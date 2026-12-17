/* Zotero arXiv Daily · 检索配置台前端
 * 纯原生 JS，无外部依赖。所有写入都通过本地 /api/* 请求完成。
 */
'use strict';

const $ = (id) => document.getElementById(id);

const SOURCE_ORDER = ['arxiv', 'biorxiv', 'medrxiv', 'chemrxiv'];
const SOURCE_META = {
  arxiv: {
    title: 'arXiv',
    sub: '预印本 · RSS / 提交日期查询',
    logo: 'arXiv',
    logoClass: 'arxiv',
    catLabel: 'arXiv 分类',
    placeholder: 'q-bio.GN\nq-bio.QM\ncs.LG\nstat.ML',
    presets: ['q-bio.GN', 'q-bio.QM', 'cs.LG', 'stat.ML'],
  },
  biorxiv: {
    title: 'bioRxiv',
    sub: '生命科学预印本',
    logo: 'bio',
    logoClass: 'biorxiv',
    catLabel: 'bioRxiv 分类',
    placeholder: 'bioinformatics\ngenomics\ncancer biology\nmolecular biology\ncell biology',
    presets: ['bioinformatics', 'genomics', 'cancer biology', 'molecular biology', 'cell biology'],
  },
  medrxiv: {
    title: 'medRxiv',
    sub: '临床医学预印本',
    logo: 'med',
    logoClass: 'medrxiv',
    catLabel: 'medRxiv 分类',
    placeholder: 'oncology\ngenetic and genomic medicine',
    presets: ['oncology', 'genetic and genomic medicine'],
  },
  chemrxiv: {
    title: 'chemRxiv',
    sub: '化学预印本 · Crossref',
    logo: 'chem',
    logoClass: 'chemrxiv',
    catLabel: 'chemRxiv 分类',
    placeholder: '',
    presets: [],
  },
};

const state = {
  repo: '',
  config: null,
  yaml: '',
  explanation: null,
  loaded: false,
  dirty: false,
  yamlDirty: false,
  saving: false,
  loading: false,
  previewTimer: null,
  previewSeq: 0,
  toastTimer: null,
  keywordPreview: null,
  lastSavedText: '',
  serverTime: '',
  status: null,
  statusLoading: false,
  statusTimer: null,
  autoBusy: false,
};

/* -------------------------------------------------------------------------- */
/* 基础工具                                                                    */
/* -------------------------------------------------------------------------- */

function escapeHtml(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function api(path, body) {
  const init = { method: body === undefined ? 'GET' : 'POST', headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(path, init);
  } catch (err) {
    return { ok: false, status: 0, data: { ok: false, error: '无法连接本地配置台服务：' + err.message } };
  }
  let data = null;
  try {
    data = await resp.json();
  } catch (err) {
    data = null;
  }
  if (!data || typeof data !== 'object') data = { ok: false, error: 'HTTP ' + resp.status };
  return { ok: resp.ok && data.ok === true, status: resp.status, data };
}

function showToast(message, kind, ms) {
  const toast = $('toast');
  if (!toast) return;
  toast.textContent = message;
  toast.className = 'toast show' + (kind ? ' ' + kind : '');
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.remove('show'), ms || 4200);
}

function setYamlStatus(text, cls) {
  const el = $('yamlStatus');
  if (!el) return;
  el.textContent = text;
  el.className = 'inline-status' + (cls ? ' ' + cls : '');
}

function showValidation(errors, headline) {
  const box = $('validationBox');
  if (!box) return;
  box.replaceChildren();
  box.hidden = false;
  const title = document.createElement('div');
  title.className = 'v-title';
  title.textContent = headline || '请修正以下问题';
  box.appendChild(title);
  const list = document.createElement('ul');
  (errors || []).forEach((err) => {
    const li = document.createElement('li');
    if (err && err.path) {
      const code = document.createElement('code');
      code.textContent = err.path;
      li.appendChild(code);
      li.appendChild(document.createTextNode(' ' + (err.message || '')));
    } else {
      li.textContent = (err && err.message) || String(err);
    }
    list.appendChild(li);
  });
  box.appendChild(list);
}

function clearValidation() {
  const box = $('validationBox');
  if (!box) return;
  box.hidden = true;
  box.replaceChildren();
}

