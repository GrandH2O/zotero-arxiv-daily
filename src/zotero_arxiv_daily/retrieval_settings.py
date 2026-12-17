"""Helpers for the optional ``retrieval`` section of the configuration.

The retrieval settings are deliberately kept separate from the source
retrievers so that every source interprets ``lookback_days`` in the same
way: the last N calendar days in UTC, including today.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from collections.abc import Mapping


def _retrieval_value(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, Mapping):
        retrieval = config.get("retrieval")
    else:
        retrieval = getattr(config, "retrieval", None)
    if retrieval is None:
        return default
    if hasattr(retrieval, "get"):
        try:
            return retrieval.get(key, default)
        except Exception:
            pass
    return getattr(retrieval, key, default)


def get_lookback_days(config: Any) -> int | None:
    """Return the configured lookback window in days, or ``None``.

    ``None`` keeps the source-specific default behaviour (arXiv RSS,
    bioRxiv/medRxiv latest posting date, chemRxiv last 24 hours).
    """
    raw = _retrieval_value(config, "lookback_days", None)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValueError("retrieval.lookback_days must be a positive integer or null.")
    if isinstance(raw, float) and not raw.is_integer():
        raise ValueError("retrieval.lookback_days must be a positive integer or null.")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("retrieval.lookback_days must be a positive integer or null.") from exc
    if value < 1:
        raise ValueError("retrieval.lookback_days must be a positive integer or null.")
    return value


def get_max_candidates_per_source(config: Any) -> int | None:
    """Return the optional per-source candidate cap, or ``None`` for unlimited."""
    raw = _retrieval_value(config, "max_candidates_per_source", None)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValueError("retrieval.max_candidates_per_source must be a positive integer or null.")
    if isinstance(raw, float) and not raw.is_integer():
        raise ValueError(
            "retrieval.max_candidates_per_source must be a positive integer or null."
        )
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "retrieval.max_candidates_per_source must be a positive integer or null."
        ) from exc
    if value < 1:
        raise ValueError("retrieval.max_candidates_per_source must be a positive integer or null.")
    return value


def get_lookback_start(config: Any, now: datetime | None = None) -> datetime | None:
    """Return the 00:00 UTC start of the configured lookback window.

    ``lookback_days=1`` means "today (UTC) only"; ``lookback_days=2`` means
    "yesterday and today (UTC)", and so on.  Returns ``None`` when no
    lookback window is configured.
    """
    days = get_lookback_days(config)
    if days is None:
        return None
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    start_date = now.date() - timedelta(days=days - 1)
    return datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
