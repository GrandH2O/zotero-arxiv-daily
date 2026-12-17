# Zotero arXiv Daily · 本地检索配置台

一个只在本机运行的网页服务，用来配置「每天到底抓什么、怎么排序、推送什么」。
它读写的是 GitHub 仓库里的 Actions Variable `CUSTOM_CONFIG`，因此保存后下一次 workflow
运行就生效，无需改代码或重新部署。

## 启动

```bash
cd /Users/tyt/Work/zotero-arxiv-daily
./tools/config_dashboard/start.sh          # 默认 http://127.0.0.1:8765/
./tools/config_dashboard/start.sh --open   # 启动并在默认浏览器打开
```

`start.sh` 使用仓库自己的 `.venv/bin/python`；如尚未安装依赖，先执行 `uv sync --frozen`。
也可以直接运行：

```bash
.venv/bin/python tools/config_dashboard/server.py --port 8765
```

服务只监听 `127.0.0.1`。本机已安装一个 LaunchAgent（见下文），登录后会自动在
<http://127.0.0.1:8765/> 提供服务。

## 页面上可以配置什么

顶部实时生成的「当前检索逻辑」会随表单改动即时更新。

1. **检索来源与领域** — 开关 arXiv / bioRxiv / medRxiv / chemRxiv，编辑每个平台的
   category 列表、arXiv cross-list 开关、chemRxiv 新版 preprint 开关。未选中的来源不会
   参与抓取。
2. **关键词策略** — `keywords.enabled`、来源模式 `auto | manual | hybrid | off`、
   自动提取器 `llm | tfidf`、最多提取关键词数、手动关键词（每行一个）、命中加分
   `match_boost`。支持「从 Zotero 摘要预览关键词」（仅预览，不保存、不发邮件），
   可把候选词加入手动关键词。
3. **时间范围与数量** — 回溯窗口 `retrieval.lookback_days`（1/3/7/14/30/自定义天；
   留空沿用各来源原行为）、每来源候选上限 `retrieval.max_candidates_per_source`
   （留空不限，用于控制 rerank 时间）、最终推送篇数 `executor.max_paper_num`、
   无新论文时是否发空邮件 `executor.send_empty`。时间窗口按 UTC 自然日（含今天）计算。
4. **Zotero 文献范围** — `zotero.include_path` / `ignore_path` 的集合路径 glob。
5. **语义排序与摘要模型** — `executor.reranker`（local / api）、本地模型
   `reranker.local.model`、TL;DR 语言 `llm.language`、模型、`max_tokens`、调用模式、
   调试模式 `executor.debug`。调试模式可保持「跟随工作流环境」（Test 为 DEBUG=true，
   每日 Main 为 false）、强制开启或强制关闭。
6. **高级 YAML** — 直接编辑完整 `CUSTOM_CONFIG` 原文。可校验并应用回表单；表单中未列出
   的字段（如 `reranker.local.encode_kwargs`、`reranker.api.*`）可在 YAML 中修改。
7. **运行与计划** — 查看 `main.yml` 的定时计划、下次运行时间与 GitHub 工作流状态；
   一键暂停/恢复每日自动运行（写 `AUTO_RUN` 变量），也可直接在页面上「保存并运行
   Test」或「保存并立即正式运行」；下方列出 Main / Test 最近运行、状态与链接，每 15 秒
   自动刷新，也可手动刷新。

## 保存、备份与测试

- **保存到 GitHub** 会依次校验 → 生成 YAML → 把旧 `CUSTOM_CONFIG` 写到
  `~/.config/zotero-arxiv-daily/backups/CUSTOM_CONFIG-YYYYmmdd-HHMMSS.yaml`（0600）→
  `gh variable set CUSTOM_CONFIG` → 回读校验。回读不一致会明确报错。
- **保存并运行 Test** 在保存后会额外触发 `.github/workflows/test.yml`
  （`DEBUG=true`，每个来源最多 10 篇，约 2–4 分钟，**会真的发邮件**）。