function parseListText(text) {
  const out = [];
  String(text == null ? '' : text)
    .split(/[\n,，]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .forEach((s) => {
      if (!out.includes(s)) out.push(s);
    });
  return out;
}

function parseManualText(text) {
  const out = [];
  const seen = new Set();
  String(text == null ? '' : text)
    .split(/[\n,，;；]+/)
    .map((s) => s.trim().replace(/\s+/g, ' '))
    .filter(Boolean)
    .forEach((s) => {
      const low = s.toLowerCase();
      if (!seen.has(low)) {
        seen.add(low);
        out.push(s);
      }
    });
  return out;
}

function toNumberOrNull(raw) {
  const s = String(raw == null ? '' : raw).trim();
  if (s === '') return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

function checkedRadio(name) {
  const el = document.querySelector('input[name="' + name + '"]:checked');
  return el ? el.value : '';
}

function setRadio(name, value) {
  document.querySelectorAll('input[name="' + name + '"]').forEach((el) => {
    el.checked = el.value === value;
  });
}

function categoriesOf(name) {
  const v = state.config && state.config.source && state.config.source[name]
    ? state.config.source[name].category
    : null;
  return Array.isArray(v) ? v : [];
}

/* -------------------------------------------------------------------------- */
/* 来源卡片                                                                    */
/* -------------------------------------------------------------------------- */

function sourceCardHtml(name, enabled) {
  const m = SOURCE_META[name];
  const cats = categoriesOf(name);
  let extra = '';
  if (name === 'arxiv') {
    const cross = !!(state.config.source && state.config.source.arxiv && state.config.source.arxiv.include_cross_list);
    extra = '<label class="mini-check"><input type="checkbox" data-role="arxiv-cross"' + (cross ? ' checked' : '') + '> 包含 cross-list 论文（其他分类的交叉列入）</label>';
  } else if (name === 'chemrxiv') {
    const nv = !!(state.config.source && state.config.source.chemrxiv && state.config.source.chemrxiv.include_new_versions);
    extra = '<div class="source-placeholder">chemRxiv 没有分类过滤：检索全部新预印本（每天几十篇），再由语义排序筛选。</div>'
      + '<label class="mini-check"><input type="checkbox" data-role="chemrxiv-new-versions"' + (nv ? ' checked' : '') + '> 包含已有预印本的新版本（v2、v3…）</label>';
  }
  let catBlock = '';
  if (name !== 'chemrxiv') {
    const presetButtons = m.presets.map((p) =>
      '<button type="button" class="chip" data-action="source-preset" data-source="' + name + '" data-preset="' + escapeHtml(p) + '">' + escapeHtml(p) + '</button>'
    ).join('');
    catBlock = ''
      + '<div class="field">'
      + '<label class="field-label" for="cats-' + name + '">' + escapeHtml(m.catLabel) + ' <span class="field-hint">每行一个，也可逗号分隔</span></label>'
      + '<textarea id="cats-' + name + '" data-role="categories" data-source="' + name + '" rows="3" spellcheck="false" placeholder="' + escapeHtml(m.placeholder) + '"></textarea>'
      + '<div class="source-cat-meta"><span class="source-badge" data-role="cat-count" data-source="' + name + '"></span></div>'
      + '<div class="chip-row">' + presetButtons
      + '<button type="button" class="chip quiet" data-action="source-clear" data-source="' + name + '">清空</button></div>'
      + '</div>';
  }
  return ''
    + '<div class="source-card' + (enabled ? ' is-on' : '') + '" data-source-card="' + name + '">'
    + '  <div class="source-top">'
    + '    <span class="source-logo ' + m.logoClass + '">' + escapeHtml(m.logo) + '</span>'
    + '    <div class="source-title"><strong>' + escapeHtml(m.title) + '</strong><span class="source-sub">' + escapeHtml(m.sub) + '</span></div>'
    + '    <label class="switch" title="启用 ' + escapeHtml(m.title) + '"><input type="checkbox" data-role="source-toggle" data-source="' + name + '"' + (enabled ? ' checked' : '') + '><span class="slider"></span><span class="sr-only">启用 ' + escapeHtml(m.title) + '</span></label>'
    + '  </div>'
    + '  <div class="source-body">' + catBlock + extra + '</div>'
    + '</div>';
}

function renderSourceGrid() {
  const grid = $('sourceGrid');
  if (!grid || !state.config) return;
  const selected = (state.config.executor && state.config.executor.source) || [];
  grid.innerHTML = SOURCE_ORDER.map((name) => sourceCardHtml(name, selected.includes(name))).join('');
  SOURCE_ORDER.forEach((name) => {
    if (name === 'chemrxiv') return;
    const ta = document.getElementById('cats-' + name);
    if (ta) ta.value = categoriesOf(name).join('\n');
  });
  updateSourceCounts();
}

function updateSourceCounts() {
  SOURCE_ORDER.forEach((name) => {
    const card = document.querySelector('[data-source-card="' + name + '"]');
    if (!card) return;
    const toggle = card.querySelector('input[data-role="source-toggle"]');
    card.classList.toggle('is-on', !!(toggle && toggle.checked));
    const ta = document.getElementById('cats-' + name);
    if (!ta) return;
    const arr = parseListText(ta.value);
    const badge = card.querySelector('[data-role="cat-count"]');
    if (badge) badge.textContent = arr.length ? arr.length + ' 个分类' : '还没有分类';
    const lower = new Set(arr.map((s) => s.toLowerCase()));
    card.querySelectorAll('button[data-action="source-preset"]').forEach((b) => {
      b.classList.toggle('is-on', lower.has((b.dataset.preset || '').toLowerCase()));
    });
  });
}

function handleSourceToggle(toggle) {
  const name = toggle.dataset.source;
  const ta = document.getElementById('cats-' + name);
  if (toggle.checked && ta && parseListText(ta.value).length === 0) {
    ta.value = SOURCE_META[name].presets.join('\n');
  }
  updateSourceCounts();
}

/* -------------------------------------------------------------------------- */
/* 表单赋值 / 收集                                                              */
/* -------------------------------------------------------------------------- */

function applyConfigToForm(config) {
  state.config = config;
  renderSourceGrid();
  setFormValues(config);
}

function setFormValues(cfg) {
  const kw = (cfg && cfg.keywords) || {};
  const rt = (cfg && cfg.retrieval) || {};
  const ex = (cfg && cfg.executor) || {};
  const zt = (cfg && cfg.zotero) || {};
  const rr = (cfg && cfg.reranker) || {};
  const llm = (cfg && cfg.llm) || {};

  $('keywordsEnabled').checked = !!kw.enabled;
  setRadio('kwMode', kw.mode || 'auto');
  setRadio('kwExtractor', kw.extractor || 'llm');
  $('numKeywords').value = kw.num_keywords == null ? '' : String(kw.num_keywords);
  $('manualKeywords').value = Array.isArray(kw.manual) ? kw.manual.join('\n') : '';
  $('matchBoost').value = kw.match_boost == null ? '1' : String(kw.match_boost);
  const rangeVal = kw.match_boost == null ? 1 : Number(kw.match_boost);
  $('boostRange').value = String(Math.max(0, Math.min(3, Number.isFinite(rangeVal) ? rangeVal : 1)));

  $('lookbackDays').value = rt.lookback_days == null ? '' : String(rt.lookback_days);
  $('maxCandidates').value = rt.max_candidates_per_source == null ? '' : String(rt.max_candidates_per_source);
  $('maxPaperNum').value = ex.max_paper_num == null ? '' : String(ex.max_paper_num);
  $('sendEmpty').checked = !!ex.send_empty;

  $('includePath').value = Array.isArray(zt.include_path) ? zt.include_path.join('\n') : '';
  $('ignorePath').value = Array.isArray(zt.ignore_path) ? zt.ignore_path.join('\n') : '';

  $('rerankerSelect').value = ex.reranker || 'local';
  $('localModel').value = (rr.local && rr.local.model) || '';
  $('apiBaseUrl').value = (rr.api && rr.api.base_url) || '';
  $('apiKey').value = (rr.api && rr.api.key) || '';
  $('apiModel').value = (rr.api && rr.api.model) || '';
  $('apiBatchSize').value = (rr.api && rr.api.batch_size != null) ? String(rr.api.batch_size) : '';

  $('llmLanguage').value = llm.language || '';
  $('llmModel').value = (llm.generation_kwargs && llm.generation_kwargs.model) || '';
  $('llmMaxTokens').value = (llm.generation_kwargs && llm.generation_kwargs.max_tokens != null) ? String(llm.generation_kwargs.max_tokens) : '';
  $('llmApiMode').value = llm.api_mode || 'chat_completion';

  let debugVal = 'follow';
  if (ex.debug === true) debugVal = 'true';
  else if (ex.debug === false) debugVal = 'false';
  $('debugMode').value = debugVal;

  updateKeywordUI();
  updateRerankerUI();
  highlightLookbackPreset();
  updateLookbackHint();
  updateManualHint();
}

function collectConfig() {
  const c = JSON.parse(JSON.stringify(state.config || {}));
  c.executor = c.executor || {};
  c.source = c.source || {};
  c.keywords = c.keywords || {};
  c.retrieval = c.retrieval || {};
  c.zotero = c.zotero || {};
  c.reranker = c.reranker || {};
  c.reranker.local = c.reranker.local || {};
  c.reranker.api = c.reranker.api || {};
  c.llm = c.llm || {};
  c.llm.generation_kwargs = c.llm.generation_kwargs || {};

  // executor
  c.executor.source = Array.from(document.querySelectorAll('input[data-role="source-toggle"]:checked'))
    .map((el) => el.dataset.source);
  c.executor.max_paper_num = toNumberOrNull($('maxPaperNum').value);
  c.executor.send_empty = $('sendEmpty').checked;
  const dbg = $('debugMode').value;
  c.executor.debug = dbg === 'follow' ? '${oc.env:DEBUG,null}' : (dbg === 'true');
  c.executor.reranker = $('rerankerSelect').value;

  // keywords
  c.keywords.enabled = $('keywordsEnabled').checked;
  c.keywords.mode = checkedRadio('kwMode') || 'auto';
  c.keywords.extractor = checkedRadio('kwExtractor') || 'llm';
  c.keywords.manual = parseManualText($('manualKeywords').value);
  c.keywords.num_keywords = toNumberOrNull($('numKeywords').value);
  c.keywords.match_boost = toNumberOrNull($('matchBoost').value);

  // retrieval
  c.retrieval.lookback_days = toNumberOrNull($('lookbackDays').value);
  c.retrieval.max_candidates_per_source = toNumberOrNull($('maxCandidates').value);

  // sources
  ['arxiv', 'biorxiv', 'medrxiv'].forEach((name) => {
    const ta = document.getElementById('cats-' + name);
    c.source[name] = c.source[name] || {};
    c.source[name].category = parseListText(ta ? ta.value : '');
  });
  c.source.arxiv = c.source.arxiv || {};
  const crossEl = document.querySelector('input[data-role="arxiv-cross"]');
  c.source.arxiv.include_cross_list = !!(crossEl && crossEl.checked);
  c.source.chemrxiv = c.source.chemrxiv || {};
  const nvEl = document.querySelector('input[data-role="chemrxiv-new-versions"]');
  c.source.chemrxiv.include_new_versions = !!(nvEl && nvEl.checked);

  // Zotero paths
  let inc = parseListText($('includePath').value);
  let ign = parseListText($('ignorePath').value);
  c.zotero.include_path = inc.length ? inc : null;
  c.zotero.ignore_path = ign.length ? ign : null;

  // reranker
  c.reranker.local.model = $('localModel').value.trim();
  const apiKeyRaw = $('apiKey').value.trim();
  c.reranker.api.base_url = $('apiBaseUrl').value.trim() || null;
  c.reranker.api.key = apiKeyRaw || null;
  c.reranker.api.model = $('apiModel').value.trim() || null;
  c.reranker.api.batch_size = toNumberOrNull($('apiBatchSize').value);

  // LLM
  c.llm.language = $('llmLanguage').value.trim();
  c.llm.generation_kwargs.model = $('llmModel').value.trim();
  c.llm.generation_kwargs.max_tokens = toNumberOrNull($('llmMaxTokens').value);
  c.llm.api_mode = $('llmApiMode').value;

  return c;
}

/* -------------------------------------------------------------------------- */
/* 动态 UI 状态                                                                */
/* -------------------------------------------------------------------------- */

function updateKeywordUI() {
  const enabled = $('keywordsEnabled').checked;
  const mode = checkedRadio('kwMode') || 'auto';
  const extractor = checkedRadio('kwExtractor') || 'llm';
  const fields = $('keywordFields');
  if (fields) fields.classList.toggle('is-off', !enabled || mode === 'off');

  document.querySelectorAll('.mode-card').forEach((card) => {
    const input = card.querySelector('input');
    const isActive = !!(input && input.checked);
    card.classList.toggle('is-active', isActive);
    card.classList.toggle('is-disabled', !enabled);
  });

  const autoOn = enabled && (mode === 'auto' || mode === 'hybrid');
  const manualOn = enabled && (mode === 'manual' || mode === 'hybrid');

  document.querySelectorAll('input[name="kwExtractor"]').forEach((el) => { el.disabled = !autoOn; });
  $('kwExtractorGroup').classList.toggle('is-disabled', !autoOn);
  $('numKeywords').disabled = !autoOn;
  $('manualKeywords').disabled = !manualOn;
  $('kwExtractorHintTag').textContent = autoOn ? '自动 / 混合模式' : '仅自动 / 混合模式生效';

  $('extractorHint').textContent = extractor === 'llm'
    ? '调用 LLM 从去重摘要中提炼关键词；调用失败时自动回退到本地 TF-IDF，不中断流程。'
    : '本地统计摘要中的 TF-IDF 高权重词；不调用 LLM、不消耗 token，结果更偏词面高频。';

  $('keywordsEnabledHint').textContent = enabled
    ? '开启后，每轮会自动处理关键词并给命中论文加分；下方选择关键词来源与提取方式。'
    : '已关闭：不会提取关键词，也不会应用命中加分；完全按语义相似度排序。';

  updateManualHint();
}

function updateManualHint() {
  const list = parseManualText($('manualKeywords').value);
  const mode = checkedRadio('kwMode') || 'auto';
  if (list.length === 0) {
    $('manualHint').textContent = '还没有手动词';
  } else {
    $('manualHint').textContent = '已识别 ' + list.length + ' 个手动词' + ((mode === 'manual' || mode === 'hybrid') ? '' : '（当前模式未使用）');
  }
  refreshKeywordChipStates();
}

function updateRerankerUI() {
  const val = $('rerankerSelect').value;
  $('localRerankerFields').hidden = val !== 'local';
  $('apiRerankerFields').hidden = val !== 'api';
  $('rerankerSelectHint').textContent = val === 'local'
    ? '当前：本地 SentenceTransformer 模型（首次运行需要下载模型权重，之后完全离线）。'
    : '当前：调用 OpenAI 兼容的 embeddings API；长候选列表会更快，需要填好下方 api 字段。';
  try {
    const enc = state.config && state.config.reranker && state.config.reranker.local
      ? state.config.reranker.local.encode_kwargs : {};
    $('encodeKwargsHint').textContent = 'encode_kwargs（如需改动请用高级 YAML）：' + JSON.stringify(enc || {});
  } catch (err) {
    $('encodeKwargsHint').textContent = '';
  }
}

function highlightLookbackPreset() {
  const v = String($('lookbackDays').value || '').trim();
  document.querySelectorAll('#lookbackPresets .preset').forEach((b) => {
    b.classList.toggle('is-active', v === '' ? b.dataset.lookback === '' : b.dataset.lookback === v);
  });
  const se = document.querySelector('#lookbackPresets .preset[data-lookback=""]');
  if (se) {
    se.textContent = v === '' ? '不限 · 默认' : '不限 · 默认';
  }
}

function updateLookbackHint() {
  const raw = String($('lookbackDays').value || '').trim();
  const hint = $('lookbackHint');
  if (raw === '') {
    hint.textContent = '留空：各来源沿用默认行为——arXiv 最新 RSS、bioRxiv/medRxiv 最新发布日、chemRxiv 最近 24 小时。';
    return;
  }
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1 || n > 60) {
    hint.textContent = '请输入 1–60 的整数天数，或留空。当前值会被校验拒绝。';
    return;
  }
  const now = new Date();
  const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - (n - 1)));
  const startLabel = start.toISOString().slice(0, 10);
  const endLabel = now.toISOString().slice(0, 10);
  hint.textContent = '最近 ' + n + ' 个 UTC 自然日（含今天）：' + startLabel + ' 00:00 UTC → ' + endLabel
    + '。arXiv 走日期查询，bioRxiv/medRxiv 走日期区间，chemRxiv 从窗口起点起。';
}

