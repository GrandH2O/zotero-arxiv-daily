"""Tests for the optional retrieval lookback / cap helpers."""

from datetime import datetime, timezone

import pytest
from omegaconf import OmegaConf

from zotero_arxiv_daily.retrieval_settings import (
    get_lookback_days,
    get_lookback_start,
    get_max_candidates_per_source,
)


def test_missing_retrieval_block_returns_none():
    config = OmegaConf.create({})
    assert get_lookback_days(config) is None
    assert get_max_candidates_per_source(config) is None
    assert get_lookback_start(config) is None


def test_lookback_and_cap_are_read():
    config = OmegaConf.create({"retrieval": {"lookback_days": 3, "max_candidates_per_source": 50}})
    assert get_lookback_days(config) == 3
    assert get_max_candidates_per_source(config) == 50


@pytest.mark.parametrize("bad_value", [0, -1, True, "abc", 1.5])
def test_invalid_lookback_raises_value_error(bad_value):
    config = OmegaConf.create({"retrieval": {"lookback_days": bad_value}})
    with pytest.raises(ValueError, match="lookback_days"):
        get_lookback_days(config)


@pytest.mark.parametrize("bad_value", [0, -5, True, "abc"])
def test_invalid_cap_raises_value_error(bad_value):
    config = OmegaConf.create({"retrieval": {"max_candidates_per_source": bad_value}})
    with pytest.raises(ValueError, match="max_candidates_per_source"):
        get_max_candidates_per_source(config)


def test_lookback_start_is_utc_calendar_day_inclusive():
    config = OmegaConf.create({"retrieval": {"lookback_days": 3}})
    now = datetime(2026, 12, 17, 15, 30, tzinfo=timezone.utc)
    assert get_lookback_start(config, now=now) == datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    # 1 day means today only, and a naive datetime is treated as UTC.
    config1 = OmegaConf.create({"retrieval": {"lookback_days": 1}})
    assert get_lookback_start(config1, now=datetime(2026, 12, 17, 1, 0)) == datetime(
        2026, 12, 17, 0, 0, tzinfo=timezone.utc
    )
    # Non-UTC input is converted before the calendar date is taken.
    from datetime import timedelta

    shanghai = timezone(timedelta(hours=8))
    late_local = datetime(2026, 12, 18, 2, 0, tzinfo=shanghai)  # 2026-12-17 18:00 UTC
    assert get_lookback_start(config1, now=late_local) == datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)
