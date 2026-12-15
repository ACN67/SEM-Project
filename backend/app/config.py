"""Process configuration from environment variables (see .env.example)."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path


def _decimal(value: str | None, default: Decimal) -> Decimal:
    try:
        result=Decimal(value) if value is not None and value!='' else default
    except InvalidOperation as exc:
        raise ValueError("invalid budget configuration") from exc
    if not result.is_finite():
        raise ValueError("budget must be finite")
    return result


@dataclass
class Settings:
    database_url: str | None
    model_base_url: str | None
    model_name: str | None
    model_api_key: str | None
    runtime_dir: Path
    admin_credential: str | None
    budget_cny: Decimal
    per_call_reserve_cny: Decimal
    top_k: int
    libreoffice_bin: Path | None = None
    pdf_convert_timeout_seconds: float = 90.0
    chapter_concurrency: int = 2
    model_reasoning_effort: str | None = None
    model_timeout_seconds: float = 60.0

    def __post_init__(self):
        if type(self.chapter_concurrency) is not int or not 1 <= self.chapter_concurrency <= 3:
            raise ValueError("CHAPTER_CONCURRENCY must be an integer from 1 to 3")
        if not math.isfinite(self.model_timeout_seconds) or self.model_timeout_seconds <= 0:
            raise ValueError("MODEL_TIMEOUT_SECONDS must be positive and finite")
        if self.model_reasoning_effort is not None and self.model_reasoning_effort not in ("low", "medium", "high"):
            raise ValueError("MODEL_REASONING_EFFORT must be low, medium, or high")
        if not math.isfinite(self.pdf_convert_timeout_seconds) or self.pdf_convert_timeout_seconds <= 0:
            raise ValueError("PDF_CONVERT_TIMEOUT_SECONDS must be positive and finite")
        if not self.budget_cny.is_finite() or self.budget_cny<0:
            raise ValueError("budget must be nonnegative and finite")
        if not self.per_call_reserve_cny.is_finite() or self.per_call_reserve_cny<=0:
            raise ValueError("per-call reservation must be positive and finite")

    @classmethod
    def from_env(cls, env: dict | None = None) -> Settings:
        source = os.environ if env is None else env
        database_url = (source.get("DATABASE_URL") or "").strip() or None
        libreoffice_bin = (source.get("LIBREOFFICE_BIN") or "").strip()
        return cls(
            database_url=database_url,
            model_base_url=(source.get("MODEL_BASE_URL") or "").strip() or None,
            model_name=(source.get("MODEL_NAME") or "").strip() or None,
            model_api_key=(source.get("MODEL_API_KEY") or "").strip() or None,
            runtime_dir=Path(source.get("RUNTIME_DIR") or "./runtime"),
            admin_credential=(source.get("ADMIN_CREDENTIAL") or "").strip() or None,
            budget_cny=_decimal(source.get("BUDGET_CNY"), Decimal("100.00")),
            per_call_reserve_cny=_decimal(source.get("PER_CALL_RESERVE_CNY"), Decimal("0.10")),
            chapter_concurrency=int(source.get("CHAPTER_CONCURRENCY", "2")),
            top_k=int(source.get("RETRIEVAL_TOP_K") or "10"),
            libreoffice_bin=Path(libreoffice_bin) if libreoffice_bin else None,
            pdf_convert_timeout_seconds=float(source.get("PDF_CONVERT_TIMEOUT_SECONDS", "90.0")),
            model_reasoning_effort=(source.get("MODEL_REASONING_EFFORT") or "").strip() or None,
            model_timeout_seconds=float(source.get("MODEL_TIMEOUT_SECONDS", "60.0")),
        )

    @property
    def model_configured(self) -> bool:
        return bool(
            self.model_base_url and self.model_name and self.model_api_key
        )
