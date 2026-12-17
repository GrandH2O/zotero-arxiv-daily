"""Extract salient keywords from Zotero abstracts and prioritize matching papers.

The workflow is intentionally simple and robust:

1. Deduplicate the Zotero abstracts and ask the configured LLM for a short,
   ordered list of salient keywords (JSON only).
2. If the LLM call or JSON parsing fails, fall back to a local TF-IDF keyword
   extractor, so the pipeline never becomes dependent on a second LLM call.
3. Match each keyword against every candidate paper (title + abstract).
   Every matched keyword adds ``keywords.match_boost`` to the semantic
   relevance score produced by the reranker.  When ``match_boost`` is 0 the
   keywords are only displayed and do not affect ranking.

The optional ``keywords.mode`` setting controls where the keyword list comes
from: ``auto`` (default: LLM, with TF-IDF fallback), ``manual`` (only
``keywords.manual``), ``hybrid`` (manual keywords first, then automatically
extracted ones), or ``off``.  ``keywords.extractor`` can be ``llm`` (default)
or ``tfidf`` for the automatic part.
"""

from __future__ import annotations

import json
import re
from typing import Any

from loguru import logger
from omegaconf import DictConfig

from .protocol import CorpusPaper, Paper, _request_llm

# Also used by the test stubs in tests/canned_responses.py to recognize the
# keyword request.  Keep the prompt starting with this exact sentence.
KEYWORD_EXTRACTION_MARKER = (
    "You are a research assistant who extracts salient research keywords from a Zotero library."
)

KEYWORD_SYSTEM_PROMPT = (
    f"{KEYWORD_EXTRACTION_MARKER} "
    "Read the abstracts and identify the most salient scientific keywords and short phrases that "
    "best represent the library's research topics, methods, diseases, and biological concepts. "
    "Return 10-12 keywords ordered from most to least salient. Prefer broad 1-3 word core concepts "
    "that are likely to appear in the title or abstract of a related paper. When both an abbreviation "
    "and its full form are widely used, include both as separate keywords (for example, include both "
    "'cfDNA' and 'cell-free DNA'). Avoid overly specific composite phrases that occur in only one "
    "abstract. "
    "Avoid generic words such as 'study', 'analysis', 'method', 'results', 'paper', or 'data'; "
    "do not include author names or institutions. Respond with one JSON "
    'object only, in the form {"keywords": ["...", "..."]}.'
)

KEYWORD_MAX_INPUT_TOKENS = 20000
KEYWORD_MAX_OUTPUT_TOKENS = 512
KEYWORD_MODES = ("auto", "manual", "hybrid", "off")
KEYWORD_EXTRACTORS = ("llm", "tfidf")

_GENERIC_KEYWORDS = {
    "study",
    "studies",
    "analysis",
    "analyses",
    "method",
    "methods",
    "methodology",
    "research",
    "paper",
    "papers",
    "result",
    "results",
    "data",
    "dataset",
    "datasets",
    "model",
    "models",
    "approach",
    "approaches",
    "evidence",
    "review",
    "systematic review",
    "meta-analysis",
    "article",
    "articles",
}


