const API = '/api/longterm';
const THEME_KEY = 'ntd-theme';
const DEFAULT_DISCLAIMER = '本页仅基于公开数据做事实监测与用户自设规则提示，不构成投资建议，也不代表任何机构持仓或交易确认。';
const EXAMPLE_CONFIG = `{
  "version": 1,
  "funds": [
    { "code": "110020", "weight": 25 },
    { "code": "000961", "weight": 15 },
    { "code": "163407", "weight": 10 },
    { "code": "510300", "weight": 5 },
    { "code": "001548", "weight": 15 },
    { "code": "110003", "weight": 10 },
    { "code": "000478", "weight": 20 }
  ],
  "policy": {
    "targets": {
      "000300": 45,
      "000016": 25,
      "000905": 30
    },
    "deviation_pp": 5,
    "drawdown_review_pct": 15
  }
}`;

const state = {
  themeMode: 'auto',
  data: null,
  loading: false,
  refreshing: false,
  pollTimer: null,
  refreshStartedAt: 0,
  proxyChart: null,
  proxySeries: null,
  toastTimer: null,
  summaryText: '',
  loadSeq: 0
};

function $(id) {
  return document.getElementById(id);
}

function appendChildren(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false || child === '') continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
}

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') el.className = value;
      else if (key === 'text') el.textContent = value;
      else if (key === 'style') {
        if (typeof value === 'string') el.style.cssText = value;
        else Object.assign(el.style, value);
      } else if (key === 'dataset') Object.assign(el.dataset, value);
      else if (key === 'on') {
        for (const [evName, fn] of Object.entries(value)) el.addEventListener(evName, fn);
      } else if (value === true) el.setAttribute(key, '');
      else el.setAttribute(key, String(value));
    }
  }
  appendChildren(el, children);
  return el;
}

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

function fixed(v, d) {
  let s = Number(v).toFixed(d);
  if (/^-0(\.0+)?$/.test(s)) s = s.slice(1);
  return s;
}

function fPct(v, d = 2) {
  return isNum(v) ? fixed(v, d) + '%' : null;
}

function fSigned(v, d = 2) {
  if (!isNum(v)) return null;
  const s = fixed(Math.abs(v), d);
  return (v > 0 ? '+' : v < 0 ? '-' : '') + s;
}

function fSignedPct(v, d = 2) {
  const s = fSigned(v, d);
  return s === null ? null : s + '%';
}

function fSignedPp(v, d = 2) {
  const s = fSigned(v, d);
  return s === null ? null : s + ' pp';
}

function fSignedYi(v, d = 2) {
  const s = fSigned(v, d);
  return s === null ? null : s + ' 亿元';
}

function fDateTime(iso) {
  if (!iso) return '—';
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(String(iso));
  if (m) return m[1] + ' ' + m[2];
  return String(iso).replace('T', ' ');
}

function shortDate(d) {
  if (typeof d === 'string' && d.length >= 10) return d.slice(5, 10);
  return d || '—';
}

function signClass(v) {
  if (!isNum(v)) return '';
  if (v > 0) return 'is-pos';
  if (v < 0) return 'is-neg';
  return '';
}

function warningText(w) {
  if (!w) return '';
  if (typeof w === 'string') return w;
  return w.message || w.code || '';
}

function warningList(warnings) {
  const out = [];
  for (const w of warnings || []) {
    const t = warningText(w);
    if (t && !out.includes(t)) out.push(t);
  }
  return out;
}

function chip(text, tone = '') {
  return h('span', { class: 'lt-chip' + (tone ? ' lt-chip-' + tone : '') }, text);
}

function inlineCode(text) {
  return h('code', null, text);
}

function setStateBadge(text, tone) {
  const el = $('stateBadge');
  el.textContent = text;
  el.className = 'badge ' + (tone === 'ok' ? 'badge-live' : tone === 'error' ? 'lt-badge-error' : 'badge-idle');
}

function setMeta(id, text) {
  $(id).textContent = text || '';
}

function cssVar(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function hexToRgba(color, alpha) {
  let c = String(color || '').trim();
  if (/^#[0-9a-f]{3}$/i.test(c)) c = '#' + c[1] + c[1] + c[2] + c[2] + c[3] + c[3];
  if (/^#[0-9a-f]{6}$/i.test(c)) {
    const r = parseInt(c.slice(1, 3), 16);
    const g = parseInt(c.slice(3, 5), 16);
    const b = parseInt(c.slice(5, 7), 16);
    return 'rgba(' + r + ', ' + g + ', ' + b + ', ' + alpha + ')';
  }
  return c;
}

/* theme */

const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');

function resolveTheme() {
  return state.themeMode === 'auto' ? (darkQuery.matches ? 'dark' : 'light') : state.themeMode;
}

function themeLabelText() {
  if (state.themeMode === 'auto') return '主题：跟随系统';
  return state.themeMode === 'dark' ? '主题：深色' : '主题：浅色';
}

function applyTheme() {
  const resolved = resolveTheme();
  const changed = document.documentElement.dataset.theme !== resolved;
  document.documentElement.dataset.theme = resolved;
  $('themeLabel').textContent = themeLabelText();
  if (changed) drawProxyChart();
}

function initTheme() {
  let stored = null;
  try {
    stored = window.localStorage.getItem(THEME_KEY);
  } catch (e) {
    stored = null;
  }
  if (stored === 'light' || stored === 'dark' || stored === 'auto') state.themeMode = stored;
  applyTheme();
  if (darkQuery.addEventListener) {
    darkQuery.addEventListener('change', () => {
      if (state.themeMode === 'auto') applyTheme();
    });
  }
}

function cycleTheme() {
  const order = ['auto', 'light', 'dark'];
  state.themeMode = order[(order.indexOf(state.themeMode) + 1) % order.length];
  try {
    window.localStorage.setItem(THEME_KEY, state.themeMode);
  } catch (e) {
    /* storage may be unavailable */
  }
  applyTheme();
}

/* charts */

function disposeCharts() {
  if (state.proxyChart) {
    try {
      state.proxyChart.dispose();
    } catch (e) {
      /* ignore dispose failure */
    }
    state.proxyChart = null;
  }
}

function drawProxyChart() {
  disposeCharts();
  const el = $('proxyChart');
  const series = state.proxySeries;
  if (!el || !Array.isArray(series) || !series.length) return;
  if (!window.echarts || typeof window.echarts.init !== 'function') {
    el.textContent = '图表组件未加载，代理水平最新读数见右侧指标。';
    return;
  }
  const dates = series.map((p) => (p && p.trade_date ? String(p.trade_date) : ''));
  const values = series.map((p) => (p && isNum(p.level) ? p.level : null));
  const accent = cssVar('--accent', '#9a7413');
  const text = cssVar('--text', '#171b22');
  const muted = cssVar('--muted', '#5f6a7a');
  const line = cssVar('--line', '#dfe3e9');
  const panel = cssVar('--panel', '#ffffff');
  try {
    const chart = window.echarts.init(el, null, { renderer: 'canvas' });
    chart.setOption({
      animation: false,
      grid: { left: 8, right: 14, top: 14, bottom: 4, containLabel: true },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: panel,
        borderColor: line,
        textStyle: { color: text, fontSize: 12 },
        axisPointer: { type: 'line', lineStyle: { color: accent, opacity: 0.5 } },
        valueFormatter: (val) => (isNum(val) ? Number(val).toFixed(2) + ' 点' : '—')
      },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        axisLine: { lineStyle: { color: line } },
        axisTick: { show: false },
        axisLabel: {
          color: muted,
          fontSize: 10,
          hideOverlap: true,
          formatter: (val) => (typeof val === 'string' && val.length >= 7 ? val.slice(0, 7) : val)
        }
      },
      yAxis: {
        type: 'value',
        scale: true,
        splitNumber: 4,
        axisLabel: { color: muted, fontSize: 10, formatter: (val) => fixed(Number(val), 0) },
        splitLine: { lineStyle: { color: line, type: 'dashed', opacity: 0.6 } }
      },
      series: [
        {
          name: '代理水平',
          type: 'line',
          data: values,
          showSymbol: false,
          smooth: false,
          lineStyle: { color: accent, width: 1.8 },
          itemStyle: { color: accent },
          areaStyle: {
            color: new window.echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: hexToRgba(accent, 0.22) },
              { offset: 1, color: hexToRgba(accent, 0) }
            ])
          }
        }
      ]
    });
    state.proxyChart = chart;
  } catch (e) {
    el.textContent = '图表渲染失败，代理水平最新读数见右侧指标。';
  }
}

/* api, loading and refresh */

