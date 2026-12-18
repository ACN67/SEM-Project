"""Admin-only runtime model & API configuration with hot reload (gitignored file)."""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from threading import Lock
from typing import Literal

from pydantic import Field, field_validator

from ..config import Settings
from ..contracts.models import Model
from ..generation import ChatCompletionsClient, GenerationService
from .storage import ingest_error

ReasoningEffort = Literal["low", "medium", "high"]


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
    return cleaned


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
        client_factory=None,
    ) -> None:
        self._lock = Lock()
        self._runtime_dir = runtime_dir
        self._path = runtime_dir / "model_config.json"
        self._settings = settings
        self._orchestration = orchestration
        self._admin_knowledge = admin_knowledge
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
                self._override = {
                    "base_url": _validate_base_url(str(raw["base_url"])),
                    "model_name": str(raw["model_name"]).strip(),
                    "api_key": str(raw["api_key"]).strip(),
                    "reasoning_effort": raw.get("reasoning_effort") or None,
                    "timeout_seconds": float(raw.get("timeout_seconds") or 60.0),
                }
                self._apply_active()
        except Exception:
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

    def _apply_active(self) -> None:
        from ..orchestration import FIXED_WRITER_MODEL_ID, FixedWriter

        _, active = self._active_raw()
        if active is None:
            self._orchestration.generation = GenerationService(FixedWriter())
            self._orchestration.model_id = FIXED_WRITER_MODEL_ID
            if self._admin_knowledge is not None:
                self._admin_knowledge.llm_completer = None
            return
        client = self._client_factory(
            active["base_url"],
            active["model_name"],
            active["api_key"],
            timeout=active["timeout_seconds"],
            reasoning_effort=active["reasoning_effort"],
        )
        self._orchestration.generation = GenerationService(client)
        self._orchestration.model_id = active["model_name"]
        if self._admin_knowledge is not None:
            quick_client = self._client_factory(
                active["base_url"],
                active["model_name"],
                active["api_key"],
                timeout=min(5.0, active["timeout_seconds"]),
                reasoning_effort=None,
            )
            self._admin_knowledge.llm_completer = quick_client.complete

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
            _, current = self._active_raw()
            api_key = payload.api_key or (current["api_key"] if current else None)
            if not api_key:
                raise ingest_error("INVALID_REQUEST", "首次配置模型时请填写 API Key。")
            saved = {
                "base_url": payload.base_url,
                "model_name": payload.model_name,
                "api_key": api_key,
                "reasoning_effort": payload.reasoning_effort,
                "timeout_seconds": payload.timeout_seconds,
            }
            self._runtime_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
            self._override = saved
            self._apply_active()
        return self.get_public_config()

    def reset(self) -> dict:
        with self._lock:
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
        api_key = override.api_key or (current["api_key"] if current else None)
        reasoning_effort = (
            override.reasoning_effort
            if "reasoning_effort" in override.model_fields_set
            else (current["reasoning_effort"] if current else None)
        )
        timeout = override.timeout_seconds or (current["timeout_seconds"] if current else 20.0)
        if not base_url or not model_name or not api_key:
            raise ingest_error("INVALID_REQUEST", "请先填写完整的 API 请求地址、模型名称与 API Key。")

        started = time.perf_counter()
        try:
            client = self._client_factory(
                base_url,
                model_name,
                api_key,
                timeout=min(25.0, float(timeout)),
                reasoning_effort=reasoning_effort,
            )
            reply = client.complete("仅回复 OK 两个字母。", "ping")
            elapsed = int((time.perf_counter() - started) * 1000)
            preview = (reply or "").strip()[:40]
            return {
                "ok": True,
                "model_name": model_name,
                "latency_ms": elapsed,
                "message": f"连接成功（{elapsed} ms），模型返回：{preview or 'OK'}",
            }
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            detail = str(exc).replace(api_key, "***")
            return {
                "ok": False,
                "model_name": model_name,
                "latency_ms": elapsed,
                "message": f"连接失败：{detail[:240]}",
            }
