"""Core helpers for the local Zotero arXiv Daily config dashboard.

Everything that changes state or needs to be unit-tested lives here.  The
HTTP layer in ``server.py`` only deals with JSON and static files.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from zotero_arxiv_daily.keywords import (  # noqa: E402
    KEYWORD_EXTRACTORS,
    KEYWORD_MODES,
    normalize_manual_keywords,
)
from zotero_arxiv_daily.retrieval_settings import (  # noqa: E402
    get_lookback_start,
    get_max_candidates_per_source,
)

DEFAULT_REPO = "GrandH2O/zotero-arxiv-daily"
ALLOWED_SOURCES = ("arxiv", "biorxiv", "medrxiv", "chemrxiv")
DEBUG_PLACEHOLDER = "${oc.env:DEBUG,null}"
DEBUG_FOLLOW_PREFIX = "${oc.env:DEBUG"

STATE_DIR = Path(
    os.environ.get("ZAD_DASHBOARD_STATE_DIR", Path.home() / ".config" / "zotero-arxiv-daily")
)
SECRETS_FILE = STATE_DIR / "secrets.env"
BACKUP_DIR = STATE_DIR / "backups"


class DashboardError(Exception):
    """A user-facing problem (gh failure, missing tool, bad gateway...)."""


class ConfigValidationError(DashboardError):
    def __init__(self, errors: list[dict[str, str]]):
        self.errors = errors
        summary = "; ".join(f"{e['path']}: {e['message']}" for e in errors[:3])
        super().__init__(summary)

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "errors": self.errors}


# ---------------------------------------------------------------------------
# gh / GitHub variable access
# ---------------------------------------------------------------------------

def get_repo_slug() -> str:
    override = os.environ.get("ZAD_DASHBOARD_REPO")
    if override:
        return override.strip()
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "remote", "get-url", "fork"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        # https://github.com/owner/repo.git or git@github.com:owner/repo.git
        match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", out)
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    except Exception:
        pass
    return DEFAULT_REPO


def find_gh() -> str:
    override = os.environ.get("ZAD_GH_BIN")
    if override:
        return override
    found = shutil.which("gh")
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / "gh", Path("/opt/homebrew/bin/gh"), Path("/usr/local/bin/gh")):
        if candidate.exists():
            return str(candidate)
    raise DashboardError(
        "找不到 gh CLI。请先安装 GitHub CLI 并完成 `gh auth login`，或设置 ZAD_GH_BIN。"
    )


def _gh(args: list[str], *, input_text: str | None = None, timeout: int = 90) -> str:
    env = os.environ.copy()
    env.setdefault("GH_PROMPT_DISABLED", "1")
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = local_bin + os.pathsep + env.get("PATH", "")
    try:
        proc = subprocess.run(
            [find_gh(), *args],
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except FileNotFoundError as exc:
        raise DashboardError("找不到 gh CLI。") from exc
    except subprocess.TimeoutExpired as exc:
        raise DashboardError(f"gh 命令超时（{timeout}s）：{' '.join(args[:2])}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:800]
        raise DashboardError(f"gh {' '.join(args[:2])} 失败：{detail}")
    return proc.stdout


def load_remote_config(repo: str | None = None) -> tuple[dict[str, Any], str]:
    repo = repo or get_repo_slug()
    raw = _gh(["variable", "get", "CUSTOM_CONFIG", "--repo", repo])
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise DashboardError(f"GitHub 变量 CUSTOM_CONFIG 不是合法 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise DashboardError("GitHub 变量 CUSTOM_CONFIG 的内容不是 YAML 对象（mapping）。")
    return data, raw


def dump_config(config: Mapping[str, Any]) -> str:
    return yaml.safe_dump(
        _to_plain(config),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    ).rstrip("\n")


def _to_plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    return value


def save_remote_config(new_config: Mapping[str, Any], repo: str | None = None) -> dict[str, Any]:
    """Validate, back up, write and verify the GitHub Actions variable."""
    repo = repo or get_repo_slug()
    config = validate_config(copy.deepcopy(dict(new_config)))
    text = dump_config(config)

    old_raw = ""
    try:
        _, old_raw = load_remote_config(repo)
    except DashboardError:
        old_raw = ""
    backup_path: Path | None = None
    if old_raw.strip():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = BACKUP_DIR / f"CUSTOM_CONFIG-{stamp}.yaml"
        backup_path.write_text(old_raw, encoding="utf-8")
        try:
            backup_path.chmod(0o600)
        except OSError:
            pass

    _gh(["variable", "set", "CUSTOM_CONFIG", "--repo", repo], input_text=text)
    stored = _gh(["variable", "get", "CUSTOM_CONFIG", "--repo", repo])
    if stored.replace("\r\n", "\n").rstrip("\n") != text.rstrip("\n"):
        raise DashboardError(
            "已写入 CUSTOM_CONFIG，但回读内容与提交内容不一致；请刷新后检查 GitHub 变量。"
        )
    return {
        "ok": True,
        "config": config,
        "yaml": text,
        "repo": repo,
        "backup": str(backup_path) if backup_path else None,
        "bytes": len(text.encode("utf-8")),
    }


def trigger_test_run(repo: str | None = None) -> dict[str, Any]:
    repo = repo or get_repo_slug()
    out = _gh(
        ["workflow", "run", "test.yml", "--repo", repo, "--ref", "main"],
        timeout=60,
    ).strip()
    return {
        "ok": True,
        "message": "已触发 Test 工作流。它使用 DEBUG=true（每个来源最多 10 篇）并会发送真实邮件，通常 2–4 分钟完成。",
        "url": f"https://github.com/{repo}/actions/workflows/test.yml",
        "detail": out,
    }


AUTO_RUN_VARIABLE = "AUTO_RUN"
RUN_LIST_FIELDS = (
    "databaseId,workflowName,displayTitle,status,conclusion,event,"
    "headSha,createdAt,updatedAt,url"
)
MAIN_WORKFLOW_NAME = "Send emails daily"
TEST_WORKFLOW_NAME = "Test"


def trigger_main_run(repo: str | None = None) -> dict[str, Any]:
    """Dispatch the real daily workflow (no DEBUG truncation)."""
    repo = repo or get_repo_slug()
    out = _gh(
        ["workflow", "run", "main.yml", "--repo", repo, "--ref", "main"],
        timeout=60,
    ).strip()
    return {
        "ok": True,
        "message": "已触发正式运行（Send emails daily）。它按当前 CUSTOM_CONFIG 完整执行并真实发送每日邮件，通常 12–25 分钟；状态会自动刷新。",
        "url": f"https://github.com/{repo}/actions/workflows/main.yml",
        "detail": out,
    }


def get_schedule_info(now: datetime | None = None) -> dict[str, Any]:
    """Describe daily schedule from main.yml and compute its next UTC occurrence."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        text = (REPO_ROOT / ".github" / "workflows" / "main.yml").read_text(encoding="utf-8")
    except OSError:
        text = ""
    match = re.search(r"^\s*-\s*cron:\s*['\"]([^'\"]+)['\"]\s*$", text, re.MULTILINE)
    cron = match.group(1).strip() if match else None
    if cron:
        daily = re.fullmatch(r"(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*", cron)
        if daily:
            minute, hour = int(daily.group(1)), int(daily.group(2))
            if 0 <= minute <= 59 and 0 <= hour <= 23:
                next_utc = now.astimezone(timezone.utc).replace(
                    hour=hour, minute=minute, second=0, microsecond=0
                )
                if next_utc <= now:
                    next_utc += timedelta(days=1)
                local = next_utc.astimezone(ZoneInfo("Asia/Shanghai"))
                return {
                    "cron": cron,
                    "label": f"每天 {hour:02d}:{minute:02d} UTC（北京时间 {local.strftime('%H:%M')}）",
                    "next_run_utc": next_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
    return {
        "cron": cron,
        "label": f"cron: {cron}" if cron else "未找到定时计划",
        "next_run_utc": None,
    }


def _json_list(raw: str, what: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError as exc:
        raise DashboardError(f"解析{what}失败：{exc}") from exc
    if not isinstance(data, list):
        raise DashboardError(f"{what}格式不正确（需要列表）")
    return [item for item in data if isinstance(item, dict)]


def get_run_status(repo: str | None = None) -> dict[str, Any]:
    """Return auto-run status, schedule, and the latest Main/Test runs.

    Failures are reported as human-readable warnings inside the payload rather
    than hiding the whole status section (for example transient gh errors).
    """
    repo = repo or get_repo_slug()
    warnings: list[str] = []
    workflows: list[dict[str, Any]] = []
    try:
        workflows = _json_list(
            _gh(
                ["workflow", "list", "--repo", repo, "--all", "--json", "id,name,state,path"],
                timeout=45,
            ),
            "工作流状态",
        )
    except Exception as exc:  # noqa: BLE001 - shown to the user as a warning
        warnings.append(f"读取工作流状态失败：{exc}")

    def _workflow(path: str, name: str) -> dict[str, Any] | None:
        for item in workflows:
            if item.get("path") == path or item.get("name") == name:
                return item
        return None

    main_wf = _workflow(".github/workflows/main.yml", MAIN_WORKFLOW_NAME)
    test_wf = _workflow(".github/workflows/test.yml", TEST_WORKFLOW_NAME)
    workflow_state = str(main_wf.get("state", "unknown")) if main_wf else "unknown"

    var_enabled = True
    try:
        values = _json_list(
            _gh(["variable", "list", "--repo", repo, "--json", "name,value"], timeout=45),
            "仓库变量",
        )
        found = next((v for v in values if v.get("name") == AUTO_RUN_VARIABLE), None)
        if found is not None:
            var_enabled = str(found.get("value", "")).strip().lower() not in ("false", "0", "no", "off")
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"读取 {AUTO_RUN_VARIABLE} 变量失败：{exc}")

    runs: list[dict[str, Any]] = []
    try:
        raw_runs = _json_list(
            _gh(
                ["run", "list", "--repo", repo, "--limit", "12", "--json", RUN_LIST_FIELDS],
                timeout=45,
            ),
            "运行记录",
        )
        for item in raw_runs:
            name = str(item.get("workflowName", ""))
            if name == MAIN_WORKFLOW_NAME:
                kind = "main"
            elif name == TEST_WORKFLOW_NAME:
                kind = "test"
            else:
                continue
            runs.append(
                {
                    "id": item.get("databaseId"),
                    "kind": kind,
                    "workflow": name,
                    "title": item.get("displayTitle") or name,
                    "status": item.get("status") or "unknown",
                    "conclusion": item.get("conclusion") or "",
                    "event": item.get("event") or "",
                    "head_sha": item.get("headSha") or "",
                    "created_at": item.get("createdAt") or "",
                    "updated_at": item.get("updatedAt") or "",
                    "url": item.get("url") or "",
                }
            )
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"读取运行记录失败：{exc}")
    runs.sort(key=lambda item: item.get("created_at") or "", reverse=True)

    return {
        "ok": True,
        "repo": repo,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "auto_run": {
            "enabled": bool(var_enabled and workflow_state == "active"),
            "variable_enabled": bool(var_enabled),
            "variable": AUTO_RUN_VARIABLE,
            "workflow_state": workflow_state,
            "schedule": get_schedule_info(),
        },
        "workflows": workflows,
        "runs": runs,
        "warnings": warnings,
    }