async function request(url, options = {}, timeoutMs = 30000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, { ...options, signal: ctrl.signal, cache: 'no-store' });
    let payload = null;
    let parseFailed = false;
    try {
      payload = await res.json();
    } catch (e) {
      parseFailed = true;
    }
    if (!res.ok) {
      const detail = payload && typeof payload.detail === 'string' ? payload.detail : payload && typeof payload.message === 'string' ? payload.message : '';
      const err = new Error(detail || '接口返回 HTTP ' + res.status);
      err.status = res.status;
      throw err;
    }
    if (parseFailed || payload === null) {
      throw new Error('接口返回的数据无法解析');
    }
    return payload;
  } catch (e) {
    if (e && e.name === 'AbortError') {
      const err = new Error('请求超时，请稍后重试');
      err.timeout = true;
      throw err;
    }
    if (e instanceof TypeError) {
      const err = new Error('网络异常，无法连接服务；请确认服务正在运行后重试。');
      err.network = true;
      throw err;
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function skeletonBlocks(kind) {
  if (kind === 'flows') {
    return [
      h('div', { class: 'lt-skel-block is-line' }),
      h('div', { class: 'lt-skel-row' }, [0, 1, 2].map(() => h('div', { class: 'lt-skel-block' }))),
      h('div', { class: 'lt-skel-block is-tall' }),
      h('div', { class: 'lt-skel-row is-two' }, h('div', { class: 'lt-skel-block is-tall' }), h('div', { class: 'lt-skel-block is-tall' }))
    ];
  }
  if (kind === 'valuation' || kind === 'risk') {
    return [
      h('div', { class: 'lt-skel-block is-line' }),
      h('div', { class: 'lt-skel-row is-two' }, h('div', { class: 'lt-skel-block is-tall' }), h('div', { class: 'lt-skel-block is-tall' })),
      h('div', { class: 'lt-skel-block is-line' })
    ];
  }
  return [
    h('div', { class: 'lt-skel-block is-line' }),
    h('div', { class: 'lt-skel-block is-tall' }),
    h('div', { class: 'lt-skel-row' }, [0, 1, 2].map(() => h('div', { class: 'lt-skel-block' })))
  ];
}

function renderSkeleton(id, kind) {
  $(id).replaceChildren(h('div', { class: 'lt-skel', 'aria-hidden': 'true' }, skeletonBlocks(kind)));
}

function skeletonMode() {
  setMeta('holdingsMeta', '加载中…');
  setMeta('valuationMeta', '加载中…');
  setMeta('riskMeta', '加载中…');
  setMeta('flowsMeta', '加载中…');
  setMeta('disciplineMeta', '加载中…');
  renderSkeleton('holdingsBody', 'holdings');
  renderSkeleton('valuationBody', 'valuation');
  renderSkeleton('riskBody', 'risk');
  renderSkeleton('flowsBody', 'flows');
  renderSkeleton('disciplineBody', 'discipline');
}

function setLoadingUI() {
  setStateBadge('加载中', 'idle');
  $('asOfBadge').textContent = '数据截至 —';
  $('topNotices').replaceChildren();
  $('factSec').classList.add('hidden');
  $('errorSec').classList.add('hidden');
  $('emptySec').classList.add('hidden');
  $('faqSec').classList.add('hidden');
  $('loadingSec').classList.remove('hidden');
  $('loadingText').textContent = '加载中…';
  $('sections').classList.remove('hidden');
  $('footerSources').replaceChildren();
  $('topDisclaimer').textContent = DEFAULT_DISCLAIMER;
  $('footerDisclaimer').textContent = DEFAULT_DISCLAIMER;
  $('ltMain').setAttribute('aria-busy', 'true');
  state.proxySeries = null;
  disposeCharts();
  skeletonMode();
}

function updateRefreshButton() {
  const btn = $('refreshBtn');
  const busy = state.loading || state.refreshing;
  btn.disabled = busy;
  btn.textContent = state.refreshing ? '刷新中…' : state.loading ? '加载中…' : '刷新长期数据';
  btn.setAttribute('aria-busy', state.refreshing ? 'true' : 'false');
}

async function loadOverview() {
  const seq = ++state.loadSeq;
  state.loading = true;
  updateRefreshButton();
  $('retryBtn').disabled = true;
  if (!state.data) {
    setLoadingUI();
  } else {
    $('errorSec').classList.add('hidden');
    $('loadingSec').classList.remove('hidden');
    $('loadingText').textContent = '正在重新加载数据…';
    $('ltMain').setAttribute('aria-busy', 'true');
  }
  try {
    const data = await request(API + '/overview', { method: 'GET' }, 30000);
    if (seq !== state.loadSeq) return;
    if (!data || typeof data !== 'object' || (data.state !== 'ready' && data.state !== 'empty_config')) {
      throw new Error('接口返回了无法识别的数据结构');
    }
    state.loading = false;
    state.data = data;
    renderAll(data);
  } catch (err) {
    if (seq !== state.loadSeq) return;
    state.loading = false;
    showError(err);
  } finally {
    if (seq === state.loadSeq) {
      updateRefreshButton();
      $('retryBtn').disabled = false;
      $('ltMain').setAttribute('aria-busy', 'false');
    }
  }
}

function showError(err) {
  const prev = state.data;
  const is422 = err && err.status === 422;
  const timeout = err && err.timeout;
  $('loadingSec').classList.add('hidden');
  $('errorSec').classList.remove('hidden');
  $('retryBtn').disabled = false;
  $('ltMain').setAttribute('aria-busy', 'false');
  setStateBadge(is422 ? '配置校验失败' : timeout ? '请求超时' : '加载失败', 'error');
  $('errorTitle').textContent = is422 ? '配置校验失败' : timeout ? '请求超时' : '加载失败';
  $('errorMsg').textContent = err && err.message ? err.message : '未知错误';
  if (prev) {
    $('asOfBadge').textContent = '数据截至 ' + (prev.as_of || '—');
    $('sections').classList.toggle('hidden', prev.state !== 'ready');
    $('factSec').classList.toggle('hidden', prev.state !== 'ready');
    $('emptySec').classList.add('hidden');
    $('faqSec').classList.toggle('hidden', prev.state !== 'ready');
    $('errorHint').textContent = '加载失败，当前显示上次成功获取的数据（数据截至 ' + (prev.as_of || '—') + '），可能不是最新。可点击重试重新加载。';
  } else {
    $('asOfBadge').textContent = '数据截至 —';
    $('sections').classList.add('hidden');
    $('factSec').classList.add('hidden');
    $('emptySec').classList.add('hidden');
    $('faqSec').classList.add('hidden');
    $('topNotices').replaceChildren();
    if (is422) {
      $('errorHint').textContent = '请修正 config/funds.json 后点击重试。常见校验项：funds 为数组；每项 code 为 6 位数字字符串且不重复；weight 需全部填写或全部省略；policy 中的数值需为正数。保存后重新加载本页即可生效。';
    } else if (timeout) {
      $('errorHint').textContent = '服务响应时间较长，请稍后点击重试。';
    } else {
      $('errorHint').textContent = '请确认服务正在运行且网络可用，然后点击重试。';
    }
  }
}

function showToast(message, tone = 'info', ms = 6000) {
  const el = $('toast');
  if (state.toastTimer) {
    clearTimeout(state.toastTimer);
    state.toastTimer = null;
  }
  el.textContent = message;
  el.className = 'lt-toast' + (tone === 'ok' ? ' lt-toast-ok' : tone === 'error' ? ' lt-toast-error' : '');
  el.classList.remove('hidden');
  if (ms > 0) {
    state.toastTimer = setTimeout(() => {
      el.classList.add('hidden');
      state.toastTimer = null;
    }, ms);
  }
}

function hideToast() {
  if (state.toastTimer) {
    clearTimeout(state.toastTimer);
    state.toastTimer = null;
  }
  $('toast').classList.add('hidden');
}

async function startRefresh() {
  if (state.refreshing || state.loading) return;
  state.refreshing = true;
  updateRefreshButton();
  showToast('正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…', 'info', 0);
  try {
    const res = await request(API + '/refresh', { method: 'POST' }, 15000);
    if (res && res.ok === false) throw new Error(res.message || '刷新任务启动失败');
    if (res && res.message) showToast(res.message, 'info', 0);
    state.refreshStartedAt = Date.now();
    pollRefresh();
  } catch (err) {
    state.refreshing = false;
    updateRefreshButton();
    showToast('刷新任务启动失败：' + (err && err.message ? err.message : '未知错误'), 'error', 9000);
  }
}

async function pollRefresh() {
  if (!state.refreshing) return;
  if (Date.now() - state.refreshStartedAt > 180000) {
    state.refreshing = false;
    updateRefreshButton();
    showToast('刷新已超过 180 秒，可能仍在进行；请稍后重新加载本页查看结果。', 'error', 9000);
    return;
  }
  try {
    const st = await request(API + '/refresh/status', { method: 'GET' }, 15000);
    if (st && st.running) {
      state.pollTimer = setTimeout(pollRefresh, 2000);
      return;
    }
    state.refreshing = false;
    updateRefreshButton();
    if (st && st.ok) {
      showToast('刷新完成：' + (st.message || '长期数据缓存已更新'), 'ok', 6000);
      await loadOverview();
    } else {
      showToast('刷新失败：' + (st && st.message ? st.message : '未知原因') + '（旧缓存与当前页面数据保留）', 'error', 9000);
    }
  } catch (err) {
    state.refreshing = false;
    updateRefreshButton();
    showToast('无法获取刷新状态：' + (err && err.message ? err.message : '未知错误') + '，请稍后重试。', 'error', 9000);
  }
}

/* top-level render */

function renderFooterSources(data) {
  const items = [];
  for (const s of Array.isArray(data.sources) ? data.sources : []) {
    if (!s) continue;
    const label = s.name || s.id || '数据源';
    items.push(h('li', null, label + (s.as_of ? ' · 截至 ' + s.as_of : '')));
  }
  $('footerSources').replaceChildren(...items);
}

function renderAll(data) {
  disposeCharts();
  state.proxySeries = null;
  $('loadingSec').classList.add('hidden');
  $('errorSec').classList.add('hidden');
  $('ltMain').setAttribute('aria-busy', 'false');
  const disclaimer = typeof data.disclaimer === 'string' && data.disclaimer ? data.disclaimer : DEFAULT_DISCLAIMER;
  $('topDisclaimer').textContent = disclaimer;
  $('footerDisclaimer').textContent = disclaimer;
  $('asOfBadge').textContent = '数据截至 ' + (data.as_of || '—');
  renderFooterSources(data);
  if (data.state === 'empty_config' || !Array.isArray(data.funds) || data.funds.length === 0) {
    renderEmpty(data);
    return;
  }
  $('emptySec').classList.add('hidden');
  $('faqSec').classList.remove('hidden');
  setStateBadge('数据就绪', 'ok');
  $('factSec').classList.remove('hidden');
  $('sections').classList.remove('hidden');
  renderNotices(data);
  renderFacts(data);
  renderHoldings(data);
  renderValuation(data);
  renderRisk(data);
  renderFlows(data);
  renderDiscipline(data);
}

function renderEmpty(data) {
  setStateBadge('空配置', 'idle');
  state.proxySeries = null;
  disposeCharts();
  $('sections').classList.add('hidden');
  $('factSec').classList.add('hidden');
  $('faqSec').classList.add('hidden');
  $('topNotices').replaceChildren();
  const msgs = warningList(data.warnings);
  $('emptyMsg').textContent = msgs.join(' ');
  $('emptyExample').textContent = EXAMPLE_CONFIG;
  $('emptySec').classList.remove('hidden');
}

function renderNotices(data) {
  const items = [];
  const skipInfo = new Set(['ETF_PROXY_CALIBER', 'ETF_PROXY_SAMPLE_SHORT']);
  for (const w of Array.isArray(data.warnings) ? data.warnings : []) {
    const text = warningText(w);
    if (!text) continue;
    const level = w && w.level === 'error' ? 'error' : w && w.level === 'warn' ? 'warn' : 'info';
    if (w && w.scope && String(w.scope).indexOf('fund:') === 0) continue;
    if (level === 'info' && w && skipInfo.has(w.code)) continue;
    const icon = level === 'info' ? 'i' : '!';
    items.push(
      h('div', { class: 'lt-notice lt-notice-' + level, role: level === 'error' ? 'alert' : null },
        h('span', { class: 'lt-notice-ico', 'aria-hidden': 'true' }, icon),
        h('div', null, w && w.code ? h('span', { class: 'lt-notice-code' }, w.code) : null, text)
      )
    );
  }
  $('topNotices').replaceChildren(...items);
}

function renderFacts(data) {
  const funds = Array.isArray(data.funds) ? data.funds : [];
  const cfg = data.config || {};
  const policy = cfg.policy || {};
  const rules = Array.isArray(data.discipline) ? data.discipline : [];
  const active = funds.filter((f) => f && f.status !== 'unsupported' && f.status !== 'degraded').length;
  const degraded = funds.filter((f) => f && f.status === 'degraded').length;
  const unsupported = funds.filter((f) => f && f.status === 'unsupported').length;
  $('factAsOf').textContent = data.as_of || '—';
  $('factAsOfSub').textContent = '本地库最新交易日 ' + (data.meta && data.meta.local_db_latest_trade_date ? data.meta.local_db_latest_trade_date : data.as_of || '—');
  $('factGen').textContent = fDateTime(data.generated_at);
  $('factFunds').textContent = funds.length + ' 只';
  $('factFundsSub').textContent = '正常纳入 ' + active + ' 只' + (degraded ? ' · 已降级 ' + degraded : '') + (unsupported ? ' · 不纳入 ' + unsupported : '');
  const weightMode = cfg.weight_mode;
  if (weightMode === 'equal_default') {
    $('factWeight').textContent = '未配置权重';
    $('factWeight').nextElementSibling.textContent = '按等权展示 · 权重来自 config/funds.json';
  } else if (weightMode === 'explicit') {
    $('factWeight').textContent = '显式权重';
    $('factWeight').nextElementSibling.textContent = '按相对值归一化 · 权重来自 config/funds.json';
  } else {
    $('factWeight').textContent = '—';
    $('factWeight').nextElementSibling.textContent = '权重来自 config/funds.json，未填按等权';
  }
  const box = $('factRulesBox');
  if (policy.configured) {
    const hit = rules.filter((r) => r && r.status === 'triggered').length;
    const evaluable = rules.filter((r) => r && (r.status === 'triggered' || r.status === 'ok')).length;
    $('factRules').textContent = rules.length ? '触及 ' + hit + ' 项' : '已配置';
    $('factRulesSub').textContent = rules.length ? evaluable + ' 项可评估 · 共 ' + rules.length + ' 项规则' : '当前没有可评估的规则项';
    box.classList.toggle('is-hit', hit > 0);
  } else {
    $('factRules').textContent = '未配置';
    $('factRulesSub').textContent = '仅展示事实读数';
    box.classList.remove('is-hit');
  }
}

/* holdings */

function nameSourceLabel(s) {
  switch (s) {
    case 'eastmoney_f10': return '天天基金 F10';
    case 'config':
    case 'manual': return '手动配置';
    case 'local':
    case 'local_db':
    case 'etf_basic': return '本地基金池';
    case 'code_fallback': return '代码回退';
    default: return s || '—';
  }
}

function indexSourceLabel(s) {
  switch (s) {
    case 'auto': return '自动解析';
    case 'config':
    case 'manual': return '手动配置';
    case 'local':
    case 'local_db':
    case 'etf_basic': return '本地基金池';
    case 'unresolved': return '未识别';
    default: return s || '—';
  }
}

function mappingModeInfo(f) {
  const mode = f && f.mapping_mode;
  const status = f && f.status;
  if (mode === 'tracked_index') {
    return { label: '按跟踪指数', tone: 'accent', hint: 'tracked_index：按基金跟踪指数口径计入，不代表真实持仓穿透或基金净值' };
  }
  if (mode === 'manual_proxy') {
    return { label: '参考指数代理', tone: 'warn', hint: 'manual_proxy：主动基金按配置的参考指数代理，非真实持仓穿透或净值' };
  }
  if (status === 'unsupported') {
    return { label: '不参与聚合', tone: 'off', hint: '未参与指数暴露、估值、回撤与纪律聚合' };
  }
  return { label: '未映射', tone: 'off', hint: '未识别跟踪指数或未参与聚合' };
}

function mappingChip(f) {
  const info = mappingModeInfo(f);
  return h('span', { class: 'lt-chip lt-chip-' + info.tone, title: info.hint }, info.label);
}

function proxyFunds(data) {
  return (Array.isArray(data.funds) ? data.funds : []).filter((f) => f && f.mapping_mode === 'manual_proxy');
}

function proxyProxyInfo(data) {
  const funds = proxyFunds(data);
  const byIndex = new Map();
  for (const f of funds) {
    if (!f.index_code) continue;
    if (!byIndex.has(f.index_code)) byIndex.set(f.index_code, []);
    byIndex.get(f.index_code).push(f.code);
  }
  return { funds, byIndex };
}

function proxyIndexHint(data, indexCode) {
  const funds = proxyFunds(data).filter((f) => f.index_code === indexCode);
  if (!funds.length) return null;
  return '含参考指数代理基金：' + funds.map((f) => f.code).join('、') + '；按参考指数代理，非真实持仓穿透或净值。';
}

function proxyGlobalHint(data) {
  const funds = proxyFunds(data);
  if (!funds.length) return null;
  return '参考指数代理提示：' + funds.map((f) => (f.code || '') + '（' + (f.name || '') + '）').join('、') + '按配置的参考指数纳入；相关暴露、估值、回撤与纪律按参考指数代理口径，非真实持仓穿透或净值。';
}

function buildFundsTable(funds) {
  const thead = h('thead', null,
    h('tr', null,
      h('th', { scope: 'col' }, '代码'),
      h('th', { scope: 'col' }, '名称'),
      h('th', { scope: 'col' }, '类型'),
      h('th', { scope: 'col' }, '跟踪指数 / 来源'),
      h('th', { scope: 'col' }, '映射模式'),
      h('th', { scope: 'col' }, '风格'),
      h('th', { scope: 'col', class: 'num' }, '权重'),
      h('th', { scope: 'col' }, '解析来源')
    )
  );
  const rows = [];
  for (const f of funds) {
    if (!f) continue;
    const status = f.status || 'ok';
    const rowClass = status === 'unsupported' ? 'is-unsupported' : status === 'degraded' ? 'is-degraded' : '';
    const nameCell = h('td', { class: 'name' },
      h('span', null, f.name || f.code || '—'),
      ' ',
      status === 'unsupported' ? chip('不纳入统计', 'off') : status === 'degraded' ? chip('已降级', 'warn') : status === 'ok' ? null : chip(String(status), 'muted')
    );
    const idxText = f.index_code ? (f.index || f.index_code) : (f.index ? f.index + '（代码未识别）' : '未识别');
    const idxSub = f.index_code ? f.index_code + ' · 指数来源：' + indexSourceLabel(f.index_source) : '指数来源：' + indexSourceLabel(f.index_source);
    const idxCell = h('td', { class: 'lt-cellwrap' }, idxText, h('span', { class: 'lt-sub' }, idxSub));
    const typeText = f.type && f.type !== 'unknown' ? f.type : '未知类型';
    const mappingCell = h('td', { class: 'nowrap' }, mappingChip(f));
    const weightCell = h('td', { class: 'num' }, isNum(f.weight_pct) ? f.weight_pct.toFixed(1) + '%' : '—', f.weight_basis === 'equal_default' ? h('span', { class: 'lt-sub' }, '等权缺省') : null);
    const srcCell = h('td', { class: 'lt-cellwrap' }, '名称：' + nameSourceLabel(f.name_source), h('span', { class: 'lt-sub' }, '指数：' + indexSourceLabel(f.index_source)));
    rows.push(h('tr', { class: rowClass },
      h('td', { class: 'code' }, f.code || '—'),
      nameCell,
      h('td', { class: 'lt-cellwrap' }, typeText),
      idxCell,
      mappingCell,
      h('td', { class: 'nowrap' }, f.style || '未分类'),
      weightCell,
      srcCell
    ));
    const notes = [];
    const fw = Array.isArray(f.warnings) ? f.warnings : [];
    const hasWarn = (code) => fw.some((w) => w && w.code === code);
    if (status === 'unsupported') notes.push('非指数型基金，默认不纳入统计；可在 config/funds.json 中为该项填写 index 或 index_code 作为参考指数代理（代理口径，不代表真实持仓穿透或净值）。其权重计入未识别权重。');
    if (status === 'degraded') notes.push('元数据或跟踪指数未完全解析：可点击顶部「刷新长期数据」补全缓存，或在 config/funds.json 中为该条填写 name / index / index_code。');
    if (status === 'ok' && f.mapping_mode === 'manual_proxy' && !hasWarn('REFERENCE_INDEX_PROXY')) {
      notes.push('参考指数代理：按配置的 index / index_code 作为参考指数代理纳入，非真实持仓穿透或净值。');
    }
    for (const w of fw) {
      if (w && w.code === 'FUND_TYPE_UNSUPPORTED') continue;
      const text = warningText(w);
      if (text && !notes.includes(text)) notes.push(text);
    }
    if (notes.length) rows.push(h('tr', { class: 'lt-row-note' }, h('td', { colspan: '8' }, notes.join(' '))));
  }
  return h('div', { class: 'lt-table-wrap' },
    h('table', { class: 'lt-table is-sticky' },
      h('caption', { class: 'lt-sr' }, '基金配置清单：代码、名称、类型、跟踪指数、映射模式、风格、权重与解析来源'),
      thead,
      h('tbody', null, rows)
    )
  );
}

function buildExposure(exp, proxyInfo) {
  if (!exp) {
    return [h('div', { class: 'lt-nodata' }, '暂无指数暴露数据。', h('span', { class: 'lt-nodata-sub' }, '接口未返回 exposure，或当前没有可解析的持仓。'))];
  }
  const byIndex = Array.isArray(exp.by_index) ? exp.by_index : [];
  const pByIndex = proxyInfo && proxyInfo.byIndex ? proxyInfo.byIndex : new Map();
  const list = byIndex.length
    ? h('div', { class: 'lt-exp-list' }, byIndex.map((it) => {
        const pct = isNum(it.weight_pct) ? Math.max(0, Math.min(100, it.weight_pct)) : 0;
        const meta = [];
        if (isNum(it.target_weight_pct)) meta.push('目标 ' + it.target_weight_pct.toFixed(1) + '%');
        if (isNum(it.deviation_pp)) meta.push('偏离 ' + fSignedPp(it.deviation_pp));
        const count = isNum(it.fund_count) ? it.fund_count : Array.isArray(it.fund_codes) ? it.fund_codes.length : 0;
        meta.push(count + ' 只基金');
        const pCodes = pByIndex.get(it.index_code) || [];
        if (pCodes.length) meta.push('含参考指数代理：' + pCodes.join('、'));
        return h('div', { class: 'lt-exp-row' },
          h('div', { class: 'lt-exp-top' },
            h('span', { class: 'lt-exp-name' },
              h('span', null, it.index || it.index_code || '未命名指数'),
              h('span', { class: 'lt-code-tag' }, it.index_code || ''),
              it.style ? chip(it.style, 'muted') : null,
              it.duplicate ? chip('同指数重复', 'warn') : null,
              pCodes.length ? chip('含参考指数代理', 'warn') : null
            ),
            h('span', { class: 'lt-exp-pct' }, isNum(it.weight_pct) ? it.weight_pct.toFixed(1) + '%' : '—')
          ),
          h('div', { class: 'lt-bar-track', role: 'img', 'aria-label': (it.index || it.index_code || '指数') + ' 指数暴露 ' + (isNum(it.weight_pct) ? it.weight_pct.toFixed(1) + '%' : '暂无') },
            h('span', { class: 'lt-bar-fill', style: 'width:' + pct + '%' })
          ),
          h('div', { class: 'lt-exp-sub' }, meta.join(' · '))
        );
      }))
    : h('div', { class: 'lt-nodata' }, '暂无可解析的指数暴露。', h('span', { class: 'lt-nodata-sub' }, '请检查基金的跟踪指数是否可以识别。'));

  const unresolved = isNum(exp.unresolved_weight_pct) ? exp.unresolved_weight_pct : 0;
  let unresolvedNode = null;
  if (unresolved > 0.0001) {
    unresolvedNode = h('div', { class: 'lt-inline-warn' },
      '未识别或不纳入统计的权重为 ' + unresolved.toFixed(1) + '%，不计入指数暴露与后续聚合；可解析权重合计 ' + (isNum(exp.resolved_weight_pct) ? exp.resolved_weight_pct.toFixed(1) + '%' : '—') + '。可在 config/funds.json 中为相关基金补充 index / index_code，或先刷新长期数据缓存。'
    );
  }

  let proxyExposureNode = null;
  if (proxyInfo && proxyInfo.funds && proxyInfo.funds.length) {
    proxyExposureNode = h('div', { class: 'lt-inline-warn' },
      '参考指数代理：' + proxyInfo.funds.map((f) => (f.code || '') + '（' + (f.name || '') + ' → ' + (f.index || f.index_code || '—') + '）').join('、') + '按参考指数代理，非真实持仓穿透或净值；其暴露与偏离判定仅按配置的参考指数口径。'
    );
  }

  const byStyle = Array.isArray(exp.by_style) ? exp.by_style : [];
  const styleList = byStyle.length
    ? h('div', { class: 'lt-exp-list' }, byStyle.map((s) => {
        const pct = isNum(s.weight_pct) ? Math.max(0, Math.min(100, s.weight_pct)) : 0;
        const codes = Array.isArray(s.index_codes) && s.index_codes.length ? s.index_codes.join('、') : '无';
        return h('div', { class: 'lt-exp-row' },
          h('div', { class: 'lt-exp-top' },
            h('span', { class: 'lt-exp-name' }, h('span', null, s.style || '未分类')),
            h('span', { class: 'lt-exp-pct' }, isNum(s.weight_pct) ? s.weight_pct.toFixed(1) + '%' : '—')
          ),
          h('div', { class: 'lt-bar-track', role: 'img', 'aria-label': (s.style || '未分类') + ' 风格占比 ' + (isNum(s.weight_pct) ? s.weight_pct.toFixed(1) + '%' : '暂无') },
            h('span', { class: 'lt-bar-fill is-style', style: 'width:' + pct + '%' })
          ),
          h('div', { class: 'lt-exp-sub' }, '包含指数：' + codes)
        );
      }))
    : h('div', { class: 'lt-nodata' }, '暂无风格占比。');

  const c = exp.concentration;
  let concNodes;
  if (c && typeof c === 'object') {
    const top3 = Array.isArray(c.top3_indices) ? c.top3_indices : [];
    const partial = c.status === 'partial' || (isNum(c.coverage_pct) && c.coverage_pct < 99.999) || unresolved > 0.0001;
    concNodes = [
      h('div', { class: 'lt-conc-grid', role: 'group', 'aria-label': '集中度读数' },
        h('div', { class: 'lt-conc' }, h('div', { class: 'lt-conc-k' }, '指数 HHI'), h('div', { class: 'lt-conc-v' }, isNum(c.index_hhi) ? c.index_hhi.toFixed(3) : '—'), h('div', { class: 'lt-conc-s' }, 'Σ 指数暴露占比²')),
        h('div', { class: 'lt-conc' }, h('div', { class: 'lt-conc-k' }, '有效指数数'), h('div', { class: 'lt-conc-v' }, isNum(c.effective_n) ? c.effective_n.toFixed(2) : '—'), h('div', { class: 'lt-conc-s' }, '1 ÷ HHI')),
        h('div', { class: 'lt-conc' }, h('div', { class: 'lt-conc-k' }, '第一大指数'), h('div', { class: 'lt-conc-v' }, isNum(c.top1_index_pct) ? c.top1_index_pct.toFixed(1) + '%' : '—'), h('div', { class: 'lt-conc-s' }, top3[0] || '—')),
        h('div', { class: 'lt-conc' }, h('div', { class: 'lt-conc-k' }, '前三大指数'), h('div', { class: 'lt-conc-v' }, isNum(c.top3_index_pct) ? c.top3_index_pct.toFixed(1) + '%' : '—'), h('div', { class: 'lt-conc-s' }, top3.length ? top3.join('、') : '—')),
        h('div', { class: 'lt-conc' }, h('div', { class: 'lt-conc-k' }, '基金层 HHI'), h('div', { class: 'lt-conc-v' }, isNum(c.fund_hhi) ? c.fund_hhi.toFixed(3) : '—'), h('div', { class: 'lt-conc-s' }, 'Σ 基金权重²（含未识别）'))
      ),
      partial
        ? h('div', { class: 'lt-inline-warn' }, '集中度按已解析指数归一计算，覆盖率 ' + (isNum(c.coverage_pct) ? c.coverage_pct.toFixed(1) : isNum(exp.resolved_weight_pct) ? exp.resolved_weight_pct.toFixed(1) : '—') + '%，为部分覆盖（partial），不代表完整组合。')
        : null
    ];
  } else {
    concNodes = [h('div', { class: 'lt-nodata' }, '暂无集中度读数。')];
  }

  const dups = Array.isArray(exp.duplicates) ? exp.duplicates : [];
  const dupCard = h('div', { class: 'lt-subcard' },
    h('h3', null, '同指数重复暴露 ', isNum(exp.duplicate_exposure_pct) ? chip('组合重复暴露比例 ' + exp.duplicate_exposure_pct.toFixed(1) + '%', dups.length ? 'warn' : 'muted') : null),
    dups.length
      ? h('div', null,
          h('ul', { class: 'lt-dup-list' }, dups.map((d) => {
            const df = Array.isArray(d.funds) ? d.funds : [];
            return h('li', null,
              h('b', null, (d.fund_count ?? df.length) + ' 只基金同跟踪' + (d.index || d.index_code || '同一指数')),
              '，合计指数暴露 ' + (isNum(d.weight_pct) ? d.weight_pct.toFixed(1) + '%' : '—'),
              df.length ? h('span', { class: 'lt-code-tag' }, '（' + df.map((x) => x.code + ' ' + (isNum(x.weight_pct) ? x.weight_pct.toFixed(1) + '%' : '—')).join('、') + '）') : null
            );
          }))
        )
      : h('p', { class: 'lt-submeta' }, '未发现两只及以上基金跟踪同一指数。'),
    h('p', { class: 'lt-submeta' }, '仅陈述配置中的同指数重复事实；是否调整由你自己判断。')
  );

  return [
    h('div', { class: 'lt-grid-2' },
      h('div', { class: 'lt-subcard' }, h('h3', null, '按指数暴露'), list, proxyExposureNode, unresolvedNode),
      h('div', { class: 'lt-subcol' },
        h('div', { class: 'lt-subcard' }, h('h3', null, '风格占比'), styleList, h('p', { class: 'lt-submeta' }, '风格为项目自定的展示分组（大盘 / 中小盘 / 成长 / 未分类），不是中证或国证官方风格分类；未分类含未识别与不纳入统计的权重。')),
        h('div', { class: 'lt-subcard' }, h('h3', null, '集中度'), concNodes)
      )
    ),
    dupCard
  ];
}

function overlapChip(status) {
  if (status === 'ok') return chip('披露可用', 'ok');
  if (status === 'partial') return chip('部分可用', 'warn');
  if (status === 'unavailable' || !status) return chip('暂无披露', 'off');
  return chip(String(status), 'muted');
}

function buildIndexTop10(ov) {
  const d = ov && ov.stock_level ? ov.stock_level.index_top10 : null;
  const title = '指数前十大成分重叠';
  const note = '口径：仅指数披露的前十大成分，公共股票按代码对齐，加权重叠下界 = Σ min(权重A, 权重B)；不是全成分重叠，也不是实时全持仓。';
  const indices = d && Array.isArray(d.indices) ? d.indices : [];
  const pairs = d && Array.isArray(d.pairs) ? d.pairs : [];
  if (!d || d.status === 'unavailable' || (!indices.length && !pairs.length)) {
    return h('div', { class: 'lt-subcard' },
      h('div', { class: 'lt-subhead' }, h('h3', null, title), d && d.status ? overlapChip(d.status) : null),
      h('div', { class: 'lt-nodata' }, '暂无成分披露', h('span', { class: 'lt-nodata-sub' }, '中证指数官网前十大权重未覆盖或缓存缺失；可稍后点击「刷新长期数据」。')),
      h('p', { class: 'lt-submeta' }, note)
    );
  }
  const metaBits = [];
  if (d.as_of) metaBits.push('权重截止日 ' + d.as_of);
  metaBits.push('来源：' + (d.source === 'csindex_official_top10' ? '中证指数官网前十大权重' : d.source || '中证指数官网前十大权重'));
  const coveredRows = [];
  if (indices.length) {
    coveredRows.push(h('div', { class: 'lt-exp-sub' }, '已覆盖：' + indices.map((i) => (i.index || i.index_code) + (isNum(i.top10_weight_pct) ? '（前十大合计 ' + i.top10_weight_pct.toFixed(2) + '%）' : '')).join('、')));
  }
  const uncovered = Array.isArray(d.uncovered_index_codes) ? d.uncovered_index_codes : [];
  if (uncovered.length) coveredRows.push(h('div', { class: 'lt-exp-sub' }, '未覆盖指数：' + uncovered.join('、') + '（无披露数据，不猜测、不计入重叠）'));
  const sorted = pairs.slice().sort((a, b) => (Number(b.weighted_overlap_pct) || 0) - (Number(a.weighted_overlap_pct) || 0));
  const pairTable = sorted.length
    ? h('div', { class: 'lt-table-wrap' }, h('table', { class: 'lt-table' },
        h('caption', { class: 'lt-sr' }, '指数前十大成分公共股票与加权重叠下界'),
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, '指数 A'), h('th', { scope: 'col' }, '指数 B'), h('th', { scope: 'col', class: 'num' }, '公共只数'), h('th', { scope: 'col', class: 'num' }, '加权重叠下界'))),
        h('tbody', null, sorted.map((p) => h('tr', null,
          h('td', { class: 'nowrap' }, p.a_index || p.a_index_code || '—'),
          h('td', { class: 'nowrap' }, p.b_index || p.b_index_code || '—'),
          h('td', { class: 'num' }, String(isNum(p.common_count) ? p.common_count : (Array.isArray(p.common_stocks) ? p.common_stocks.length : '—'))),
          h('td', { class: 'num' }, isNum(p.weighted_overlap_pct) ? p.weighted_overlap_pct.toFixed(2) + '%' : '—')
        )))
      ))
    : h('p', { class: 'lt-submeta' }, '暂无可比对的指数对。');
  const commonPairs = sorted.filter((p) => Array.isArray(p.common_stocks) && p.common_stocks.length);
  const commonList = commonPairs.length
    ? h('ul', { class: 'lt-common-list' }, commonPairs.map((p) => h('li', null,
        h('b', null, (p.a_index || p.a_index_code) + ' × ' + (p.b_index || p.b_index_code) + '：'),
        p.common_stocks.map((s) => (s.name || s.code) + '（' + (isNum(s.a_weight_pct) ? s.a_weight_pct.toFixed(2) + '%' : '—') + ' / ' + (isNum(s.b_weight_pct) ? s.b_weight_pct.toFixed(2) + '%' : '—') + '）').join('、')
      )))
    : null;
  return h('div', { class: 'lt-subcard' },
    h('div', { class: 'lt-subhead' }, h('h3', null, title), overlapChip(d.status)),
    h('p', { class: 'lt-submeta' }, metaBits.join(' · ')),
    coveredRows,
    pairTable,
    commonList,
    h('p', { class: 'lt-submeta' }, note)
  );
}