def normalize_for_match(text: str | None) -> str:
    """Normalize text for case-, punctuation-, and hyphen-insensitive matching."""
    if not text:
        return ""
    text = text.casefold().replace("’", "'")
    text = re.sub(r"[\W_]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def normalize_keyword(value: Any) -> str:
    """Normalize a single keyword while keeping a readable lowercase form."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", text)
    text = text.strip("\"'`")
    text = re.sub(r"\s+", " ", text).strip(" .,;:")
    return text.lower()


def _is_usable_keyword(keyword: str) -> bool:
    if not keyword or len(keyword) < 2 or len(keyword) > 80:
        return False
    if len(keyword.split()) > 8:
        return False
    key = normalize_for_match(keyword)
    if not key or key in _GENERIC_KEYWORDS:
        return False
    return True


def _unique_abstracts(corpus: list[CorpusPaper]) -> list[str]:
    """Return non-empty, de-duplicated abstracts, newest Zotero item first."""
    abstracts: list[str] = []
    seen: set[str] = set()
    for paper in sorted(corpus, key=lambda c: c.added_date, reverse=True):
        abstract = " ".join((paper.abstract or "").split())
        if not abstract:
            continue
        key = abstract.casefold()
        if key in seen:
            continue
        seen.add(key)
        abstracts.append(abstract)
    return abstracts


def build_keyword_prompt(corpus: list[CorpusPaper]) -> tuple[str, int]:
    """Build the LLM user prompt from unique Zotero abstracts.

    Returns ``(prompt, number_of_unique_abstracts)``.  Very large libraries are
    truncated to ``KEYWORD_MAX_INPUT_TOKENS`` with the most recently added
    abstracts first so that the prompt stays within a reasonable size.
    """
    abstracts = _unique_abstracts(corpus)
    if not abstracts:
        return "", 0
    header = (
        f"Abstracts from the user's Zotero library ({len(abstracts)} unique abstracts):\n\n"
        "Focus on concepts that recur across multiple abstracts and on terms likely to appear "
        "verbatim in related papers. Include both abbreviations and full forms when both are common.\n\n"
    )
    blocks = [f"[{i}] {abstract}" for i, abstract in enumerate(abstracts, 1)]
    prompt = header + "\n\n".join(blocks)

    try:
        import tiktoken

        enc = tiktoken.encoding_for_model("gpt-4o")
        tokens = enc.encode(prompt)
        if len(tokens) > KEYWORD_MAX_INPUT_TOKENS:
            prompt = enc.decode(tokens[:KEYWORD_MAX_INPUT_TOKENS])
            logger.info(
                f"Zotero abstracts exceed {KEYWORD_MAX_INPUT_TOKENS} tokens; "
                "truncated the keyword prompt to the most recently added items."
            )
    except Exception as exc:  # pragma: no cover - only hit if tiktoken data is unavailable
        logger.warning(f"Could not count keyword prompt tokens with tiktoken: {exc}")

    return prompt, len(abstracts)


def parse_keywords(text: str | None, max_keywords: int = 12) -> list[str]:
    """Parse the LLM response into a deduplicated, ordered keyword list."""
    if not text:
        return []
    raw = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", raw, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()

    data = None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        for pattern in (r"\{.*\}", r"\[.*\]"):
            match = re.search(pattern, raw, flags=re.DOTALL)
            if not match:
                continue
            try:
                data = json.loads(match.group(0))
                break
            except json.JSONDecodeError:
                continue

    if isinstance(data, dict):
        values = data.get("keywords")
        if values is None:
            values = data.get("keyword")
    elif isinstance(data, list):
        values = data
    else:
        # Last resort: accept one keyword/phrase per line or comma-separated list.
        # A single unstructured sentence is not a valid keyword response.
        if not re.search(r"[\n,]", raw):
            return []
        values = re.split(r"[\n,]", raw)

    if not isinstance(values, list):
        return []

    keywords: list[str] = []
    seen: set[str] = set()
    for value in values:
        keyword = normalize_keyword(value)
        if not _is_usable_keyword(keyword):
            continue
        key = normalize_for_match(keyword)
        if key in seen:
            continue
        seen.add(key)
        keywords.append(keyword)
        if len(keywords) >= max_keywords:
            break
    return keywords


def normalize_manual_keywords(values: Any, max_keywords: int | None = None) -> list[str]:
    """Normalize user-supplied keywords from a list or a newline/comma string.

    Manual keywords are intentionally not filtered by the generic-word list:
    if the user typed a keyword, it is kept as long as it is non-empty and
    reasonably short.  Duplicates (including case/punctuation variants) are
    removed while preserving the user's order.
    """
    if values is None:
        return []
    if isinstance(values, str):
        candidates = re.split(r"[\n,;]+", values)
    elif isinstance(values, (list, tuple, set)) or (
        not isinstance(values, (str, bytes, dict)) and hasattr(values, "__iter__")
    ):
        candidates = list(values)
    else:
        return []

    keywords: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        keyword = normalize_keyword(value)
        if not keyword or len(keyword) > 80 or len(keyword.split()) > 10:
            continue
        key = normalize_for_match(keyword)
        if not key or key in seen:
            continue
        seen.add(key)
        keywords.append(keyword)
        if max_keywords is not None and len(keywords) >= max_keywords:
            break
    return keywords


def fallback_extract_keywords(corpus: list[CorpusPaper], max_keywords: int = 12) -> list[str]:
    """Offline TF-IDF fallback used when the LLM call or its JSON output fails."""
    abstracts = _unique_abstracts(corpus)
    if not abstracts:
        return []
    try:
        import numpy as np
        from sklearn.feature_extraction.text import TfidfVectorizer

        vectorizer = TfidfVectorizer(
            stop_words="english",
            ngram_range=(1, 2),
            sublinear_tf=True,
            max_features=3000,
            token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9-]+\b",
        )
        matrix = vectorizer.fit_transform(abstracts)
        terms = vectorizer.get_feature_names_out()
        scores = np.asarray(matrix.mean(axis=0)).ravel()
        doc_freq = np.asarray((matrix > 0).sum(axis=0)).ravel()
    except Exception as exc:
        logger.warning(f"Fallback keyword extraction failed: {exc}")
        return []

    keywords: list[str] = []
    seen: set[str] = set()
    for idx in np.argsort(scores)[::-1]:
        if len(abstracts) > 1 and doc_freq[idx] < 2:
            continue
        keyword = normalize_keyword(str(terms[idx]))
        if not _is_usable_keyword(keyword):
            continue
        key = normalize_for_match(keyword)
        if key in seen:
            continue
        seen.add(key)
        keywords.append(keyword)
        if len(keywords) >= max_keywords:
            break
    return keywords


def _extract_auto_keywords(
    corpus: list[CorpusPaper], openai_client: Any, config: DictConfig, max_keywords: int
) -> list[str]:
    """Run the LLM keyword extractor, or TF-IDF when requested/on failure."""
    prompt, num_abstracts = build_keyword_prompt(corpus)
    if not prompt:
        logger.warning("No Zotero abstracts available for keyword extraction.")
        return []

    extractor = str(config.keywords.get("extractor", "llm") or "llm").lower()
    if extractor not in KEYWORD_EXTRACTORS:
        logger.warning(
            f"Unknown keywords.extractor {extractor!r}; expected one of {KEYWORD_EXTRACTORS}. Using 'llm'."
        )
        extractor = "llm"

    if extractor == "tfidf":
        logger.info(f"Extracting salient keywords from {num_abstracts} unique Zotero abstracts with TF-IDF...")
        return fallback_extract_keywords(corpus, max_keywords=max_keywords)

    generation_kwargs = dict(config.llm.generation_kwargs)
    generation_kwargs["max_tokens"] = min(
        int(generation_kwargs.get("max_tokens", KEYWORD_MAX_OUTPUT_TOKENS)),
        KEYWORD_MAX_OUTPUT_TOKENS,
    )
    llm_params = {
        "api_mode": config.llm.get("api_mode", "chat_completion"),
        "generation_kwargs": generation_kwargs,
    }
    messages = [
        {"role": "system", "content": KEYWORD_SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]

    try:
        logger.info(f"Extracting salient keywords from {num_abstracts} unique Zotero abstracts...")
        response = _request_llm(openai_client, llm_params, messages)
        keywords = parse_keywords(response, max_keywords=max_keywords)
        if keywords:
            return keywords
        logger.warning("LLM keyword extraction returned no usable keywords; using TF-IDF fallback.")
    except Exception as exc:
        logger.warning(f"LLM keyword extraction failed ({exc}); using TF-IDF fallback.")

    fallback = fallback_extract_keywords(corpus, max_keywords=max_keywords)
    if fallback:
        logger.info("Using TF-IDF fallback keywords.")
    else:
        logger.warning("Keyword extraction returned no keywords; semantic ranking only.")
    return fallback


def _merge_keywords(*groups: list[str]) -> list[str]:
    """Concatenate keyword groups, removing duplicates by normalized form."""
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for keyword in group:
            key = normalize_for_match(keyword)
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(keyword)
    return merged


def extract_salient_keywords(
    corpus: list[CorpusPaper], openai_client: Any, config: DictConfig
) -> list[str]:
    """Return the keywords for this run according to ``keywords.mode``.

    ``auto`` (default) uses the configured extractor (LLM with TF-IDF
    fallback), ``manual`` uses only ``keywords.manual``, ``hybrid`` starts
    with the manual list and appends automatically extracted keywords, and
    ``off`` disables keyword extraction completely.
    """
    keywords_config = config.keywords
    if not bool(keywords_config.get("enabled", False)):
        return []

    mode = str(keywords_config.get("mode", "auto") or "auto").lower()
    if mode not in KEYWORD_MODES:
        logger.warning(
            f"Unknown keywords.mode {mode!r}; expected one of {KEYWORD_MODES}. Using 'auto'."
        )
        mode = "auto"
    if mode == "off":
        return []

    max_keywords = max(1, int(keywords_config.num_keywords))
    manual = normalize_manual_keywords(keywords_config.get("manual", []))

    if mode == "manual":
        if not manual:
            logger.warning("keywords.mode is 'manual' but keywords.manual is empty; no keywords will be used.")
        return manual

    auto = _extract_auto_keywords(corpus, openai_client, config, max_keywords)
    if mode == "hybrid":
        combined = _merge_keywords(manual, auto)
        if not combined:
            logger.warning("No keywords available from manual list or automatic extraction.")
        return combined

    return auto


def _keyword_pattern(keyword: str) -> re.Pattern[str] | None:
    """Compile a word-boundary pattern tolerating a simple trailing plural."""
    normalized = normalize_for_match(keyword)
    parts = normalized.split()
    if not parts:
        return None
    patterned_parts = []
    for part in parts:
        if len(part) > 3 and part.endswith("s") and not part.endswith("ss"):
            patterned_parts.append(re.escape(part[:-1]) + "s?")
        else:
            patterned_parts.append(re.escape(part))
    return re.compile(rf"(?<!\w){r'\s+'.join(patterned_parts)}(?!\w)")


def match_keywords(text: str | None, keywords: list[str]) -> list[str]:
    """Return keywords (in the given order) that occur in ``text``."""
    normalized_text = normalize_for_match(text)
    if not normalized_text:
        return []
    matches: list[str] = []
    seen: set[str] = set()
    for keyword in keywords:
        key = normalize_for_match(keyword)
        if not key or key in seen:
            continue
        pattern = _keyword_pattern(keyword)
        if pattern is not None and pattern.search(normalized_text):
            seen.add(key)
            matches.append(keyword)
    return matches


def apply_keyword_priority(papers: list[Paper], keywords: list[str], boost: float = 1.0) -> list[Paper]:
    """Annotate keyword matches, add the match bonus to every paper's score and re-sort.

    ``papers`` are expected to be the semantic reranking output.  A paper with
    ``n`` distinct matched keywords gets ``score + n * boost``.  Papers without
    matches keep their original semantic score.  The function mutates the
    paper objects (``matched_keywords`` and ``score``) and returns a new sorted
    list; the input order is preserved for ties.
    """
    for paper in papers:
        matched = match_keywords(f"{paper.title}\n{paper.abstract}", keywords)
        paper.matched_keywords = matched
        if matched and paper.score is not None and boost:
            paper.score = float(paper.score) + float(boost) * len(matched)

    def sort_key(paper: Paper) -> float:
        return float(paper.score) if paper.score is not None else float("-inf")

    return sorted(papers, key=sort_key, reverse=True)