def set_auto_run_enabled(enabled: bool, repo: str | None = None) -> dict[str, Any]:
    """Turn the daily schedule on/off without disabling the whole workflow.

    main.yml checks the repository variable AUTO_RUN for schedule events only;
    workflow_dispatch (manual Main / Test) still works while paused.
    """
    repo = repo or get_repo_slug()
    value = "true" if enabled else "false"
    if enabled:
        # Recover if the workflow itself was disabled in GitHub's UI.
        _gh(["workflow", "enable", "main.yml", "--repo", repo], timeout=60)
    _gh(
        ["variable", "set", AUTO_RUN_VARIABLE, "--repo", repo, "--body", value],
        timeout=60,
    )
    stored = _gh(["variable", "get", AUTO_RUN_VARIABLE, "--repo", repo], timeout=60)
    if stored.strip().lower() != value:
        raise DashboardError(
            f"已写入 {AUTO_RUN_VARIABLE}，但回读值与预期不一致；请刷新后检查 GitHub 仓库变量。"
        )
    return {
        "ok": True,
        "enabled": enabled,
        "variable": AUTO_RUN_VARIABLE,
        "message": (
            "已开启每日自动运行：定时触发会按当前 CUSTOM_CONFIG 正常执行。"
            if enabled
            else "已暂停每日自动运行：定时触发将被跳过；手动运行与 Test 不受影响。"
        ),
    }