function buildFundTop10(ov, fundNameByCode) {
  const d = ov && ov.stock_level ? ov.stock_level.fund_top10 : null;
  const title = '基金前十大重仓重叠';
  const note = '口径：仅基金季报披露的前十大重仓股（占净值比例），公共股票按代码对齐，加权重叠下界 = Σ min(权重A, 权重B)；报告期滞后，不含非股票持仓。';
  const funds = d && Array.isArray(d.funds) ? d.funds : [];
  const pairs = d && Array.isArray(d.pairs) ? d.pairs : [];
  const invalidHoldings = d && Array.isArray(d.invalid_holdings) ? d.invalid_holdings : [];
  const invalidCodes = d && Array.isArray(d.invalid_fund_codes) ? d.invalid_fund_codes : [];
  const uncoveredFunds = d && Array.isArray(d.uncovered_fund_codes) ? d.uncovered_fund_codes : [];
  let invalidNode = null;
  if (invalidHoldings.length || invalidCodes.length) {
    const bits = invalidHoldings.length
      ? invalidHoldings.map((x) => (x.fund_code || '—') + '（' + (x.reason || '披露权重未通过值域校验') + '）')
      : invalidCodes;
    invalidNode = h('div', { class: 'lt-inline-warn' },
      '披露值域校验未通过，已忽略且不参与重叠：' + bits.join('、') + '。异常重仓数据不会展示，其他基金照常；可点击「刷新长期数据」重新生成缓存。'
    );
  }
  if (!d || d.status === 'unavailable' || (!funds.length && !pairs.length)) {
    return h('div', { class: 'lt-subcard' },
      h('div', { class: 'lt-subhead' }, h('h3', null, title), d && d.status ? overlapChip(d.status) : null),
      h('div', { class: 'lt-nodata' }, '暂无基金持仓披露', h('span', { class: 'lt-nodata-sub' }, '天天基金 F10 季报前十大重仓未覆盖或缓存缺失；可稍后点击「刷新长期数据」。')),
      invalidNode,
      h('p', { class: 'lt-submeta' }, note)
    );
  }
  const dates = Array.from(new Set(funds.map((f) => f.report_date).filter(Boolean)));
  const metaBits = [];
  metaBits.push('来源：天天基金 F10 季报前十大重仓');
  if (dates.length) metaBits.push('报告期 ' + dates.join('、'));
  if (d.status) metaBits.push('状态 ' + d.status);
  const coverage = funds.length
    ? h('div', { class: 'lt-exp-sub' }, '已披露基金：' + funds.map((f) => f.fund_code + (isNum(f.top10_weight_pct) ? '（前十大占净值 ' + f.top10_weight_pct.toFixed(2) + '%）' : '')).join('、'))
    : null;
  const uncoveredNode = uncoveredFunds.length
    ? h('div', { class: 'lt-exp-sub' }, '未形成有效披露的基金：' + uncoveredFunds.join('、') + '（不猜测、不参与重叠）')
    : null;
  const sorted = pairs.slice().sort((a, b) => (Number(b.weighted_overlap_nav_pct) || 0) - (Number(a.weighted_overlap_nav_pct) || 0));
  const fundLabel = (code) => {
    const nm = fundNameByCode.get(code);
    return h('td', { class: 'lt-cellwrap' }, h('span', { class: 'lt-code-tag' }, code || '—'), nm ? h('span', { class: 'lt-cell-name' }, ' ' + nm) : null);
  };
  const pairTable = sorted.length
    ? h('div', { class: 'lt-table-wrap' }, h('table', { class: 'lt-table' },
        h('caption', { class: 'lt-sr' }, '基金前十大重仓公共股票与加权净值重叠下界'),
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, '基金 A'), h('th', { scope: 'col' }, '基金 B'), h('th', { scope: 'col', class: 'num' }, '公共只数'), h('th', { scope: 'col', class: 'num' }, '加权下界（占净值）'))),
        h('tbody', null, sorted.map((p) => h('tr', null,
          fundLabel(p.a_fund_code),
          fundLabel(p.b_fund_code),
          h('td', { class: 'num' }, String(isNum(p.common_count) ? p.common_count : (Array.isArray(p.common_stocks) ? p.common_stocks.length : '—'))),
          h('td', { class: 'num' }, isNum(p.weighted_overlap_nav_pct) ? p.weighted_overlap_nav_pct.toFixed(2) + '%' : '—')
        )))
      ))
    : h('p', { class: 'lt-submeta' }, '暂无可比对的基金对。');
  const commonPairs = sorted.filter((p) => Array.isArray(p.common_stocks) && p.common_stocks.length);
  const commonList = commonPairs.length
    ? h('ul', { class: 'lt-common-list' }, commonPairs.map((p) => h('li', null,
        h('b', null, p.a_fund_code + ' × ' + p.b_fund_code + '：'),
        p.common_stocks.map((s) => (s.name || s.code) + '（' + (isNum(s.a_weight_pct) ? s.a_weight_pct.toFixed(2) + '%' : '—') + ' / ' + (isNum(s.b_weight_pct) ? s.b_weight_pct.toFixed(2) + '%' : '—') + '）').join('、')
      )))
    : null;
  return h('div', { class: 'lt-subcard' },
    h('div', { class: 'lt-subhead' }, h('h3', null, title), overlapChip(d.status)),
    h('p', { class: 'lt-submeta' }, metaBits.join(' · ')),
    invalidNode,
    coverage,
    uncoveredNode,
    pairTable,
    commonList,
    h('p', { class: 'lt-submeta' }, note)
  );
}

function renderHoldings(data) {
  const funds = Array.isArray(data.funds) ? data.funds : [];
  const cfg = data.config || {};
  const exp = data.exposure;
  const weightMode = cfg.weight_mode || (funds[0] && funds[0].weight_basis) || null;
  const equalDefault = weightMode === 'equal_default';
  const badge = equalDefault ? chip('等权（未配置 weight）', 'warn') : weightMode === 'explicit' ? chip('显式权重 · 相对值归一化', 'accent') : chip('权重口径未返回', 'muted');
  const weightNote = equalDefault
    ? '权重来自 config/funds.json，未填按等权。当前未配置权重，按等权展示；页面权重是相对仓位，不是金额或市值。'
    : '权重来自 config/funds.json，未填按等权；当前为显式 weight，按相对值归一化。页面权重是相对仓位，不是金额或市值。';
  setMeta('holdingsMeta', funds.length + ' 只基金 · ' + (equalDefault ? '等权（未配置 weight）' : weightMode === 'explicit' ? '显式权重（相对值归一化）' : '权重口径 —'));
  const nodes = [];
  nodes.push(h('div', { class: 'lt-subblock' },
    h('div', { class: 'lt-subhead' }, h('h3', null, '基金配置清单 ', badge)),
    h('p', { class: 'lt-submeta' }, weightNote),
    buildFundsTable(funds)
  ));
  const proxyInfo = proxyProxyInfo(data);
  nodes.push(...buildExposure(exp, proxyInfo));
  const ov = data.overlap;
  const fundNameByCode = new Map(funds.filter(Boolean).map((f) => [f.code, f.name || f.code]));
  nodes.push(h('div', { class: 'lt-subblock' },
    h('div', { class: 'lt-subhead' }, h('h3', null, '股票级重叠 ', chip('增强 · 可降级', 'muted')), h('span', { class: 'lt-submeta' }, '两套披露口径分开列示、不混用；仅前十大，为重叠下界，不是实时全持仓。')),
    h('div', { class: 'lt-grid-2' }, buildIndexTop10(ov), buildFundTop10(ov, fundNameByCode))
  ));
  $('holdingsBody').replaceChildren(...nodes);
}

/* valuation */

const FIELD_LABELS = {
  pe_ttm: 'PE(TTM)',
  pe_percentile_pct: 'PE 分位',
  pb: 'PB',
  pb_percentile_pct: 'PB 分位',
  dividend_yield_pct: '股息率',
  roe_pct: 'ROE',
  erp_pct: 'ERP',
  erp_percentile_pct: 'ERP 分位'
};

function srcLabel(source) {
  if (!source) return '';
  const s = String(source);
  if (s.indexOf('csindex') === 0) return '中证官网';
  if (s.indexOf('danjuan') === 0) return '蛋卷';
  if (s.indexOf('computed') === 0) return '自算';
  return s;
}

function srcText(source, asOf) {
  return [srcLabel(source), asOf].filter(Boolean).join(' · ');
}

function freqLabel(f) {
  if (f === 'daily') return '日频';
  if (f === 'weekly') return '周频';
  return f ? String(f) : '';
}

function windowText(w) {
  if (!w || typeof w !== 'object') return '分位窗口未返回';
  const parts = [];
  if (w.start && w.end) parts.push(w.start + ' 至 ' + w.end);
  else if (w.end) parts.push('截至 ' + w.end);
  if (isNum(w.sample_n)) parts.push('样本 ' + w.sample_n);
  if (w.frequency) parts.push(freqLabel(w.frequency));
  return parts.length ? '窗口 ' + parts.join(' · ') : '分位窗口未返回';
}

function makeMeter(pct, label) {
  const clamped = Math.max(0, Math.min(100, pct));
  return h('div', { class: 'lt-meter', role: 'img', 'aria-label': label + ' ' + pct.toFixed(1) + '%' },
    h('span', { class: 'lt-meter-fill', style: 'width:' + clamped + '%' }),
    h('span', { class: 'lt-meter-mark', style: 'left:' + clamped + '%' })
  );
}

function metricCell(label, valueNode, subNodes) {
  return h('div', { class: 'lt-metric' },
    h('div', { class: 'lt-metric-k' }, label),
    valueNode,
    (subNodes || []).filter(Boolean).map((s) => (typeof s === 'string' ? h('div', { class: 'lt-metric-sub' }, s) : s))
  );
}

function valOk(text) {
  return h('div', { class: 'lt-metric-v' }, text);
}

function valMissing(text = '暂无估值') {
  return h('div', { class: 'lt-metric-v is-missing' }, text);
}

function percentileCell(label, pct, window, hasBase, meterLabel) {
  if (!isNum(pct)) {
    return metricCell(label, valMissing('暂无历史分位'), [hasBase ? '分位数据不可得' : '当前值暂无估值']);
  }
  return metricCell(label, valOk(pct.toFixed(1) + '%'), [makeMeter(pct, meterLabel), windowText(window)]);
}

function buildValuationCard(v, proxyHint) {
  const status = v.status || (isNum(v.pe_ttm) || isNum(v.pb) || isNum(v.dividend_yield_pct) ? 'ok' : 'unavailable');
  const tone = status === 'ok' ? 'ok' : status === 'partial' ? 'warn' : status === 'unavailable' ? 'off' : 'muted';
  const statusText = status === 'ok' ? '数据完整' : status === 'partial' ? '部分可用' : status === 'unavailable' ? '暂无估值' : String(status);
  const head = h('div', { class: 'lt-card-head' },
    h('div', { class: 'lt-card-title' },
      h('h3', null, v.index || v.index_code || '指数'),
      h('span', { class: 'lt-code-tag' }, v.index_code || ''),
      v.style ? chip(v.style, 'muted') : null,
      proxyHint ? chip('含参考指数代理', 'warn') : null
    ),
    chip(statusText, tone)
  );
  const warnings = warningList(v.warnings);
  const warningNodes = warnings.map((t) => h('p', null, t));
  const pe = isNum(v.pe_ttm) ? v.pe_ttm : null;
  const pb = isNum(v.pb) ? v.pb : null;
  const dy = isNum(v.dividend_yield_pct) ? v.dividend_yield_pct : null;
  const erp = isNum(v.erp_pct) ? v.erp_pct : null;
  const roe = isNum(v.roe_pct) ? v.roe_pct : null;
  if (status === 'unavailable' || (pe === null && pb === null && dy === null)) {
    const missingLabels = (Array.isArray(v.missing) ? v.missing : []).map((k) => FIELD_LABELS[k] || k);
    return h('div', { class: 'lt-val-card' },
      head,
      proxyHint ? h('div', { class: 'lt-proxy-inline' }, proxyHint) : null,
      h('div', { class: 'lt-nodata' }, '暂无估值（数据源未覆盖）', h('span', { class: 'lt-nodata-sub' }, '公开数据源暂未覆盖该指数的 PE / PB / 股息率；页面不估算、不补值，其他指数照常展示。' + (missingLabels.length ? ' 缺失字段：' + missingLabels.join('、') + '。' : ''))),
      warnings.length ? h('div', { class: 'lt-val-notes' }, warningNodes) : null
    );
  }
  const peSrc = srcText(v.pe_source, v.pe_as_of);
  const pbSrc = srcText(v.pb_source, v.pb_as_of);
  const dySrc = srcText(v.dividend_yield_source, v.dividend_yield_as_of);
  const dyp = isNum(v.dividend_yield_percentile_pct) ? v.dividend_yield_percentile_pct : null;
  const treasury = isNum(v.treasury_10y_pct) ? v.treasury_10y_pct : null;
  const cells = [
    metricCell('PE（TTM）', pe !== null ? valOk(fixed(pe, 2) + ' 倍') : valMissing(), [pe !== null ? peSrc || '来源未返回' : '公开数据源暂无覆盖']),
    percentileCell('PE 近 10 年分位', v.pe_percentile_pct, v.pe_percentile_window, pe !== null, 'PE 历史分位'),
    metricCell('PB', pb !== null ? valOk(fixed(pb, 2) + ' 倍') : valMissing(), [pb !== null ? pbSrc || '来源未返回' : '公开数据源暂无覆盖']),
    percentileCell('PB 近 10 年分位', v.pb_percentile_pct, v.pb_percentile_window, pb !== null, 'PB 历史分位'),
    metricCell('股息率', dy !== null ? valOk(fixed(dy, 2) + '%') : valMissing(), [dy !== null ? dySrc || '来源未返回' : '公开数据源暂无覆盖', dyp !== null ? '历史分位 ' + dyp.toFixed(1) + '%' : '历史分位：暂无可靠公开源']),
    metricCell('ROE（辅助）', roe !== null ? valOk(fixed(roe, 2) + '%') : valMissing('暂无数据'), [roe !== null ? srcLabel(v.roe_source) || '来源未返回' : '公开数据源暂无覆盖']),
    metricCell('ERP（股权风险溢价）', erp !== null ? valOk(fixed(erp, 2) + ' pp') : valMissing(), ['100 / PE(TTM) − 10Y 国债', treasury !== null ? '10Y 国债 ' + fixed(treasury, 3) + '%' + (v.treasury_as_of ? ' · ' + v.treasury_as_of : '') : '10Y 国债收益率暂无']),
    percentileCell('ERP 近 10 年分位', v.erp_percentile_pct, v.erp_percentile_window, erp !== null, 'ERP 历史分位')
  ];
  const missingLabels = (Array.isArray(v.missing) ? v.missing : []).filter((k) => k !== 'dividend_yield_percentile_pct').map((k) => FIELD_LABELS[k] || k);
  return h('div', { class: 'lt-val-card' },
    head,
    proxyHint ? h('div', { class: 'lt-proxy-inline' }, proxyHint) : null,
    h('div', { class: 'lt-val-metrics' }, cells),
    missingLabels.length || warnings.length
      ? h('div', { class: 'lt-val-notes' },
          missingLabels.length ? h('p', null, '缺失字段：' + missingLabels.join('、') + '（对应格显示为暂无估值或暂无历史分位，不以 0 代替）。') : null,
          warningNodes
        )
      : null
  );
}