function updateDirtyBadge() {
  const badge = $('dirtyBadge');
  const text = $('dirtyText');
  const meta = $('saveMeta');
  if (!badge || !text || !meta) return;
  badge.classList.remove('saved', 'dirty', 'error');
  if (!state.loaded) {
    badge.classList.add('saved');
    text.textContent = '读取中';
    meta.textContent = '';
    return;
  }
  if (state.dirty) {
    badge.classList.add('dirty');
    text.textContent = '有未保存修改';
    meta.textContent = '尚未写入 GitHub';
  } else {
    badge.classList.add('saved');
    text.textContent = '已与 GitHub 同步';
    meta.textContent = state.lastSavedText || '';
  }
}

function markDirty() {
  if (!state.dirty) {
    state.dirty = true;
    updateDirtyBadge();
  }
}

function updateStats() {
  if (!state.config) return;
  const ex = state.config.executor || {};
  const rt = state.config.retrieval || {};
  const n = ex.max_paper_num;
  $('heroCount').textContent = (n == null || Number.isNaN(Number(n))) ? '–' : String(n);
  $('heroSources').textContent = String((ex.source || []).length);
  const lb = rt.lookback_days;
  if (lb == null) {
    $('heroLookback').textContent = '不限';
    $('heroLookbackUnit').textContent = '';
  } else {
    $('heroLookback').textContent = String(lb);
    $('heroLookbackUnit').textContent = '天';
  }
  const runMax = $('runMaxPaper');
  if (runMax) runMax.textContent = (n == null || Number.isNaN(Number(n))) ? '–' : String(n);
}