# ---------------------------------------------------------------------------
# Config validation and explanation
# ---------------------------------------------------------------------------

def load_base_config() -> dict[str, Any]:
    with open(REPO_ROOT / "config" / "base.yaml", "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise DashboardError("config/base.yaml 不是 YAML 对象")
    return data


def deep_merge_missing(defaults: Any, value: Any) -> Any:
    """Return ``value`` with missing dictionary keys filled from ``defaults``."""
    if isinstance(defaults, dict) and isinstance(value, dict):
        merged = copy.deepcopy(value)
        for key, default_value in defaults.items():
            if key not in merged:
                merged[key] = copy.deepcopy(default_value)
            else:
                merged[key] = deep_merge_missing(default_value, merged[key])
        return merged
    return value


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _as_bool(value: Any, path: str, errors: list[dict[str, str]]) -> bool:
    if not isinstance(value, bool):
        errors.append({"path": path, "message": "必须是 true 或 false"})
        return False
    return value


def _string_list(
    value: Any,
    path: str,
    errors: list[dict[str, str]],
    *,
    required: bool = False,
    max_items: int = 120,
) -> list[str] | None:
    if value is None:
        if required:
            errors.append({"path": path, "message": "不能为空"})
        return None
    if not isinstance(value, (list, tuple)):
        errors.append({"path": path, "message": "必须是文本列表（每行一个）"})
        return None
    out: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append({"path": f"{path}[{index}]", "message": "必须是非空字符串"})
            continue
        cleaned = item.strip()
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    if len(out) > max_items:
        errors.append({"path": path, "message": f"最多允许 {max_items} 项"})
        out = out[:max_items]
    if required and not out:
        errors.append({"path": path, "message": "至少需要 1 项"})
    return out


def _pattern_list(value: Any, path: str, errors: list[dict[str, str]]) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        errors.append({"path": path, "message": "必须是 glob 列表，或留空（null）"})
        return None
    out: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append({"path": f"{path}[{index}]", "message": "必须是非空 glob 字符串"})
            continue
        if item.strip() not in out:
            out.append(item.strip())
    return out or None


def validate_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a dashboard config; return the normalized dict.

    Raises ``ConfigValidationError`` with a user-readable list of problems.
    """
    errors: list[dict[str, str]] = []
    if not isinstance(raw, Mapping):
        raise ConfigValidationError([{"path": "", "message": "配置必须是一个 YAML 对象"}])

    config = deep_merge_missing(load_base_config(), _to_plain(raw))
    for section in ("zotero", "email", "llm", "keywords", "retrieval", "reranker", "executor", "source"):
        if not isinstance(config.get(section), dict):
            errors.append({"path": section, "message": "必须是对象"})
            config[section] = {}

    # -- executor -----------------------------------------------------------
    executor = config["executor"]
    raw_sources = executor.get("source")
    sources: list[str] = []
    if not isinstance(raw_sources, list) or not raw_sources:
        errors.append({"path": "executor.source", "message": "至少选择一个检索来源"})
    else:
        for item in raw_sources:
            if item not in ALLOWED_SOURCES:
                errors.append({"path": "executor.source", "message": f"未知来源：{item}"})
            elif item not in sources:
                sources.append(item)
    executor["source"] = sources

    max_paper_num = executor.get("max_paper_num")
    if not _is_int(max_paper_num) or not 1 <= max_paper_num <= 500:
        errors.append({"path": "executor.max_paper_num", "message": "必须是 1–500 的整数"})
    else:
        executor["max_paper_num"] = int(max_paper_num)
    executor["send_empty"] = _as_bool(executor.get("send_empty", False), "executor.send_empty", errors)
    if executor.get("reranker") not in ("local", "api"):
        errors.append({"path": "executor.reranker", "message": "必须是 local 或 api"})
    debug = executor.get("debug", False)
    if not isinstance(debug, bool):
        if not (isinstance(debug, str) and debug.strip().startswith(DEBUG_FOLLOW_PREFIX)):
            errors.append(
                {
                    "path": "executor.debug",
                    "message": "必须是 true/false，或 ${oc.env:DEBUG,...} 占位符（让工作流决定）",
                }
            )

    # -- source -------------------------------------------------------------
    source = config["source"]
    for name in ("arxiv", "biorxiv", "medrxiv"):
        section = source.get(name)
        if not isinstance(section, dict):
            errors.append({"path": f"source.{name}", "message": "必须是对象"})
            source[name] = section = {}
        categories = _string_list(
            section.get("category"),
            f"source.{name}.category",
            errors,
            required=name in sources,
        )
        section["category"] = categories
    arxiv_cfg = source["arxiv"]
    arxiv_cfg["include_cross_list"] = _as_bool(
        arxiv_cfg.get("include_cross_list", False), "source.arxiv.include_cross_list", errors
    )
    chemrxiv_cfg = source.get("chemrxiv")
    if not isinstance(chemrxiv_cfg, dict):
        errors.append({"path": "source.chemrxiv", "message": "必须是对象"})
        source["chemrxiv"] = chemrxiv_cfg = {}
    chemrxiv_cfg["include_new_versions"] = _as_bool(
        chemrxiv_cfg.get("include_new_versions", False),
        "source.chemrxiv.include_new_versions",
        errors,
    )

    # -- retrieval ----------------------------------------------------------
    retrieval = config["retrieval"]
    lookback = retrieval.get("lookback_days")
    if lookback == "":
        lookback = None
    if lookback is not None:
        if isinstance(lookback, float) and lookback.is_integer():
            lookback = int(lookback)
        if not _is_int(lookback) or lookback < 1:
            errors.append({"path": "retrieval.lookback_days", "message": "必须留空，或填写 ≥1 的整数（天）"})
            lookback = None
        elif lookback > 60:
            errors.append({"path": "retrieval.lookback_days", "message": "建议不超过 60 天；上限 60 天"})
            lookback = None
    retrieval["lookback_days"] = lookback

    cap = retrieval.get("max_candidates_per_source")
    if cap == "":
        cap = None
    if cap is not None:
        if isinstance(cap, float) and cap.is_integer():
            cap = int(cap)
        if not _is_int(cap) or cap < 1:
            errors.append(
                {"path": "retrieval.max_candidates_per_source", "message": "必须留空，或填写 ≥1 的整数（篇）"}
            )
            cap = None
        elif cap > 1000:
            errors.append({"path": "retrieval.max_candidates_per_source", "message": "上限 1000 篇"})
            cap = None
    retrieval["max_candidates_per_source"] = cap

    # -- keywords -----------------------------------------------------------
    kw = config["keywords"]
    kw["enabled"] = _as_bool(kw.get("enabled", False), "keywords.enabled", errors)
    mode = str(kw.get("mode", "auto") or "auto").lower()
    if mode not in KEYWORD_MODES:
        errors.append({"path": "keywords.mode", "message": f"必须是 {', '.join(KEYWORD_MODES)} 之一"})
        mode = "auto"
    kw["mode"] = mode
    extractor = str(kw.get("extractor", "llm") or "llm").lower()
    if extractor not in KEYWORD_EXTRACTORS:
        errors.append(
            {"path": "keywords.extractor", "message": f"必须是 {', '.join(KEYWORD_EXTRACTORS)} 之一"}
        )
        extractor = "llm"
    kw["extractor"] = extractor

    manual_raw = kw.get("manual", [])
    if manual_raw is None:
        manual_raw = []
    if isinstance(manual_raw, str) or isinstance(manual_raw, (list, tuple)):
        manual = normalize_manual_keywords(manual_raw, max_keywords=100)
    else:
        errors.append({"path": "keywords.manual", "message": "必须是文本列表或按行分隔的文本"})
        manual = []
    if mode == "manual" and not manual:
        errors.append({"path": "keywords.manual", "message": "“仅手动”模式至少需要填写 1 个关键词"})
    kw["manual"] = manual

    num_keywords = kw.get("num_keywords")
    if not _is_int(num_keywords) or not 1 <= num_keywords <= 50:
        errors.append({"path": "keywords.num_keywords", "message": "必须是 1–50 的整数"})
    else:
        kw["num_keywords"] = int(num_keywords)
    boost = kw.get("match_boost")
    if isinstance(boost, bool) or not isinstance(boost, (int, float)) or not 0 <= float(boost) <= 10:
        errors.append({"path": "keywords.match_boost", "message": "必须是 0–10 的数字"})
    else:
        kw["match_boost"] = float(boost)

    # -- zotero paths -------------------------------------------------------
    zotero = config["zotero"]
    zotero["include_path"] = _pattern_list(
        zotero.get("include_path"), "zotero.include_path", errors
    )
    zotero["ignore_path"] = _pattern_list(
        zotero.get("ignore_path"), "zotero.ignore_path", errors
    )

    # -- reranker -----------------------------------------------------------
    reranker = config["reranker"]
    local = reranker.get("local")
    if not isinstance(local, dict):
        errors.append({"path": "reranker.local", "message": "必须是对象"})
        reranker["local"] = local = {}
    model = str(local.get("model", "") or "").strip()
    if executor.get("reranker") == "local" and (not model or model == "???"):
        errors.append({"path": "reranker.local.model", "message": "使用本地 reranker 时必填"})
    local["model"] = model
    encode_kwargs = local.get("encode_kwargs")
    if encode_kwargs is not None and not isinstance(encode_kwargs, dict):
        errors.append({"path": "reranker.local.encode_kwargs", "message": "必须是对象"})
    api = reranker.get("api")
    if not isinstance(api, dict):
        errors.append({"path": "reranker.api", "message": "必须是对象"})
        reranker["api"] = api = {}
    batch_size = api.get("batch_size")
    if batch_size is not None and (not _is_int(batch_size) or batch_size < 1):
        errors.append({"path": "reranker.api.batch_size", "message": "必须为正整数或留空"})
    if executor.get("reranker") == "api":
        for key in ("key", "base_url", "model"):
            if not str(api.get(key) or "").strip() or str(api.get(key)).strip() == "???":
                errors.append({"path": f"reranker.api.{key}", "message": "使用 API reranker 时必填"})

    # -- llm ----------------------------------------------------------------
    llm = config["llm"]
    gen = llm.get("generation_kwargs")
    if not isinstance(gen, dict):
        errors.append({"path": "llm.generation_kwargs", "message": "必须是对象"})
        llm["generation_kwargs"] = gen = {}
    llm_model = str(gen.get("model", "") or "").strip()
    if not llm_model or llm_model == "???":
        errors.append({"path": "llm.generation_kwargs.model", "message": "请填写模型名称"})
    gen["model"] = llm_model
    max_tokens = gen.get("max_tokens")
    if not _is_int(max_tokens) or max_tokens < 1:
        errors.append({"path": "llm.generation_kwargs.max_tokens", "message": "必须是 ≥1 的整数"})
    else:
        gen["max_tokens"] = int(max_tokens)
    if llm.get("api_mode") not in ("chat_completion", "response"):
        errors.append({"path": "llm.api_mode", "message": "必须是 chat_completion 或 response"})
    language = str(llm.get("language", "") or "").strip()
    if not language:
        errors.append({"path": "llm.language", "message": "请填写 TL;DR 语言"})
    llm["language"] = language

    if errors:
        raise ConfigValidationError(errors)
    return config


def explain_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """Produce the live plain-language explanation shown in the dashboard."""
    cfg = config
    executor = cfg.get("executor", {})
    sources = list(executor.get("source") or [])
    source_cfg = cfg.get("source", {})
    kw = cfg.get("keywords", {})
    retrieval = cfg.get("retrieval", {})
    sections: list[dict[str, Any]] = []
    warnings: list[str] = []

    # Sources & categories
    lines: list[str] = []
    if "arxiv" in sources:
        cats = source_cfg.get("arxiv", {}).get("category") or []
        cross = source_cfg.get("arxiv", {}).get("include_cross_list", False)
        lines.append(
            f"arXiv：{'、'.join(cats) if cats else '未设置分类'}（{len(cats)} 个分类，"
            f"{'包含' if cross else '不包含'} cross-list）"
        )
    if "biorxiv" in sources:
        cats = source_cfg.get("biorxiv", {}).get("category") or []
        lines.append(f"bioRxiv：{'、'.join(cats) if cats else '未设置分类'}（{len(cats)} 个分类）")
    if "medrxiv" in sources:
        cats = source_cfg.get("medrxiv", {}).get("category") or []
        lines.append(f"medRxiv：{'、'.join(cats) if cats else '未设置分类'}（{len(cats)} 个分类）")
    if "chemrxiv" in sources:
        lines.append("chemRxiv：全量新预印本（Crossref，无分类过滤，数量少、由语义排序筛选）")
    if not lines:
        lines.append("尚未选择任何来源")
    sections.append({"title": "检索来源", "lines": lines})

    # Time window
    lookback = retrieval.get("lookback_days")
    time_lines: list[str] = []
    if lookback:
        try:
            start = get_lookback_start(cfg, now=datetime.now(timezone.utc))
            start_label = start.strftime("%Y-%m-%d %H:%M UTC") if start else ""
        except Exception:
            start_label = ""
        time_lines.append(
            f"时间窗口：最近 {lookback} 个 UTC 自然日（含今天{f'，自 {start_label} 起' if start_label else ''}）。"
        )
        time_lines.append(
            "arXiv 改用提交日期查询接口（按 SubmittedDate 降序）；bioRxiv/medRxiv 用日期区间（分页）；"
            "chemRxiv 从该窗口起点开始。"
        )
    else:
        time_lines.append("时间窗口：未设置固定回溯窗口，沿用各来源的默认行为。")
        time_lines.append("arXiv 取最新 RSS；bioRxiv/medRxiv 取最新发布日；chemRxiv 取最近 24 小时。")
    cap = retrieval.get("max_candidates_per_source")
    if cap:
        time_lines.append(f"每个来源最多保留 {cap} 篇候选论文（先按来源抓取，再截取前 {cap} 篇）。")
    else:
        time_lines.append("每个来源的候选论文数量：不限制（由来源自身返回量决定）。")
    time_lines.append(f"最终推送到邮件的论文数：{executor.get('max_paper_num', '—')} 篇。")
    if executor.get("send_empty"):
        time_lines.append("没有新论文时：仍发送一封空邮件。")
    else:
        time_lines.append("没有新论文时：不发送邮件。")
    sections.append({"title": "时间范围与数量", "lines": time_lines})

    # Keywords
    kw_lines: list[str] = []
    enabled = bool(kw.get("enabled", False))
    mode = kw.get("mode", "auto")
    if not enabled or mode == "off":
        kw_lines.append("关键词：未启用。完全按语义相似度排序（再乘时间衰减）。")
    else:
        mode_labels = {
            "auto": "自动提取（从 Zotero 摘要）",
            "manual": "仅使用手动关键词",
            "hybrid": "混合：手动关键词 + 自动提取",
        }
        kw_lines.append(f"关键词来源：{mode_labels.get(mode, mode)}。")
        if mode != "manual":
            extractor = kw.get("extractor", "llm")
            if extractor == "llm":
                kw_lines.append(
                    f"自动提取：LLM 从去重后的 Zotero 摘要中提炼最多 {kw.get('num_keywords', 12)} 个关键词；"
                    "调用失败时自动回退到本地 TF-IDF（不依赖第二次 LLM 调用）。"
                )
            else:
                kw_lines.append(
                    f"自动提取：本地 TF-IDF（离线、不调用 LLM），最多 {kw.get('num_keywords', 12)} 个关键词。"
                )
        manual = kw.get("manual") or []
        if mode in ("manual", "hybrid"):
            if manual:
                kw_lines.append(f"手动关键词（{len(manual)} 个）：{'、'.join(manual)}")
            else:
                kw_lines.append("手动关键词：空。")
        boost = kw.get("match_boost", 0)
        if float(boost) == 0:
            kw_lines.append("命中加分：match_boost = 0，关键词只会展示，不会改变排序。")
        else:
            kw_lines.append(
                f"命中加分：标题/摘要每命中一个不同关键词，语义分 +{boost}（分数为 0–10 量级）；"
                "命中关键词的论文会排到前面，其余按语义分自然补位。"
            )
    sections.append({"title": "关键词", "lines": kw_lines})

    # Ranking & LLM
    rr = cfg.get("reranker", {})
    lines = []
    if executor.get("reranker") == "api":
        api = rr.get("api", {})
        lines.append(f"语义排序：API embedding（模型 {api.get('model', '—')}）。")
    else:
        lines.append(
            f"语义排序：本地模型 {rr.get('local', {}).get('model', '—')}（SentenceTransformer）。"
        )
    lines.append("排序时会对较新的 Zotero 文献略加权（按 dateAdded 的时间衰减），再结合关键词加分。")
    llm = cfg.get("llm", {})
    gen = llm.get("generation_kwargs", {})
    llm_line = (
        f"TL;DR 语言：{llm.get('language', '—')}；模型：{gen.get('model', '—')}；"
        f"max_tokens：{gen.get('max_tokens', '—')}"
    )
    if enabled and mode in ("auto", "hybrid") and kw.get("extractor", "llm") == "llm":
        llm_line += "（同一个 LLM 也用于关键词提取，关键词调用的 max_tokens 上限 512）"
    lines.append(llm_line + "。")
    sections.append({"title": "语义排序与摘要模型", "lines": lines})

    # Zotero scope
    zotero = cfg.get("zotero", {})
    include = zotero.get("include_path")
    ignore = zotero.get("ignore_path")
    zlines = []
    if include:
        zlines.append(f"只使用匹配这些 Zotero 集合路径的文献：{'；'.join(include)}")
    if ignore:
        zlines.append(f"排除匹配这些 Zotero 集合路径的文献：{'；'.join(ignore)}")
    if not zlines:
        zlines.append("Zotero 范围：整个文库（仅保留有摘要的期刊文章/会议论文/预印本）。")
    sections.append({"title": "Zotero 文献范围", "lines": zlines})

    # Warnings
    if lookback and not cap:
        warnings.append(
            "已设置时间范围但没有设置“每个来源候选上限”：回溯越久候选越多，本地重排会变慢"
            "（此前 225 篇候选约 6.5 分钟）。建议同时设置每来源候选上限。"
        )
    if lookback and lookback > 7:
        warnings.append(
            "时间范围超过 7 天：arXiv 日期查询会抓取更多结果（每次请求间隔 3 秒），可能耗时较长并触发限流。"
        )
    if cap and executor.get("max_paper_num") and cap < int(executor.get("max_paper_num", 0)):
        warnings.append(
            "每个来源候选上限小于最终推送篇数：全部来源加起来可能不够填满 max_paper_num。"
        )
    if "chemrxiv" in sources:
        warnings.append("chemRxiv 没有分类过滤（Crossref 不提供 chemRxiv 分类），返回的是全量新预印本。")
    if enabled and mode == "manual" and not (kw.get("manual") or []):
        warnings.append("当前是“仅手动关键词”模式但没有手动关键词：保存前请至少填一个，或切换到自动模式。")
    debug = executor.get("debug", False)
    if debug is True:
        warnings.append("调试模式已强制开启：每个来源只保留前 10 篇，仅适合试跑，不建议用于每日正式推送。")
    elif isinstance(debug, str) and debug.startswith(DEBUG_FOLLOW_PREFIX):
        if "DEBUG" in debug:
            warnings.append(
                "调试模式跟随工作流环境变量：Test 工作流会设 DEBUG=true（每来源最多 10 篇）；"
                "每日 Main 工作流为 false（完整抓取）。"
            )

    return {"ok": True, "sections": sections, "warnings": warnings}


# ---------------------------------------------------------------------------
# Keyword preview (live Zotero abstract -> keywords, without sending email)
# ---------------------------------------------------------------------------

def read_env_file(path: Path | None = None) -> dict[str, str]:
    path = path or SECRETS_FILE
    result: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return result
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def load_secrets_into_env() -> None:
    for key, value in read_env_file().items():
        os.environ.setdefault(key, value)


def _fetch_preview_corpus(cfg: Any):
    """Fetch the filtered Zotero corpus for the keyword preview."""
    from datetime import datetime as _dt

    from pyzotero import zotero
    from zotero_arxiv_daily.protocol import CorpusPaper
    from zotero_arxiv_daily.utils import glob_match

    try:
        zot = zotero.Zotero(str(cfg.zotero.user_id), "user", str(cfg.zotero.api_key))
        collections = {c["key"]: c for c in zot.everything(zot.collections())}
        items = zot.everything(
            zot.items(itemType="conferencePaper || journalArticle || preprint")
        )
    except Exception as exc:
        raise DashboardError(f"读取 Zotero 文库失败：{exc}") from exc

    def collection_path(col_key: str) -> str:
        parent = collections[col_key]["data"].get("parentCollection")
        name = collections[col_key]["data"].get("name", "")
        if parent:
            return collection_path(parent) + "/" + name
        return name

    items = [item for item in items if (item.get("data", {}).get("abstractNote") or "").strip()]
    corpus = []
    for item in items:
        data = item["data"]
        try:
            added = _dt.strptime(data["dateAdded"], "%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            added = _dt(1970, 1, 1)
        paths = []
        for col_key in data.get("collections", []) or []:
            if col_key in collections:
                try:
                    paths.append(collection_path(col_key))
                except Exception:
                    pass
        corpus.append(
            CorpusPaper(
                title=data.get("title", ""),
                abstract=data.get("abstractNote", ""),
                added_date=added,
                paths=paths,
            )
        )

    include = cfg.zotero.get("include_path")
    ignore = cfg.zotero.get("ignore_path")
    if include:
        corpus = [
            paper
            for paper in corpus
            if any(glob_match(path, pattern) for path in paper.paths for pattern in include)
        ]
    if ignore:
        corpus = [
            paper
            for paper in corpus
            if not any(glob_match(path, pattern) for path in paper.paths for pattern in ignore)
        ]
    return corpus


def preview_keywords(
    config: Mapping[str, Any], extractor: str | None = None, num_keywords: int | None = None
) -> dict[str, Any]:
    """Extract preview keywords using the live Zotero library (no email, no save)."""
    load_secrets_into_env()
    from omegaconf import OmegaConf

    from zotero_arxiv_daily.keywords import _unique_abstracts, extract_salient_keywords

    extractor = str(extractor or config.get("keywords", {}).get("extractor", "llm") or "llm").lower()
    if extractor not in KEYWORD_EXTRACTORS:
        raise DashboardError(f"未知的关键词提取方式：{extractor}")
    try:
        num = int(num_keywords if num_keywords is not None else config.get("keywords", {}).get("num_keywords", 12))
    except (TypeError, ValueError):
        num = 12
    num = max(1, min(num, 50))

    try:
        cfg = OmegaConf.create(copy.deepcopy(_to_plain(config)))
    except Exception as exc:
        raise DashboardError(f"配置无法解析：{exc}") from exc

    try:
        corpus = _fetch_preview_corpus(cfg)
    except DashboardError:
        raise
    except Exception as exc:
        raise DashboardError(f"读取 Zotero 文库失败：{exc}") from exc
    if not corpus:
        raise DashboardError("应用当前 Zotero 过滤条件后没有带摘要的条目，无法提取关键词。")

    try:
        llm_container = OmegaConf.to_container(cfg.llm, resolve=False)
    except Exception:
        llm_container = copy.deepcopy(config.get("llm", {}))
    preview_cfg = OmegaConf.create(
        {
            "keywords": {
                "enabled": True,
                "mode": "auto",
                "extractor": extractor,
                "manual": [],
                "num_keywords": num,
                "match_boost": 1.0,
            },
            "llm": llm_container,
        }
    )

    client = None
    if extractor == "llm":
        try:
            api_key = str(cfg.llm.api.key)
            base_url = str(cfg.llm.api.base_url)
        except Exception as exc:
            raise DashboardError(
                "无法从本地 secrets.env 读取 OPENAI_API_KEY / OPENAI_API_BASE。"
            ) from exc
        if not api_key or api_key == "???":
            raise DashboardError("LLM API key 为空；请在 ~/.config/zotero-arxiv-daily/secrets.env 中设置。")
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url)

    keywords = extract_salient_keywords(corpus, client, preview_cfg)
    return {
        "ok": True,
        "keywords": keywords,
        "extractor": extractor,
        "abstracts": len(corpus),
        "unique_abstracts": len(_unique_abstracts(corpus)),
        "model": str(cfg.llm.generation_kwargs.model),
        "note": "仅预览，不会保存配置、不会发送邮件。",
    }