function renderValuation(data) {
  const list = Array.isArray(data.valuation) ? data.valuation : [];
  const asOf = (data.meta && data.meta.valuation_as_of) || data.as_of || '—';
  setMeta('valuationMeta', list.length ? '估值截止 ' + asOf + ' · ' + list.length + ' 个相关指数' : '暂无估值数据');
  const nodes = [];
  const pg = proxyGlobalHint(data);
  if (pg) nodes.push(h('div', { class: 'lt-inline-warn' }, pg));
  const ten = list.find((v) => v && isNum(v.treasury_10y_pct));
  if (ten) {
    nodes.push(h('div', { class: 'lt-callout' },
      h('span', { class: 'lt-callout-ico', 'aria-hidden': 'true' }, 'i'),
      h('div', null, h('b', null, '10 年期国债收益率'), '：' + fixed(ten.treasury_10y_pct, 3) + '%' + (ten.treasury_as_of ? '（截至 ' + ten.treasury_as_of + '）' : '') + '，用于 ERP = 100 / PE(TTM) − 10Y 国债收益率。')
    ));
  }
  if (!list.length) {
    nodes.push(h('div', { class: 'lt-nodata' }, '暂无估值数据', h('span', { class: 'lt-nodata-sub' }, '可稍后点击顶部「刷新长期数据」更新估值缓存。')));
  } else {
    nodes.push(h('div', { class: 'lt-val-grid' }, list.map((v) => buildValuationCard(v, proxyIndexHint(data, v && v.index_code)))));
  }
  nodes.push(h('div', { class: 'lt-fineprint' },
    h('p', null, '公式：ERP = 100 / PE(TTM) − 10 年期国债收益率（单位：pp，可为负）；PE 为滚动市盈率（TTM，倍），PB 为市净率（倍），股息率与 ROE 为百分比。'),
    h('p', null, 'PE 主源为中证指数官网，中证未覆盖的指数（如创业板指、深证100）使用蛋卷；不同来源的 PE 口径存在差异，跨指数比较时请结合来源与截止日。PB、股息率与 ROE 以蛋卷为主源，中证官网仅在覆盖时作为 PB 与股息率的回退。'),
    h('p', null, '历史分位 = 窗口内严格小于当前值的观测数 ÷ 样本数 × 100%；窗口为数据截止日前近 10 个日历年（不足 10 年用全部可得样本），频率随来源（日频 / 周频）并在各格下方标注。股息率历史分位暂无可靠公开源，仅展示当前股息率。')
  ));
  $('valuationBody').replaceChildren(...nodes);
}

/* risk */

function riskStat(label, value, sub, valueClass, extra) {
  return h('div', { class: 'lt-stat' + (extra && extra.wide ? ' is-wide' : '') },
    h('div', { class: 'lt-stat-k' }, label),
    value,
    sub ? h('div', { class: 'lt-stat-s' }, sub) : null
  );
}

function buildRiskCard(idx, proxyHint) {
  const status = idx.status || 'ok';
  const head = h('div', { class: 'lt-card-head' },
    h('div', { class: 'lt-card-title' },
      h('h3', null, idx.index || idx.index_code || '指数'),
      h('span', { class: 'lt-code-tag' }, idx.index_code || ''),
      idx.style ? chip(idx.style, 'muted') : null,
      proxyHint ? chip('含参考指数代理', 'warn') : null
    ),
    status === 'ok' ? chip('日线可得', 'ok') : status === 'unavailable' ? chip('暂无日线', 'off') : chip(status === 'partial' ? '部分可用' : String(status), 'warn')
  );
  const warnings = warningList(idx.warnings);
  if (status === 'unavailable' || !isNum(idx.close)) {
    return h('div', { class: 'lt-risk-card' },
      head,
      proxyHint ? h('div', { class: 'lt-proxy-inline' }, proxyHint) : null,
      h('div', { class: 'lt-nodata' }, '本地无该指数日线，无法计算', h('span', { class: 'lt-nodata-sub' }, warnings.join(' ') || '该指数不在本地指数日线中，或历史样本不足；不估算、不补值。')),
      warnings.length ? h('div', { class: 'lt-val-notes' }, warnings.map((t) => h('p', null, t))) : null
    );
  }
  const dd1 = isNum(idx.drawdown_1y_pct) ? idx.drawdown_1y_pct : null;
  const dd3 = isNum(idx.drawdown_3y_pct) ? idx.drawdown_3y_pct : null;
  const mdd = isNum(idx.max_drawdown_pct) ? idx.max_drawdown_pct : null;
  const maDev = isNum(idx.ma200_deviation_pct) ? idx.ma200_deviation_pct : null;
  const banner = h('div', { class: 'lt-dd-banner' },
    h('span', { class: 'lt-dd-big' + (dd1 !== null ? ' ' + signClass(dd1) : '') }, dd1 !== null ? fixed(dd1, 2) + '%' : '暂无数据'),
    h('span', { class: 'lt-dd-label' }, h('b', null, '距 1 年高点回撤'), dd1 !== null ? (idx.drawdown_1y_peak_date ? '高点 ' + idx.drawdown_1y_peak_date : '高点日期未返回') : '至少需要 2 个观测')
  );
  const dd3Sub = [dd3 !== null ? (idx.drawdown_3y_peak_date ? '高点 ' + idx.drawdown_3y_peak_date : '高点日期未返回') : '样本不足', idx.drawdown_3y_full_window === false ? '历史不足 3 年，按可得全部' : ''].filter(Boolean).join(' · ');
  const mddSub = mdd !== null ? ['峰 ' + (idx.max_drawdown_peak_date || '—') + ' → 谷 ' + (idx.max_drawdown_trough_date || '—'), idx.max_drawdown_recovery_date ? '收复日 ' + idx.max_drawdown_recovery_date : '尚未收复'].join(' · ') : '样本不足';
  const maSub = isNum(idx.ma200) ? 'MA200 ' + fixed(idx.ma200, 2) + ' 点' : '需至少 200 个交易日';
  const volItems = [['20 日', idx.vol_20_pct], ['60 日', idx.vol_60_pct], ['250 日', idx.vol_250_pct]].map(([lab, val]) =>
    h('span', { class: 'lt-vol-item' }, h('em', null, lab), isNum(val) ? fixed(val, 2) + '%' : '—')
  );
  const stats = h('div', { class: 'lt-stat-grid' },
    riskStat('距 3 年高点回撤', h('div', { class: 'lt-stat-v' + (dd3 !== null ? ' ' + signClass(dd3) : '') }, dd3 !== null ? fixed(dd3, 2) + '%' : '暂无数据'), dd3Sub),
    riskStat('全样本最大回撤', h('div', { class: 'lt-stat-v' + (mdd !== null ? ' ' + signClass(mdd) : '') }, mdd !== null ? fixed(mdd, 2) + '%' : '暂无数据'), mddSub),
    riskStat('200 日均线偏离', maDev !== null ? h('div', { class: 'lt-stat-v ' + signClass(maDev) }, fixed(maDev, 2) + '%') : h('div', { class: 'lt-stat-v is-na' }, '样本不足 200 日'), maSub),
    riskStat('收盘点位', h('div', { class: 'lt-stat-v' }, fixed(idx.close, 2) + ' 点'), (idx.as_of || '—') + ' · ' + (isNum(idx.sample_days) ? idx.sample_days + ' 个交易日' : '交易日数未返回')),
    riskStat('已实现波动率（年化，20 / 60 / 250 日）', h('div', { class: 'lt-vol-list' }, volItems), null, null, { wide: true })
  );
  return h('div', { class: 'lt-risk-card' }, head, proxyHint ? h('div', { class: 'lt-proxy-inline' }, proxyHint) : null, banner, stats, warnings.length ? h('div', { class: 'lt-val-notes' }, warnings.map((t) => h('p', null, t))) : null);
}

function buildProxy(risk, proxyHint) {
  const p = risk.portfolio_proxy;
  if (!p || p.status === 'unavailable' || !Array.isArray(p.series) || !p.series.length || !isNum(p.last_level)) {
    return h('div', { class: 'lt-proxy' },
      h('div', { class: 'lt-card-head' }, h('div', { class: 'lt-card-title' }, h('h3', null, '组合指数代理'), chip('暂无代理', 'off'))),
      proxyHint ? h('div', { class: 'lt-proxy-inline' }, proxyHint) : null,
      h('div', { class: 'lt-nodata' }, '暂无组合指数代理', h('span', { class: 'lt-nodata-sub' }, warningList(p && p.warnings).join(' ') || '本地缺少已解析指数的日线，或配置中没有可用的指数暴露。')),
      h('p', { class: 'lt-submeta' }, '组合指数代理使用配置相对权重与跟踪指数收盘价构造，仅作代理口径，不代表真实账户收益。')
    );
  }
  const status = p.status || 'ok';
  const head = h('div', { class: 'lt-card-head' },
    h('div', { class: 'lt-card-title' },
      h('h3', null, '组合指数代理'),
      chip(status === 'ok' ? '代理可算' : status === 'partial' ? '部分覆盖' : String(status), status === 'ok' ? 'ok' : 'warn')
    ),
    h('span', { class: 'lt-submeta' }, '基期 ' + (p.start_date || '—') + ' = ' + (isNum(p.base_level) ? fixed(p.base_level, 0) : '1000') + ' 点 · ' + (isNum(p.trading_days) ? p.trading_days + ' 个交易日' : '交易日数未返回') + ' · 截至 ' + (p.as_of || '—'))
  );
  const chartCard = h('div', { class: 'lt-proxy-chart-card' },
    h('figcaption', null, h('span', null, '代理水平走势（恒定权重、每日再平衡）'), h('em', null, '单位：点 · 基期 1000')),
    h('div', { class: 'lt-proxy-chart', id: 'proxyChart', role: 'img', 'aria-label': '组合指数代理水平走势，自基期 1000 点至最新 ' + fixed(p.last_level, 2) + ' 点' })
  );
  const now = h('div', { class: 'lt-proxy-now' },
    h('div', { class: 'lt-proxy-now-k' }, '最新代理水平'),
    h('div', { class: 'lt-proxy-level' }, fixed(p.last_level, 2), h('small', null, '点')),
    h('div', { class: 'lt-proxy-return' }, '自起点 ', isNum(p.return_since_start_pct) ? h('b', { class: signClass(p.return_since_start_pct) }, fSignedPct(p.return_since_start_pct)) : '—', ' · 基期 ' + (p.start_date || '—'))
  );
  const ddSub = (key, dateKey) => (isNum(p[key]) ? '高点 ' + (p[dateKey] || '—') + (p.drawdown_3y_full_window === false && key === 'drawdown_3y_pct' ? ' · 历史不足 3 年' : '') : '样本不足');
  const stats = h('div', { class: 'lt-stat-grid' },
    riskStat('距 1 年高点回撤', h('div', { class: 'lt-stat-v' + (isNum(p.drawdown_1y_pct) ? ' ' + signClass(p.drawdown_1y_pct) : '') }, isNum(p.drawdown_1y_pct) ? fixed(p.drawdown_1y_pct, 2) + '%' : '暂无数据'), ddSub('drawdown_1y_pct', 'drawdown_1y_peak_date')),
    riskStat('距 3 年高点回撤', h('div', { class: 'lt-stat-v' + (isNum(p.drawdown_3y_pct) ? ' ' + signClass(p.drawdown_3y_pct) : '') }, isNum(p.drawdown_3y_pct) ? fixed(p.drawdown_3y_pct, 2) + '%' : '暂无数据'), ddSub('drawdown_3y_pct', 'drawdown_3y_peak_date')),
    riskStat('全样本最大回撤', h('div', { class: 'lt-stat-v' + (isNum(p.max_drawdown_pct) ? ' ' + signClass(p.max_drawdown_pct) : '') }, isNum(p.max_drawdown_pct) ? fixed(p.max_drawdown_pct, 2) + '%' : '暂无数据'), isNum(p.max_drawdown_pct) ? '峰 ' + (p.max_drawdown_peak_date || '—') + ' → 谷 ' + (p.max_drawdown_trough_date || '—') + ' · ' + (p.max_drawdown_recovery_date ? '收复日 ' + p.max_drawdown_recovery_date : '尚未收复') : '样本不足'),
    riskStat('200 日均线偏离', isNum(p.ma200_deviation_pct) ? h('div', { class: 'lt-stat-v ' + signClass(p.ma200_deviation_pct) }, fixed(p.ma200_deviation_pct, 2) + '%') : h('div', { class: 'lt-stat-v is-na' }, '暂无数据'), '价格指数口径'),
    riskStat('250 日年化波动率', h('div', { class: 'lt-stat-v' }, isNum(p.vol_250_pct) ? fixed(p.vol_250_pct, 2) + '%' : '暂无数据'), '已实现波动率'),
    riskStat('样本交易日数', h('div', { class: 'lt-stat-v' }, isNum(p.trading_days) ? p.trading_days + ' 个' : '—'), '截至 ' + (p.as_of || '—'))
  );
  const weights = Array.isArray(p.weights) ? p.weights : [];
  const excluded = Array.isArray(p.excluded_index_codes) ? p.excluded_index_codes : [];
  const assumptions = Array.isArray(p.assumptions) && p.assumptions.length ? p.assumptions : [
    '用跟踪指数日收盘价（价格指数，不含分红再投资）代理基金净值，不含管理费、托管费、交易成本、跟踪误差与折溢价。',
    '权重取自配置的相对权重并按指数合并归一化，不是真实持仓市值或成本。',
    '恒定权重、每日再平衡，不是用户真实账户的长期持有路径，也不是实盘再平衡。',
    '历史自 ' + (p.start_date || '2023-10-09') + ' 起，未覆盖更早周期。'
  ];
  const detail = h('div', { class: 'lt-proxy-detail' },
    h('div', { class: 'lt-proxy-block' },
      h('h4', null, '权重构成（配置相对权重，按指数合并）'),
      weights.length ? h('div', { class: 'lt-chip-row' }, weights.map((w) => chip((w.index || w.index_code) + ' ' + (isNum(w.weight_pct) ? w.weight_pct.toFixed(1) + '%' : '—') + (w.index_code ? ' · ' + w.index_code : ''), 'muted'))) : h('p', { class: 'lt-submeta' }, '权重未返回。'),
      excluded.length ? h('div', { class: 'lt-inline-warn', style: 'margin-top:8px' }, '已剔除（本地无日线）：' + excluded.join('、') + '；剩余权重重新归一化，代理为部分覆盖（partial），不代表完整组合。') : null
    ),
    h('div', { class: 'lt-proxy-block' },
      h('h4', null, '口径与假设'),
      h('ul', { class: 'lt-assumptions' }, assumptions.map((a) => h('li', null, a)))
    )
  );
  const callout = h('div', { class: 'lt-callout' },
    h('span', { class: 'lt-callout-ico', 'aria-hidden': 'true' }, 'i'),
    h('div', null, h('b', null, '非真实账户收益：'), '组合指数代理以跟踪指数价格收益代理基金净值，不含费用、分红与跟踪误差，且为恒定权重每日再平衡，不是实盘路径。本页未接入个人成本价与实际持仓市值，不计算个人账户的持有收益回撤；回撤以跟踪指数或组合指数代理为代理口径。')
  );
  return h('div', { class: 'lt-proxy' }, head, proxyHint ? h('div', { class: 'lt-proxy-inline' }, proxyHint) : null, h('div', { class: 'lt-proxy-grid' }, chartCard, h('div', { class: 'lt-proxy-side' }, now, stats)), detail, callout);
}

function renderRisk(data) {
  const risk = data.risk;
  state.proxySeries = null;
  disposeCharts();
  const rw = (data.meta && data.meta.risk_window) || {};
  const metaParts = [];
  if (rw.start && rw.end) metaParts.push('窗口 ' + rw.start + ' 至 ' + rw.end);
  if (isNum(rw.trading_days)) metaParts.push(rw.trading_days + ' 个交易日');
  if (data.as_of) metaParts.push('截至 ' + data.as_of);
  metaParts.push('日频 · 价格指数口径');
  setMeta('riskMeta', risk ? metaParts.join(' · ') : '暂无风险数据');
  const nodes = [];
  if (!risk || typeof risk !== 'object') {
    $('riskBody').replaceChildren(h('div', { class: 'lt-nodata' }, '暂无回撤与风险数据', h('span', { class: 'lt-nodata-sub' }, '接口未返回 risk，或本地指数日线缺失。')));
    return;
  }
  const pg = proxyGlobalHint(data);
  if (pg) nodes.push(h('div', { class: 'lt-inline-warn' }, pg));
  const indices = Array.isArray(risk.indices) ? risk.indices : [];
  if (indices.length) {
    nodes.push(h('div', { class: 'lt-subblock' },
      h('div', { class: 'lt-subhead' }, h('h3', null, '逐指数回撤与波动'), h('span', { class: 'lt-submeta' }, '回撤为负值，%'))
      , h('div', { class: 'lt-risk-grid' }, indices.map((idx) => buildRiskCard(idx, proxyIndexHint(data, idx && idx.index_code))))
    ));
  } else {
    nodes.push(h('div', { class: 'lt-nodata' }, '暂无可计算回撤的已解析指数。'));
  }
  const proxy = buildProxy(risk, pg);
  state.proxySeries = risk.portfolio_proxy && Array.isArray(risk.portfolio_proxy.series) && risk.portfolio_proxy.series.length && isNum(risk.portfolio_proxy.last_level) ? risk.portfolio_proxy.series : null;
  nodes.push(proxy);
  nodes.push(h('div', { class: 'lt-fineprint' },
    h('p', null, '距 1 年高点回撤 =（收盘 ÷ 近 365 个自然日最高收盘 − 1）× 100%；距 3 年高点回撤同理使用 1095 个自然日；全样本最大回撤取样本区间内任意谷底相对此前高点的最大跌幅，并给出峰、谷与收复日。'),
    h('p', null, '200 日均线偏离 =（收盘 ÷ 最近 200 个交易日收盘均值 − 1）× 100%，样本不足 200 日时不计算；已实现波动率为最近 20 / 60 / 250 个日对数收益的样本标准差 × √252 × 100%。'),
    h('p', null, '本地指数日线为价格指数、不含分红，历史自 ' + (rw.start || '2023-10-09') + ' 起；回撤与波动仅描述历史价格位置，不代表对未来走势的判断。')
  ));
  $('riskBody').replaceChildren(...nodes);
  drawProxyChart();
}