function renderSummary(exp) {
  const box = $('summarySections');
  const warnBox = $('summaryWarnings');
  if (!box || !warnBox) return;
  if (!exp) {
    box.innerHTML = '<p class="summary-placeholder">等待配置…</p>';
    warnBox.hidden = true;
    return;
  }
  const html = (exp.sections || []).map((section) =>
    '<div class="summary-section"><h3>' + escapeHtml(section.title) + '</h3><ul>'
    + (section.lines || []).map((line) => '<li>' + escapeHtml(line) + '</li>').join('')
    + '</ul></div>'
  ).join('');
  box.innerHTML = html || '<p class="summary-placeholder">暂无内容</p>';
  const warnings = exp.warnings || [];
  if (warnings.length) {
    warnBox.hidden = false;
    warnBox.innerHTML = '<h4>需要注意</h4><ul>'
      + warnings.map((w) => '<li>' + escapeHtml(w) + '</li>').join('') + '</ul>';
  } else {
    warnBox.hidden = true;
    warnBox.innerHTML = '';
  }
}

/* -------------------------------------------------------------------------- */
/* 关键词预览 / 手工加入                                                        */
/* -------------------------------------------------------------------------- */

function refreshKeywordChipStates() {
  if (!state.keywordPreview) return;
  const lower = new Set(parseManualText($('manualKeywords').value).map((s) => s.toLowerCase()));
  document.querySelectorAll('#keywordPreviewResults .keyword-chip').forEach((btn) => {
    const kw = (btn.dataset.keyword || '').toLowerCase();
    const added = lower.has(kw);
    btn.classList.toggle('is-added', added);
    btn.disabled = added;
    btn.title = added ? '已加入手动关键词' : '点击加入手动关键词';
  });
}

function renderKeywordPreviewResults(data) {
  const container = $('keywordPreviewResults');
  if (!container) return;
  const keywords = Array.isArray(data.keywords) ? data.keywords : [];
  const engine = data.extractor === 'tfidf' ? '本地 TF-IDF' : 'LLM 提炼';
  container.hidden = false;
  if (keywords.length === 0) {
    container.innerHTML = '<div class="kw-result-head"><span>' + engine + ' · 没有提取到候选关键词</span>'
      + '<span class="kw-result-meta">来自 ' + escapeHtml(data.abstracts) + ' 篇摘要</span></div>'
      + '<div class="hint" style="margin-top:4px">摘要可能太短。可以手动填写关键词，或尝试把提取数量调大。</div>';
    return;
  }
  const chips = keywords.map((kw) =>
    '<button type="button" class="keyword-chip" data-action="kw-add" data-keyword="' + escapeHtml(kw) + '">' + escapeHtml(kw) + '</button>'
  ).join('');
  container.innerHTML = '<div class="kw-result-head"><span>' + engine + ' · 候选关键词 ' + keywords.length + ' 个</span>'
    + '<span class="kw-result-meta">来自 ' + escapeHtml(data.abstracts) + ' 篇摘要（去重后 ' + escapeHtml(data.unique_abstracts)
    + ' 篇）· ' + escapeHtml(data.model || '') + '</span></div>'
    + '<div class="kw-chip-list">' + chips + '</div>'
    + '<div class="kw-actions"><button type="button" class="link-btn" data-action="kw-add-all">全部加入手动关键词</button>'
    + '<span class="hint" style="margin:0">点击词条可单独加入手动词；保存前不会改动 GitHub 配置。</span></div>';
  refreshKeywordChipStates();
}

