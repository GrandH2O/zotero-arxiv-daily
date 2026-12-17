"""Tests for the local config dashboard's pure-python core helpers."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from tools.config_dashboard import core


def valid_config() -> dict:
    """A complete config with the settings that base.yaml leaves as ???."""
    cfg = copy.deepcopy(core.load_base_config())
    cfg["zotero"].update(user_id="22913255", api_key="zotero-test-key")
    cfg["email"].update(
        sender="sender@example.com",
        receiver="receiver@example.com",
        smtp_server="smtp.qq.com",
        smtp_port=465,
        sender_password="smtp-auth-code",
    )
    cfg["llm"]["api"].update(key="llm-test-key", base_url="https://api.deepseek.com/v1")
    cfg["llm"]["generation_kwargs"].update(model="deepseek-chat", max_tokens=2048)
    cfg["source"]["arxiv"]["category"] = ["q-bio.GN", "q-bio.QM"]
    cfg["source"]["biorxiv"]["category"] = ["bioinformatics"]
    cfg["source"]["medrxiv"]["category"] = ["oncology"]
    cfg["executor"].update(
        source=["arxiv", "biorxiv", "medrxiv"], max_paper_num=15, reranker="local"
    )
    cfg["keywords"].update(enabled=True, mode="auto", extractor="llm", num_keywords=12)
    return cfg


def test_validate_fills_missing_blocks_from_base_defaults():
    raw = valid_config()
    raw.pop("keywords")
    raw.pop("retrieval")
    config = core.validate_config(raw)
    assert config["keywords"] == {
        "enabled": False,
        "mode": "auto",
        "extractor": "llm",
        "manual": [],
        "num_keywords": 12,
        "match_boost": 1.0,
    }
    assert config["retrieval"] == {
        "lookback_days": None,
        "max_candidates_per_source": None,
    }


def test_validate_normalizes_manual_keywords_and_numeric_values():
    raw = valid_config()
    raw["keywords"].update(
        mode="hybrid", extractor="tfidf", manual=[" Cell-free DNA ", "CFDNA"], num_keywords=8, match_boost=1.5
    )
    raw["retrieval"].update(lookback_days=3.0, max_candidates_per_source=50)
    config = core.validate_config(raw)
    assert config["keywords"]["manual"] == ["cell-free dna", "cfdna"]
    assert config["keywords"]["num_keywords"] == 8
    assert config["keywords"]["match_boost"] == 1.5
    assert config["retrieval"] == {"lookback_days": 3, "max_candidates_per_source": 50}


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("executor", "max_paper_num", 0),
        ("executor", "max_paper_num", 501),
        ("keywords", "num_keywords", 0),
        ("keywords", "num_keywords", 51),
        ("keywords", "match_boost", 11),
    ],
)
def test_validate_rejects_out_of_range_ints(section, key, value):
    raw = valid_config()
    raw[section][key] = value
    with pytest.raises(core.ConfigValidationError) as exc:
        core.validate_config(raw)
    assert any(e["path"] == f"{section}.{key}" for e in exc.value.errors)


def test_validate_manual_mode_requires_a_keyword():
    raw = valid_config()
    raw["keywords"].update(mode="manual", manual=[])
    with pytest.raises(core.ConfigValidationError) as exc:
        core.validate_config(raw)
    errors = exc.value.errors
    assert {"path": "keywords.manual", "message": "“仅手动”模式至少需要填写 1 个关键词"} in errors


def test_validate_reports_multiple_errors_including_both_retrieval_limits():
    raw = valid_config()
    raw["executor"].update(source=["arxiv"], reranker="api")
    raw["retrieval"].update(lookback_days=61, max_candidates_per_source=1001)
    raw["source"]["arxiv"]["category"] = []
    raw["llm"]["generation_kwargs"]["model"] = ""
    with pytest.raises(core.ConfigValidationError) as exc:
        core.validate_config(raw)
    paths = {e["path"] for e in exc.value.errors}
    assert {
        "retrieval.lookback_days",
        "retrieval.max_candidates_per_source",
        "source.arxiv.category",
        "llm.generation_kwargs.model",
        "reranker.api.key",
        "reranker.api.base_url",
        "reranker.api.model",
    } <= paths
    messages = {e["path"]: e["message"] for e in exc.value.errors}
    assert "上限 60 天" in messages["retrieval.lookback_days"]
    assert "上限 1000 篇" in messages["retrieval.max_candidates_per_source"]


def test_validate_rejects_unknown_source_and_non_mapping_config():
    raw = valid_config()
    raw["executor"]["source"] = ["arxiv", "arxiv"]
    raw["executor"]["source"] = ["arxiv", "not-a-source"]
    with pytest.raises(core.ConfigValidationError) as exc:
        core.validate_config(raw)
    assert any("未知来源" in e["message"] for e in exc.value.errors)

    with pytest.raises(core.ConfigValidationError) as exc:
        core.validate_config(["not", "a", "mapping"])  # type: ignore[arg-type]
    assert exc.value.errors == [{"path": "", "message": "配置必须是一个 YAML 对象"}]


def test_dump_config_roundtrips_through_yaml():
    config = core.validate_config(valid_config())
    text = core.dump_config(config)
    assert yaml.safe_load(text) == config
    assert "source:" in text and "keywords:" in text


def test_explain_config_describes_limits_and_manual_keywords():
    raw = valid_config()
    raw["keywords"].update(mode="manual", manual=["cell-free dna", "liquid biopsy"], match_boost=1.5)
    raw["retrieval"].update(lookback_days=3, max_candidates_per_source=50)
    explained = core.explain_config(core.validate_config(raw))
    assert explained["ok"] is True
    titles = [s["title"] for s in explained["sections"]]
    assert titles == ["检索来源", "时间范围与数量", "关键词", "语义排序与摘要模型", "Zotero 文献范围"]
    text = "\n".join(line for section in explained["sections"] for line in section["lines"])
    assert "最近 3 个 UTC 自然日" in text
    assert "每个来源最多保留 50 篇候选论文" in text
    assert "手动关键词（2 个）：cell-free dna、liquid biopsy" in text
    assert "语义分 +1.5" in text
    assert "最终推送到邮件的论文数：15 篇" in text


def test_explain_config_warns_about_debug_placeholder():
    raw = valid_config()
    raw["executor"]["debug"] = core.DEBUG_PLACEHOLDER
    explained = core.explain_config(core.validate_config(raw))
    assert any("调试模式跟随工作流" in warning for warning in explained["warnings"])


def test_load_remote_config_rejects_invalid_yaml(monkeypatch):
    monkeypatch.setattr(core, "_gh", lambda args, **kwargs: "zotero: [not closed\n")
    with pytest.raises(core.DashboardError, match="不是合法 YAML"):
        core.load_remote_config("owner/repo")


def test_save_remote_config_backs_up_old_value_and_verifies_readback(monkeypatch, tmp_path):
    old_raw = yaml.safe_dump(valid_config(), sort_keys=False, allow_unicode=True)
    store = {"value": old_raw}
    calls: list[tuple[list[str], str | None]] = []

    def fake_gh(args, *, input_text=None, timeout=90):
        calls.append((list(args), input_text))
        if args[:2] == ["variable", "get"]:
            return store["value"]
        if args[:2] == ["variable", "set"]:
            store["value"] = input_text or ""
            return ""
        raise AssertionError(args)

    backups = tmp_path / "backups"
    monkeypatch.setattr(core, "_gh", fake_gh)
    monkeypatch.setattr(core, "BACKUP_DIR", backups)

    new_config = valid_config()
    new_config["retrieval"]["lookback_days"] = 3
    result = core.save_remote_config(new_config, repo="owner/repo")

    assert result["ok"] is True
    assert result["repo"] == "owner/repo"
    assert yaml.safe_load(store["value"])["retrieval"]["lookback_days"] == 3
    backup = Path(result["backup"])
    assert backup.parent == backups
    assert backup.read_text(encoding="utf-8") == old_raw
    assert result["yaml"] == store["value"]
    assert any(args[:2] == ["variable", "set"] for args, _ in calls)


def test_save_remote_config_detects_readback_mismatch(monkeypatch, tmp_path):
    raw_text = yaml.safe_dump(valid_config(), sort_keys=False, allow_unicode=True)

    def fake_gh(args, *, input_text=None, timeout=90):
        if args[:2] == ["variable", "get"]:
            return raw_text if input_text is None and len(calls) == 0 else "different: true\n"
        if args[:2] == ["variable", "set"]:
            calls.append("set")
            return ""
        raise AssertionError(args)

    calls: list = []
    monkeypatch.setattr(core, "_gh", fake_gh)
    monkeypatch.setattr(core, "BACKUP_DIR", tmp_path / "backups")
    with pytest.raises(core.DashboardError, match="不一致"):
        core.save_remote_config(valid_config(), repo="owner/repo")


def test_trigger_test_run_calls_test_workflow(monkeypatch):
    seen: list[list[str]] = []

    def fake_gh(args, *, input_text=None, timeout=90):
        seen.append(list(args))
        return ""

    monkeypatch.setattr(core, "_gh", fake_gh)
    result = core.trigger_test_run(repo="owner/repo")
    assert result["ok"] is True
    assert "test.yml" in " ".join(seen[0])
    assert "--ref" in seen[0] and seen[0][-1] == "main"
    assert result["url"] == "https://github.com/owner/repo/actions/workflows/test.yml"