/* flows */

function flowReason(status, fallback = '暂无数据') {
  switch (status) {
    case 'insufficient_history': return '样本不足';
    case 'stale': return '份额源未日更';
    case 'unavailable': return '暂无有效单日';
    case 'partial': return '覆盖不完整';
    case 'not_configured': return '未配置';
    default: return fallback;
  }
}

function cumulativeKpi(label, c, fallbackDays) {
  const required = c && isNum(c.required_days) ? c.required_days : fallbackDays;
  const covered = c && isNum(c.covered_days) ? c.covered_days : null;
  const status = c && c.status;
  if (c && status === 'ok' && isNum(c.net_flow_yi)) {
    return h('div', { class: 'lt-kpi' },
      h('div', { class: 'lt-kpi-k' }, label),
      h('div', { class: 'lt-kpi-v ' + signClass(c.net_flow_yi) }, fSignedYi(c.net_flow_yi)),
      h('div', { class: 'lt-kpi-s' }, (c.window_start || '—') + ' 至 ' + (c.window_end || '—') + ' · ' + (covered ?? required) + '/' + required + ' 个完整单日')
    );
  }
  const reason = status === 'stale' ? '份额源未日更' : status === 'insufficient_history' ? '样本不足' : flowReason(status, '暂无数据');
  const subs = [];
  if (status === 'insufficient_history') subs.push('仅完整单日估算计入，不用已有天数合计代替');
  else if (status === 'stale') subs.push('份额源未日更时该窗口不给出数值');
  if (c && isNum(c.observed_total_days)) subs.push('全样本有效单日 ' + c.observed_total_days + ' 个');
  if (c && isNum(c.window_end)) subs.push('截至 ' + c.window_end);
  return h('div', { class: 'lt-kpi' },
    h('div', { class: 'lt-kpi-k' }, label),
    h('div', { class: 'lt-kpi-v is-na' }, reason + ' · ' + (covered ?? '—') + '/' + required + ' 日'),
    h('div', { class: 'lt-kpi-s' }, subs.join(' · '))
  );
}

function buildFlowChart(flows, opts) {
  const o = opts || {};
  const daily = (Array.isArray(flows.daily) ? flows.daily.slice() : []).filter(Boolean).sort((a, b) => String(a.trade_date || '').localeCompare(String(b.trade_date || '')));
  const validAbs = daily.filter((d) => !(isNum(d.span_days) && d.span_days > 1) && d.complete !== false && d.trusted !== false && isNum(d.net_flow_yi)).map((d) => Math.abs(d.net_flow_yi));
  const maxAbs = validAbs.length ? Math.max(Math.max(...validAbs), 0.01) : 1;
  const cols = daily.map((d) => {
    const date = d.trade_date || '—';
    const okSpan = !(isNum(d.span_days) && d.span_days > 1);
    const covered = isNum(d.covered_funds) ? d.covered_funds : null;
    const total = isNum(d.total_funds) ? d.total_funds : null;
    const partialCover = covered !== null && total !== null && covered < total;
    let reason = '';
    if (!okSpan) reason = '跨 ' + d.span_days + ' 日';
    else if (d.trusted === false || d.status === 'stale') reason = '未日更';
    else if (d.complete === false || d.status === 'partial' || partialCover) reason = '不完整';
    else if (!isNum(d.net_flow_yi)) reason = '无值';
    const usable = reason === '';
    let aria = date + '：';
    let valTop = null;
    let valBottom = null;
    let posBar = null;
    let negBar = null;
    let tag = null;
    if (usable) {
      const v = d.net_flow_yi;
      const hPct = Math.max(1.5, Math.min(100, Math.abs(v) / maxAbs * 100));
      if (v > 0) {
        valTop = h('span', { class: 'lt-fval is-pos' }, fSigned(v, 2));
        posBar = h('span', { class: 'lt-fbar is-pos' + (d.is_topup ? ' is-topup' : ''), style: 'height:' + hPct + '%' });
        aria += '净申购估算 +' + fixed(v, 2) + ' 亿元';
      } else if (v < 0) {
        valBottom = h('span', { class: 'lt-fval is-neg' }, fSigned(v, 2));
        negBar = h('span', { class: 'lt-fbar is-neg', style: 'height:' + hPct + '%' });
        aria += '净赎回估算 ' + fixed(v, 2) + ' 亿元';
      } else {
        valTop = h('span', { class: 'lt-fval' }, '0.00');
        posBar = h('span', { class: 'lt-fbar is-zero' });
        aria += '净申赎估算 0.00 亿元';
      }
      if (d.is_topup) {
        tag = h('span', { class: 'lt-ftag' }, '托底日');
        aria += '；托底日观察标签';
      }
      aria += '；覆盖 ' + (d.covered_funds ?? '—') + '/' + (d.total_funds ?? '—') + ' 只';
    } else {
      valTop = h('span', { class: 'lt-fval' }, reason || '无值');
      tag = h('span', { class: 'lt-ftag is-muted' }, '未计入');
      aria += (reason || '无有效值') + '，未计入累计与托底判定';
    }
    return h('div', { class: 'lt-fcol', role: 'listitem', 'aria-label': aria, title: aria },
      valTop || h('span', { class: 'lt-fval' }),
      h('div', { class: 'lt-fpos' }, posBar),
      h('div', { class: 'lt-fzero' }),
      h('div', { class: 'lt-fneg' }, negBar),
      valBottom || h('span', { class: 'lt-fval' }),
      h('span', { class: 'lt-fdate' }, shortDate(date)),
      tag || h('span', { class: 'lt-ftag' })
    );
  });
  const legend = h('p', { class: 'lt-legend' },
    h('span', { class: 'lt-legend-item' }, h('i', { class: 'lt-legend-swatch is-pos' }), o.posLabel || '净申购估算（正）'),
    h('span', { class: 'lt-legend-item' }, h('i', { class: 'lt-legend-swatch is-neg' }), o.negLabel || '净赎回估算（负）'),
    h('span', { class: 'lt-legend-item' }, h('i', { class: 'lt-legend-swatch is-topup' }), o.topupLabel || '描边 +「托底日」= 单日有效估算超过阈值'),
    h('span', { class: 'lt-legend-item' }, o.tailLegend || '不完整或未日更的日期标为「未计入」，不画 0 值柱')
  );
  return h('div', { class: 'lt-flowchart' },
    h('div', { class: 'lt-flowchart-head' }, h('h4', null, o.title || '日度净申赎估算（单日柱）'), h('span', null, o.meta || '单位：亿元 · 仅完整且份额可信的单日计入累计与托底判定'), h('span', { class: 'lt-fchart-hint' }, '左右滑动查看全部单日')),
    daily.length
      ? h('div', { class: 'lt-fchart-scroll' }, h('div', { class: 'lt-fchart', role: 'list', 'aria-label': o.ariaLabel || '日度净申赎估算柱状时间线' }, cols))
      : h('div', { class: 'lt-nodata' }, '暂无单日区间数据。'),
    legend
  );
}

function buildStyleStrength(ss) {
  if (!ss || !Array.isArray(ss.groups) || !ss.groups.length) {
    return h('div', { class: 'lt-nodata' }, '暂无风格相对强弱数据', h('span', { class: 'lt-nodata-sub' }, '需要已解析指数在本地有足够日线（5 / 20 / 60 个交易日）与上证综指基准。'));
  }
  const windows = Array.isArray(ss.windows) && ss.windows.length ? ss.windows : [5, 20, 60];
  const groups = ss.groups;
  let maxAbsRel = 0.01;
  for (const g of groups) {
    for (const n of windows) {
      const v = g['relative_' + n + 'd_pp'];
      if (isNum(v)) maxAbsRel = Math.max(maxAbsRel, Math.abs(v));
    }
  }
  const bench = ss.benchmark || {};
  const cards = groups.map((g) => {
    const indices = Array.isArray(g.indices) ? g.indices : [];
    const empty = g.status === 'empty' || !indices.length;
    const rank = g.rank_20d;
    const head = h('div', { class: 'lt-style-head' },
      h('h4', null, g.style || '未分类'),
      empty ? chip('未配置该风格', 'off') : chip('20 日相对强弱 第 ' + (isNum(rank) ? rank : '—') + ' 名', isNum(rank) ? 'accent' : 'muted')
    );
    if (empty) {
      return h('div', { class: 'lt-style-card' }, head, h('p', { class: 'lt-submeta' }, '配置中没有该风格下可用的指数日线，暂不计算。'));
    }
    const rows = windows.map((n) => {
      const ret = g['return_' + n + 'd_pct'];
      const rel = g['relative_' + n + 'd_pp'];
      let bar = null;
      if (isNum(rel)) {
        const w = Math.max(0.8, Math.min(50, Math.abs(rel) / maxAbsRel * 50));
        const fillStyle = rel >= 0 ? 'left:50%;width:' + w + '%' : 'left:' + (50 - w) + '%;width:' + w + '%';
        bar = h('div', { class: 'lt-relbar', role: 'img', 'aria-label': '近 ' + n + ' 日相对基准 ' + fSignedPp(rel) },
          h('span', { class: 'lt-relbar-axis' }),
          h('span', { class: 'lt-relbar-fill ' + signClass(rel), style: fillStyle })
        );
      } else {
        bar = h('div', { class: 'lt-relbar' }, h('span', { class: 'lt-relbar-axis' }));
      }
      return h('div', { class: 'lt-style-row' },
        h('span', { class: 'lt-style-win' }, '近 ' + n + ' 日'),
        h('span', { class: 'lt-style-vals' }, '组收益 ', isNum(ret) ? h('b', { class: signClass(ret) }, fSignedPct(ret)) : h('b', null, '暂无'), ' · 相对基准 ', isNum(rel) ? h('b', { class: signClass(rel) }, fSignedPp(rel)) : h('b', null, '暂无')),
        bar
      );
    });
    const twenty = indices.filter((i) => isNum(i.return_20d_pct));
    const sub = twenty.length ? '组内 20 日：' + twenty.map((i) => (i.index || i.index_code) + ' ' + fSignedPct(i.return_20d_pct)).join('、') : null;
    return h('div', { class: 'lt-style-card' }, head, rows, sub ? h('p', { class: 'lt-style-sub' }, sub) : null);
  });
  return h('div', { class: 'lt-subblock' },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '风格相对强弱 ', chip('价格口径', 'muted')),
      h('span', { class: 'lt-submeta' }, '基准：' + (bench.index_name || '上证综指') + '（' + (bench.index_code || '000001') + '） · 窗口 ' + windows.join(' / ') + ' 个交易日 · 以数据截止日为终点')
    ),
    h('div', { class: 'lt-style-grid' }, cards),
    h('div', { class: 'lt-notes' },
      h('p', null, '相对强弱 = 风格组等权收益 − 上证综指收益（单位：pp）；组收益为组内可得指数区间收益的等权平均。'),
      h('p', null, '本模块只使用指数收盘价，不是资金流强弱，也不代表任何配置倾向；窗口截至数据截止日，不按周五重采样，按周度频率查看即可。')
    )
  );
}