function addManualKeyword(keyword) {
  const kw = String(keyword || '').trim();
  if (!kw) return;
  const list = parseManualText($('manualKeywords').value);
  const lower = new Set(list.map((s) => s.toLowerCase()));
  if (lower.has(kw.toLowerCase())) {
    showToast('“' + kw + '” 已经在上方手动词列表里了', 'success', 2600);
    return;
  }
  list.push(kw);
  $('manualKeywords').value = list.join('\n');
  updateManualHint();
  refreshKeywordChipStates();
  markDirty();
  schedulePreview();
  showToast('已加入手动关键词：' + kw, 'success', 2200);
}

function addAllKeywordPreview() {
  if (!state.keywordPreview) return;
  const list = parseManualText($('manualKeywords').value);
  const lower = new Set(list.map((s) => s.toLowerCase()));
  let added = 0;
  (state.keywordPreview.keywords || []).forEach((kw) => {
    if (!lower.has(kw.toLowerCase())) {
      lower.add(kw.toLowerCase());
      list.push(kw);
      added += 1;
    }
  });
  if (!added) {
    showToast('候选关键词已经全部在手动列表里了', 'success', 2600);
    return;
  }
  $('manualKeywords').value = list.join('\n');
  updateManualHint();
  refreshKeywordChipStates();
  markDirty();
  schedulePreview();
  showToast('已加入 ' + added + ' 个候选词到手动词列表', 'success', 2800);
}

async function previewKeywords() {
  const btn = $('keywordPreviewBtn');
  if (!btn || btn.disabled) return;
  const status = $('keywordPreviewStatus');
  const cfg = collectConfig();
  const numRaw = Number($('numKeywords').value);
  btn.classList.add('is-busy');
  btn.disabled = true;
  status.className = 'inline-status';
  status.textContent = '正在读取 Zotero 文库并提取关键词…（LLM 约需数秒）';
  try {
    const res = await api('/api/keywords/preview', {
      config: cfg,
      extractor: checkedRadio('kwExtractor') || 'llm',
      num_keywords: Number.isFinite(numRaw) ? numRaw : 12,
    });
    if (!res.ok) {
      if (Array.isArray(res.data.errors)) showValidation(res.data.errors);
      throw new Error(res.data.error || '提取失败');
    }
    state.keywordPreview = res.data;
    renderKeywordPreviewResults(res.data);
    status.className = 'inline-status success';
    if (res.data.keywords.length === 0) {
      status.textContent = '提取完成，但没有找到合适的候选关键词。';
    } else {
      status.textContent = '完成：从 ' + res.data.abstracts + ' 篇摘要（去重后 ' + res.data.unique_abstracts + ' 篇）提取了 ' + res.data.keywords.length + ' 个关键词。';
    }
  } catch (err) {
    status.className = 'inline-status error';
    status.textContent = '提取失败：' + err.message;
    showToast('关键词预览失败：' + err.message, 'error', 6000);
  } finally {
    btn.classList.remove('is-busy');
    btn.disabled = false;
  }
}

/* -------------------------------------------------------------------------- */
/* 实时校验预览                                                                */
/* -------------------------------------------------------------------------- */

function schedulePreview() {
  clearTimeout(state.previewTimer);
  state.previewTimer = setTimeout(runPreview, 260);
}

async function runPreview() {
  if (!state.config || state.saving) return;
  let cfg;
  try {
    cfg = collectConfig();
  } catch (err) {
    return;
  }
  const seq = ++state.previewSeq;
  const res = await api('/api/preview', { config: cfg });
  if (seq !== state.previewSeq) return;
  if (res.ok) {
    state.config = res.data.config;
    state.yaml = res.data.yaml;
    state.explanation = res.data.explanation;
    renderSummary(state.explanation);
    updateStats();
    clearValidation();
    if (!state.yamlDirty && document.activeElement !== $('yamlEditor')) {
      $('yamlEditor').value = state.yaml;
      setYamlStatus('已与表单同步');
    }
  } else {
    if (Array.isArray(res.data.errors)) showValidation(res.data.errors);
    else showValidation([{ path: '', message: res.data.error || '配置校验失败' }]);
  }
}

/* -------------------------------------------------------------------------- */
/* 读取 / 保存 / YAML                                                          */
/* -------------------------------------------------------------------------- */

function hydrate(data) {
  state.repo = data.repo || '';
  state.config = data.config;
  state.yaml = data.yaml || data.raw_yaml || '';
  state.explanation = data.explanation || null;
  state.loaded = true;
  state.dirty = false;
  state.yamlDirty = false;
  state.keywordPreview = null;
  state.serverTime = data.server_time || '';
  state.lastSavedText = data.server_time ? '读取于 ' + data.server_time.slice(11, 16) + ' UTC' : '刚读取';

  $('repoPill').textContent = state.repo;
  $('actionsLink').href = state.repo ? ('https://github.com/' + state.repo + '/actions') : '#';

  $('loadingScreen').hidden = true;
  const app = $('app');
  app.hidden = false;
  const lc = document.querySelector('.loading-card');
  if (lc) lc.classList.remove('error');
  const results = $('keywordPreviewResults');
  if (results) { results.hidden = true; results.innerHTML = ''; }
  const ks = $('keywordPreviewStatus');
  if (ks) { ks.className = 'inline-status'; ks.textContent = ''; }

  applyConfigToForm(state.config);
  renderSummary(state.explanation);
  updateStats();
  $('yamlEditor').value = state.yaml;
  setYamlStatus('已与表单同步');
  clearValidation();
  updateDirtyBadge();
  updateLookbackHint();
}

function showLoadError(message) {
  const screen = $('loadingScreen');
  const card = screen ? screen.querySelector('.loading-card') : null;
  const text = $('loadingText');
  screen.hidden = false;
  $('app').hidden = true;
  if (card) card.classList.add('error');
  if (text) text.textContent = '读取 CUSTOM_CONFIG 失败：' + message;
  if (card && !document.getElementById('retryLoadBtn')) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'retryLoadBtn';
    btn.className = 'btn btn-primary btn-sm';
    btn.textContent = '重试';
    btn.style.marginLeft = '10px';
    btn.addEventListener('click', () => { window.location.reload(); });
    card.appendChild(btn);
  }
}

