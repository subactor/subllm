from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .audit import ArchiveReference, CompletionAudit
from .errors import (
    PROVIDER_RATE_LIMIT_CODE,
    PROVIDER_UNAVAILABLE_CODE,
    RESPONSE_QUALITY_CODE,
    CompletionError,
)
from .generation import GenerationUsage


@dataclass(frozen=True)
class CompletionAttempt:
    provider: str
    model: str
    outcome: str
    duration_ms: int
    diagnostic_code: str | None = None


@dataclass(frozen=True)
class CompletionCacheReceipt:
    """Reuse attribution; source_usage is historical, never newly billed usage."""

    state: str
    key_digest: str = ""
    source_request_id: str | None = None
    source_archive: ArchiveReference | None = None
    content_digest: str | None = None
    source_usage: tuple[tuple[str, int | None], ...] = ()


@dataclass(frozen=True)
class CompletionResponse:
    content: str
    provider: str
    model: str
    usage: Mapping[str, Any] = field(default_factory=dict)
    finish_reason: str = ""
    attempts: tuple[CompletionAttempt, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)
    audit: CompletionAudit | None = None
    generation: GenerationUsage | None = None
    cache: CompletionCacheReceipt | None = None
    tool_calls: tuple[Mapping[str, Any], ...] = ()
    degradation: str | None = None


@dataclass(frozen=True)
class CodeEditResponse:
    provider: str
    model: str
    response: str


class _RetryableAttemptError(CompletionError):
    def __init__(
        self,
        message: str,
        *,
        outcome: str,
        provider_level: bool = True,
        diagnostic_code: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message, diagnostic_code=diagnostic_code)
        self.outcome = outcome
        self.provider_level = provider_level
        # A fixed identifier (e.g. quality.QUALITY_REASONS), never provider text.
        self.reason = reason


def _attempt_diagnostic_code(outcome: str) -> str:
    if outcome == "quota_exhausted":
        return "SUBLLM-PROVIDER-QUOTA-EXHAUSTED"
    if outcome in {"invalid_response", "quality_rejected"}:
        return RESPONSE_QUALITY_CODE
    if outcome == "http_429":
        return PROVIDER_RATE_LIMIT_CODE
    return PROVIDER_UNAVAILABLE_CODE