function buildSummaryText(data) {
  const lines = [];
  const funds = Array.isArray(data.funds) ? data.funds : [];
  const cfg = data.config || {};
  const policy = cfg.policy || {};
  const rules = Array.isArray(data.discipline) ? data.discipline : [];
  lines.push('长期持有参考台 · 数据摘要');
  lines.push('数据截至 ' + (data.as_of || '—') + '；生成时间 ' + fDateTime(data.generated_at) + '；内容按接口数据自动拼装，不含操作提示。');
  const weightMode = cfg.weight_mode || (funds[0] && funds[0].weight_basis) || null;
  const degraded = funds.filter((f) => f && f.status === 'degraded').length;
  const unsupported = funds.filter((f) => f && f.status === 'unsupported').length;
  let l1 = '一、配置：共 ' + funds.length + ' 只基金；权重口径：' + (weightMode === 'equal_default' ? '未配置 weight，按等权展示' : weightMode === 'explicit' ? '显式 weight，按相对值归一化' : '未返回') + '。';
  if (degraded) l1 += '已降级 ' + degraded + ' 只；';
  if (unsupported) l1 += '不纳入统计 ' + unsupported + ' 只；';
  lines.push(l1.replace(/；$/, '。'));
  const exp = data.exposure;
  if (exp) {
    const byIndex = Array.isArray(exp.by_index) ? exp.by_index : [];
    const sorted = byIndex.slice().sort((a, b) => (Number(b.weight_pct) || 0) - (Number(a.weight_pct) || 0));
    const top3 = sorted.slice(0, 3).map((x) => (x.index || x.index_code) + ' ' + (isNum(x.weight_pct) ? x.weight_pct.toFixed(1) + '%' : '—'));
    let l2 = '二、指数暴露：' + (top3.length ? '前三大 ' + top3.join('、') + '；' : '暂无可解析指数；');
    if (isNum(exp.duplicate_exposure_pct)) l2 += '同指数重复暴露合计 ' + exp.duplicate_exposure_pct.toFixed(1) + '%';
    const dups = Array.isArray(exp.duplicates) ? exp.duplicates : [];
    if (dups.length) l2 += '（' + dups.map((d) => (d.fund_count ?? (Array.isArray(d.funds) ? d.funds.length : 0)) + ' 只同跟踪' + (d.index || d.index_code || '同一指数')).join('；') + '）';
    l2 += '；';
    if (exp.concentration && typeof exp.concentration === 'object') {
      const c = exp.concentration;
      l2 += '指数 HHI ' + (isNum(c.index_hhi) ? c.index_hhi.toFixed(3) : '—') + '，有效指数数 ' + (isNum(c.effective_n) ? c.effective_n.toFixed(2) : '—') + (c.status === 'partial' ? '（部分覆盖）' : '') + '；';
    }
    if (isNum(exp.unresolved_weight_pct) && exp.unresolved_weight_pct > 0.0001) l2 += '未识别或不纳入统计权重 ' + exp.unresolved_weight_pct.toFixed(1) + '%；';
    lines.push(l2.replace(/；$/, '。'));
  }
  const vals = Array.isArray(data.valuation) ? data.valuation : [];
  if (vals.length) {
    const parts = vals.map((v) => {
      if (!v) return '';
      const pe = isNum(v.pe_ttm) ? v.pe_ttm : null;
      const pb = isNum(v.pb) ? v.pb : null;
      const dy = isNum(v.dividend_yield_pct) ? v.dividend_yield_pct : null;
      const erp = isNum(v.erp_pct) ? v.erp_pct : null;
      if (pe === null && pb === null && dy === null) return (v.index || v.index_code) + ' 暂无估值';
      const bits = [];
      if (pe !== null) bits.push('PE ' + fixed(pe, 2) + ' 倍（近 10 年分位 ' + (isNum(v.pe_percentile_pct) ? v.pe_percentile_pct.toFixed(1) + '%' : '暂无') + '）');
      if (pb !== null) bits.push('PB ' + fixed(pb, 2) + ' 倍（近 10 年分位 ' + (isNum(v.pb_percentile_pct) ? v.pb_percentile_pct.toFixed(1) + '%' : '暂无') + '）');
      if (dy !== null) bits.push('股息率 ' + fixed(dy, 2) + '%');
      if (erp !== null) bits.push('ERP ' + fixed(erp, 2) + ' pp（近 10 年分位 ' + (isNum(v.erp_percentile_pct) ? v.erp_percentile_pct.toFixed(1) + '%' : '暂无') + '）');
      return (v.index || v.index_code) + '：' + bits.join('，');
    }).filter(Boolean);
    lines.push('三、估值（截至 ' + ((data.meta && data.meta.valuation_as_of) || data.as_of || '—') + '）：' + parts.join('；') + '。');
  } else {
    lines.push('三、估值：暂无估值数据。');
  }
  const risk = data.risk;
  if (risk && typeof risk === 'object') {
    const bits = [];
    const p = risk.portfolio_proxy;
    if (p && isNum(p.drawdown_1y_pct)) {
      bits.push('组合指数代理距 1 年高点回撤 ' + fixed(p.drawdown_1y_pct, 2) + '%' + (p.drawdown_1y_peak_date ? '（高点 ' + p.drawdown_1y_peak_date + '）' : '') + '，全样本最大回撤 ' + (isNum(p.max_drawdown_pct) ? fixed(p.max_drawdown_pct, 2) + '%' : '—') + '，200 日均线偏离 ' + (isNum(p.ma200_deviation_pct) ? fixed(p.ma200_deviation_pct, 2) + '%' : '—') + '（非真实账户收益）');
    } else {
      bits.push('组合指数代理暂无');
    }
    const idxs = (Array.isArray(risk.indices) ? risk.indices : []).filter((x) => x && isNum(x.drawdown_1y_pct));
    if (idxs.length) {
      const deepest = idxs.slice().sort((a, b) => a.drawdown_1y_pct - b.drawdown_1y_pct)[0];
      bits.push('已解析指数中距 1 年高点回撤最深：' + (deepest.index || deepest.index_code) + ' ' + fixed(deepest.drawdown_1y_pct, 2) + '%' + (deepest.drawdown_1y_peak_date ? '（高点 ' + deepest.drawdown_1y_peak_date + '）' : ''));
    }
    lines.push('四、回撤与位置：' + bits.join('；') + '。');
  }
  const flows = data.flows;
  if (flows && typeof flows === 'object') {
    const sample = flows.sample || {};
    let styleTail = '';
    const ss = flows.style_strength;
    if (ss && Array.isArray(ss.groups)) {
      const ranked = ss.groups.filter((g) => isNum(g.rank_20d) && isNum(g.relative_20d_pp)).sort((a, b) => a.rank_20d - b.rank_20d);
      if (ranked.length) styleTail = '20 日风格相对强弱（价格口径，相对 ' + ((ss.benchmark && ss.benchmark.index_name) || '上证综指') + '）：' + ranked.map((g) => g.style + ' ' + fSignedPp(g.relative_20d_pp)).join('、') + '；';
    }
    const summarizeFlowCum = (cum, prefix) => {
      const c5 = cum && cum['5d'];
      const c20 = cum && cum['20d'];
      let t = '';
      if (c5 && c5.status === 'ok' && isNum(c5.net_flow_yi)) t += prefix + '5 日累计净申赎估算 ' + fSignedYi(c5.net_flow_yi) + '（' + (c5.window_start || '—') + ' 至 ' + (c5.window_end || '—') + '）；';
      else t += prefix + '5 日累计：' + flowReason(c5 && c5.status, '暂无数据') + (c5 && isNum(c5.covered_days) && isNum(c5.required_days) ? '（' + c5.covered_days + '/' + c5.required_days + ' 日）' : '') + '；';
      if (c20 && c20.status === 'ok' && isNum(c20.net_flow_yi)) t += prefix + '20 日累计 ' + fSignedYi(c20.net_flow_yi) + '；';
      else t += prefix + '20 日累计：' + flowReason(c20 && c20.status, '暂无数据') + (c20 && isNum(c20.covered_days) && isNum(c20.required_days) ? '（' + c20.covered_days + '/' + c20.required_days + ' 个单日）' : '') + '，不以已有天数合计代替；';
      return t;
    };
    let l5 = '五、阶段资金面（周度参考）：';
    const ep = flows.etf_proxy && typeof flows.etf_proxy === 'object' ? flows.etf_proxy : null;
    if (ep) {
      const eps = ep.sample || {};
      const epc = ep.coverage || {};
      l5 += '【场内 ETF 指数代理口径，非场外基金真实申赎、非你的账户收益】';
      if (ep.status === 'unavailable') {
        l5 += '暂无场内 ETF 指数代理数据（status=unavailable）；';
      } else {
        l5 += 'status=' + (ep.status || '—') + '，代理 ETF ' + (ep.etf_count ?? '—') + ' 只，覆盖指数 ' + (epc.indices_ok ?? '—') + '/' + (epc.tracked_indices ?? '—') + '；';
        l5 += summarizeFlowCum(ep.cumulative, '代理口径');
        const pst = ep.net_subscription_streak;
        if (pst && pst.status === 'ok' && isNum(pst.days)) l5 += pst.days > 0 ? '代理口径连续净申购 ' + pst.days + ' 天（' + (pst.from_date || '—') + ' 至 ' + (pst.to_date || '—') + '）；' : '代理口径最新完整单日未出现连续净申购（' + (pst.to_date || '—') + '）；';
        else l5 += '代理口径连续净申购：' + flowReason(pst && pst.status, '暂无数据') + '；';
        const pb = ep.breadth;
        if (pb && pb.status === 'ok' && isNum(pb.breadth_pct)) {
          l5 += '代理口径净申购广度 ' + (pb.net_subscribe_funds ?? '—') + '/' + (pb.valid_funds ?? '—') + '（' + pb.breadth_pct.toFixed(1) + '%）';
          if (isNum(pb.net_subscribe_indices) && isNum(pb.valid_indices)) l5 += '、指数层面 ' + pb.net_subscribe_indices + '/' + pb.valid_indices;
          l5 += '；';
        } else {
          l5 += '代理口径净申购广度：' + flowReason(pb && pb.status, '暂无数据') + '；';
        }
        const ptp = ep.topup;
        if (ptp) l5 += '代理口径托底日观察 ' + (isNum(ptp.sample_count) ? ptp.sample_count : 0) + ' 天（阈值 ' + (isNum(ptp.threshold_yi) ? ptp.threshold_yi.toFixed(2) : '—') + ' 亿元，仅观察标签、不构成机构行为确认）；';
        l5 += '代理样本 ' + (eps.start || '—') + ' 至 ' + (eps.end || '—') + '（' + (eps.snapshot_dates ?? '—') + ' 个快照日、' + (eps.valid_single_day_days ?? '—') + ' 个有效单日区间' + (eps.short_sample ? '，短样本' : '') + '）；';
      }
      const cov = flows.coverage || {};
      const missing = Array.isArray(cov.missing) ? cov.missing : [];
      l5 += '【直接口径（配置基金，次级对照）】份额覆盖 ' + (cov.with_share_series ?? '—') + '/' + (cov.configured ?? '—') + ' 只' + (missing.length ? '，缺 ' + missing.length + ' 只（' + missing.join('、') + '）' : '') + '；';
      l5 += summarizeFlowCum(flows.cumulative, '直接口径');
      l5 += '直接口径合计不完整时不显示数值，不以 0 代替；';
    } else {
      l5 += '份额样本 ' + (sample.start || '—') + ' 至 ' + (sample.end || '—') + '，' + (sample.snapshot_dates ?? '—') + ' 个快照日、' + (sample.valid_single_day_days ?? '—') + ' 个相邻单日区间';
      if (sample.short_sample) l5 += '（短样本）';
      l5 += '。';
      l5 += summarizeFlowCum(flows.cumulative, '');
      const st = flows.net_subscription_streak;
      if (st && st.status === 'ok' && isNum(st.days)) l5 += st.days > 0 ? '连续净申购 ' + st.days + ' 天（' + (st.from_date || '—') + ' 至 ' + (st.to_date || '—') + '）；' : '最新完整单日未出现连续净申购；';
      else l5 += '连续净申购：' + flowReason(st && st.status, '暂无数据') + '；';
      const b = flows.breadth;
      if (b && b.status === 'ok' && isNum(b.breadth_pct)) l5 += '最新单日净申购广度 ' + (b.net_subscribe_funds ?? '—') + '/' + (b.valid_funds ?? '—') + '（' + b.breadth_pct.toFixed(1) + '%）；';
      else l5 += '净申购广度：' + flowReason(b && b.status, '暂无数据') + '；';
      const tp = flows.topup;
      if (tp) l5 += '托底日观察标签 ' + (isNum(tp.sample_count) ? tp.sample_count : 0) + ' 天（阈值 ' + (isNum(tp.threshold_yi) ? tp.threshold_yi.toFixed(2) : '—') + ' 亿元，仅观察标签）；';
    }
    l5 += styleTail;
    lines.push(l5.replace(/；$/, '。'));
  }
  if (policy.configured) {
    const hitDev = rules.filter((r) => r && r.kind === 'deviation' && r.status === 'triggered').length;
    const hitDd = rules.filter((r) => r && r.kind === 'drawdown_review' && r.status === 'triggered').length;
    const okN = rules.filter((r) => r && r.status === 'ok').length;
    const other = rules.filter((r) => r && r.status !== 'triggered' && r.status !== 'ok').length;
    let l6 = '六、用户自设规则：偏离容忍度 ' + (isNum(policy.deviation_pp) ? policy.deviation_pp.toFixed(1) + ' pp' : '未设置') + '，回撤复核阈值 ' + (isNum(policy.drawdown_review_pct) ? policy.drawdown_review_pct.toFixed(1) + '%' : '未设置') + '。';
    if (rules.length) l6 += '本次触及：再平衡偏离 ' + hitDev + ' 项、回撤复核 ' + hitDd + ' 项；未触及 ' + okN + ' 项；未评估或未配置 ' + other + ' 项。以上仅为事实读数与用户自设规则状态，触及仅表示条件成立。';
    else l6 += '当前没有可评估的规则项。';
    lines.push(l6);
  } else {
    lines.push('六、用户自设规则：未配置 policy，当前仅展示事实读数，不做任何规则判定。');
  }
  lines.push('说明：仅信息参考，不构成投资建议；指数/份额数据为代理口径，非真实账户收益；净申赎为份额变动 × 收盘价的估算，非官方申赎确认。');
  return lines.join('\n');
}

async function copySummary() {
  const text = state.summaryText || '';
  const msg = $('copyMsg');
  if (!msg) return;
  if (!text) {
    msg.textContent = '暂无可复制的摘要';
    msg.className = 'lt-copy-msg is-err';
    return;
  }
  let ok = false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      ok = true;
    }
  } catch (e) {
    ok = false;
  }
  if (!ok) {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      ta.style.top = '0';
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand('copy');
      ta.remove();
    } catch (e) {
      ok = false;
    }
  }
  if (ok) {
    msg.textContent = '已复制到剪贴板';
    msg.className = 'lt-copy-msg is-ok';
  } else {
    msg.textContent = '复制失败，请手动选中上方摘要文本复制';
    msg.className = 'lt-copy-msg is-err';
  }
}

function buildStreakKpi(st, leadLabel) {
  const s = st || {};
  const label = leadLabel || '连续净申购';
  if (s.status === 'ok' && isNum(s.days)) {
    const sub = s.days > 0
      ? (s.from_date || '—') + ' 至 ' + (s.to_date || '—') + ' · 连续完整单日净申购估算为正'
      : '最新完整单日未出现净申购' + (s.to_date ? '（' + s.to_date + '）' : '');
    return h('div', { class: 'lt-kpi' },
      h('div', { class: 'lt-kpi-k' }, label),
      h('div', { class: 'lt-kpi-v' + (s.days > 0 ? ' is-pos' : '') }, s.days + ' 天'),
      h('div', { class: 'lt-kpi-s' }, sub)
    );
  }
  const reason = s.status === 'stale' ? '份额源未日更' : s.status === 'unavailable' ? '暂无有效单日' : flowReason(s.status, '暂无数据');
  return h('div', { class: 'lt-kpi' },
    h('div', { class: 'lt-kpi-k' }, label),
    h('div', { class: 'lt-kpi-v is-na' }, reason),
    h('div', { class: 'lt-kpi-s' }, '连续天数需最新完整单日估算有效，缺失日不跳过')
  );
}

function buildBreadthKpi(br, opts) {
  const b = br || {};
  const o = opts || {};
  if (b.status === 'ok' && isNum(b.breadth_pct) && isNum(b.valid_funds)) {
    const subs = [(b.trade_date || '—') + ' · ' + (b.basis === 'proxy_etfs' ? '代理 ETF 份额增加只数 / 有效代理 ETF 数' : '份额增加的基金只数 / 有效覆盖基金数')];
    if (isNum(b.net_subscribe_indices) && isNum(b.valid_indices)) subs.push('指数层面 ' + b.net_subscribe_indices + '/' + b.valid_indices);
    return h('div', { class: 'lt-kpi' },
      h('div', { class: 'lt-kpi-k' }, o.label || '净申购广度'),
      h('div', { class: 'lt-kpi-v' }, (b.net_subscribe_funds ?? '—') + '/' + b.valid_funds + ' · ' + b.breadth_pct.toFixed(1) + '%'),
      h('div', { class: 'lt-kpi-s' }, subs.join(' · '))
    );
  }
  const reason = b.status === 'stale' ? '份额源未日更' : flowReason(b.status, '暂无数据');
  return h('div', { class: 'lt-kpi' },
    h('div', { class: 'lt-kpi-k' }, o.label || '净申购广度'),
    h('div', { class: 'lt-kpi-v is-na' }, reason),
    h('div', { class: 'lt-kpi-s' }, '最新完整单日有效后给出，缺失不计为 0')
  );
}

function buildTopupKpi(tp, opts) {
  const t = tp || {};
  const o = opts || {};
  const count = isNum(t.sample_count) ? t.sample_count : Array.isArray(t.days) ? t.days.length : null;
  const threshold = isNum(t.threshold_yi) ? t.threshold_yi.toFixed(2) + ' 亿元' : '阈值未返回';
  let sub;
  if (o.proxy) sub = count === 0 ? '暂无有效完整单日，不计托底日 · 阈值 ' + threshold : '代理 ETF 合计单日估算超过阈值 ' + threshold + ' · 仅完整单日';
  else sub = count === 0 ? '暂无有效完整单日，不计托底日 · 阈值 ' + threshold : '单日估算超过阈值 ' + threshold + ' · 仅完整单日';
  return h('div', { class: 'lt-kpi' },
    h('div', { class: 'lt-kpi-k' }, o.label || '托底日观察', ' ', chip('观察标签', 'muted')),
    h('div', { class: 'lt-kpi-v' }, count !== null ? count + ' 天' : '—'),
    h('div', { class: 'lt-kpi-s' }, sub)
  );
}

function buildBridged(bridged, title, note) {
  const list = Array.isArray(bridged) ? bridged : [];
  if (!list.length) return null;
  return h('div', { class: 'lt-bridged' },
    h('h4', null, title || '跨期累计差额（非单日，单独列示）'),
    h('ul', null, list.map((b) => h('li', null,
      (b.from_date || '—') + ' → ' + (b.trade_date || '—') + ' · 跨 ' + (b.span_days ?? '—') + ' 个交易日 · ',
      h('b', null, fSignedYi(b.net_flow_yi) || '—'),
      ' · 覆盖 ' + (b.covered_funds ?? '—') + '/' + (b.total_funds ?? '—') + ' 只',
      b.note ? ' · ' + b.note : ''
    ))),
    h('p', null, note || '跨期差额只作展示，不计入单日柱、5/20 日累计、连续净申购天数与托底日判定。')
  );
}

function flowSampleParts(sample) {
  const s = sample || {};
  const required20 = isNum(s.required_for_20d) ? s.required_for_20d : 20;
  const short = s.short_sample === true || (isNum(s.valid_single_day_days) && s.valid_single_day_days < required20);
  return { s, required20, short };
}

function buildSampleStrip(sample) {
  const p = flowSampleParts(sample);
  const s = p.s;
  return h('div', { class: 'lt-sample-strip' },
    h('span', null, '样本区间 ', h('b', null, (s.start || '—') + ' 至 ' + (s.end || '—'))),
    h('span', null, '快照日 ', h('b', null, String(s.snapshot_dates ?? '—') + ' 个')),
    h('span', null, '相邻单日区间 ', h('b', null, String(s.valid_single_day_days ?? '—') + ' 个')),
    h('span', null, '20 日累计需 ', h('b', null, String(p.required20) + ' 个单日')),
    h('span', null, '口径 ', h('b', null, '份额变动 × 收盘价估算（未扣费用，折溢价未计）'))
  );
}

function buildTrustLines(trust, scopeLabel) {
  const nodes = [];
  if (!trust || !trust.markets) return nodes;
  const lab = (s) => (s === 'ok' ? '正常' : s === 'stale' ? '未日更' : '未知');
  const pair = Array.isArray(trust.latest_pair) && trust.latest_pair.length === 2 ? ' · 最新区间 ' + trust.latest_pair[0] + ' → ' + trust.latest_pair[1] : '';
  nodes.push(h('div', { class: 'lt-sample-strip' }, h('span', null, '份额可信度（同一市场 ≥70% 标的份额未变则判为未日更）：沪市 ', h('b', null, lab(trust.markets.sh)), ' · 深市 ', h('b', null, lab(trust.markets.sz)), pair, scopeLabel ? ' · ' + scopeLabel : '')));
  if (trust.markets.sh === 'stale' || trust.markets.sz === 'stale') {
    nodes.push(h('div', { class: 'lt-alert lt-alert-warn', role: 'note' },
      h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, '!'),
      h('div', { class: 'lt-alert-body' }, h('strong', null, '份额源未日更'), '对应市场的份额未按日更新，相关单日估算与累计不显示数字，也不会当作 0。')
    ));
  }
  return nodes;
}

function buildDirectCoverageNodes(flows) {
  const cov = flows.coverage;
  if (!cov || typeof cov !== 'object') return [];
  const missing = Array.isArray(cov.missing) ? cov.missing : [];
  if (missing.length) {
    const covText = '份额覆盖：含份额序列 ' + (cov.with_share_series ?? '—') + '/' + (cov.configured ?? '—') + ' 只，含最新区间 ' + (cov.with_latest_interval ?? '—') + ' 只；缺份额 ' + missing.length + ' 只：' + missing.join('、');
    return [h('div', { class: 'lt-inline-warn' }, covText + '。缺份额的基金（场外基金通常无本地场内份额与收盘价序列）不计入净申赎合计，当日合计标记为不完整，不使用其他 ETF 补缺口，也不以 0 代替。')];
  }
  return [h('div', { class: 'lt-sample-strip' }, h('span', null, '份额覆盖：含份额序列 ' + (cov.with_share_series ?? '—') + '/' + (cov.configured ?? '—') + ' 只，含最新区间 ' + (cov.with_latest_interval ?? '—') + ' 只；无缺失'))];
}