async function loadFromGithub(first) {
  if (state.loading || state.saving) return;
  state.loading = true;
  if (!first) {
    $('reloadBtn').classList.add('is-busy');
    $('reloadBtn').disabled = true;
  }
  try {
    const res = await api('/api/config');
    if (!res.ok) throw new Error(res.data.error || '读取失败');
    if (res.data.valid === false) {
      const msg = (res.data.errors || []).map((e) => (e.path || '') + ' ' + (e.message || '')).join('；');
      throw new Error('GitHub 上的 CUSTOM_CONFIG 未通过校验：' + (msg || '未知错误'));
    }
    hydrate(res.data);
    loadStatus(false);
    if (!first) showToast('已从 GitHub 重新读取 CUSTOM_CONFIG', 'success', 3000);
  } catch (err) {
    if (first) showLoadError(err.message || String(err));
    else showToast('读取失败：' + (err.message || err), 'error', 6500);
  } finally {
    state.loading = false;
    if (!first) {
      $('reloadBtn').classList.remove('is-busy');
      $('reloadBtn').disabled = false;
    }
  }
}

async function reloadFromGithub() {
  if (state.saving || state.loading) return;
  if (state.dirty && !window.confirm('有未保存的修改，确定从 GitHub 重新读取并丢弃这些修改吗？')) return;
  await loadFromGithub(false);
}

async function syncYamlFromForm() {
  if (state.saving) return;
  clearTimeout(state.previewTimer);
  const res = await api('/api/preview', { config: collectConfig() });
  if (!res.ok) {
    if (Array.isArray(res.data.errors)) showValidation(res.data.errors);
    else showValidation([{ path: '', message: res.data.error || '配置校验失败' }]);
    showToast('当前表单有需要修正的地方，未能刷新 YAML', 'error', 4500);
    return;
  }
  state.config = res.data.config;
  state.yaml = res.data.yaml;
  state.explanation = res.data.explanation;
  state.yamlDirty = false;
  $('yamlEditor').value = state.yaml;
  setYamlStatus('已与表单同步');
  renderSummary(state.explanation);
  updateStats();
  clearValidation();
  markDirty();
  showToast('YAML 已按当前表单刷新', 'success', 2200);
}

async function applyYaml() {
  if (state.saving) return;
  const text = $('yamlEditor').value;
  const res = await api('/api/yaml/parse', { yaml: text });
  if (!res.ok) {
    if (Array.isArray(res.data.errors)) showValidation(res.data.errors, 'YAML 校验失败');
    else showValidation([{ path: 'yaml', message: res.data.error || 'YAML 校验失败' }], 'YAML 校验失败');
    setYamlStatus('校验失败，请查看右侧提示', 'error');
    showToast('YAML 校验失败，未应用', 'error', 5000);
    return;
  }
  state.config = res.data.config;
  state.yaml = res.data.yaml;
  state.explanation = res.data.explanation;
  state.yamlDirty = false;
  applyConfigToForm(state.config);
  renderSummary(state.explanation);
  updateStats();
  clearValidation();
  $('yamlEditor').value = state.yaml;
  setYamlStatus('已应用到表单，记得保存到 GitHub', 'success');
  markDirty();
  showToast('YAML 已校验并应用到表单', 'success', 3000);
}

function setSaveButtons(busy) {
  document.querySelectorAll('[data-run-kind]').forEach((el) => {
    el.disabled = busy;
  });
  ['reloadBtn', 'refreshRunsBtn'].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = busy;
  });
  const autoBtn = $('autoRunToggleBtn');
  if (autoBtn) autoBtn.disabled = busy || !state.status;
}

const SAVE_MODES = {
  save: { endpoint: '/api/config', btnId: 'saveBtn', lastSavedText: '已保存 · 备份已生成' },
  test: { endpoint: '/api/test-run', btnId: 'testRunBtn', lastSavedText: '已保存并触发 Test' },
  main: { endpoint: '/api/main-run', btnId: 'mainRunBtn', lastSavedText: '已保存并触发 Main' },
};

async function saveConfig(kind, triggerBtn) {
  if (kind === true) kind = 'test';
  if (kind === false || kind === undefined || kind === null) kind = 'save';
  const mode = SAVE_MODES[kind] || SAVE_MODES.save;
  if (state.saving || state.autoBusy) return;
  if (kind === 'main' && !window.confirm('正式运行会按当前配置立即执行完整流程并发送真实邮件，通常 12–25 分钟。确定继续吗？')) return;
  state.saving = true;
  clearTimeout(state.previewTimer);
  const btn = triggerBtn || $(mode.btnId);
  if (btn) btn.classList.add('is-busy');
  setSaveButtons(true);
  clearValidation();

  try {
    if (state.yamlDirty) {
      const parsed = await api('/api/yaml/parse', { yaml: $('yamlEditor').value });
      if (!parsed.ok) {
        if (Array.isArray(parsed.data.errors)) showValidation(parsed.data.errors, 'YAML 校验失败');
        else showValidation([{ path: 'yaml', message: parsed.data.error || 'YAML 校验失败' }], 'YAML 校验失败');
        setYamlStatus('校验失败，请查看右侧提示', 'error');
        showToast('YAML 有误，未保存', 'error', 5000);
        return;
      }
      state.config = parsed.data.config;
      state.yaml = parsed.data.yaml;
      state.explanation = parsed.data.explanation;
      state.yamlDirty = false;
      applyConfigToForm(state.config);
      $('yamlEditor').value = state.yaml;
      setYamlStatus('已与表单同步');
    }

    const cfg = collectConfig();
    const res = await api(mode.endpoint, { config: cfg });

    if (!res.ok) {
      if (Array.isArray(res.data.errors)) showValidation(res.data.errors);
      else showValidation([{ path: '', message: res.data.error || '保存失败' }]);
      showToast('保存失败：' + (Array.isArray(res.data.errors) ? res.data.errors.length + ' 处需要修正' : (res.data.error || '未知错误')), 'error', 6000);
      return;
    }

    state.config = res.data.config;
    state.yaml = res.data.yaml;
    state.explanation = res.data.explanation;
    state.yamlDirty = false;
    state.dirty = false;
    state.lastSavedText = mode.lastSavedText;
    state.keywordPreview = null;

    applyConfigToForm(state.config);
    renderSummary(state.explanation);
    updateStats();
    $('yamlEditor').value = state.yaml;
    setYamlStatus('已与表单同步');
    clearValidation();
    updateDirtyBadge();

    const actionMessage = $('runActionMessage');
    if (kind === 'test') {
      showToast('已保存并触发 Test 工作流，约 2–4 分钟后在「最近运行」查看结果。', 'success', 6000);
      if (actionMessage) { actionMessage.hidden = false; actionMessage.textContent = 'Test 已触发（DEBUG 调试，约 2–4 分钟）。下面「最近运行」会自动刷新。'; }
      setTimeout(() => loadStatus(false), 1200);
    } else if (kind === 'main') {
      showToast('已保存并触发正式运行 Main（约 12–25 分钟），状态会自动刷新；完成后会真实发送每日邮件。', 'success', 6500);
      if (actionMessage) { actionMessage.hidden = false; actionMessage.textContent = '正式运行 Main 已触发（约 12–25 分钟）。下面「最近运行」会自动刷新。'; }
      setTimeout(() => loadStatus(false), 1200);
    } else {
      showToast('已保存到 GitHub，CUSTOM_CONFIG 已更新；下一轮工作流会使用新配置。', 'success', 4500);
    }
  } catch (err) {
    showValidation([{ path: '', message: '请求失败：' + (err && err.message ? err.message : String(err)) }]);
    showToast('保存出错：' + (err && err.message ? err.message : String(err)), 'error', 6000);
  } finally {
    state.saving = false;
    if (btn) btn.classList.remove('is-busy');
    setSaveButtons(false);
  }
}

