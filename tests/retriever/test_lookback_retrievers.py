"""Tests for retrieval.lookback_days / max_candidates_per_source integration."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from omegaconf import open_dict

import zotero_arxiv_daily.retriever.arxiv_retriever as arxiv_retriever
from zotero_arxiv_daily.retriever.arxiv_retriever import ArxivRetriever
from zotero_arxiv_daily.retriever.biorxiv_retriever import BiorxivRetriever


def _fake_arxiv(title, published, primary_category, entry_id):
    return SimpleNamespace(
        title=title,
        authors=[SimpleNamespace(name="Test Author")],
        summary="Test abstract",
        pdf_url=f"https://arxiv.org/pdf/{entry_id}",
        entry_id=f"https://arxiv.org/abs/{entry_id}",
        source_url=lambda: f"https://arxiv.org/e-print/{entry_id}",
        published=published,
        primary_category=primary_category,
    )


def test_arxiv_lookback_uses_date_query_and_filters_primary_categories(config, monkeypatch):
    now = datetime.now(timezone.utc)
    in_window = now - timedelta(minutes=30)
    earlier = now - timedelta(minutes=40)
    too_old = now - timedelta(days=10)
    target = _fake_arxiv("Target paper", in_window, "cs.LG", "2612.00001")
    cross = _fake_arxiv("Cross-listed paper", earlier, "cs.CL", "2612.00002")
    old = _fake_arxiv("Old paper", too_old, "cs.LG", "2612.00003")
    captured = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def results(self, search):
            captured["query"] = search.query
            captured["max_results"] = search.max_results
            return iter([old, cross, target])

    monkeypatch.setattr(arxiv_retriever.arxiv, "Client", FakeClient)
    with open_dict(config.source.arxiv):
        config.source.arxiv.category = ["cs.LG"]
        config.source.arxiv.include_cross_list = False
    with open_dict(config.retrieval):
        config.retrieval.lookback_days = 2

    retriever = ArxivRetriever(config)
    raw = retriever._retrieve_raw_papers()

    assert [paper.title for paper in raw] == ["Target paper"]
    assert "submittedDate:[" in captured["query"]
    assert "cat:cs.LG" in captured["query"]
    assert captured["client_kwargs"]["delay_seconds"] == 3.0
    assert captured["client_kwargs"]["num_retries"] == 3

    # include_cross_list=true keeps both primary and cross-listed papers and
    # max_candidates_per_source caps the number of API results requested.
    with open_dict(config.source.arxiv):
        config.source.arxiv.include_cross_list = True
    with open_dict(config.retrieval):
        config.retrieval.max_candidates_per_source = 5
    raw = ArxivRetriever(config)._retrieve_raw_papers()
    assert [paper.title for paper in raw] == ["Target paper", "Cross-listed paper"]
    assert captured["max_results"] == 5


def test_biorxiv_lookback_uses_date_interval_and_paginates(config, monkeypatch):
    import requests

    now = datetime.now(timezone.utc).date()
    today = now.isoformat()
    yesterday = (now - timedelta(days=1)).isoformat()
    lookback_start = (now - timedelta(days=2)).isoformat()  # lookback_days=3 includes today
    too_old = (now - timedelta(days=5)).isoformat()
    records = [
        {"doi": "10.1101/a", "date": yesterday, "category": "bioinformatics"},
        {"doi": "10.1101/b", "date": today, "category": "bioinformatics"},
        {"doi": "10.1101/c", "date": yesterday, "category": "genomics"},
        {"doi": "10.1101/d", "date": too_old, "category": "bioinformatics"},
    ]
    pages = {
        0: {"messages": [{"status": "ok", "total": "3"}], "collection": records[:2]},
        2: {"messages": [{"status": "ok", "total": "3"}], "collection": records[2:3]},
    }
    requested = []

    def _patched_get(url, **kwargs):
        requested.append(url)
        cursor = int(url.rstrip("/").split("/")[-1])
        response = SimpleNamespace(raise_for_status=lambda: None)
        response.json = lambda: pages[cursor]
        return response

    monkeypatch.setattr(requests, "get", _patched_get)
    monkeypatch.setattr("zotero_arxiv_daily.retriever.base.sleep", lambda _: None)
    monkeypatch.setattr(BiorxivRetriever, "page_size", 2)
    with open_dict(config.source):
        config.source.biorxiv = {"category": ["bioinformatics"]}
    with open_dict(config.retrieval):
        config.retrieval.lookback_days = 3

    raw = BiorxivRetriever(config)._retrieve_raw_papers()

    assert [item["doi"] for item in raw] == ["10.1101/b", "10.1101/a"]
    assert len(requested) == 2
    assert f"/biorxiv/{lookback_start}/{today}/0" in requested[0]
    assert f"/biorxiv/{lookback_start}/{today}/2" in requested[1]


def test_base_retriever_applies_max_candidates_cap(config, monkeypatch):
    import requests

    # Two biorxiv items on the latest date, but the cap is 1.
    response = {
        "messages": [{"status": "ok"}],
        "collection": [
            {
                "date": "2026-12-17", "category": "bioinformatics", "title": "first",
                "authors": "A; B", "abstract": "abstract", "doi": "10.1101/first", "version": "1",
            },
            {
                "date": "2026-12-17", "category": "bioinformatics", "title": "second",
                "authors": "C; D", "abstract": "abstract", "doi": "10.1101/second", "version": "1",
            },
        ],
    }

    def _patched_get(url, **kwargs):
        resp = SimpleNamespace(raise_for_status=lambda: None)
        resp.json = lambda: response
        return resp

    monkeypatch.setattr(requests, "get", _patched_get)
    monkeypatch.setattr("zotero_arxiv_daily.retriever.base.sleep", lambda _: None)
    with open_dict(config.source):
        config.source.biorxiv = {"category": ["bioinformatics"]}
    with open_dict(config.retrieval):
        config.retrieval.lookback_days = None
        config.retrieval.max_candidates_per_source = 1

    retriever = BiorxivRetriever(config)
    raw = retriever._retrieve_raw_papers()
    assert [item["title"] for item in raw] == ["first", "second"]

    converted = retriever.retrieve_papers()
    assert len(converted) == 1


def _set_arxiv_lookback_config(config):
    with open_dict(config.source.arxiv):
        config.source.arxiv.category = ["cs.LG"]
        config.source.arxiv.include_cross_list = False
    with open_dict(config.retrieval):
        config.retrieval.lookback_days = 2


def test_arxiv_date_query_retries_http_429_then_succeeds(config, monkeypatch):
    now = datetime.now(timezone.utc)
    target = _fake_arxiv("Target paper", now - timedelta(minutes=5), "cs.LG", "2612.00001")
    calls = []
    sleeps = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def results(self, search):
            calls.append(1)

            def _results():
                if len(calls) <= 2:
                    raise arxiv_retriever.arxiv.HTTPError("https://export.arxiv.org/api/query", 0, 429)
                yield target

            return _results()

    monkeypatch.setattr(arxiv_retriever.arxiv, "Client", FakeClient)
    monkeypatch.setattr(arxiv_retriever, "sleep", lambda seconds: sleeps.append(seconds))
    _set_arxiv_lookback_config(config)

    raw = ArxivRetriever(config)._retrieve_raw_papers()

    assert [paper.title for paper in raw] == ["Target paper"]
    assert len(calls) == 3
    assert sleeps == [30, 60]


def test_arxiv_date_query_raises_after_repeated_429(config, monkeypatch):
    calls = []
    sleeps = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def results(self, search):
            calls.append(1)
            raise arxiv_retriever.arxiv.HTTPError("https://export.arxiv.org/api/query", 0, 429)

    monkeypatch.setattr(arxiv_retriever.arxiv, "Client", FakeClient)
    monkeypatch.setattr(arxiv_retriever, "sleep", lambda seconds: sleeps.append(seconds))
    _set_arxiv_lookback_config(config)

    with pytest.raises(arxiv_retriever.arxiv.HTTPError) as exc_info:
        ArxivRetriever(config)._retrieve_raw_papers()

    assert exc_info.value.status == 429
    assert len(calls) == arxiv_retriever.ARXIV_429_MAX_ATTEMPTS
    assert sleeps == [30, 60, 90, 120]


def test_arxiv_date_query_does_not_retry_non_429_http_error(config, monkeypatch):
    calls = []
    sleeps = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def results(self, search):
            calls.append(1)
            raise arxiv_retriever.arxiv.HTTPError("https://export.arxiv.org/api/query", 0, 503)

    monkeypatch.setattr(arxiv_retriever.arxiv, "Client", FakeClient)
    monkeypatch.setattr(arxiv_retriever, "sleep", lambda seconds: sleeps.append(seconds))
    _set_arxiv_lookback_config(config)

    with pytest.raises(arxiv_retriever.arxiv.HTTPError) as exc_info:
        ArxivRetriever(config)._retrieve_raw_papers()

    assert exc_info.value.status == 503
    assert len(calls) == 1
    assert sleeps == []