function buildDirectDetailNodes(data, flows) {
  const nodes = [];
  const sample = flows.sample || (data.meta && data.meta.share_sample) || {};
  const sp = flowSampleParts(sample);
  const notice = sample.notice || ('份额快照样本仅自 ' + (sample.start || '—') + ' 至 ' + (sample.end || '—') + '（' + (sample.snapshot_dates ?? '—') + ' 个快照日、' + (sample.valid_single_day_days ?? '—') + ' 个相邻单日区间）；净申赎为份额变动×收盘价估算，非官方申赎确认。');
  nodes.push(h('div', { class: 'lt-alert ' + (sp.short ? 'lt-alert-warn' : 'lt-alert-neutral'), role: 'note' },
    h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, sp.short ? '!' : 'i'),
    h('div', { class: 'lt-alert-body' },
      h('strong', null, sp.short ? '直接口径样本提示：20 日累计样本不足（已有 ' + (sample.valid_single_day_days ?? '—') + '/' + sp.required20 + ' 个相邻单日区间）' : '直接口径样本范围'),
      notice
    )
  ));
  nodes.push(buildSampleStrip(sample));
  nodes.push(...buildDirectCoverageNodes(flows));
  nodes.push(...buildTrustLines(flows.trust, '配置基金'));
  const cum = flows.cumulative || {};
  nodes.push(h('div', { class: 'lt-kpi-grid' },
    cumulativeKpi('5 日累计净申赎', cum['5d'], 5),
    cumulativeKpi('20 日累计净申赎', cum['20d'], 20),
    buildStreakKpi(flows.net_subscription_streak, '连续净申购'),
    buildBreadthKpi(flows.breadth, { label: '净申购广度' }),
    buildTopupKpi(flows.topup, {})
  ));
  nodes.push(buildFlowChart(flows));
  const tp = flows.topup || {};
  nodes.push(h('div', { class: 'lt-notes' },
    h('p', null, '「托底日」沿用主看板叫法，仅表示配置基金单日有效净申购估算额超过阈值 ' + (isNum(tp.threshold_yi) ? tp.threshold_yi.toFixed(2) : '—') + ' 亿元，不代表任何机构行为、托底资金或未来走势的确认；因统计范围限定为配置基金，同一天结果可能与盘中看板的托底信号不同。'),
    h('p', null, '红柱为净申购估算（正），绿柱为净赎回估算（负）；仅 span_days = 1、份额可信且覆盖齐全的单日进入累计、连续天数、广度与托底判定；跨期与缺失日期不画 0 值柱。')
  ));
  const bridged = buildBridged(flows.bridged, '跨期累计差额（非单日，单独列示）');
  if (bridged) nodes.push(bridged);
  const byIndex = Array.isArray(flows.by_index) ? flows.by_index : [];
  if (byIndex.length) {
    const rows = byIndex.map((x) => {
      const latest = isNum(x.latest_net_flow_yi) ? h('b', { class: signClass(x.latest_net_flow_yi) }, fSignedYi(x.latest_net_flow_yi)) : h('span', { class: 'lt-submeta' }, flowReason(x.status || x.cumulative_5d_status, '—'));
      const five = isNum(x.net_flow_5d_yi) ? h('b', { class: signClass(x.net_flow_5d_yi) }, fSignedYi(x.net_flow_5d_yi)) : h('span', { class: 'lt-submeta' }, flowReason(x.cumulative_5d_status, '样本不足'));
      return h('tr', null,
        h('td', { class: 'nowrap' }, x.index || x.index_code || '—', h('span', { class: 'lt-sub' }, (x.index_code || '') + (Array.isArray(x.fund_codes) && x.fund_codes.length ? ' · ' + x.fund_codes.join('、') : ''))),
        h('td', { class: 'num' }, latest, h('span', { class: 'lt-sub' }, isNum(x.latest_net_flow_yi) ? x.latest_trade_date || '—' : flowReason(x.status, '暂无有效单日'))),
        h('td', { class: 'num' }, five, h('span', { class: 'lt-sub' }, x.cumulative_5d_status === 'ok' ? '连续 5 个完整单日' : flowReason(x.cumulative_5d_status, '样本不足')))
      );
    });
    nodes.push(h('div', { class: 'lt-subblock' },
      h('div', { class: 'lt-subhead' }, h('h3', null, '按指数净申赎（配置基金）'), h('span', { class: 'lt-submeta' }, '同一指数下多只配置基金合并；5 日累计仅在该指数覆盖基金连续 5 个完整单日齐全时给出')),
      h('div', { class: 'lt-table-wrap' }, h('table', { class: 'lt-table' },
        h('caption', { class: 'lt-sr' }, '按指数净申赎：最新单日与 5 日累计'),
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, '指数'), h('th', { scope: 'col', class: 'num' }, '最新单日净申赎（亿元）'), h('th', { scope: 'col', class: 'num' }, '5 日累计净申赎（亿元）'))),
        h('tbody', null, rows)
      ))
    ));
  }
  nodes.push(h('div', { class: 'lt-notes' },
    h('p', null, '净申赎估算 =（本日份额 − 上一快照份额）× 本日收盘价；收盘价用于近似净值，未扣费用，折溢价未计；这是估算值，不是基金公司公布的申赎数据或官方资金流。'),
    h('p', null, '5 / 20 日累计只累加完整的相邻单日估算：最近 N 个交易日每一天都齐全才给出数值，否则显示「样本不足 n/N 日」，不用已有天数合计代替。连续净申购要求从最新完整单日向前逐日为正值，遇到非正值、缺口或无效日即停止。'),
    h('p', null, '份额样本当前仅覆盖 ' + (sample.start || '—') + ' 至 ' + (sample.end || '—') + '，属早期读数；本区块按周度参考使用，不构成统计显著性结论。')
  ));
  return nodes;
}

function buildDirectPrimary(data, flows) {
  return h('div', { class: 'lt-direct is-primary' },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '直接口径：配置基金（configured_funds） ', chip('主口径', 'accent')),
      h('span', { class: 'lt-submeta' }, '直接统计配置基金自身的份额数据；与场内 ETF 指数代理口径相互独立')
    ),
    buildDirectDetailNodes(data, flows)
  );
}

function buildDirectSecondary(data, flows) {
  const cov = flows.coverage || {};
  const missing = Array.isArray(cov.missing) ? cov.missing : [];
  let explain;
  if (missing.length) {
    explain = '份额覆盖 ' + (cov.with_share_series ?? '—') + '/' + (cov.configured ?? '—') + ' 只，缺 ' + missing.length + ' 只：' + missing.join('、') + '。场外基金通常没有本地场内份额与收盘价序列，因此直接口径单日合计不完整、不显示数值（不以 0 代替），5/20 日累计样本不足，连续净申购与广度暂无有效单日。上方「场内 ETF 指数代理口径」为独立参考，不是这些基金的真实申赎。';
  } else {
    explain = '直接口径当日合计不完整或无有效单日样本（份额覆盖 ' + (cov.with_share_series ?? '—') + '/' + (cov.configured ?? '—') + ' 只）。不完整合计不进入累计与托底判定，不以 0 代替；上方「场内 ETF 指数代理口径」为独立参考。';
  }
  return h('div', { class: 'lt-direct is-secondary' },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '直接口径：配置基金（configured_funds） ', chip('次级对照 · 合计不完整', 'muted')),
      h('span', { class: 'lt-submeta' }, '仅说明配置基金自身的份额覆盖；场外基金无日度份额时如实为空，不使用代理数据填充')
    ),
    h('div', { class: 'lt-alert lt-alert-neutral', role: 'note' },
      h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, 'i'),
      h('div', { class: 'lt-alert-body' }, h('strong', null, '直接口径覆盖缺口说明'), explain)
    ),
    h('details', { class: 'lt-details lt-direct-details' },
      h('summary', null, '查看直接口径明细（样本提示 / 5 日与 20 日累计 / 日度柱 / 跨期差额 / 按指数）'),
      h('div', { class: 'lt-direct-details-body' }, buildDirectDetailNodes(data, flows))
    )
  );
}

function proxyStatusText(status, kind) {
  if (kind === 'index') {
    if (status === 'ok') return '覆盖完整';
    if (status === 'partial') return '部分覆盖';
    if (status === 'unavailable') return '无数据';
    if (status === 'stale') return '份额源未日更';
    return String(status || '—');
  }
  if (status === 'ok') return '代理可用';
  if (status === 'partial') return '部分覆盖 · 合计不完整';
  if (status === 'unavailable') return '暂无代理数据';
  if (status === 'stale') return '份额源未日更';
  return String(status || '不可用');
}

function proxyStatusTone(status) {
  return status === 'ok' ? 'accent' : status === 'partial' || status === 'stale' ? 'warn' : 'off';
}

function poolLabel(pool) {
  if (pool === 'core') return '核心池';
  if (pool === 'watch_only') return '观察池';
  if (pool === 'none') return '无代理 ETF';
  return pool || '—';
}

function etfShareStatusText(s) {
  if (s === 'ok') return '份额足够';
  if (s === 'insufficient_history') return '历史不足';
  if (s === 'missing') return '缺份额';
  return s || '';
}

function buildEtfList(etfs, etfCodes) {
  const arr = Array.isArray(etfs) && etfs.length ? etfs : (Array.isArray(etfCodes) ? etfCodes.map((code) => ({ code })) : []);
  if (!arr.length) return h('span', { class: 'lt-submeta' }, '无');
  return h('div', { class: 'lt-etf-list' }, arr.map((e) => {
    const isOk = !e.status || e.status === 'ok';
    const bits = [];
    if (isNum(e.share_rows)) bits.push(e.share_rows + ' 行');
    if (e.status && e.status !== 'ok') bits.push(etfShareStatusText(e.status));
    return h('span', { class: 'lt-etf-item' + (isOk ? '' : ' is-missing'), title: (e.name || '') + ' · ' + (e.status || 'ok') },
      h('span', { class: 'lt-etf-code' }, e.code || '—'),
      e.name ? h('span', { class: 'lt-etf-name' }, e.name) : null,
      bits.length ? h('span', { class: 'lt-etf-rows' }, bits.join(' · ')) : null
    );
  }));
}

function buildEtfProxyBlock(proxy, data, primary) {
  const label = proxy.label || '场内 ETF 指数代理口径';
  const notice = proxy.notice || '场内 ETF 份额代理：仅反映你持有基金所跟踪指数的场内 ETF 份额变化，不代表你持有的场外基金真实申赎，也不是你的账户收益或交易确认。';
  const basis = proxy.basis || '按你持有基金跟踪的指数（含主动基金手动指定的参考指数），用本地监测池中跟踪该指数的场内 ETF 的真实份额变化×当日收盘估算净申赎；优先核心池（grp=core），该指数没有核心池标的时用观察池全部；每只 ETF 只计一次。';
  const status = proxy.status || 'unavailable';
  const asOf = proxy.as_of || data.as_of || '—';
  const cov = proxy.coverage || {};
  const indices = Array.isArray(proxy.indices) ? proxy.indices : [];
  const etfCodes = Array.isArray(proxy.etf_codes) ? proxy.etf_codes : [];
  const p = flowSampleParts(proxy.sample || {});
  const ps = p.s;
  const nodes = [];
  nodes.push(h('div', { class: 'lt-subhead' },
    h('h3', null, label + ' ', chip(primary ? '主要参考 · 代理口径' : '附加代理口径', primary ? 'accent' : 'muted'), ' ', h('span', { class: 'lt-chip lt-chip-' + proxyStatusTone(status) }, proxyStatusText(status, 'proxy'))),
    h('span', { class: 'lt-submeta' }, '数据截至 ' + asOf + ' · 代理 ETF ' + (proxy.etf_count ?? etfCodes.length) + ' 只 · 跟踪指数 ' + (isNum(cov.tracked_indices) ? cov.tracked_indices : indices.length) + ' 个 · 独立口径，不与直接口径合计混加')
  ));
  nodes.push(h('div', { class: 'lt-alert lt-alert-proxy', role: 'note' },
    h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, '代'),
    h('div', { class: 'lt-alert-body' },
      h('strong', null, label + '（代理数据，非真实申赎）'),
      h('div', null, notice),
      h('div', { class: 'lt-proxy-basis' }, '口径说明：' + basis),
      proxy.valuation_label ? h('div', { class: 'lt-proxy-valuation' }, '估值口径：' + proxy.valuation_label) : null
    )
  ));
  const skipCodes = ['ETF_PROXY_CALIBER', 'ETF_PROXY_SAMPLE_SHORT'];
  const proxyWarnMsgs = [];
  for (const w of Array.isArray(proxy.warnings) ? proxy.warnings : []) {
    if (!w) continue;
    if (typeof w === 'object' && skipCodes.includes(w.code)) continue;
    const t = warningText(w);
    if (t && !proxyWarnMsgs.includes(t)) proxyWarnMsgs.push(t);
  }
  if (status === 'unavailable' || !indices.length) {
    nodes.push(h('div', { class: 'lt-nodata' }, '暂无场内 ETF 指数代理数据',
      h('span', { class: 'lt-nodata-sub' }, (proxyWarnMsgs.length ? proxyWarnMsgs.join(' ') + ' ' : '') + '当前没有可代理的跟踪指数或代理 ETF 份额历史（status=unavailable）；不显示 0，也不用个别 ETF 或其他指数代替。直接口径与风格强弱仍照常展示。')
    ));
    return h('div', { class: 'lt-etfproxy' + (primary ? ' is-primary' : '') + ' is-unavailable' }, nodes);
  }
  const covBits = [];
  covBits.push('跟踪指数 ' + (cov.tracked_indices ?? indices.length) + ' 个（覆盖完整 ' + (cov.indices_ok ?? '—') + ' · 部分 ' + (cov.indices_partial ?? '—') + ' · 无数据 ' + (cov.indices_unavailable ?? '—') + '）');
  covBits.push('代理 ETF ' + (cov.proxy_etfs ?? proxy.etf_count ?? etfCodes.length) + ' 只（含份额序列 ' + (cov.with_share_series ?? '—') + ' · 含历史 ' + (cov.with_history ?? '—') + ' · 含最新区间 ' + (cov.with_latest_interval ?? '—') + '）');
  nodes.push(h('div', { class: 'lt-sample-strip' }, covBits.map((t) => h('span', null, t))));
  nodes.push(h('div', { class: 'lt-sample-strip' }, h('span', null, '代理 ETF 集合（' + etfCodes.length + ' 只）：', h('b', null, etfCodes.length ? etfCodes.join('、') : '无'))));
  const cmissing = Array.isArray(cov.missing) ? cov.missing : [];
  const cinsuf = Array.isArray(cov.insufficient_history) ? cov.insufficient_history : [];
  if (cmissing.length || cinsuf.length) {
    nodes.push(h('div', { class: 'lt-inline-warn' },
      '代理覆盖缺口：' + (cmissing.length ? '无份额 ' + cmissing.join('、') : '') + (cmissing.length && cinsuf.length ? '；' : '') + (cinsuf.length ? '历史不足（<2 行）' + cinsuf.join('、') : '') + '。覆盖不全时合计与对应指数不显示数值，不用个别 ETF 冒充完整；代理口径按指数行中覆盖完整的指数仍独立展示。'
    ));
  }
  if (proxyWarnMsgs.length) nodes.push(h('div', { class: 'lt-notes' }, proxyWarnMsgs.map((t) => h('p', null, t))));

  const indexRows = indices.map((ix) => {
    const miss = Array.isArray(ix.missing) ? ix.missing : [];
    const insuf = Array.isArray(ix.insufficient_history) ? ix.insufficient_history : [];
    const gapBits = [];
    if (miss.length) gapBits.push('缺份额：' + miss.join('、'));
    if (insuf.length) gapBits.push('历史不足：' + insuf.join('、'));
    return h('tr', null,
      h('td', { class: 'nowrap' }, h('span', { class: 'lt-strong' }, ix.index || ix.index_code || '—'), h('span', { class: 'lt-sub' }, [ix.index_code, ix.style].filter(Boolean).join(' · '))),
      h('td', { class: 'num' }, isNum(ix.weight_pct) ? ix.weight_pct.toFixed(1) + '%' : '—'),
      h('td', { class: 'nowrap' }, chip(poolLabel(ix.pool), ix.pool === 'core' ? 'muted' : ix.pool === 'none' ? 'off' : 'warn')),
      h('td', { class: 'lt-cellwrap' }, buildEtfList(ix.etfs, ix.etf_codes), gapBits.length ? h('span', { class: 'lt-sub' }, gapBits.join('；')) : null),
      h('td', { class: 'num' }, (ix.covered ?? '—') + '/' + (ix.total ?? '—')),
      h('td', { class: 'nowrap' }, h('span', { class: 'lt-chip lt-chip-' + proxyStatusTone(ix.status) }, proxyStatusText(ix.status, 'index')))
    );
  });
  nodes.push(h('div', { class: 'lt-subblock' },
    h('div', { class: 'lt-subhead' }, h('h3', null, '指数覆盖与代理 ETF'), h('span', { class: 'lt-submeta' }, '每指数优先核心池全部；无核心池标的时用观察池全部；每只 ETF 只计一次')),
    h('div', { class: 'lt-table-wrap' }, h('table', { class: 'lt-table' },
      h('caption', { class: 'lt-sr' }, '场内 ETF 指数代理口径：跟踪指数、暴露权重、代理 ETF 与覆盖状态'),
      h('thead', null, h('tr', null, h('th', { scope: 'col' }, '跟踪指数'), h('th', { scope: 'col', class: 'num' }, '暴露权重'), h('th', { scope: 'col' }, '池'), h('th', { scope: 'col' }, '代理 ETF（代码 · 名称 · 份额行数）'), h('th', { scope: 'col', class: 'num' }, '覆盖'), h('th', { scope: 'col' }, '状态'))),
      h('tbody', null, indexRows)
    ))
  ));

  const pnotice = ps.notice || ('场内 ETF 指数代理口径：份额快照仅自 ' + (ps.start || '—') + ' 至 ' + (ps.end || '—') + '（' + (ps.snapshot_dates ?? '—') + ' 个快照日、' + (ps.valid_single_day_days ?? '—') + ' 个相邻单日区间）；20 日累计样本不足；净申赎为份额变动×收盘价估算，非官方申赎确认；仅反映所跟踪指数的场内 ETF，不代表你持有的场外基金真实申赎。');
  nodes.push(h('div', { class: 'lt-alert ' + (p.short ? 'lt-alert-warn' : 'lt-alert-neutral'), role: 'note' },
    h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, p.short ? '!' : 'i'),
    h('div', { class: 'lt-alert-body' },
      h('strong', null, p.short ? '代理口径样本提示：20 日累计样本不足（已有 ' + (ps.valid_single_day_days ?? '—') + '/' + p.required20 + ' 个相邻单日区间）' : '代理口径样本范围'),
      pnotice
    )
  ));
  nodes.push(buildSampleStrip(ps));
  nodes.push(...buildTrustLines(proxy.trust, '代理 ETF'));

  const pcum = proxy.cumulative || {};
  nodes.push(h('div', { class: 'lt-kpi-grid' },
    cumulativeKpi('代理口径 5 日累计净申赎', pcum['5d'], 5),
    cumulativeKpi('代理口径 20 日累计净申赎', pcum['20d'], 20),
    buildStreakKpi(proxy.net_subscription_streak, '代理口径连续净申购'),
    buildBreadthKpi(proxy.breadth, { label: '代理口径净申购广度' }),
    buildTopupKpi(proxy.topup, { proxy: true, label: '代理口径托底日观察' })
  ));

  nodes.push(buildFlowChart(proxy, {
    title: '代理 ETF 日度净申赎估算（单日柱）',
    meta: '单位：亿元 · 代理 ETF 合计 · 仅完整且份额可信的单日计入代理累计与托底判定',
    ariaLabel: '场内 ETF 指数代理口径：代理 ETF 日度净申赎估算柱状时间线',
    posLabel: '代理 ETF 合计净申购估算（正）',
    negLabel: '代理 ETF 合计净赎回估算（负）',
    topupLabel: '描边 +「托底日」= 代理 ETF 合计单日估算超过阈值',
    tailLegend: '不完整或未日更的日期标为「未计入」，不画 0 值柱'
  }));

  const ptp = proxy.topup || {};
  nodes.push(h('div', { class: 'lt-notes' },
    h('p', null, ptp.note || ('「托底日」仅为观察标签：代理 ETF 合计单日有效净申购估算额超过阈值 ' + (isNum(ptp.threshold_yi) ? ptp.threshold_yi.toFixed(2) : '—') + ' 亿元，不代表任何机构行为确认，也不代表你持有的场外基金真实申赎或账户收益。')),
    h('p', null, '代理合计只对全部代理 ETF 份额与收盘齐全、且所属市场可信的单日给出数值；任一跟踪指数覆盖不全时合计为 partial 或空，不用个别 ETF 代替。按指数行只取决于该指数自己的代理 ETF，互不阻塞。'),
    h('p', null, '红柱为代理 ETF 合计净申购估算（正），绿柱为合计净赎回估算（负）；仅 span_days = 1 的有效单日进入代理累计、连续天数、广度与托底判定；跨期与缺失日期不画 0 值柱。')
  ));

  const pBridged = buildBridged(proxy.bridged, '代理口径跨期累计差额（非单日，单独列示）', '跨期差额只作展示，不计入代理单日柱、5/20 日累计、连续净申购天数与托底日判定。');
  if (pBridged) nodes.push(pBridged);

  const pByIndex = Array.isArray(proxy.by_index) ? proxy.by_index : [];
  if (pByIndex.length) {
    const rows = pByIndex.map((x) => {
      const latest = isNum(x.latest_net_flow_yi) ? h('b', { class: signClass(x.latest_net_flow_yi) }, fSignedYi(x.latest_net_flow_yi)) : h('span', { class: 'lt-submeta' }, proxyStatusText(x.status, 'index'));
      const five = isNum(x.net_flow_5d_yi) ? h('b', { class: signClass(x.net_flow_5d_yi) }, fSignedYi(x.net_flow_5d_yi)) : h('span', { class: 'lt-submeta' }, flowReason(x.cumulative_5d_status, '样本不足'));
      const twenty = isNum(x.net_flow_20d_yi) ? h('b', { class: signClass(x.net_flow_20d_yi) }, fSignedYi(x.net_flow_20d_yi)) : h('span', { class: 'lt-submeta' }, flowReason(x.cumulative_20d_status, '样本不足'));
      const covMeta = '代理 ETF：' + (Array.isArray(x.etf_codes) && x.etf_codes.length ? x.etf_codes.join('、') : '无') + ' · 覆盖 ' + (x.covered ?? '—') + '/' + (x.total ?? '—') + ' · ' + poolLabel(x.pool);
      return h('tr', null,
        h('td', { class: 'nowrap' }, h('span', { class: 'lt-strong' }, x.index || x.index_code || '—'), h('span', { class: 'lt-sub' }, (x.index_code || '') + ' · ' + covMeta)),
        h('td', { class: 'num' }, latest, h('span', { class: 'lt-sub' }, isNum(x.latest_net_flow_yi) ? (x.latest_trade_date || '—') : flowReason(x.status, '暂无有效单日'))),
        h('td', { class: 'num' }, five, h('span', { class: 'lt-sub' }, x.cumulative_5d_status === 'ok' ? '连续 5 个完整单日' : flowReason(x.cumulative_5d_status, '样本不足'))),
        h('td', { class: 'num' }, twenty, h('span', { class: 'lt-sub' }, x.cumulative_20d_status === 'ok' ? '连续 20 个完整单日' : flowReason(x.cumulative_20d_status, '样本不足'))),
        h('td', { class: 'nowrap' }, h('span', { class: 'lt-chip lt-chip-' + proxyStatusTone(x.status) }, proxyStatusText(x.status, 'index')))
      );
    });
    nodes.push(h('div', { class: 'lt-subblock' },
      h('div', { class: 'lt-subhead' }, h('h3', null, '代理口径按指数净申赎'), h('span', { class: 'lt-submeta' }, '每指数只取决于自己的代理 ETF；仅覆盖完整且份额可信时给数值，覆盖不全 / 无数据 / 未日更如实显示状态')),
      h('div', { class: 'lt-table-wrap' }, h('table', { class: 'lt-table' },
        h('caption', { class: 'lt-sr' }, '场内 ETF 指数代理口径按指数净申赎：最新单日、5 日、20 日与状态'),
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, '跟踪指数 / 代理 ETF'), h('th', { scope: 'col', class: 'num' }, '最新单日（亿元）'), h('th', { scope: 'col', class: 'num' }, '5 日累计（亿元）'), h('th', { scope: 'col', class: 'num' }, '20 日累计（亿元）'), h('th', { scope: 'col' }, '状态'))),
        h('tbody', null, rows)
      ))
    ));
  }

  nodes.push(h('div', { class: 'lt-fineprint' },
    h('p', null, '强制口径：' + notice),
    h('p', null, '选样与计算：' + basis),
    h('p', null, '净申赎估算 =（本日代理 ETF 份额 − 上一快照份额）× 本日代理 ETF 收盘价；收盘价近似净值，未扣费用，折溢价未计。代理口径与直接口径相互独立，不合并、不互相覆盖；不代表任何机构行为确认、未来走势、你持有的场外基金真实申赎或你的账户收益。')
  ));
  return h('div', { class: 'lt-etfproxy' + (primary ? ' is-primary' : '') }, nodes);
}