/* -------------------------------------------------------------------------- */
/* 运行与计划                                                                  */
/* -------------------------------------------------------------------------- */

const RUN_STATE_META = {
  success: ['成功', 'success'],
  failure: ['失败', 'failure'],
  cancelled: ['已取消', 'muted'],
  skipped: ['已跳过', 'muted'],
  timed_out: ['超时', 'failure'],
  action_required: ['需要处理', 'warn'],
  neutral: ['完成', 'muted'],
  startup_failure: ['启动失败', 'failure'],
};

function fmtBeijing(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false,
    }).format(d);
  } catch (err) {
    return d.toLocaleString();
  }
}

function runStateInfo(run) {
  const status = String(run.status || 'unknown');
  if (status === 'completed') {
    const conclusion = String(run.conclusion || '');
    const meta = RUN_STATE_META[conclusion] || [conclusion || '已完成', 'muted'];
    return { label: meta[0], cls: meta[1] };
  }
  if (status === 'in_progress') return { label: '运行中', cls: 'running' };
  if (['queued', 'waiting', 'requested', 'pending'].includes(status)) return { label: '排队中', cls: 'queued' };
  return { label: status, cls: 'muted' };
}

function runRowHtml(run) {
  const st = runStateInfo(run);
  const isMain = run.kind === 'main';
  const kindLabel = isMain ? 'Main · 正式' : 'Test · 调试';
  const title = run.title || run.workflow || (isMain ? 'Send emails daily' : 'Test');
  const sha = (run.head_sha || '').slice(0, 7);
  const sub = [sha ? 'commit ' + sha : '', run.event || ''].filter(Boolean).join(' · ');
  const href = run.url || '#';
  return '<a class="run-row" href="' + escapeHtml(href) + '" target="_blank" rel="noopener">'
    + '<span class="run-kind ' + (isMain ? 'main' : 'test') + '">' + escapeHtml(kindLabel) + '</span>'
    + '<span class="run-main"><strong>' + escapeHtml(title) + '</strong>'
    + (sub ? '<span class="run-sub">' + escapeHtml(sub) + '</span>' : '') + '</span>'
    + '<span class="run-when" title="' + escapeHtml(run.created_at || '') + '">' + escapeHtml(fmtBeijing(run.created_at)) + '</span>'
    + '<span class="run-state ' + st.cls + '">' + escapeHtml(st.label) + '</span>'
    + '<span class="run-id">#' + escapeHtml(String(run.id == null ? '—' : run.id)) + ' ↗</span>'
    + '</a>';
}

function renderRunStatus(data) {
  if (!data) return;
  const auto = data.auto_run || {};
  const schedule = auto.schedule || {};
  const enabled = auto.enabled === true;
  const wfState = String(auto.workflow_state || 'unknown');

  const badge = $('autoRunBadge');
  if (badge) badge.className = 'status-badge ' + (enabled ? 'saved' : 'dirty');
  if ($('autoRunBadgeText')) $('autoRunBadgeText').textContent = enabled ? '自动运行已开启' : '自动运行已暂停';
  if ($('autoRunSchedule')) $('autoRunSchedule').textContent = schedule.label || '未找到定时计划';
  if ($('autoRunNext')) {
    if (!enabled) $('autoRunNext').textContent = '已暂停（不自动运行）';
    else if (schedule.next_run_utc) $('autoRunNext').textContent = fmtBeijing(schedule.next_run_utc) + '（北京时间）';
    else $('autoRunNext').textContent = '—';
  }
  if ($('autoRunWorkflowState')) {
    const wfLabels = {
      active: 'active（可正常触发）',
      disabled_manually: 'disabled（被手动禁用）',
      disabled_fork: 'disabled_fork（fork 未启用）',
      deleted: '已删除',
      unknown: '未知',
    };
    $('autoRunWorkflowState').textContent = wfLabels[wfState] || wfState;
  }
  const toggle = $('autoRunToggleBtn');
  if (toggle) {
    toggle.textContent = enabled ? '⏸ 暂停每日自动运行' : '▶ 开启每日自动运行';
    toggle.className = 'btn ' + (enabled ? 'btn-quiet' : 'btn-primary') + ' btn-block';
    toggle.disabled = state.autoBusy || state.saving;
  }
  const hint = $('autoRunHint');
  if (hint) {
    hint.textContent = enabled
      ? '自动运行已开启：按上面的计划自动执行 Main（使用当前已保存的 CUSTOM_CONFIG）。暂停只会跳过定时触发。'
      : '自动运行已暂停：定时触发会被跳过。手动 Main 和 Test 仍可立即运行。';
  }

  const list = $('runList');
  if (list) {
    const runs = Array.isArray(data.runs) ? data.runs : [];
    list.innerHTML = runs.length
      ? runs.map(runRowHtml).join('')
      : '<div class="run-empty">还没有 Main 或 Test 的运行记录。</div>';
  }
  const warningBox = $('runListHint');
  if (warningBox) {
    const warnings = Array.isArray(data.warnings) ? data.warnings : [];
    warningBox.hidden = warnings.length === 0;
    warningBox.textContent = warnings.length ? ('部分状态读取失败：' + warnings.join('；')) : '';
    warningBox.classList.toggle('error', warnings.length > 0);
  }
  if ($('runsCheckedAt')) {
    $('runsCheckedAt').textContent = data.checked_at ? ('更新于 ' + fmtBeijing(data.checked_at) + ' 北京时间') : '已刷新';
  }
}

