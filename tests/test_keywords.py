"""Tests for zotero_arxiv_daily.keywords and keyword rendering."""

from datetime import datetime

import pytest
from omegaconf import OmegaConf

from tests.canned_responses import make_sample_paper
from zotero_arxiv_daily.construct_email import render_email
from zotero_arxiv_daily.keywords import (
    apply_keyword_priority,
    build_keyword_prompt,
    extract_salient_keywords,
    fallback_extract_keywords,
    match_keywords,
    normalize_for_match,
    normalize_keyword,
    parse_keywords,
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


def _keyword_config(enabled=True, num_keywords=5, match_boost=1.0):
    return OmegaConf.create(
        {
            "keywords": {
                "enabled": enabled,
                "num_keywords": num_keywords,
                "match_boost": match_boost,
            },
            "llm": {
                "api_mode": "chat_completion",
                "generation_kwargs": {"max_tokens": 16384, "model": "gpt-4o-mini"},
            },
        }
    )


# ---------------------------------------------------------------------------
# normalization / parsing
# ---------------------------------------------------------------------------


def test_normalize_for_match_handles_hyphen_punctuation_and_unicode():
    assert normalize_for_match("Cell-free DNA / cfDNA — α-synuclein") == "cell free dna cfdna α synuclein"
    assert normalize_for_match(None) == ""


def test_normalize_keyword_strips_bullets_and_lowercases():
    assert normalize_keyword("  1. Cell-free DNA.  ") == "cell-free dna"
    assert normalize_keyword("- DNASE1L3") == "dnase1l3"
    assert normalize_keyword(123) == ""
    assert normalize_keyword(None) == ""


def test_parse_keywords_accepts_json_fenced_json_and_list():
    assert parse_keywords('{"keywords": ["cfDNA", "Cell-free DNA", "DNASE1L3"]}') == [
        "cfdna",
        "cell-free dna",
        "dnase1l3",
    ]
    assert parse_keywords('```json\n{"keywords": ["alpha", "beta"]}\n```') == ["alpha", "beta"]
    assert parse_keywords('["alpha", "beta"]') == ["alpha", "beta"]
    assert parse_keywords('Here are the keywords: {"keywords": ["alpha", "beta"]}') == ["alpha", "beta"]


def test_parse_keywords_filters_generic_terms_and_limits_count():
    text = '{"keywords": ["study", "cell-free dna", "cell-free dna", "paper", "alpha", "beta", "gamma"]}'
    assert parse_keywords(text, max_keywords=2) == ["cell-free dna", "alpha"]


def test_parse_keywords_accepts_plain_lines_as_last_resort():
    assert parse_keywords("1. cell-free dna\n2. dnase1l3\n3. end motifs") == [
        "cell-free dna",
        "dnase1l3",
        "end motifs",
    ]


def test_parse_keywords_returns_empty_for_missing_or_garbage():
    assert parse_keywords(None) == []
    assert parse_keywords("   ") == []
    assert parse_keywords('{"keywords": "not a list"}') == []


# ---------------------------------------------------------------------------
# matching / boosting
# ---------------------------------------------------------------------------


def test_match_keywords_handles_hyphen_and_simple_plural():
    text = "We study cell-free DNA and altered end motif profiles in cfDNA."
    assert match_keywords(text, ["cell-free DNA", "end motifs", "absent term"]) == [
        "cell-free DNA",
        "end motifs",
    ]


def test_match_keywords_uses_word_boundaries():
    assert match_keywords("cfDNA is not plain DNA", ["dna"]) == ["dna"]
    assert match_keywords("cfDNA is not plain DNA", ["cfdna"]) == ["cfdna"]


def test_match_keywords_deduplicates_by_normalized_form():
    assert match_keywords("Cell-free DNA in cfDNA", ["Cell-free DNA", "cell free dna"]) == [
        "Cell-free DNA"
    ]


def test_apply_keyword_priority_boosts_annotates_and_sorts():
    papers = [
        make_sample_paper(title="Alpha", abstract="no match here", score=5.0),
        make_sample_paper(title="Beta", abstract="widget engineering here", score=2.0),
        make_sample_paper(title="Gamma", abstract="a novel approach", score=3.0),
    ]
    result = apply_keyword_priority(papers, ["widget engineering", "novel approach"], boost=1.5)

    assert [p.title for p in result] == ["Alpha", "Gamma", "Beta"]
    assert result[0].score == 5.0
    assert result[0].matched_keywords == []
    assert result[1].score == 4.5
    assert result[1].matched_keywords == ["novel approach"]
    assert result[2].score == 3.5
    assert result[2].matched_keywords == ["widget engineering"]


def test_apply_keyword_priority_zero_boost_does_not_change_scores():
    papers = [
        make_sample_paper(title="Alpha", abstract="no match", score=5.0),
        make_sample_paper(title="Beta", abstract="widget engineering", score=2.0),
    ]
    result = apply_keyword_priority(papers, ["widget engineering"], boost=0)
    assert [p.title for p in result] == ["Alpha", "Beta"]
    assert [p.score for p in result] == [5.0, 2.0]
    assert result[1].matched_keywords == ["widget engineering"]


# ---------------------------------------------------------------------------
# prompt / extraction
# ---------------------------------------------------------------------------


def test_build_keyword_prompt_deduplicates_whitespace_and_abstracts():
    corpus = [
        CorpusPaper(title="A", abstract="Same abstract.", added_date=datetime(2026, 1, 1), paths=[]),
        CorpusPaper(title="B", abstract="  Same   abstract. ", added_date=datetime(2026, 1, 2), paths=[]),
        CorpusPaper(title="C", abstract="Another abstract.", added_date=datetime(2026, 1, 3), paths=[]),
    ]
    prompt, count = build_keyword_prompt(corpus)
    assert count == 2
    assert prompt.count("Same abstract.") == 1
    assert "[1]" in prompt and "[2]" in prompt
    assert "unique abstracts" in prompt


def test_fallback_extract_keywords_returns_meaningful_terms():
    keywords = fallback_extract_keywords(_corpus(), max_keywords=8)
    assert 0 < len(keywords) <= 8
    assert all(keyword == keyword.lower() for keyword in keywords)
    assert "cell-free dna" in keywords
    assert len({normalize_for_match(k) for k in keywords}) == len(keywords)


def test_extract_salient_keywords_uses_llm_and_limits_output_tokens(monkeypatch):
    captured = {}

    def fake_request_llm(openai_client, llm_params, messages):
        captured["llm_params"] = llm_params
        captured["messages"] = messages
        return '{"keywords": ["Alpha", "Beta", "Gamma", "Delta"]}'

    monkeypatch.setattr("zotero_arxiv_daily.keywords._request_llm", fake_request_llm)
    config = _keyword_config(num_keywords=3)
    keywords = extract_salient_keywords(_corpus(), object(), config)

    assert keywords == ["alpha", "beta", "gamma"]
    assert captured["llm_params"]["generation_kwargs"]["max_tokens"] == 512
    assert captured["llm_params"]["generation_kwargs"]["model"] == "gpt-4o-mini"
    assert captured["llm_params"]["api_mode"] == "chat_completion"
    assert "Cell-free DNA fragmentomics" in captured["messages"][1]["content"]


def test_extract_salient_keywords_disabled_returns_empty_without_calling_llm(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("LLM should not be called when keywords are disabled")

    monkeypatch.setattr("zotero_arxiv_daily.keywords._request_llm", fail)
    assert extract_salient_keywords(_corpus(), object(), _keyword_config(enabled=False)) == []


@pytest.mark.parametrize("bad_response", ["not json at all", RuntimeError("api down")])
def test_extract_salient_keywords_falls_back_when_llm_fails(monkeypatch, bad_response):
    def fake_request_llm(openai_client, llm_params, messages):
        if isinstance(bad_response, Exception):
            raise bad_response
        return bad_response

    monkeypatch.setattr("zotero_arxiv_daily.keywords._request_llm", fake_request_llm)
    keywords = extract_salient_keywords(_corpus(), object(), _keyword_config())
    assert keywords
    assert "cell-free dna" in keywords


# ---------------------------------------------------------------------------
# email rendering / config defaults
# ---------------------------------------------------------------------------


def test_render_email_shows_keywords_and_matched_keywords():
    paper = make_sample_paper(title="Matched Paper", matched_keywords=["widget engineering"])
    html = render_email([paper], keywords=["widget engineering", "novel approach"])
    assert "Keywords from your Zotero abstracts" in html
    assert "widget engineering" in html
    assert "novel approach" in html
    assert "Matched Keywords:" in html


def test_render_email_without_keywords_keeps_existing_markup():
    paper = make_sample_paper(title="Plain Paper")
    html = render_email([paper])
    assert "Keywords from your Zotero abstracts" not in html
    assert "Matched Keywords:" not in html
    assert "Plain Paper" in html


def test_keywords_base_config_defaults_to_disabled(config):
    assert config.keywords.enabled is False
    assert config.keywords.num_keywords == 12
    assert config.keywords.match_boost == 1.0