- **保存并立即正式运行** 在保存后触发 `.github/workflows/main.yml`（完整流程，约
  12–25 分钟，**会真的发邮件**）；点击后会要求确认一次。
- **自动运行开关** 写仓库变量 `AUTO_RUN=true|false`。暂停只把变量设为 `false`，不禁用
  workflow；`main.yml` 的 job 上有条件
  `if: ${{ github.event_name == 'workflow_dispatch' || vars.AUTO_RUN != 'false' }}`，
  所以定时触发会跳过，手动 Main/Test 仍可运行。恢复时先确保 `main.yml` 已启用（被禁用
  时页面会调用 `gh workflow enable`），再把 `AUTO_RUN` 设为 `true`。
- **最近运行** 通过 `gh run list` / `gh workflow list` 读取 Main 与 Test 最近 12 条记录；
  页面每 15 秒自动刷新，也可以点「刷新状态」。
- 关键词预览需要本机 Zotero 正在运行（通过 local API 读取文库摘要），LLM 预览还需要
  本机 `~/.config/zotero-arxiv-daily/secrets.env` 或环境变量中有
  `OPENAI_API_KEY`/`OPENAI_API_BASE`（或使用本地 TF-IDF，不需要网络）。
- 该 secrets 文件只用于本机关键词预览，不经过网页返回、不写入 GitHub；价值更低的
  Zotero key 同样只从文件读取。

## 安全

- 服务绑定 `127.0.0.1`，不监听外网；对 `POST`/`PUT` 校验 `Origin`/`Referer` 必须是
  本机页面（否则 403）。
- 静态文件路径先做白名单校验，防止目录穿越。
- 保存操作依赖本机已登录的 `gh` CLI（用户 `GrandH2O` 的 token 存在系统 keychain/gh 配置中）。
- 页面不会回显任何 secret 值；YAML 中只保留 `${oc.env:...}` 占位符。

## 文件结构

```
tools/config_dashboard/
├── core.py        # 纯 Python：读取/校验/解释配置，gh 读写，关键词预览
├── server.py      # 标准库 ThreadingHTTPServer，127.0.0.1:8765，JSON API + 静态文件
├── start.sh       # 启动脚本
├── README.md
└── static/
    ├── index.html # 单页表单（7 个区块 + 实时摘要/预览侧栏）
    ├── style.css
    └── app.js     # 表单状态、实时摘要/YAML 同步、API 调用
```

主要 API：`GET /api/config`、`POST /api/config`（保存）、`POST /api/preview`（校验并返回
解释，不保存）、`POST /api/keywords/preview`、`POST /api/yaml/render`、`POST /api/yaml/parse`、
`POST /api/test-run`、`POST /api/main-run`（可选带 `config` 先保存再触发 Main）、
`POST /api/auto-run`（`{"enabled": true|false}`，暂停/恢复每日自动运行）、
`GET /api/status`（计划、下次运行、AUTO_RUN、工作流状态、最近 Main/Test 运行）、
`GET /api/health`。

主工作流在定时触发时会检查 `AUTO_RUN != 'false'`（见 `.github/workflows/main.yml`）。
如果需要把 `.github/workflows/main.yml` 的改动 push 到 fork，`gh` token 需要
`workflow` scope：`gh auth refresh -h github.com -s workflow`。

## 测试与卸载

```bash
uv run --frozen pytest -q tests/test_dashboard_core.py tests/test_dashboard_run_controls.py
```

LaunchAgent 的 plist 位于
`~/Library/LaunchAgents/com.tyt.zotero-arxiv-daily.dashboard.plist`，日志在
`~/.config/zotero-arxiv-daily/dashboard.log`。停用或卸载：

```bash
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.tyt.zotero-arxiv-daily.dashboard.plist
rm ~/Library/LaunchAgents/com.tyt.zotero-arxiv-daily.dashboard.plist
```

手动启动（前台）：`./tools/config_dashboard/start.sh`。