async function loadStatus(showError) {
  if (state.statusLoading) return;
  state.statusLoading = true;
  const btn = $('refreshRunsBtn');
  if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
  try {
    const res = await api('/api/status');
    if (!res.ok) throw new Error(res.data.error || '读取运行状态失败');
    state.status = res.data;
    renderRunStatus(state.status);
    if (showError) showToast('运行状态已刷新', 'success', 2200);
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    if ($('runList')) $('runList').innerHTML = '<div class="run-empty error">读取运行状态失败：' + escapeHtml(msg) + '</div>';
    if (showError) showToast('读取运行状态失败：' + msg, 'error', 5000);
  } finally {
    state.statusLoading = false;
    if (btn) { btn.disabled = state.saving || state.autoBusy; btn.classList.remove('is-busy'); }
  }
}

async function toggleAutoRun() {
  if (state.autoBusy || state.saving) return;
  const auto = state.status && state.status.auto_run ? state.status.auto_run : null;
  if (!auto) return;
  const target = !(auto.enabled === true);
  if (!target && !window.confirm('暂停每日自动运行？暂停期间定时触发将被跳过；手动 Main / Test 仍可使用。')) return;
  state.autoBusy = true;
  setSaveButtons(true);
  const btn = $('autoRunToggleBtn');
  if (btn) btn.classList.add('is-busy');
  try {
    const res = await api('/api/auto-run', { enabled: target });
    if (!res.ok) throw new Error(res.data.error || '更新自动运行状态失败');
    if (res.data.status) state.status = res.data.status;
    renderRunStatus(state.status);
    showToast(res.data.message || (target ? '已开启自动运行' : '已暂停自动运行'), 'success', 5000);
  } catch (err) {
    showToast('更新自动运行失败：' + (err && err.message ? err.message : String(err)), 'error', 6000);
  } finally {
    state.autoBusy = false;
    if (btn) btn.classList.remove('is-busy');
    setSaveButtons(false);
    if (state.status) renderRunStatus(state.status);
  }
}

function startStatusPolling() {
  if (state.statusTimer) return;
  state.statusTimer = setInterval(() => {
    if (document.hidden || !state.loaded || state.saving || state.autoBusy || state.statusLoading) return;
    loadStatus(false);
  }, 15000);
}

/* -------------------------------------------------------------------------- */
/* 事件绑定                                                                    */
/* -------------------------------------------------------------------------- */

function onFormEvent(e) {
  const t = e.target;
  if (!t || !t.matches || !t.matches('input, select, textarea')) return;
  if (t.id === 'yamlEditor') return;

  if (t.id === 'boostRange') {
    $('matchBoost').value = t.value;
  } else if (t.id === 'matchBoost') {
    const v = Number(t.value);
    if (t.value.trim() !== '' && Number.isFinite(v)) {
      $('boostRange').value = String(Math.max(0, Math.min(3, v)));
    }
  }

  if (t.name === 'kwMode') {
    $('keywordsEnabled').checked = t.value !== 'off';
  } else if (t.id === 'keywordsEnabled') {
    const m = checkedRadio('kwMode');
    if (t.checked && (!m || m === 'off')) setRadio('kwMode', 'auto');
  }

  const role = t.dataset ? t.dataset.role : '';
  if (role === 'source-toggle') handleSourceToggle(t);
  if (role === 'categories') updateSourceCounts();
  if (t.id === 'manualKeywords') updateManualHint();
  if (t.id === 'lookbackDays') { highlightLookbackPreset(); updateLookbackHint(); }
  if (t.id === 'rerankerSelect') updateRerankerUI();
  if (t.id === 'keywordsEnabled' || t.name === 'kwMode' || t.name === 'kwExtractor') updateKeywordUI();

  markDirty();
  schedulePreview();
}

function onAppClick(e) {
  const btn = e.target && e.target.closest ? e.target.closest('button[data-action]') : null;
  if (!btn) return;
  const action = btn.dataset.action;
  if (action === 'lookback') {
    $('lookbackDays').value = btn.dataset.lookback || '';
    highlightLookbackPreset();
    updateLookbackHint();
    markDirty();
    schedulePreview();
  } else if (action === 'source-preset') {
    const name = btn.dataset.source;
    const ta = document.getElementById('cats-' + name);
    if (!ta) return;
    const value = btn.dataset.preset || '';
    const arr = parseListText(ta.value);
    const idx = arr.findIndex((x) => x.toLowerCase() === value.toLowerCase());
    if (idx >= 0) arr.splice(idx, 1); else arr.push(value);
    ta.value = arr.join('\n');
    updateSourceCounts();
    markDirty();
    schedulePreview();
  } else if (action === 'source-clear') {
    const name = btn.dataset.source;
    const ta = document.getElementById('cats-' + name);
    if (ta) ta.value = '';
    updateSourceCounts();
    markDirty();
    schedulePreview();
  } else if (action === 'kw-add') {
    addManualKeyword(btn.dataset.keyword || '');
  } else if (action === 'kw-add-all') {
    addAllKeywordPreview();
  }
}

function bindEvents() {
  $('app').addEventListener('input', onFormEvent);
  $('app').addEventListener('change', onFormEvent);
  $('app').addEventListener('click', onAppClick);
  $('reloadBtn').addEventListener('click', reloadFromGithub);
  document.querySelectorAll('[data-run-kind]').forEach((btn) => {
    btn.addEventListener('click', () => saveConfig(btn.dataset.runKind, btn));
  });
  $('autoRunToggleBtn').addEventListener('click', toggleAutoRun);
  $('refreshRunsBtn').addEventListener('click', () => loadStatus(true));
  $('keywordPreviewBtn').addEventListener('click', previewKeywords);
  $('yamlApplyBtn').addEventListener('click', applyYaml);
  $('yamlSyncBtn').addEventListener('click', syncYamlFromForm);
  $('yamlEditor').addEventListener('input', () => {
    state.yamlDirty = true;
    setYamlStatus('有未应用的修改', 'error');
  });
  window.addEventListener('beforeunload', (e) => {
    if (state.dirty) {
      e.preventDefault();
      e.returnValue = '';
    }
  });
}

function init() {
  bindEvents();
  startStatusPolling();
  loadFromGithub(true);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
