"""Dependency providers and wiring helpers for the 3:4 workbench router."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app import vision
from app.main_3_4.orchestrator import (
    FetcherLike,
    OrchestrationResult,
    generate_candidates_for_item,
)
from app.main_3_4.review import VisionReviewer
from app.main_3_4.scan_transport import CdpScanDriver
from app.main_3_4.scanner import QianniuScanTransport
from app.main_3_4.source_fetcher import HttpSourceImageFetcher
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.main_3_4.writeback import WritebackContract
from app.vision_magpie import validate_magpie_base_url

CandidateGeneratorFn = Callable[..., Awaitable[OrchestrationResult]]


def get_vision_reviewer() -> VisionReviewer | None:
    """Build ``MagpieVisionReviewer`` when Magpie key + https base exist."""
    key = vision.get_magpie_api_key()
    base = vision.get_magpie_base_url()
    if not key or not base:
        return None
    try:
        validate_magpie_base_url(base)
    except vision.VisionConfigError:
        return None
    return MagpieVisionReviewer()


def get_writeback_contract() -> WritebackContract:
    """Dependency hook for verified writeback route + session; fail-closed."""
    return WritebackContract()


def get_scan_driver() -> CdpScanDriver | QianniuScanTransport | None:
    """Dependency hook for an injected CDP scan driver; defaults to None."""
    return None


def get_source_fetcher() -> FetcherLike:
    """Dependency hook for source-image downloads; defaults to SSRF-safe httpx."""
    return HttpSourceImageFetcher()


def get_candidate_generator() -> CandidateGeneratorFn:
    """Dependency hook returning the candidate generation orchestrator."""
    return generate_candidates_for_item


def monotonic_iso_clock(after_iso: str | None) -> Callable[[], str]:
    """Return a clock strictly later than *after_iso* for ordered retries."""

    def _clock() -> str:
        now_dt = datetime.now(UTC)
        if after_iso:
            try:
                prev_dt = datetime.fromisoformat(after_iso)
                if prev_dt.tzinfo is None:
                    prev_dt = prev_dt.replace(tzinfo=UTC)
                if now_dt <= prev_dt:
                    now_dt = prev_dt + timedelta(microseconds=1)
            except ValueError:
                pass
        return now_dt.isoformat()

    return _clock


def format_scan_error_detail(exc: Any) -> str:
    """Format ``<CODE>: <evidence>`` for ScanResponse.detail."""
    evidence = (getattr(exc, 'evidence', '') or '').strip()
    message = (getattr(exc, 'message', '') or '').strip()
    code = getattr(getattr(exc, 'code', None), 'value', 'SCAN_ERROR')
    reason = evidence or message or 'scan failed'
    return f'{code}: {reason}'
