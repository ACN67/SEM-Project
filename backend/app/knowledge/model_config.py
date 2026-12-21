"""Admin-only runtime model & API configuration with hot reload (gitignored file)."""
from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from ..config import Settings
from ..contracts.models import ErrorInfo, Model
from ..contracts.services import ServiceError
from ..generation import ChatCompletionsClient, GenerationService
from .storage import ingest_error

ReasoningEffort = Literal["low", "medium", "high"]
logger = logging.getLogger(__name__)


def mask_api_key(key: str | None) -> str:
    raw = (key or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "****"
    return f"{raw[:4]}****{raw[-4:]}"


def _validate_base_url(value: str) -> str:
    cleaned = value.strip().rstrip("/")
    if not cleaned.startswith(("http://", "https://")):
        raise ValueError("API 请求地址必须以 http:// 或 https:// 开头。")
    parts = urlsplit(cleaned)
    if not parts.hostname or parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError("API 请求地址格式无效，请勿包含查询参数、锚点或内嵌凭据。")
    return cleaned


def _url_origin(url: str | None) -> tuple[str, str, int] | None:
    if not url:
        return None
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.hostname:
        return None
    default_port = 443 if parts.scheme.lower() == "https" else 80
    return (parts.scheme.lower(), parts.hostname.lower(), parts.port or default_port)


class ModelConfigUpdate(Model):
    base_url: str = Field(min_length=1, max_length=512)
    model_name: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=512)
    reasoning_effort: ReasoningEffort | None = None
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)

    @field_validator("base_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        return _validate_base_url(value)

    @field_validator("api_key", "reasoning_effort", mode="before")
    @classmethod
    def empty_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def check_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("超时时间必须是有限正数。")
        return value


class ModelConfigTest(Model):
    base_url: str | None = Field(default=None, max_length=512)
    model_name: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=512)
    reasoning_effort: ReasoningEffort | None = None
    timeout_seconds: float | None = Field(default=None, gt=0, le=600)

    @field_validator("base_url", "model_name", "api_key", "reasoning_effort", mode="before")
    @classmethod
    def empty_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("base_url")
    @classmethod
    def check_url(cls, value: str | None) -> str | None:
        return _validate_base_url(value) if value is not None else None