function hasValidDirectDaily(flows) {
  const daily = flows && Array.isArray(flows.daily) ? flows.daily : [];
  return daily.some((d) => d && !(isNum(d.span_days) && d.span_days > 1) && d.complete !== false && d.trusted !== false && isNum(d.net_flow_yi));
}

function renderFlows(data) {
  const flows = data.flows;
  const asOf = (flows && flows.as_of) || data.as_of || '—';
  const proxy = flows && flows.etf_proxy && typeof flows.etf_proxy === 'object' ? flows.etf_proxy : null;
  const directValid = flows ? hasValidDirectDaily(flows) : false;
  const proxyPrimary = !!(proxy && !directValid);
  let metaText = '暂无资金面数据';
  if (flows) metaText = '数据截至 ' + asOf + (proxy ? ' · 场内 ETF 指数代理口径' + (directValid ? ' + 直接口径' : ' + 直接口径（次级）') : ' · 范围：配置基金 · 净申赎为估算');
  setMeta('flowsMeta', metaText);
  if (!flows || typeof flows !== 'object') {
    $('flowsBody').replaceChildren(h('div', { class: 'lt-nodata' }, '暂无阶段资金面数据', h('span', { class: 'lt-nodata-sub' }, '接口未返回 flows，或本地份额与日线数据不可用。')));
    return;
  }
  const nodes = [];
  if (proxyPrimary) {
    nodes.push(buildEtfProxyBlock(proxy, data, true));
    nodes.push(buildDirectSecondary(data, flows));
  } else {
    nodes.push(buildDirectPrimary(data, flows));
    if (proxy) nodes.push(buildEtfProxyBlock(proxy, data, false));
  }
  nodes.push(buildStyleStrength(flows.style_strength));
  state.summaryText = buildSummaryText(data);
  const summaryPre = h('pre', { class: 'lt-summary-text', id: 'summaryText', tabindex: '0', 'aria-label': '按当前数据自动生成的数据摘要' }, state.summaryText);
  nodes.push(h('div', { class: 'lt-summary' },
    h('div', { class: 'lt-summary-head' }, h('h4', null, '数据摘要（按当前数据自动生成）'), h('span', null, '确定性文本 · 仅复述当前读数 · 不含操作提示')),
    summaryPre,
    h('div', { class: 'lt-summary-actions' },
      h('button', { type: 'button', class: 'lt-btn', id: 'copySummaryBtn', 'aria-label': '复制数据摘要文本', on: { click: copySummary } }, '复制摘要'),
      h('span', { class: 'lt-copy-msg', id: 'copyMsg', role: 'status', 'aria-live': 'polite' })
    )
  ));
  nodes.push(h('div', { class: 'lt-fineprint' },
    h('p', null, '资金面读法：直接口径只统计配置基金自身的份额数据；场内 ETF 指数代理口径仅用监测池中跟踪相同指数的场内 ETF 份额变化作代理参考，两者独立列示、不相加。'),
    h('p', null, '净申赎均为份额变动 × 收盘价的估算，收盘价仅近似净值，未扣费用、折溢价未计；不是基金公司公布的申赎数据，也不是任何账户收益。样本较短，仅作周度参考，不构成统计显著性结论。')
  ));
  $('flowsBody').replaceChildren(...nodes);
}


/* discipline */

function deviationStatusText(status) {
  switch (status) {
    case 'triggered': return '超出容忍带';
    case 'ok': return '未超容忍带';
    case 'not_configured': return '未设容忍度';
    case 'not_evaluated': return '未设目标';
    default: return status || '未评估';
  }
}

function drawdownStatusText(status) {
  switch (status) {
    case 'triggered': return '触及复核线';
    case 'ok': return '未触及复核线';
    case 'not_configured': return '未设复核线';
    case 'not_evaluated': return '缺回撤读数';
    default: return status || '未评估';
  }
}

function ruleTone(status) {
  if (status === 'triggered') return 'hit';
  if (status === 'ok') return 'ok';
  return 'off';
}

function buildDeviationRule(r, proxyIndexSet) {
  const tone = ruleTone(r.status);
  const msg = r.message || '';
  const isProxyIndex = !!(proxyIndexSet && proxyIndexSet.has(r.index_code));
  return h('article', { class: 'lt-rule is-' + tone, 'aria-label': '再平衡偏离：' + (r.index || r.index_code || '') + ' ' + deviationStatusText(r.status) },
    h('div', { class: 'lt-rule-head' },
      h('span', { class: 'lt-rule-title' }, r.index || r.index_code || '指数', r.index_code ? h('span', { class: 'lt-code-tag' }, r.index_code) : null, isProxyIndex ? h('span', { class: 'lt-chip lt-chip-warn' }, '参考指数代理口径') : null),
      chip(deviationStatusText(r.status), tone === 'hit' ? 'hit' : tone === 'ok' ? 'ok' : 'off')
    ),
    h('dl', { class: 'lt-rule-facts' },
      h('div', null, h('dt', null, '实际指数暴露'), h('dd', null, isNum(r.actual_pct) ? r.actual_pct.toFixed(1) + '%' : '—')),
      h('div', null, h('dt', null, '自设目标权重'), h('dd', null, isNum(r.target_pct) ? r.target_pct.toFixed(1) + '%' : '未设目标')),
      h('div', null, h('dt', null, '偏离（实际 − 目标）'), h('dd', null, isNum(r.deviation_pp) ? fSignedPp(r.deviation_pp) : '—')),
      h('div', null, h('dt', null, '自设偏离容忍度'), h('dd', null, isNum(r.threshold_pp) ? r.threshold_pp.toFixed(1) + ' pp' : '未设容忍度'))
    ),
    msg ? h('p', { class: 'lt-rule-msg' }, msg) : null
  );
}

function buildDrawdownRule(r, proxyCodeSet, proxyIndexSet) {
  const tone = ruleTone(r.status);
  const isProxy = r.scope === 'portfolio_proxy';
  const title = isProxy ? '组合指数代理' : (r.fund_code || '—') + ' · ' + (r.index || '跟踪指数');
  const isProxyFund = !isProxy && !!(proxyCodeSet && proxyCodeSet.has(r.fund_code));
  const hasProxyContext = !!((proxyCodeSet && proxyCodeSet.size) || (proxyIndexSet && proxyIndexSet.size));
  const tag = isProxy ? '组合指数代理' : isProxyFund ? '参考指数代理' : '基金跟踪指数';
  const msg = r.message || '';
  return h('article', { class: 'lt-rule is-' + tone, 'aria-label': '回撤复核：' + title + ' ' + drawdownStatusText(r.status) },
    h('div', { class: 'lt-rule-head' },
      h('span', { class: 'lt-rule-title' }, title, h('span', { class: 'lt-code-tag' }, tag),
        isProxyFund ? h('span', { class: 'lt-chip lt-chip-warn' }, '参考指数代理口径') : isProxy && hasProxyContext ? h('span', { class: 'lt-chip lt-chip-warn' }, '含参考指数代理') : null
      ),
      chip(drawdownStatusText(r.status), tone === 'hit' ? 'hit' : tone === 'ok' ? 'ok' : 'off')
    ),
    h('dl', { class: 'lt-rule-facts' },
      h('div', null, h('dt', null, '距 1 年高点回撤'), h('dd', null, isNum(r.drawdown_pct) ? fixed(r.drawdown_pct, 2) + '%' : '暂无读数')),
      h('div', null, h('dt', null, '回撤幅度'), h('dd', null, isNum(r.drawdown_pct) ? fixed(Math.abs(r.drawdown_pct), 2) + '%' : '—')),
      h('div', null, h('dt', null, '自设复核阈值'), h('dd', null, isNum(r.threshold_pct) ? r.threshold_pct.toFixed(1) + '%' : '未设阈值'))
    ),
    msg ? h('p', { class: 'lt-rule-msg' }, msg) : null
  );
}

function policyGuide() {
  const code = '{\n  "policy": {\n    "targets": { "000300": 40, "000905": 20 },\n    "deviation_pp": 5,\n    "drawdown_review_pct": 15\n  }\n}';
  return h('div', { class: 'lt-guide-card' },
    h('h3', null, '尚未配置用户规则，当前仅展示事实读数'),
    h('p', null, '纪律与再平衡只在你自己填写 config/funds.json 的 policy 后出现；页面不会擅自填入默认阈值，也不会给出任何操作指令。'),
    h('pre', { class: 'lt-code' }, h('code', null, code)),
    h('ul', { class: 'lt-guide-list' },
      h('li', null, h('b', null, 'targets'), '：按指数代码或规范指数名填写相对目标权重，页面自动归一化到合计 100%；未覆盖的已持有指数显示「未设目标」，不判定。'),
      h('li', null, h('b', null, 'deviation_pp'), '：实际指数暴露与目标偏离的绝对值达到该值（含等于）时，标记「超出容忍带」。'),
      h('li', null, h('b', null, 'drawdown_review_pct'), '：跟踪指数（或组合指数代理）距 1 年高点回撤幅度达到该值（含等于）时，标记「触及复核线」。'),
      h('li', null, '保存配置后重新加载本页即可生效；未设置的规则不会判定，阈值完全来自你的配置。')
    )
  );
}

function renderDiscipline(data) {
  const cfg = data.config || {};
  const policy = cfg.policy || { configured: false, targets: [], deviation_pp: null, drawdown_review_pct: null };
  const rules = (Array.isArray(data.discipline) ? data.discipline : []).filter(Boolean);
  const devRules = rules.filter((r) => r.kind === 'deviation');
  const ddRules = rules.filter((r) => r.kind === 'drawdown_review');
  const others = rules.filter((r) => r.kind !== 'deviation' && r.kind !== 'drawdown_review');
  setMeta('disciplineMeta', policy.configured ? '用户自设规则 · 共 ' + rules.length + ' 项 · 仅事实与规则状态' : '未配置用户规则 · 仅展示事实读数');
  const nodes = [];
  const pInfo = proxyProxyInfo(data);
  const pFunds = pInfo.funds;
  const pCodeSet = new Set(pFunds.map((f) => f.code));
  const pIndexSet = new Set(pInfo.byIndex.keys());
  const proxyNote = pFunds.length
    ? h('div', { class: 'lt-inline-warn' }, proxyGlobalHint(data) + ' 本区带「参考指数代理口径」或「含参考指数代理」标记的规则项，均按参考指数代理口径判定，不代表基金真实持仓穿透或净值。')
    : null;
  if (!policy.configured) {
    if (proxyNote) nodes.push(proxyNote);
    nodes.push(policyGuide());
    if (policy.deviation_pp !== null || policy.drawdown_review_pct !== null || (Array.isArray(policy.targets) && policy.targets.length)) {
      nodes.push(h('p', { class: 'lt-rule-note' }, '提示：当前 policy 中已有部分字段，但 configured 为 false；请检查 config/funds.json 后重新加载。'));
    }
    $('disciplineBody').replaceChildren(...nodes);
    return;
  }
  const targets = Array.isArray(policy.targets) ? policy.targets : [];
  const barItems = [
    h('span', { class: 'lt-policy-item' }, h('em', null, '偏离容忍度'), h('b', null, isNum(policy.deviation_pp) ? policy.deviation_pp.toFixed(1) + ' pp' : '未设置')),
    h('span', { class: 'lt-policy-item' }, h('em', null, '回撤复核线'), h('b', null, isNum(policy.drawdown_review_pct) ? policy.drawdown_review_pct.toFixed(1) + '%' : '未设置')),
    h('span', { class: 'lt-policy-item' }, h('em', null, '自设目标权重'), h('b', null, targets.length ? targets.map((t) => (t.index || t.key) + ' ' + (isNum(t.target_weight_pct) ? t.target_weight_pct.toFixed(1) + '%' : '—')).join('、') : '未设置'))
  ];
  nodes.push(h('div', { class: 'lt-policy-bar', role: 'group', 'aria-label': '用户自设规则参数' }, barItems));
  if (proxyNote) nodes.push(proxyNote);
  if (!rules.length) {
    nodes.push(h('div', { class: 'lt-guide-card' },
      h('h3', null, '已配置规则，但当前没有可评估的规则项'),
      h('p', null, '规则项需要已解析的指数暴露或可得的 1 年回撤读数。可在 policy 中补充 targets 与 deviation_pp（再平衡偏离），或检查长期数据缓存与指数日线是否可用。')
    ));
  }
  const devHit = devRules.filter((r) => r.status === 'triggered').length;
  const devOk = devRules.filter((r) => r.status === 'ok').length;
  const devOther = devRules.filter((r) => r.status !== 'triggered' && r.status !== 'ok').length;
  nodes.push(h('div', { class: 'lt-subblock' },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '再平衡偏离（按指数） ', chip('超出容忍带 ' + devHit, devHit ? 'hit' : 'muted'), chip('未超 ' + devOk, 'muted'), chip('未评估/未配置 ' + devOther, 'off')),
      h('span', { class: 'lt-submeta' }, '实际指数暴露 vs 你设定的目标；偏离 = 实际 − 目标（pp）；|偏离| 达到容忍度（含等于）即标记超出容忍带')
    ),
    devRules.length ? h('div', { class: 'lt-rule-list' }, devRules.map((r) => buildDeviationRule(r, pIndexSet))) : h('p', { class: 'lt-rule-note' }, '暂无再平衡偏离规则项：需要已解析的指数暴露，并在 policy.targets 中填写目标权重。')
  ));
  const ddHit = ddRules.filter((r) => r.status === 'triggered').length;
  const ddOk = ddRules.filter((r) => r.status === 'ok').length;
  const ddOther = ddRules.filter((r) => r.status !== 'triggered' && r.status !== 'ok').length;
  nodes.push(h('div', { class: 'lt-subblock' },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '回撤复核（距 1 年高点回撤） ', chip('触及复核线 ' + ddHit, ddHit ? 'hit' : 'muted'), chip('未触及 ' + ddOk, 'muted'), chip('未评估/未配置 ' + ddOther, 'off')),
      h('span', { class: 'lt-submeta' }, '回撤以跟踪指数或组合指数代理距 1 年高点回撤幅度为代理口径；幅度达到你设定的阈值（含等于）即标记触及复核线')
    ),
    ddRules.length ? h('div', { class: 'lt-rule-list' }, ddRules.map((r) => buildDrawdownRule(r, pCodeSet, pIndexSet))) : h('p', { class: 'lt-rule-note' }, '暂无回撤复核规则项：需要可得的 1 年回撤读数，并在 policy.drawdown_review_pct 中填写阈值；未设阈值时不判定。')
  ));
  if (others.length) {
    nodes.push(h('p', { class: 'lt-rule-note' }, '另有 ' + others.length + ' 条未识别类型的规则项未展示。'));
  }
  nodes.push(h('div', { class: 'lt-fineprint' },
    h('p', null, '以上条目只复述公开数据读数与你自行设定的规则条件：状态为「触及复核线」或「超出容忍带」只表示你设定的条件成立，不代表任何操作指令，也不构成投资建议。'),
    h('p', null, '本页未接入个人成本价与实际持仓市值，不计算个人账户的持有收益回撤；回撤项以跟踪指数或组合指数代理为代理口径。阈值完全来自 config/funds.json 的 policy，页面不会填入默认值。')
  ));
  $('disciplineBody').replaceChildren(...nodes);
}

/* init */

function bindEvents() {
  $('refreshBtn').addEventListener('click', startRefresh);
  $('retryBtn').addEventListener('click', () => {
    loadOverview();
  });
  $('themeToggle').addEventListener('click', cycleTheme);
  window.addEventListener('resize', () => {
    if (state.proxyChart) {
      try {
        state.proxyChart.resize();
      } catch (e) {
        /* ignore resize failure */
      }
    }
  });
}

initTheme();
bindEvents();
loadOverview();
