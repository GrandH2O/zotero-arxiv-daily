"""Tests for keywords.mode / keywords.extractor and manual keyword lists."""

from datetime import datetime

from omegaconf import OmegaConf

from zotero_arxiv_daily.keywords import (
    extract_salient_keywords,
    normalize_for_match,
    normalize_manual_keywords,
)
from zotero_arxiv_daily.protocol import CorpusPaper


def _corpus():
    return [
        CorpusPaper(
            title="A",
            abstract="Cell-free DNA fragmentomics reveals end motifs in cancer. DNA methylation and nucleosome footprints are altered in cfDNA.",
            added_date=datetime(2026, 1, 1),
            paths=[],
        ),
        CorpusPaper(
            title="B",
            abstract="We analyze cell-free DNA (cfDNA) fragmentation patterns. End motif analysis and DNA methylation are studied in cancer patients.",
            added_date=datetime(2026, 1, 2),
            paths=[],
        ),
        CorpusPaper(
            title="C",
            abstract="Nucleosome footprinting of plasma cell-free DNA enables cancer detection. Fragmentomics and DNASE1L3 are key.",
            added_date=datetime(2026, 1, 3),
            paths=[],
        ),
    ]


def _config(**overrides):
    keywords = {
        "enabled": True,
        "mode": "auto",
        "extractor": "llm",
        "manual": [],
        "num_keywords": 5,
        "match_boost": 1.0,
    }
    keywords.update(overrides)
    return OmegaConf.create(
        {
            "keywords": keywords,
            "llm": {
                "api_mode": "chat_completion",
                "generation_kwargs": {"max_tokens": 2048, "model": "test"},
            },
        }
    )


class _ForbiddenClient:
    def __getattr__(self, name):
        raise AssertionError("LLM client must not be used in this mode")


def test_manual_mode_uses_only_manual_keywords_and_skips_llm():
    result = extract_salient_keywords(
        _corpus(),
        _ForbiddenClient(),
        _config(mode="manual", manual=["cfDNA", "Liquid Biopsy", "cfdna", "  "]),
    )
    assert result == ["cfdna", "liquid biopsy"]


def test_manual_mode_empty_warns_and_returns_empty():
    assert extract_salient_keywords(_corpus(), _ForbiddenClient(), _config(mode="manual", manual=[])) == []


def test_off_mode_returns_empty_even_with_manual_keywords():
    assert extract_salient_keywords(
        _corpus(), _ForbiddenClient(), _config(mode="off", manual=["cfDNA"])
    ) == []


def test_auto_mode_with_tfidf_extractor_never_calls_llm():
    result = extract_salient_keywords(_corpus(), _ForbiddenClient(), _config(extractor="tfidf"))
    assert result
    assert any("cell" in keyword or "dna" in keyword for keyword in result)


def test_hybrid_mode_starts_with_manual_then_appends_tfidf_without_duplicates():
    result = extract_salient_keywords(
        _corpus(),
        _ForbiddenClient(),
        _config(mode="hybrid", extractor="tfidf", manual=["cell-free DNA", "liquid biopsy"]),
    )
    assert result[:2] == ["cell-free dna", "liquid biopsy"]
    assert len(result) > 2
    keys = [normalize_for_match(keyword) for keyword in result]
    assert len(keys) == len(set(keys))


def test_unknown_mode_falls_back_to_auto_and_unknown_extractor_to_llm(monkeypatch):
    # Unknown mode -> auto.  With extractor "weird" the extractor also falls
    # back to llm, so provide a simple response via the protocol helper.
    import zotero_arxiv_daily.keywords as keywords_module

    monkeypatch.setattr(
        keywords_module,
        "_request_llm",
        lambda client, params, messages: '{"keywords": ["cfDNA", "landscape"]}',
    )
    result = extract_salient_keywords(
        _corpus(), object(), _config(mode="weird", extractor="weird")
    )
    assert result == ["cfdna", "landscape"]


def test_normalize_manual_keywords_accepts_multiline_and_commas():
    result = normalize_manual_keywords("Cell-free DNA\n liquid biopsy, cfDNA;\nEnd Motifs ")
    assert result == ["cell-free dna", "liquid biopsy", "cfdna", "end motifs"]