class RuntimeModelConfigManager:
    """Manage admin-configured LLM endpoint/model/reasoning_effort without restarting."""

    def __init__(
        self,
        *,
        runtime_dir: Path,
        settings: Settings,
        orchestration,
        admin_knowledge=None,
        store=None,
        client_factory=None,
    ) -> None:
        self._lock = Lock()
        self._runtime_dir = runtime_dir
        self._path = runtime_dir / "model_config.json"
        self._settings = settings
        self._orchestration = orchestration
        self._admin_knowledge = admin_knowledge
        self._store = store
        self._client_factory = client_factory or self._default_client_factory
        self._override: dict | None = None
        self._load_saved()

    @staticmethod
    def _default_client_factory(
        base_url: str,
        model_name: str,
        api_key: str,
        *,
        timeout: float,
        reasoning_effort: str | None,
    ):
        return ChatCompletionsClient(
            base_url,
            model_name,
            api_key,
            timeout=timeout,
            reasoning_effort=reasoning_effort,
        )

    def _build_clients(self, active: dict):
        try:
            client = self._client_factory(
                active["base_url"],
                active["model_name"],
                active["api_key"],
                timeout=active["timeout_seconds"],
                reasoning_effort=active["reasoning_effort"],
            )
            quick_client = self._client_factory(
                active["base_url"],
                active["model_name"],
                active["api_key"],
                timeout=min(5.0, active["timeout_seconds"]),
                reasoning_effort=None,
            )
            return client, quick_client
        except ValueError as exc:
            raise ingest_error("INVALID_REQUEST", f"模型配置无效：{exc}") from exc

    def _load_saved(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if (
                isinstance(raw, dict)
                and raw.get("base_url")
                and raw.get("model_name")
                and raw.get("api_key")
            ):
                candidate = {
                    "base_url": _validate_base_url(str(raw["base_url"])),
                    "model_name": str(raw["model_name"]).strip(),
                    "api_key": str(raw["api_key"]).strip(),
                    "reasoning_effort": raw.get("reasoning_effort") or None,
                    "timeout_seconds": float(raw.get("timeout_seconds") or 60.0),
                }
                client, quick_client = self._build_clients(candidate)
                self._override = candidate
                self._apply_clients(candidate["model_name"], client, quick_client)
        except Exception as exc:
            logger.warning("Ignoring invalid saved model_config.json: %s", exc)
            self._override = None

    def _active_raw(self) -> tuple[str, dict | None]:
        if self._override is not None:
            return "runtime", dict(self._override)
        if self._settings.model_configured:
            return "env", {
                "base_url": self._settings.model_base_url,
                "model_name": self._settings.model_name,
                "api_key": self._settings.model_api_key,
                "reasoning_effort": self._settings.model_reasoning_effort,
                "timeout_seconds": self._settings.model_timeout_seconds,
            }
        return "demo", None

    def _apply_clients(self, model_name: str, client, quick_client) -> None:
        self._orchestration.generation = GenerationService(client)
        self._orchestration.model_id = model_name
        if self._admin_knowledge is not None:
            self._admin_knowledge.llm_completer = quick_client.complete

    def _apply_active(self) -> None:
        from ..orchestration import FIXED_WRITER_MODEL_ID, FixedWriter

        _, active = self._active_raw()
        if active is None:
            self._orchestration.generation = GenerationService(FixedWriter())
            self._orchestration.model_id = FIXED_WRITER_MODEL_ID
            if self._admin_knowledge is not None:
                self._admin_knowledge.llm_completer = None
            return
        client, quick_client = self._build_clients(active)
        self._apply_clients(active["model_name"], client, quick_client)

    def _reject_if_jobs_active(self) -> None:
        if self._store is not None and hasattr(self._store, "has_active_jobs") and self._store.has_active_jobs():
            raise ServiceError(
                ErrorInfo(
                    code="KB_CONFLICT",
                    message="当前有报告正在生成，请等待任务结束后再切换模型配置。",
                    retryable=True,
                    details={},
                )
            )

    def _resolve_api_key(self, submitted_key: str | None, target_url: str, current: dict | None) -> str:
        if submitted_key:
            return submitted_key
        if current and current.get("api_key"):
            if _url_origin(target_url) != _url_origin(current.get("base_url")):
                raise ingest_error(
                    "INVALID_REQUEST",
                    "已更换 API 服务地址，请重新填写对应的 API Key。",
                )
            return current["api_key"]
        raise ingest_error("INVALID_REQUEST", "首次配置模型时请填写 API Key。")

    def get_public_config(self) -> dict:
        with self._lock:
            source, active = self._active_raw()
            if active is None:
                return {
                    "source": "demo",
                    "configured": False,
                    "base_url": self._settings.model_base_url or "",
                    "model_name": self._settings.model_name or "",
                    "reasoning_effort": self._settings.model_reasoning_effort,
                    "timeout_seconds": self._settings.model_timeout_seconds,
                    "api_key_configured": False,
                    "api_key_masked": "",
                }
            return {
                "source": source,
                "configured": True,
                "base_url": active["base_url"],
                "model_name": active["model_name"],
                "reasoning_effort": active["reasoning_effort"],
                "timeout_seconds": active["timeout_seconds"],
                "api_key_configured": True,
                "api_key_masked": mask_api_key(active["api_key"]),
            }

    def update(self, payload: ModelConfigUpdate) -> dict:
        with self._lock:
            self._reject_if_jobs_active()
            _, current = self._active_raw()
            api_key = self._resolve_api_key(payload.api_key, payload.base_url, current)
            candidate = {
                "base_url": payload.base_url,
                "model_name": payload.model_name,
                "api_key": api_key,
                "reasoning_effort": payload.reasoning_effort,
                "timeout_seconds": payload.timeout_seconds,
            }
            # Validate and construct clients BEFORE touching disk or runtime state.
            client, quick_client = self._build_clients(candidate)
            self._runtime_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(candidate, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
            self._override = candidate
            self._apply_clients(candidate["model_name"], client, quick_client)
        return self.get_public_config()

    def reset(self) -> dict:
        with self._lock:
            self._reject_if_jobs_active()
            if self._path.exists():
                self._path.unlink()
            self._override = None
            self._apply_active()
        return self.get_public_config()

    def test_connection(self, payload: ModelConfigTest | None = None) -> dict:
        with self._lock:
            _, current = self._active_raw()
        override = payload or ModelConfigTest()
        base_url = override.base_url or (current["base_url"] if current else None)
        model_name = override.model_name or (current["model_name"] if current else None)
        if not base_url or not model_name:
            raise ingest_error("INVALID_REQUEST", "请先填写完整的 API 请求地址与模型名称。")
        api_key = self._resolve_api_key(override.api_key, base_url, current)
        reasoning_effort = (
            override.reasoning_effort
            if "reasoning_effort" in override.model_fields_set
            else (current["reasoning_effort"] if current else None)
        )
        timeout = override.timeout_seconds or (current["timeout_seconds"] if current else 20.0)

        started = time.perf_counter()
        try:
            client = self._client_factory(
                base_url,
                model_name,
                api_key,
                timeout=min(25.0, float(timeout)),
                reasoning_effort=reasoning_effort,
            )
            reply = client.complete(
                '仅返回一个合法 JSON 对象：{"ok": true}。',
                "请返回 JSON 格式的连通性测试结果。",
            )
            elapsed = int((time.perf_counter() - started) * 1000)
            preview = (reply or "").strip()[:60]
            return {
                "ok": True,
                "model_name": model_name,
                "latency_ms": elapsed,
                "message": f"连接成功（{elapsed} ms），模型返回：{preview or 'OK'}",
            }
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            if isinstance(exc, ServiceError):
                status = exc.error.details.get("status")
                extra = f"（HTTP {status}）" if status else ""
                detail = f"{exc.error.message}{extra}"
            else:
                detail = str(exc)
            detail = detail.replace(api_key, "***")
            return {
                "ok": False,
                "model_name": model_name,
                "latency_ms": elapsed,
                "message": f"连接失败（超时上限 25 秒）：{detail[:240]}",
            }
