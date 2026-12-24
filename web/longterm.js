const { key: carriedKey, line: carriedLine } = window.NTDCarried;
const API = '/api/longterm';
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
  data: null,
  loading: false,
  refreshing: false,
  pollTimer: null,
  refreshStartedAt: 0,
  proxyChart: null,
  proxySeries: null,
  toastTimer: null,
  summaryText: '',
  loadSeq: 0,
  write: { writable: false, policy: '', session: null, password: null },
  carried: [],
  historyReadonly: false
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
  const keepHidden = !state.historyReadonly;
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') el.setAttribute('class', value);
      else if (key === 'text') el.textContent = value;
      else if (key === 'style') {
        if (typeof value === 'string') el.style.cssText = value;
        else Object.assign(el.style, value);
      } else if (key === 'dataset') Object.assign(el.dataset, value);
      else if (key === 'on') {
        for (const [evName, fn] of Object.entries(value)) el.addEventListener(evName, fn);
      } else if (value === true) el.setAttribute(key, '');
      else el.setAttribute(key, String(value));
      if (keepHidden && key === 'class' && value.split(/\s+/).includes('hidden')) el.classList.add('hidden');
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

function initTheme() {
  // Same shared controller as the dashboard page: persistence failures fall back to auto/system.
  NTDTheme.create({
    labelId: 'themeLabel',
    toggleId: 'themeToggle',
    onChange: function () {
      drawProxyChart();
    }
  });
}

/* charts */

function disposeCharts() {
  if (state.historyReadonly) return;
  if (state.proxyChart) {
    try {
      const el = $('proxyChart');
      const chart = state.proxyChart;
      state.proxyChart = null;
      chart.dispose();
      el.removeAttribute('_echarts_instance_');
      el.replaceChildren();
    } catch (e) {
      /* ignore dispose failure */
    }
    state.proxyChart = null;
  }
}

function resizeProxy() {
  if (!state.proxyChart) return;
  try {
    const chart = state.proxyChart;
    const width = $('proxyChart').clientWidth;
    if (width > 0) chart.resize({ width, height: 250 });
  } catch (e) { /* best effort resize */ }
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
    const chart = window.echarts.init(el, null, { renderer: 'canvas', width: el.clientWidth, height: 250 });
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
    if (window.ResizeObserver) new ResizeObserver((entries) => {
      if (entries.some((entry) => entry.target === el) && state.proxyChart === chart) resizeProxy();
    }).observe(el);
  } catch (e) {
    el.textContent = '图表渲染失败，代理水平最新读数见右侧指标。';
  }
}

/* api, loading and refresh */

// Private names avoid collisions with ids on this page and browser window request.
async function longtermApiRequest(url, options = {}, timeoutMs = 30000) {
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
      err.code = payload && payload.error && payload.error.code;
      err.payload = payload;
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
  if (state.historyReadonly) return;
  setMeta('holdingsMeta', '加载中…');
  setMeta('valuationMeta', '加载中…');
  setMeta('riskMeta', '加载中…');
  setMeta('flowsMeta', '加载中…');
  setMeta('disciplineMeta', '加载中…');
  setMeta('judgmentMeta', '加载中…');
  renderSkeleton('holdingsBody', 'holdings');
  renderSkeleton('valuationBody', 'valuation');
  renderSkeleton('riskBody', 'risk');
  renderSkeleton('flowsBody', 'flows');
  renderSkeleton('disciplineBody', 'discipline');
  renderSkeleton('judgmentBody', 'judgment');
}

function setLoadingUI() {
  if (state.historyReadonly) return;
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
  const old = h('div', { class: 'lt-notice lt-notice-info', id: 'overviewLoadingNotice' }, '正在重新加载数据；保留旧缓存提示与原始时点，以下摘要来自上次读取。');
  $('topNotices').replaceChildren(old);
  state.proxySeries = null;

  disposeCharts();
  skeletonMode();
}

function syncHistoryOnlyControls() {
  $('historyCurrent').classList.toggle('hidden', !state.historyReadonly);
  $('historyEdit').classList.toggle('hidden', !state.historyReadonly);
}

function updateRefreshButton() {
  syncHistoryOnlyControls();
  const btn = $('refreshBtn');
  btn.classList.toggle('hidden', Boolean(state.historyReadonly));
  if (state.historyReadonly) {
    btn.disabled = true;
    btn.textContent = '只读回看';
    btn.setAttribute('aria-busy', 'false');
    return;
  }
  const busy = state.loading || state.refreshing;
  btn.disabled = busy || !state.write.writable;
  btn.textContent = state.refreshing ? '刷新中…' : state.loading ? '加载中…' : state.write.writable ? '刷新长期数据' : '只读';
  btn.setAttribute('aria-busy', state.refreshing ? 'true' : 'false');
}

async function loadOverview(onFailure) {
  if (state.historyReadonly) return;
  state.overviewFailures = state.overviewFailures || {};
  const seq = ++state.loadSeq;
  const prevData = state.data;
  const priorCarried = state.carried;
  const priorCarriedError = state.carriedError;
  state.loading = true;
  updateRefreshButton();
  $('retryBtn').disabled = true;
  if (!state.data) {
    setLoadingUI();
  } else {
    $('errorSec').classList.add('hidden');
    $('sections').classList.add('hidden');
    $('factSec').classList.add('hidden');
    $('faqSec').classList.add('hidden');
    $('loadingSec').classList.remove('hidden');
    $('loadingText').textContent = '正在重新加载数据；保留旧缓存提示与原始时点…';
    appendChildren($('topNotices'), [h('div', { class: 'lt-notice lt-notice-info', id: 'overviewLoadingNotice',
      text: state.carriedError ? '重新加载尚未完成。正在再次加载数据；保留上次成功读取的数据、旧缓存明细与原始时点。' : '正在重新加载数据；保留上次读取的摘要及旧缓存明细。' })]);
    $('ltMain').setAttribute('aria-busy', 'true');
  }
  let previousOverview = state.overview;
  try {
    const data = await longtermApiRequest(API + '/overview', { method: 'GET' }, 30000);
    if (seq !== state.loadSeq) return;
    if (!data || typeof data !== 'object' || (data.state !== 'ready' && data.state !== 'empty_config')) {
      throw new Error('接口返回了无法识别的数据结构');
    }
    state.historyReadonly = false;
    state.loading = false;
    const next = vm.stateForRender(data, seq);
    renderAll(data);
    if (seq !== state.loadSeq || vm.pending?.seq === seq) { vm.abort(seq); return; }
    Object.assign(state, next);
    updateRefreshButton();
  } catch (err) {
    if (seq !== state.loadSeq) return;
    if (vm.pending && vm.pending.seq === seq) vm.abort(seq);
    else state.data = prevData;
    state.overview = previousOverview;
    state.carried = priorCarried;
    state.carriedError = priorCarriedError;
    state.loading = false;
    state.overviewRetryPending = false;
    state.carriedError = err;
    state.failedSeq = seq;
    if (onFailure) {
      try { onFailure(err); }
      catch {
        try { showError(err); }
        catch { showToast('错误信息显示失败：' + (err.message || '未知错误') + '。已保留上次成功读取的数据。', 'error', 9000); }
      }
    } else {
      try { showError(err); }
      catch { showToast('错误信息显示失败：' + (err.message || '未知错误') + '。已保留上次成功读取的数据。', 'error', 9000); }
    }
  } finally {
    if (seq === state.loadSeq) {
      updateRefreshButton();
      $('retryBtn').disabled = false;
      $('ltMain').setAttribute('aria-busy', 'false');
    }
  }
}

function showError(err, fromRefresh = false, reloadHint = '加载失败，当前显示上次成功获取的数据') {
  if (state.historyReadonly) return;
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
  if (prev && !fromRefresh) {
    $('asOfBadge').textContent = '数据截至 ' + (prev.as_of || '—');
    $('sections').classList.toggle('hidden', prev.state !== 'ready');
    $('factSec').classList.toggle('hidden', prev.state !== 'ready');
    $('emptySec').classList.add('hidden');
    $('faqSec').classList.toggle('hidden', prev.state !== 'ready');
    $('errorHint').textContent = reloadHint + '（数据截至 ' + (prev.as_of || '—') + '），可能不是最新。可点击重试重新加载。';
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

function beginReload(onFailure) {
  if (pendingWrite.action || sessionPromise || state.loading || state.refreshing ||
      (fundEditor.open && !$('fundEditDrawer').classList.contains('hidden'))) return false;
  return loadOverview(onFailure);
}

async function startRefresh() {
  if (state.historyReadonly) return;
  if (fundEditor.open) { showToast('持仓编辑尚未关闭，暂不启动刷新。', 'info'); return; }
  if (state.refreshing === true || state.loading === true || pendingWrite.action || sessionPromise) return;
  if (state.write.writable !== true) return;
  pendingWrite.action = 'refresh';
  if (await ensureWriteSession(true) !== true) return;
  if (pendingWrite.action !== 'refresh') return;
  pendingWrite.action = null; pendingWrite.auth = false;
  closeWriteAuth();
  const ticket = ++pendingWrite.ticket;
  state.refreshing = true;
  updateRefreshButton();
  showToast('正在刷新长期持有数据（基金元数据 / 估值 / 成分 / 持仓）…', 'info', 0);
  try {
    const res = await longtermApiRequest(API + '/refresh', { method: 'POST', headers: writeHeaders() }, 15000);
    if (pendingWrite.ticket !== ticket || state.refreshing !== true) return;
    if (!res || res.started === false) {
      if (res && typeof res.status_url === 'string') { state.refreshStartedAt = Date.now(); state.pollUrl = res.status_url; pollRefresh(); return; }
      if (res && res.ok === true) { showToast(res.message || '已有刷新任务在运行', 'info', 6000); }
      state.refreshing = false; updateRefreshButton();
      return;
    }
    if (res.message) showToast(res.message, 'info', 0);
    state.refreshStartedAt = Date.now();
    state.pollUrl = typeof res.status_url === 'string' ? res.status_url : '';
    pollRefresh();
  } catch (err) {
    if (pendingWrite.ticket !== ticket) return;
    state.refreshing = false;
    updateRefreshButton();
    if (err.status === 401 || err.status === 403) {
      pendingWrite.action = 'refresh';
      writeModeUnavailable();
    } else showToast('刷新任务启动失败：' + (err && err.message ? err.message : '未知错误'), 'error', 9000);
  }
}

async function pollRefresh() {
  if (state.historyReadonly) return;
  if (!state.refreshing) return;
  if (!Number.isFinite(state.refreshStartedAt) || Date.now() - state.refreshStartedAt < 0) {
    state.refreshStartedAt = Date.now();
  }
  if (Date.now() - state.refreshStartedAt > 180000) {
    state.refreshing = false;
    updateRefreshButton();
    showToast('刷新已超过 180 秒，可能仍在进行；请稍后重新加载本页查看结果。', 'error', 9000);
    return;
  }
  let st;
  try {
    st = await longtermApiRequest(state.pollUrl || API + '/refresh/status', { method: 'GET' }, 15000);
  } catch (err) {
    try {
      state.refreshing = false;
      updateRefreshButton();
      showToast('无法获取刷新状态：' + (err && err.message ? err.message : '未知错误') + '，请稍后重试。', 'error', 9000);
    } catch {
      $('toast').textContent = '无法获取刷新状态：' + (err && err.message ? err.message : '未知错误') + '，请稍后重试。';
    }
    return;
  }
  if (st && st.running) {
    state.pollTimer = setTimeout(pollRefresh, 2000);
    return;
  }
  clearTimeout(state.pollTimer);
  state.pollTimer = null;
  state.refreshing = false;
  state.pollUrl = '';
  updateRefreshButton();
  const ok = Boolean(st && st.ok);
  const partial = Boolean(st && st.ok === false && st.partial === true && st.cache_written === true);
  if (ok || partial) {
    if (partial) state.carried = [];
    const baseMessage = ok ? '刷新完成：' + (st.message || '长期数据缓存已更新')
      : '部分源失败，新缓存已写入，旧缓存或缺口已标注：' + (st.message || ('失败 ' + (st.errors_count || 0) + ' 项'));
    const callback = (err) => showError(err, false, ok
      ? '数据已刷新，但本页重新加载失败，仍显示上次成功读取的数据'
      : '部分源失败，新缓存已保存；本页重新加载失败，仍显示上次成功读取的数据');
    if (beginReload(callback)) {
      showToast(baseMessage + (partial ? '。正在重新加载本页以显示沿用旧缓存的明细。' : ''), ok ? 'ok' : 'error', ok ? 6000 : 12000);
    } else if (pendingWrite.action || sessionPromise || state.loading || state.refreshing ||
      (fundEditor.open && !$('fundEditDrawer').classList.contains('hidden'))) {
      showToast(baseMessage + '。当前未自动重新加载本页，旧读数仍保留；关闭编辑或等待正在进行的加载后点击重试即可读取新数据。', ok ? 'ok' : 'error', ok ? 9000 : 14000);
    } else {
      showToast(baseMessage + (partial ? '。新缓存已保存，当前未自动重新加载，旧读数仍保留。' : ''), ok ? 'ok' : 'error', 9000);
    }
  } else {
    const failText = st && st.message ? st.message : '未知原因';
    showToast((failText.indexOf('刷新失败') === 0 ? failText : '刷新失败：' + failText) + '（旧缓存与当前页面数据保留）', 'error', 9000);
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

const vm = {
  pending: null,
  stateForRender(data, seq) {
    const prior = Object.fromEntries(Object.keys(state).map((key) => [key, state[key]]));
    const cached = data.meta && data.meta.market_cache;
    const carried = !cached || !Array.isArray(cached.carried) ? [] :
      (state.carried.length ? cached.carried.filter((item) => item && typeof item === 'object') : []);
    if (state.carried.length) {
      const lines = new Set(carried.map(carriedLine));
      for (const item of state.carried) if (!lines.has(carriedLine(item))) { carried.push(item); lines.add(carriedLine(item)); }
    }
    const snapshot = { ...state, data, carried, carriedError: null,
      overviewRetryPending: Boolean(state.carriedError) && seq === state.loadSeq };
    snapshot.sectionsHidden = $('sections').classList.contains('hidden');
    for (const id of ['errorSec', 'loadingSec', 'factSec', 'faqSec']) snapshot['hidden ' + id] = $(id).classList.contains('hidden');
    state.overviewFailures[seq] = { open: snapshot, saved: {} };
    vm.pending = { seq, prior, open: snapshot };
    if (state.loading) {
      state.data = data;
      state.carried = carried;
      state.carriedError = null;
      state.overviewRetryPending = snapshot.overviewRetryPending;
    }
    return {};
  },
  finish(seq) {
    if (seq !== state.loadSeq || !state.overviewFailures[seq]) return;
    const snapshot = state.overviewFailures[seq].open;
    for (const key of Object.keys(snapshot)) if (key !== 'data' && key !== 'carried') state[key] = snapshot[key];
    state.data = snapshot.data;
    state.carried = snapshot.carried;
    state.carriedError = null;
    if (vm.pending && vm.pending.seq === seq) vm.pending = null;
    $('sections').classList.toggle('hidden', snapshot.sectionsHidden);
    for (const id of ['errorSec', 'loadingSec', 'factSec', 'faqSec']) {
      if (snapshot['hidden ' + id] !== undefined) $(id).classList.toggle('hidden', snapshot['hidden ' + id]);
    }
  },
  abort(seq) {
    if (vm.pending && vm.pending.seq === seq) {
      const { prior, open } = vm.pending;
      const saved = state.overviewFailures[seq]?.saved || {};
      for (const key of Object.keys(open)) {
        if (state[key] !== open[key]) saved[key] = state[key];
        state[key] = prior[key];
      }
      vm.pending = null;
    }
    delete state.overviewFailures[seq];
  },
  saved(data) { return state.overviewFailures[state.loadSeq]?.saved || data; }
};

function renderAll(data) {
  const view = vm.saved(data);
  const saved = vm.pending && vm.pending.seq === state.loadSeq ? vm.pending.saved : null;
  disposeCharts();
  state.proxySeries = null;
  if (state.historyReadonly) {
    $('loadingSec').classList.add('hidden');
    $('errorSec').classList.add('hidden');
    $('ltMain').setAttribute('aria-busy', 'false');
    const disclaimer = typeof data.disclaimer === 'string' && data.disclaimer ? data.disclaimer : DEFAULT_DISCLAIMER;
    $('topDisclaimer').textContent = disclaimer;
    $('footerDisclaimer').textContent = disclaimer;
    $('asOfBadge').textContent = '数据截至 ' + (data.as_of || '—');
    renderFooterSources(data);
    if (data.state === 'empty_config' || !Array.isArray(data.funds) || data.funds.length === 0) {
      setStateBadge('历史 · 空配置', 'idle');
      $('sections').classList.add('hidden');
      $('factSec').classList.add('hidden');
      $('faqSec').classList.add('hidden');
      $('topNotices').replaceChildren();
      $('emptySec').classList.remove('hidden');
      $('emptyTitle').textContent = '该次快照没有配置基金';
      $('emptyLead').textContent = '以下保留当时的空配置提示。历史回看不修改当前持仓。';
      $('emptyMsg').textContent = warningList(data.warnings || []).join(' ');
      $('emptyExample').textContent = EXAMPLE_CONFIG;
      return;
    }
    $('emptySec').classList.add('hidden');
    $('faqSec').classList.remove('hidden');
    setStateBadge('历史快照 · 只读', 'idle');
    $('factSec').classList.remove('hidden');
    $('sections').classList.remove('hidden');
    renderNotices(data);
    renderFacts(data);
    renderHoldings(data);
    renderValuation(data);
    renderRisk(data);
    renderFlows(data);
    renderDiscipline(data);
    renderJudgment(data);
    $('loadingSec').classList.add('hidden');
    if (state.proxyChart) state.proxyChart.resize({ width: $('proxyChart').clientWidth, height: 250 });
    return;
  }
  if (saved && saved.proxySeries !== undefined) state.proxySeries = saved.proxySeries;
  $('loadingSec').classList.add('hidden');
  $('errorSec').classList.add('hidden');
  $('ltMain').setAttribute('aria-busy', 'false');
  const disclaimer = typeof data.disclaimer === 'string' && data.disclaimer ? data.disclaimer : DEFAULT_DISCLAIMER;
  $('topDisclaimer').textContent = disclaimer;
  $('footerDisclaimer').textContent = disclaimer;
  $('asOfBadge').textContent = '数据截至 ' + (view.as_of || '—');
  renderFooterSources(data);
  if (data.state === 'empty_config' || !Array.isArray(data.funds) || data.funds.length === 0) {
    renderEmpty(data);
    vm.finish(state.loadSeq);
    $('loadingSec').classList.add('hidden');
    return;
  }
  $('emptySec').classList.add('hidden');
  $('faqSec').classList.remove('hidden');
  setStateBadge('数据就绪', 'ok');
  $('factSec').classList.remove('hidden');
  $('sections').classList.remove('hidden');
  renderNotices(data);
  if (saved) {
    if (saved.proxyChart) state.proxyChart = saved.proxyChart;
    if (saved.proxySeries !== undefined) state.proxySeries = saved.proxySeries;
  }
  renderFacts(data);
  renderHoldings(data);
  renderValuation(data);
  renderRisk(data);
  renderFlows(data);
  renderDiscipline(data);
  renderJudgment(data);
  vm.finish(state.loadSeq);
  $('loadingSec').classList.add('hidden');
}

function renderEmpty(data) {
  const view = vm.saved(data);
  setStateBadge('空配置', 'idle');
  state.proxySeries = null;
  disposeCharts();
  $('sections').classList.add('hidden');
  $('factSec').classList.add('hidden');
  $('faqSec').classList.add('hidden');
  $('topNotices').replaceChildren();
  const msgs = warningList((view && view.warnings) || []);
  $('emptyMsg').textContent = msgs.join(' ');
  $('emptyExample').textContent = EXAMPLE_CONFIG;
  $('emptySec').classList.remove('hidden');
}

function noticeLine(w) {
  if (w && w.code === 'CACHE_CARRIED') {
    return '部分数据源刷新未完成，当前仍在使用旧缓存；这些读数不代表本次刷新成功，原始时点保留。';
  }
  if (w && w.code === 'CACHE_CONFIG_MISMATCH') {
    return '可确认配置已变，缓存指纹不匹配，未确认新值已入库；既有或缺失读数请刷新后核对。';
  }
  return warningText(w);
}

function showCachedError(err, stale = true) {
  const text = (stale
    ? '重新加载失败：' + (err && err.message ? err.message : '未知错误') + '。以下显示已有读数；旧缓存明细与原始时点保留，不表示本次刷新成功。请核对上方错误，不要据此认定数据已更新。'
    : '本页检测到可用数据（数据截至 ' + (state.data.as_of || '—') + '），但随后重新加载没有成功：'
      + (err && err.message ? err.message : '未知错误') + '。以下仍是上次成功读取的数据；旧缓存明细与原始时点保留，不表示本次刷新成功。请核对上方错误，不要据此认定数据已更新。');
  if ($('overviewErrorNotice')) $('overviewErrorNotice').textContent = text;
  appendChildren($('topNotices'), $('overviewErrorNotice') ? [] : [h('div', { class: 'lt-notice lt-notice-error role', role: 'alert', id: 'overviewErrorNotice' }, text)]);
}

function renderNotices(data) {
  const items = [];
  state.carried = data.meta && data.meta.market_cache && Array.isArray(data.meta.market_cache.carried) ? data.meta.market_cache.carried.filter((x) => x && typeof x === 'object') : [];
  const skipInfo = new Set(['ETF_PROXY_CALIBER', 'ETF_PROXY_SAMPLE_SHORT']);
  for (const w of Array.isArray(data.warnings) ? data.warnings : []) {
    const text = noticeLine(w);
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
  const carried = state.carried.slice();
  if (carried.length) {
    items.push(
      h('div', { class: 'lt-notice lt-notice-warn lt-carried', role: 'note' },
        h('span', { class: 'lt-notice-ico', 'aria-hidden': 'true' }, '!'),
        h('div', null,
          h('span', { class: 'lt-notice-code' }, '沿用旧缓存明细'),
          '以下读数在使用旧缓存，原始时点保留；沿用不等于本次刷新成功：',
          h('ul', { class: 'lt-carried-list' }, carried.map((c) => h('li', null, carriedLine(c))))
        )
      )
    );
  }
  const view = state.overviewFailures[state.loadSeq]?.saved;
  const resolved = state.carriedError && !view && state.data !== data ? state.data : (view || data);
  if (state.carriedError && (resolved.as_of !== state.failedAsOf || view)) showCachedError(state.carriedError, resolved.as_of === state.failedAsOf);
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
    h('div', { class: 'lt-conc' }, h('div', { class: 'lt-conc-k' }, '基金层 HHI（配置权重，含全部基金）'), h('div', { class: 'lt-conc-v' }, isNum(c.fund_hhi) ? c.fund_hhi.toFixed(3) : '—'), h('div', { class: 'lt-conc-s' }, 'Σ 配置权重²；未纳入基金也参与'))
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
  const saved = vm.pending && vm.pending.seq === state.loadSeq ? vm.pending.saved : null;
  state.proxySeries = null;
  if (saved && saved.proxySeries !== undefined) state.proxySeries = saved.proxySeries;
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

function presentationForFlows(flows) {
  const p = flowPresentation(flows);
  if (!p) return null;
  if (!Array.isArray(p.reasons)) p.reasons = [];
  if (!p.reasons.length) {
    const role = p.summary_key === 'proxy_only_unknown' ? 'proxy_only_unknown' : p.primary;
    p.reasons.push('判定依据：配置角色 ' + p.basis + '；主要可读参考 ' + role + '；代理角色 ' + p.proxy_role + '；直接角色 ' + p.direct_role + '；' + ((p.reason_codes || []).join('、') || '无原因代码') + '。');
  }
  return p;
}

function flowPresentation(flows) {
  let p = flows && flows.presentation;
  if (!p || typeof p !== 'object' || !['etf_proxy', 'direct', 'mixed', 'none'].includes(p.primary)) return null;
  if (p.primary === 'etf_proxy' && p.proxy_role === 'supplementary' && p.direct_role === 'unavailable' && p.summary_key === 'proxy_only_unknown') p = { ...p, primary: 'unknown', basis: 'unknown' };
  return p;
}

function summarizeDirectCoverage(flows) {
  const cov = flows.coverage || {};
  const missing = Array.isArray(cov.missing) ? cov.missing : [];
  const outside = Array.isArray(cov.not_in_direct_scope) ? cov.not_in_direct_scope : [];
  if (typeof cov.message === 'string' && cov.message) return cov.message;
  if (!isNum(cov.configured) || !isNum(cov.covered)) return '直接口径覆盖字段未返回。';
  let text = '配置基金已覆盖 ' + cov.covered + '/' + cov.configured + ' 只';
  if (cov.covered < cov.configured) text += '；未覆盖 ' + (cov.configured - cov.covered) + ' 只中，' + missing.length + ' 只为可纳入指数映射但缺份额，' + outside.length + ' 只不在直接资金口径';
  if (isNum(cov.eligible)) text += '；直接资金口径适用基金 ' + cov.eligible + '/' + cov.configured + ' 只';
  return text;
}

function summarizeFlow(section, ephemeral, label, presentation) {
  const sample = section.sample || {};
  const cum = section.cumulative || {};
  const lines = [];
  const roles = { proxy: presentation && presentation.proxy_role, direct: presentation && presentation.direct_role };
  const fi = (ephemeral ? '代理 ETF 只数' : '配置基金只数');
  const role = ephemeral ? roles.proxy : roles.direct;
  const isMajor = role === 'primary' || role === 'mixed_reference' || (ephemeral && role === 'primary');
  const basisText = ephemeral
    ? (isMajor ? '主要可读参考，非真实申赎' : role === 'supplementary' ? '代理参考，未确认场外配置' : '代理口径暂无可用读数')
    : (isMajor ? '场内直接读数或场外配置的主参考' : '直接口径独立列示，不保证场外整体');
  let intro = '【' + basisText + '】' + presentationTemplate(presentation);
  if (presentation && presentation.summary_key === 'no_flow_data' && ((ephemeral && role !== 'unavailable') || (!ephemeral && role !== 'unavailable'))) intro += ' 暂无可展示的场内代理数据：' + (presentation.reason || '原因未返回') + '。';
  if (ephemeral && presentation && presentation.primary === 'etf_proxy' && role === 'supplementary' && presentation.summary_key !== 'proxy_only_unknown') intro += ' 暂无可展示的场内代理数据；当前仅为单指数独立参考。';
  const rawBasis = presentation && Array.isArray(presentation.reasons) && presentation.reasons.length ? '（依据：' + presentation.reasons.join('；').replace(/。$/,'') + '）' : '';
  lines.push(label + (label.endsWith('：') ? '' : '：') + intro + rawBasis + '。');
  const coverage = flowsIsReadable(section, ephemeral) ? (section.coverage && (section.coverage.covered ?? section.coverage.with_share_series)) : null;
  lines.push('覆盖 ' + (isNum(coverage) ? coverage + '/' + (section.coverage.configured ?? section.coverage.total ?? '—') + ' 只' : '暂无可用完整读数') + '；份额样本 ' + (sample.start || '—') + ' 至 ' + (sample.end || '—') + '；总快照数 ' + (sample.snapshot_dates ?? '未返回') + ' 个；有效完整单日 ' + (sample.valid_single_day_days ?? '未返回') + ' 个；20 日累计需 ' + (sample.required_for_20d ?? 20) + ' 个完整单日；快照数与有效单日分开计数。');
  for (const key of ['5d', '20d']) {
    const c = cum[key];
    if (!c) { lines.push(key + ' 累计字段未返回，无合计。'); continue; }
    if (c.status === 'ok' && isNum(c.net_flow_yi)) lines.push(key + ' 累计净申赎估算 ' + fSignedYi(c.net_flow_yi) + ' 亿元（' + (c.window_start || '—') + ' 至 ' + (c.window_end || '—') + '）；完整日 ' + (c.covered_days ?? '—') + '/' + (c.required_days ?? '—') + '。');
    else if (c.status === 'insufficient_history' && isNum(c.covered_days) && isNum(c.required_days)) lines.push(key + ' 累计样本不足 ' + c.covered_days + '/' + c.required_days + '，无合计；不用已有日数代替。');
    else lines.push(key + ' 累计：' + flowReason(c.status, '无有效完整单日') + (isNum(c.covered_days) && isNum(c.required_days) ? '（' + c.covered_days + '/' + c.required_days + ' 日）' : '') + '，无合计。');
  }
  const st = section.net_subscription_streak;
  lines.push('连续净申购：' + (st && st.status === 'ok' && isNum(st.days) ? st.days > 0 ? st.days + ' 天（' + (st.from_date || '—') + ' 至 ' + (st.to_date || '—') + '）；完整日合计 ' + (cum['5d'] && cum['5d'].status === 'ok' ? '在最近 5 日齐全' : '需累计分母齐全，未齐全不代表合计') : '最新完整单日未出现连续净申购' : flowReason(st && st.status, '暂无数据')));
  const b = section.breadth;
  lines.push('最新完整单日净申购广度：' + (b && b.status === 'ok' && isNum(b.breadth_pct) ? (b.net_subscribe_funds ?? '—') + '/' + b.valid_funds + '（' + (ephemeral ? '有效代理 ETF' : '有效估算的基金') + '；' + b.breadth_pct.toFixed(1) + '%）' : flowReason(b && b.status, '暂无数据')) + '。');
  return lines.join('\n');
}

function flowsIsReadable(section, ephemeral) {
  if (!section || typeof section !== 'object' || section.status === 'unavailable' || Array.isArray(section.daily) === false) return '';
  const calendar = section.daily.filter((d) => d && isNum(d.span_days) && d.span_days === 1);
  return calendar.length > 0 && calendar.every((d) => d.status === 'ok' && d.complete === true && d.trusted === true && isNum(d.net_flow_yi));
}

function policySummary(data) {
  const cfg = data.config || {};
  const policy = cfg.policy && typeof cfg.policy === 'object' ? cfg.policy : {};
  const directConfigured = isNum(policy.deviation_pp) || isNum(policy.drawdown_review_pct)
    || (Array.isArray(policy.targets) ? policy.targets.length > 0 : policy.targets && Object.keys(policy.targets).length > 0);
  const jt = data.judgment && data.judgment.thresholds && typeof data.judgment.thresholds === 'object' ? data.judgment.thresholds : {};
  const thresholds = ['valuation_low_pct', 'valuation_high_pct', 'duplicate_exposure_review_pct', 'top1_review_pct', 'top3_review_pct'].map((k) => jt[k]);
  const custom = thresholds.some((t) => t && t.source === 'policy');
  const defaults = thresholds.some((t) => t && t.source === 'default');
  const rules = Array.isArray(data.discipline) ? data.discipline : [];
  const hit = rules.filter((r) => r && r.status === 'triggered').length;
  const evaluated = rules.filter((r) => r && ['ok', 'triggered'].includes(r.status)).length;
  let text = '六、规则状态：';
  if (directConfigured) {
    text += '自设目标或直接纪律项：' + [isNum(policy.deviation_pp) ? '偏离容忍度 ' + fixed(policy.deviation_pp, 1) + ' pp' : null,
      isNum(policy.drawdown_review_pct) ? '回撤复核 ' + fixed(policy.drawdown_review_pct, 1) + '%' : null,
      Array.isArray(policy.targets) && policy.targets.length ? '目标 ' + policy.targets.map((t) => (t.index || t.key) + ' ' + judgePct(t.target_weight_pct)).join('、') : null
    ].filter(Boolean).join('、') + '；仅对照展示这些字段和规则状态；其他项未设置不补默认。';
  } else if (custom) text += '已设置判断阈值；未设置再平衡目标或偏离容忍度等原字段证实未设的直接纪律项。';
  else if (defaults) text += '尚未设置自设偏离/回撤复核阈值或目标，判断模块采用默认阈值并明确标注；默认阈值不是自设规则。';
  else if (policy.configured === false && (thresholds.length === 0 || thresholds.every((t) => t && isNum(t.value) && t.source === 'default'))) text += '未配置自设规则；判断模块采用默认阈值并明确标注。';
  else text += '规则或量化阈值未返回，暂不能判断缺省状态；缺失阈值不按有效条件代入。';
  if (rules.length) text += ' 直接纪律项命中条件 ' + hit + ' 项，已评估 ' + evaluated + '／' + rules.length + ' 项；命中只表示条件成立。';
  else text += ' 暂无直接纪律读数；托底或位置观察阈值缺失时相应状态为未评估或不可判定，不能标为已判定。';
  return text;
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
  if (data.flows && typeof data.flows === 'object') {
    const flows = data.flows;
    const presentation = flowPresentation(flows);
    const ep = flows.etf_proxy && typeof flows.etf_proxy === 'object' ? flows.etf_proxy : null;
    let l5 = '五、阶段资金面（周度参考）：' + presentationTemplate(presentation) + '\n';
    l5 += '显示单位：亿元。按口径独立列示，金额不相加。\n';
    l5 += summarizeFlow(flows, false, '直接口径（配置基金）', presentation) + '\n' + summarizeDirectCoverage(flows) + '。\n';
    l5 += ep ? summarizeFlow(ep, true, '场内 ETF 指数代理口径（非真实申赎）', presentation) : '场内 ETF 指数代理：未返回，不补数。';
    l5 += '\n';
    const ss = flows.style_strength;
    if (ss && Array.isArray(ss.groups)) {
      const ranked = ss.groups.filter((g) => isNum(g.rank_20d) && isNum(g.relative_20d_pp)).sort((a, b) => a.rank_20d - b.rank_20d);
      if (ranked.length) l5 += '20 日风格相对强弱（收盘价，非资金流；相对 ' + ((ss.benchmark && ss.benchmark.index_name) || '上证综指') + '）：' + ranked.map((g) => g.style + ' ' + fSignedPp(g.relative_20d_pp)).join('、') + '。\n';
    }
    l5 += '净申赎为份额变动 × 收盘价的估算，非官方申赎确认，非真实账户收益。';
    lines.push(l5);
  }
  lines.push(policySummary(data));
  lines.push('说明：仅信息参考，不构成投资建议；指数/份额数据为代理口径，非真实账户收益。');
  for (const carry of state.carried) lines.push(carriedLine(carry) + '；原始时点保留，不代表本次刷新成功。');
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
    h('span', null, '总快照数 ', h('b', null, String(s.snapshot_dates ?? '—') + ' 个')),
    h('span', null, '有效完整单日 ', h('b', null, String(s.valid_single_day_days ?? '—') + ' 个')),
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
  const base = summarizeDirectCoverage(flows);
  const missing = Array.isArray(cov.missing) ? cov.missing : [];
  const outside = Array.isArray(cov.not_in_direct_scope) ? cov.not_in_direct_scope : [];
  const details = '含份额序列 ' + (cov.with_share_series ?? '—') + ' 只，含最新区间 ' + (cov.with_latest_interval ?? '—') + ' 只' + (missing.length ? '；可纳入但缺份额：' + missing.join('、') : '')
     + (outside.length ? '；不在直接资金口径：' + outside.map((x) => (typeof x === 'string' ? x : x.code || '—')).join('、') : '');
  return [h('div', { class: missing.length || outside.length ? 'lt-inline-warn' : 'lt-sample-strip' }, base + '。' + details + '。覆盖主文只读 coverage.message，未覆盖的基金不计入有效合计，也不以 0 代替。')];
}

function buildDirectDetailNodes(data, flows) {
  const nodes = [];
  const sample = flows.sample || (data.meta && data.meta.share_sample) || {};
  const sp = flowSampleParts(sample);
  const notice = sample.notice || ('份额快照样本仅自 ' + (sample.start || '—') + ' 至 ' + (sample.end || '—') + '（' + (sample.snapshot_dates ?? '—') + ' 个快照日、' + (sample.valid_single_day_days ?? '—') + ' 个相邻单日区间）；净申赎为份额变动×收盘价估算，非官方申赎确认。');
  nodes.push(h('div', { class: 'lt-alert ' + (sp.short ? 'lt-alert-warn' : 'lt-alert-neutral'), role: 'note' },
    h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, sp.short ? '!' : 'i'),
    h('div', { class: 'lt-alert-body' },
      h('strong', null, sp.short ? '直接口径样本提示：20 日累计样本不足（已有 ' + (sample.valid_single_day_days ?? '—') + '/' + sp.required20 + ' 个有效完整单日）' : '直接口径样本范围'),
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
      h('h3', null, '直接口径：配置基金（configured_funds） ', chip('场内直接读数为主', 'accent')),
      h('span', { class: 'lt-submeta' }, '直接统计配置基金自身的份额数据；与场内 ETF 指数代理口径相互独立')
    ),
    buildDirectDetailNodes(data, flows)
  );
}

function buildDirectSecondary(data, flows, presentation) {
  const p = presentation || flowPresentation(flows);
  const mixed = !!p && p.primary === 'mixed';
  const detailLabel = mixed ? '独立参考 · 仅作场内直接读数对比' : '独立参考 · 不代表场外基金整体';
  const basis = p ? (p.basis === 'offsite' ? '场外配置为主' : p.basis === 'onsite' ? '场内配置为主' : p.basis === 'mixed' ? '场内 / 场外混合，分别展示用途' : '未确认配置类型') : '独立口径列示';
  const content = flowsIsReadable(flows, false) ? h('details', { class: 'lt-details lt-direct-details' },
    h('summary', null, '查看直接口径明细（样本提示 / 5 日与 20 日累计 / 日度柱 / 跨期差额 / 按指数）'),
    h('div', { class: 'lt-direct-details-body' }, buildDirectDetailNodes(data, flows))
  ) : h('div', { class: 'lt-nodata' }, '暂无有效完整单日，直接口径金额未返回合计',
    h('span', { class: 'lt-nodata-sub' }, flowReason(flows.status || (flows.cumulative && flows.cumulative['5d'] && flows.cumulative['5d'].status), '缺失／覆盖不全／不可信') + '；不以 0 代替，不因代理有读数就视为场外整体。'),
    h('details', { class: 'lt-details lt-direct-details' },
      h('summary', null, '查看直接口径样本、覆盖与缺口明细'),
      h('div', { class: 'lt-direct-details-body' }, buildDirectDetailNodes(data, flows))
    ));
  return h('div', { class: 'lt-direct is-secondary', dataset: { flowBasis: p ? p.basis : 'independent', flowRole: p ? p.direct_role : 'independent' } },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '直接口径：配置基金（configured_funds） ', chip(detailLabel, 'muted')),
      h('span', { class: 'lt-submeta' }, basis + '；配置基金自身份额的独立读数，与代理数据不可相加，不以代理填充')
    ),
    h('div', { class: 'lt-inline-warn lt-direct-coverage' }, summarizeDirectCoverage(flows) + '。'),
    content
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

function buildEtfProxyBlock(proxy, data, presentation, unavailableAsPrimary) {
  const primary = !!presentation && ['etf_proxy', 'mixed'].includes(presentation.primary);
  const total = presentation ? ({ etf_proxy: 'proxy_role', mixed: 'proxy_role', direct: 'proxy_role', none: 'direct_role' })[presentation.primary] : null;
  const role = total ? presentation[total] : 'supplementary';
  const readable = flowsIsReadable(proxy, true);
  const roleText = !primary ? '代理参考（未确认场外配置，不计主要）'
    : role === 'unavailable' || role === 'supplementary' && presentation.primary === 'etf_proxy' ? '暂无可展示的场内代理数据'
      : role === 'mixed_reference' ? '场内 ETF 指数代理口径（场外主要可读参考，非真实申赎）'
        : '场内 ETF 指数代理口径（主要可读参考，非真实申赎）';
  const heading = roleText + ' ' + (proxy.label || '场内 ETF 指数代理口径');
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
    h('h3', null, heading + ' ', chip(primary ? (role === 'unavailable' ? '无代理读数' : role === 'mixed_reference' ? '场外主要参考 · 代理' : '主要可读参考 · 代理口径') : '未确认场外配置 · 独立对照', primary ? 'accent' : 'muted'), ' ', h('span', { class: 'lt-chip lt-chip-' + proxyStatusTone(status) }, proxyStatusText(status, 'proxy'))),
    h('span', { class: 'lt-submeta' }, '数据截至 ' + asOf + ' · 代理 ETF ' + (proxy.etf_count ?? etfCodes.length) + ' 只 · 跟踪指数 ' + (isNum(cov.tracked_indices) ? cov.tracked_indices : indices.length) + ' 个 · 独立口径，不与直接口径合计混加')
  ));
  nodes.push(h('div', { class: 'lt-alert lt-alert-proxy', role: 'note' },
    h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, '代'),
    h('div', { class: 'lt-alert-body' },
      h('strong', null, heading + '（代理数据，非真实申赎或账户收益）'),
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
  const hasAnyProxy = (Array.isArray(proxy.by_index) ? proxy.by_index : []).some((x) => x && isNum(x.latest_net_flow_yi));
  const hasCompleteProxy = (Array.isArray(proxy.daily) ? proxy.daily : []).some((d) => d && d.complete === true && d.trusted === true && isNum(d.net_flow_yi) && d.status === 'ok');
  const emptyText = hasCompleteProxy ? '当前没有可用合计；覆盖完整的单个指数参考仍见明细，未合并为组合金额。' : '暂无有效完整单日，单指数参考不代表组合整体；缺失不计为 0。';
  if (status === 'unavailable' || !indices.length) {
    const noData = h('div', { class: 'lt-nodata' }, primary ? '暂无可展示的场内代理数据' : '场内 ETF 代理参考暂无数据',
      h('span', { class: 'lt-nodata-sub' }, (proxyWarnMsgs.length ? proxyWarnMsgs.join(' ') + ' ' : '') + emptyText + ' 直接口径与价格强弱单独展示。'));
    if (unavailableAsPrimary) return h('div', { class: 'lt-etfproxy is-primary is-unavailable' }, nodes, noData);
    nodes.push(noData);
    return h('div', { class: 'lt-etfproxy' + (primary ? ' is-primary' : '') + ' is-unavailable' }, nodes);
  }
  if (primary && !hasAnyProxy) {
    nodes.push(h('div', { class: 'lt-nodata' }, role === 'unavailable' ? '场内代理在此仅作独立参考；暂无可用读数' : '暂无可展示的场内代理数据',
      h('span', { class: 'lt-nodata-sub' }, emptyText + ' 场外配置下的主要查看入口无可用值，不代表场外整体。')));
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

  const pnotice = ps.notice || ('场内 ETF 指数代理口径：份额快照仅自 ' + (ps.start || '—') + ' 至 ' + (ps.end || '—') + '（' + (ps.snapshot_dates ?? '—') + ' 个快照日、' + (ps.valid_single_day_days ?? '—') + ' 个有效完整单日）；20 日累计样本不足；净申赎为份额变动×收盘价估算，非官方申赎确认；仅反映所跟踪指数的场内 ETF，不代表你持有的场外基金真实申赎。');
  nodes.push(h('div', { class: 'lt-alert ' + (p.short ? 'lt-alert-warn' : 'lt-alert-neutral'), role: 'note' },
    h('span', { class: 'lt-alert-ico', 'aria-hidden': 'true' }, p.short ? '!' : 'i'),
    h('div', { class: 'lt-alert-body' },
      h('strong', null, p.short ? '代理口径样本提示：20 日累计样本不足（已有 ' + (ps.valid_single_day_days ?? '—') + '/' + p.required20 + ' 个有效完整单日）' : '代理口径样本范围'),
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
  return h('div', { class: 'lt-etfproxy' + (primary ? ' is-primary' : ''), dataset: { role: role || 'supplementary' } }, nodes);
}

function hasValidDirectDaily(flows) {
  return flowsIsReadable(flows, false);
}

function presentationTemplate(p) {
  if (!p) return '';
  if (p.summary_key === 'no_flow_data' && p.primary !== 'none') return '暂无可展示的场内代理数据；以下各口径独立列示可用读数。';
  if (p.proxy_role === 'mixed_reference') return '场内/场外分别：代理供场外主要参考、直接供场内读数，仍为独立、不可相加。';
  if (p.primary === 'direct') return (p.basis === 'onsite' ? '纯场内配置：' : '未确认配置类型，按已有直接读数列示；') + '直接口径为主；场内 ETF 代理为独立对照。';
  if (p.primary === 'etf_proxy' && p.proxy_role === 'primary') return '场外配置：场内 ETF 代理为主要可读参考（非真实申赎）；直接口径独立列示，不代表场外基金整体。';
  if (p.proxy_role === 'supplementary') return '未确认配置类型或场内无直接读数：场内代理仅作独立参考，不建立主要结论。';
  return (p.templates && typeof p.templates[p.summary_key] === 'string' && p.templates[p.summary_key]) || '暂无可用资金面读数；原因见各口径，不填 0，也不假定完整。';
}

function renderFlows(data) {
  const flows = data.flows;
  const asOf = (flows && flows.as_of) || data.as_of || '—';
  const proxy = flows && flows.etf_proxy && typeof flows.etf_proxy === 'object' ? flows.etf_proxy : null;
  const dailyValid = flowsIsReadable(flows, false);
  let preview = presentationForFlows(flows);
  if (preview && !preview.reasons.length) {
    preview.reasons.push((preview.reason_codes || []).join('、') + '；判定依据：配置角色 ' + preview.basis + '；主要可读参考 ' + preview.primary + '；'
      + (proxy ? '代理可展示读数 ' + (flowsIsReadable(proxy, true) ? '有' : '无') : '代理未返回')
      + '；直接口径可展示读数 ' + (dailyValid ? '有' : '无') + '。');
  }
  let metaText = '暂无资金面数据';
  if (flows) metaText = '数据截至 ' + asOf + (preview ? ' · ' + ({ direct: '纯场内直接口径为主', mixed: '场内直接 / 场外代理分别列示', etf_proxy: '场外配置代理为主要可读参考', none: '暂无可用口径' })[preview.primary] + '；主次由配置角色决定' : ' · 沿用旧响应，按各口径独立列示');
  setMeta('flowsMeta', metaText);
  $('flowsBody').replaceChildren();
  if (!flows || typeof flows !== 'object') {
    $('flowsBody').replaceChildren(h('div', { class: 'lt-nodata' }, '暂无阶段资金面数据', h('span', { class: 'lt-nodata-sub' }, '接口未返回 flows，或本地份额与日线数据不可用。')));
    return;
  }
  const nodes = [];
  if (preview) nodes.push(h('div', { class: 'lt-notice lt-notice-info lt-role lt-exposure-flow-note', role: 'note', dataset: { primary: preview.primary, proxyRole: preview.proxy_role, directRole: preview.direct_role, basis: preview.basis } }, h('p', { id: 'flowPresentationSummary' }, presentationTemplate(preview)), h('p', null, preview.reasons.join('；'))));
  if (preview) {
    const directFirst = preview.primary === 'direct';
    const addDirect = () => preview.primary === 'direct' ? nodes.push(buildDirectPrimary(data, flows)) : nodes.push(buildDirectSecondary(data, flows, preview));
    if (directFirst) addDirect();
    if (proxy) nodes.push(buildEtfProxyBlock(proxy, data, preview, !dailyValid && preview.primary === 'direct'));
    else nodes.push(h('div', { class: 'lt-nodata' }, '场内 ETF 指数代理口径未返回。'));
    if (!directFirst) addDirect();
    if (preview.primary === 'direct') nodes.push(buildDirectPrimary(data, flows));
  } else if (proxy && dailyValid) {
    nodes.push(buildDirectPrimary(data, flows));
    nodes.push(buildEtfProxyBlock(proxy, data, null, false));
  } else if (proxy) {
    nodes.push(buildEtfProxyBlock(proxy, data, null, true));
    nodes.push(buildDirectSecondary(data, flows, preview));
  } else {
    nodes.push(buildDirectPrimary(data, flows));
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
  const devRules = rules.filter((r) => r.kind === 'deviation' || (r.kind === 'rebalance' && r.scope === 'targets') || (r.kind === 'rebalance_review' && r.scope === 'targets'));
  const ddRules = rules.filter((r) => r.kind === 'drawdown_review' || r.kind === 'drawdown' || (r.kind === 'rebalance' && r.scope === 'drawdown') || (r.kind === 'rebalance_review' && r.scope === 'drawdown'));
  const others = rules.filter((r) => !devRules.includes(r) && !ddRules.includes(r));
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

/* judgment */

const JUDGMENT_THRESHOLD_FIELDS = [
  ['valuation_low_pct', '估值偏低上界'],
  ['valuation_high_pct', '估值偏高下界'],
  ['duplicate_exposure_review_pct', '单指数重复暴露复核'],
  ['top1_review_pct', 'Top1 暴露复核'],
  ['top3_review_pct', 'Top3 暴露复核']
];
const JUDGMENT_TIER_TONE = { low: 'tier-low', neutral: 'tier-neutral', high: 'tier-high', insufficient: 'tier-insufficient' };
const JUDGMENT_NORMAL_TONE = 'muted';
const JUDGMENT_REVIEW_FLAG_TONE = 'info';
const JUDGMENT_CONC_TONE = { normal: JUDGMENT_NORMAL_TONE, elevated: JUDGMENT_REVIEW_FLAG_TONE, unevaluated: 'muted' };
const JUDGMENT_REVIEW_TONE = { increase_review: JUDGMENT_REVIEW_FLAG_TONE, decrease_review: JUDGMENT_REVIEW_FLAG_TONE, none: JUDGMENT_NORMAL_TONE, not_configured_target: 'muted', insufficient_data: 'muted' };
const JUDGMENT_RULE_TEXT = {
  overweight_and_high_valuation: 'R1：高于目标达到偏离阈值，且综合估值档位偏高',
  overweight_and_elevated_concentration: 'R2：高于目标达到偏离阈值，且集中度结论偏高',
  underweight_low_valuation_normal_concentration: 'R3：低于目标达到偏离阈值，且综合估值档位偏低、集中度结论正常'
};
const JUDGMENT_MISSING_TEXT = {
  deviation_pp: '未配置偏离容忍度（policy.deviation_pp）',
  valuation: '估值档位数据不足',
  concentration: '集中度结论未评估'
};
const JUDGMENT_REASON_TEXT = { value_missing: '当前值缺失', percentile_missing: '历史分位缺失' };

function judgeNum(v, d) {
  return isNum(v) ? fixed(v, d) : '—';
}

function judgePct(v, d = 1) {
  return isNum(v) ? fixed(v, d) + '%' : '—';
}

function judgeToneClass(tone) {
  return Object.values(JUDGMENT_TIER_TONE).concat(['muted', 'info']).includes(tone) ? tone : 'muted';
}

function judgeSourceText(field, source) {
  if (source === 'policy') return '自设（policy.' + field + '）';
  if (source === 'default') return '默认';
  return source ? String(source) : '未配置';
}

function judgeThresholdText(field, t, suffix = '%') {
  if (!t || typeof t !== 'object' || !isNum(t.value)) return '未配置';
  return fixed(t.value, 1) + suffix + ' · ' + judgeSourceText(field, t.source);
}

function judgeRuleLabel(rule) {
  if (rule === 'duplicate_index') return '单指数重复暴露';
  if (rule === 'top1') return 'Top1 暴露';
  if (rule === 'top3') return 'Top3 暴露';
  return rule || '复核条件';
}

function judgmentThresholdsBar(j) {
  const th = j.thresholds && typeof j.thresholds === 'object' ? j.thresholds : {};
  const items = JUDGMENT_THRESHOLD_FIELDS.map(([field, label]) => h('span', { class: 'lt-policy-item' },
    h('em', null, label),
    h('b', null, judgeThresholdText(field, th[field]))
  ));
  return h('div', { class: 'lt-policy-bar lt-judge-thresholds', role: 'group', 'aria-label': '判断支持阈值与来源' },
    h('span', { class: 'lt-judge-thresholds-title' }, '判断阈值（生效值 · 来源）'),
    ...items
  );
}

function buildJudgmentIndicator(title, ind0) {
  const ind = ind0 && typeof ind0 === 'object' ? ind0 : {};
  const available = ind.available === true;
  const src = srcLabel(ind.source) || '—';
  const meta = '来源 ' + src + ' · 截至 ' + (ind.as_of || '—') + ' · ' + windowText(ind.window);
  if (!available) {
    const reason = JUDGMENT_REASON_TEXT[ind.reason] || (ind.reason ? String(ind.reason) : '数据不足');
    return h('div', { class: 'lt-judge-ind-row is-missing' },
      h('div', { class: 'lt-judge-ind-head' }, h('b', null, title + ' 分位'), chip('数据不足', JUDGMENT_TIER_TONE.insufficient)),
      h('div', { class: 'lt-judge-ind-main' }, title + '：数据不足（' + reason + '）；当前值 ' + judgeNum(ind.current, 2) + '，分位 ' + judgePct(ind.percentile_pct) + '，缺失不按 0 或 50 代入'),
      h('div', { class: 'lt-judge-ind-sub' }, meta)
    );
  }
  return h('div', { class: 'lt-judge-ind-row' },
    h('div', { class: 'lt-judge-ind-head' }, h('b', null, title + ' 分位 ' + judgePct(ind.percentile_pct)), chip(ind.tier_label || ind.tier || '—', JUDGMENT_TIER_TONE[ind.tier] || 'muted')),
    h('div', { class: 'lt-judge-ind-main' }, '当前值 ' + judgeNum(ind.current, 2) + ' · 分位 ' + judgePct(ind.percentile_pct) + '（' + (ind.tier_label || '—') + '）'),
    h('div', { class: 'lt-judge-ind-sub' }, meta)
  );
}

function buildJudgmentValCard(v) {
  const tier = v.tier || 'insufficient';
  const tone = JUDGMENT_TIER_TONE[tier] || 'muted';
  const basis = Array.isArray(v.basis) ? v.basis.map((k) => String(k).toUpperCase()) : [];
  const missing = Array.isArray(v.missing) ? v.missing.map((k) => String(k).toUpperCase()) : [];
  const th = v.thresholds && typeof v.thresholds === 'object' ? v.thresholds : {};
  return h('article', { class: ('lt-rule lt-judge-val ' + judgeToneClass(tone)).trim(), 'aria-label': '估值档位：' + (v.index || v.index_code || '') + ' ' + (v.tier_label || tier) },
    h('p', { class: 'lt-judge-method-id' }, '实际方法：' + (typeof v.method === 'string' && v.method ? v.method : '方法未返回')),
    h('div', { class: 'lt-rule-head' },
      h('span', { class: 'lt-rule-title' }, v.index || v.index_code || '指数', v.index_code ? h('span', { class: 'lt-code-tag' }, v.index_code) : null),
      chip(v.tier_label || tier, tone)
    ),
    h('dl', { class: 'lt-rule-facts' },
      h('div', null, h('dt', null, '综合档位'), h('dd', null, v.tier_label || tier)),
      h('div', null, h('dt', null, '综合得分'), h('dd', null, isNum(v.score) ? (v.score > 0 ? '+' + v.score : String(v.score)) : '—')),
      h('div', null, h('dt', null, '计分依据'), h('dd', null, basis.length ? basis.join('、') : '无')),
      h('div', null, h('dt', null, '数据不足指标'), h('dd', null, missing.length ? missing.join('、') : '无')),
      h('div', null, h('dt', null, '数据截至'), h('dd', null, v.as_of || '—'))
    ),
    h('div', { class: 'lt-judge-ind' }, buildJudgmentIndicator('PE', v.pe), buildJudgmentIndicator('PB', v.pb)),
    h('p', { class: 'lt-judge-th-line' }, '本指数阈值：偏低 ≤ ' + judgeThresholdText('valuation_low_pct', th.low_pct) + '；偏高 ≥ ' + judgeThresholdText('valuation_high_pct', th.high_pct)),
    v.message ? h('p', { class: 'lt-rule-msg' }, v.message) : null
  );
}

function judgmentValuationNodes(list) {
  const items = Array.isArray(list) ? list.filter(Boolean) : [];
  const counts = { low: 0, neutral: 0, high: 0, insufficient: 0 };
  items.forEach((v) => { if (counts[v.tier] !== undefined) counts[v.tier] += 1; });
  return h('div', { class: 'lt-subblock lt-judge-block', id: 'judgmentValuation' },
    h('div', { class: 'lt-subhead' },
      h('h3', null, '估值档位（按指数） ',
        chip('偏低 ' + counts.low, counts.low ? JUDGMENT_TIER_TONE.low : 'muted'),
        chip('中性 ' + counts.neutral, 'muted'),
        chip('偏高 ' + counts.high, counts.high ? JUDGMENT_TIER_TONE.high : 'muted'),
        chip('数据不足 ' + counts.insufficient, counts.insufficient ? JUDGMENT_TIER_TONE.insufficient : 'muted')
      ),
      h('span', { class: 'lt-submeta' }, '单指标档位：分位 ≤ 偏低上界为偏低，≥ 偏高下界为偏高，其余中性；综合得分由可得指标分别计 −1 / 0 / +1 后求和，缺失指标不参与、不按 0 计')
    ),
    items.length
      ? h('div', { class: 'lt-rule-list' }, items.map(buildJudgmentValCard))
      : h('p', { class: 'lt-rule-note lt-judge-empty' }, '暂无可评估的持有指数：judgment.valuation 为空（当前没有已纳入聚合的指数暴露）。')
  );
}

function judgmentConcentrationNodes(conc0, method) {
  const conc = conc0 && typeof conc0 === 'object' ? conc0 : null;
  if (!conc) {
    return h('div', { class: 'lt-subblock lt-judge-block', id: 'judgmentConcentration' },
      h('div', { class: 'lt-subhead' }, h('h3', null, '集中度结论 '), h('span', { class: 'lt-submeta' }, '按已解析指数暴露判定')),
      h('p', { class: 'lt-rule-note lt-judge-empty' }, '暂无集中度结论数据（接口未返回 judgment.concentration）；其他读数照常展示。')
    );
  }
  const status = conc.status || 'unevaluated';
  const tone = JUDGMENT_CONC_TONE[status] || 'muted';
  const metrics = conc.metrics && typeof conc.metrics === 'object' ? conc.metrics : {};
  const th = conc.thresholds && typeof conc.thresholds === 'object' ? conc.thresholds : {};
  const partial = conc.partial_coverage === true;
  const methodRows = h('details', { class: 'lt-details lt-judge-method', open: true }, h('summary', null, '此处采用的方法与口径'), h('p', null, (method && typeof method === 'object' ? method.concentration : method) || '方法未返回'));
  const nodes = [];
  nodes.push(h('div', { class: 'lt-subhead' },
    h('h3', null, '集中度结论 ', h('code', { class: 'lt-judge-method-id' }, conc.method || conc.method_id || '方法未返回'), ' ',
      chip(conc.status_label || status, tone),
      partial ? chip('部分覆盖 · 仅代表已解析部分', 'warn') : null
    ),
    h('span', { class: 'lt-submeta' }, '按已解析指数暴露判定：任一重复暴露单指数达到阈值，或 Top1 / Top3 暴露达到阈值（含等于），结论为偏高；已解析权重为 0 时未评估')
  ));
  if (partial) {
    nodes.push(h('div', { class: 'lt-inline-warn lt-judge-partial', role: 'note' },
      '仅基于已解析指数暴露（覆盖 ' + judgePct(metrics.coverage_pct) + '），未解析权重不计入分子与分母，结论不代表整体组合。'));
  }
  if (status === 'unevaluated') {
    nodes.push(methodRows);
    nodes.push(h('div', { class: 'lt-guide-card lt-judge-empty' },
      h('h3', null, '未评估：暂无可解析的指数暴露（已解析权重 0.0%）'),
      h('p', null, conc.message || '集中度结论：未评估。暂无可解析的指数暴露（已解析权重 0.0%）。'),
      h('p', null, '未评估时不触发任何阈值。阈值设置：单指数重复暴露复核 ' + judgeThresholdText('duplicate_exposure_review_pct', th.duplicate_exposure_review_pct) + '；Top1 暴露复核 ' + judgeThresholdText('top1_review_pct', th.top1_review_pct) + '；Top3 暴露复核 ' + judgeThresholdText('top3_review_pct', th.top3_review_pct) + '。')
    ));
    return h('div', { class: 'lt-subblock lt-judge-block', id: 'judgmentConcentration' }, nodes);
  }
  const facts = h('dl', { class: 'lt-rule-facts lt-judge-metrics' },
    h('div', null, h('dt', null, 'Top1 指数暴露'), h('dd', null, judgePct(metrics.top1_index_pct))),
    h('div', null, h('dt', null, 'Top3 指数暴露'), h('dd', null, judgePct(metrics.top3_index_pct))),
    h('div', null, h('dt', null, '同指数重复暴露合计'), h('dd', null, judgePct(metrics.duplicate_exposure_pct))),
    h('div', null, h('dt', null, '单指数重复暴露最大'), h('dd', null, isNum(metrics.max_duplicate_index_pct) ? judgePct(metrics.max_duplicate_index_pct) : '无')),
    h('div', null, h('dt', null, '指数 HHI（已解析部分）/ 有效指数数'), h('dd', null, judgeNum(metrics.index_hhi, 3) + ' / ' + judgeNum(metrics.effective_n, 2))),
    h('div', null, h('dt', null, '已解析覆盖'), h('dd', null, judgePct(metrics.coverage_pct))),
    h('div', null, h('dt', null, 'Top3 指数'), h('dd', null, Array.isArray(metrics.top3_indices) && metrics.top3_indices.length ? metrics.top3_indices.join('、') : '—'))
  );
  const triggers = Array.isArray(conc.triggers) ? conc.triggers.filter(Boolean) : [];
  nodes.push(methodRows);
  nodes.push(h('div', { class: 'lt-subcard lt-judge-conc' },
    facts,
    h('p', { class: 'lt-judge-th-line' }, '本区阈值：单指数重复暴露复核 ≥ ' + judgeThresholdText('duplicate_exposure_review_pct', th.duplicate_exposure_review_pct) + '；Top1 暴露复核 ≥ ' + judgeThresholdText('top1_review_pct', th.top1_review_pct) + '；Top3 暴露复核 ≥ ' + judgeThresholdText('top3_review_pct', th.top3_review_pct)),
    triggers.length
      ? h('div', { class: 'lt-judge-triggers' },
          h('div', { class: 'lt-judge-subtitle' }, '触发的复核条件（' + triggers.length + ' 项）'),
          h('ul', { class: 'lt-bullet-list lt-judge-trigger-list' }, triggers.map((t) => h('li', null,
            chip(judgeRuleLabel(t.rule), JUDGMENT_REVIEW_FLAG_TONE),
            ' ',
            h('span', { class: 'lt-judge-trigger-text' }, t.message || '')
          )))
        )
      : h('p', { class: 'lt-rule-note lt-judge-no-trigger' }, '未达到任何复核阈值。'),
    conc.message ? h('p', { class: 'lt-rule-msg' }, conc.message) : null
  ));
  return h('div', { class: 'lt-subblock lt-judge-block', id: 'judgmentConcentration' }, nodes);
}

function rrMethod(item) {
  const method = state.data && state.data.judgment && state.data.judgment.method;
  const rules = method && typeof method === 'object' && method.rules;
  return item && Array.isArray(item.matched_rules) && item.matched_rules.length ? item.matched_rules.map((r) => rules && rules[r]).filter(Boolean).join('；') : '';
}

function buildJudgmentReviewCard(item) {
  const status = item.status || 'insufficient_data';
  const tone = JUDGMENT_REVIEW_TONE[status] || 'muted';
  const matched = Array.isArray(item.matched_rules) ? item.matched_rules : [];
  const missing = Array.isArray(item.missing) ? item.missing : [];
  const th = item.thresholds && typeof item.thresholds === 'object' ? item.thresholds : {};
  const devTh = th.deviation_pp && typeof th.deviation_pp === 'object' ? th.deviation_pp : {};
  const devTxt = isNum(devTh.value)
    ? '±' + fixed(devTh.value, 1) + ' pp · ' + judgeSourceText('deviation_pp', devTh.source)
    : '未配置（policy.deviation_pp）';
  let detail;
  if (matched.length) {
    detail = h('div', { class: 'lt-judge-rules' },
      h('div', { class: 'lt-judge-subtitle' }, '命中的复核规则'),
      h('ul', { class: 'lt-bullet-list lt-judge-rule-list' }, matched.map((r) => h('li', null, JUDGMENT_RULE_TEXT[r] || String(r))))
    );
  } else if (status === 'insufficient_data') {
    detail = h('div', { class: 'lt-judge-rules lt-judge-missing' },
      h('div', { class: 'lt-judge-subtitle' }, '判定所需输入不足'),
      h('ul', { class: 'lt-bullet-list' }, missing.length
        ? missing.map((m) => h('li', null, JUDGMENT_MISSING_TEXT[m] || String(m)))
        : h('li', null, '缺少必要输入'))
    );
  } else if (status === 'not_configured_target') {
    detail = h('p', { class: 'lt-rule-note lt-judge-config-note' }, '未配置该指数的自设目标权重（policy.targets），不做方向性复核。');
  } else {
    detail = h('p', { class: 'lt-rule-note lt-judge-config-note' }, '未命中任何复核规则（R1 / R2 / R3）。');
  }
  return h('article', { class: ('lt-rule lt-judge-review ' + judgeToneClass(tone)).trim(), dataset: { judgeTone: tone }, 'aria-label': '复核规则提示：' + (item.index || item.index_code || '') + ' ' + (item.status_label || status) },
    h('p', { class: 'lt-judge-method-id' }, '复核方法：' + (typeof item.method === 'string' && item.method ? item.method : rrMethod(item) || '方法未返回')),
    h('div', { class: 'lt-rule-head' },
      h('span', { class: 'lt-rule-title' }, item.index || item.index_code || '指数', item.index_code ? h('span', { class: 'lt-code-tag' }, item.index_code) : null),
      chip(item.status_label || status, tone)
    ),
    h('dl', { class: 'lt-rule-facts' },
      h('div', null, h('dt', null, '实际指数暴露'), h('dd', null, judgePct(item.actual_pct))),
      h('div', null, h('dt', null, '自设目标权重'), h('dd', null, isNum(item.target_pct) ? judgePct(item.target_pct) : '未配置目标')),
      h('div', null, h('dt', null, '偏离（实际 − 目标）'), h('dd', null, isNum(item.deviation_pp) ? fSignedPp(item.deviation_pp) : '—')),
      h('div', null, h('dt', null, '自设偏离容忍度'), h('dd', null, isNum(item.deviation_threshold_pp) ? '±' + fixed(item.deviation_threshold_pp, 1) + ' pp' : '未配置')),
      h('div', null, h('dt', null, '综合估值档位'), h('dd', null, item.valuation_tier_label || '—')),
      h('div', null, h('dt', null, '集中度结论'), h('dd', null, item.concentration_status_label || '—')),
      h('div', null, h('dt', null, '集中度覆盖'), h('dd', null, judgePct(item.coverage_pct)))
    ),
    detail,
    h('p', { class: 'lt-judge-th-line' }, '本项阈值：偏离 ' + devTxt + '；估值 偏低 ≤ ' + judgeThresholdText('valuation_low_pct', th.valuation_low_pct) + ' / 偏高 ≥ ' + judgeThresholdText('valuation_high_pct', th.valuation_high_pct) + '；单指数重复暴露复核 ≥ ' + judgeThresholdText('duplicate_exposure_review_pct', th.duplicate_exposure_review_pct) + '；Top1 暴露复核 ≥ ' + judgeThresholdText('top1_review_pct', th.top1_review_pct) + '；Top3 暴露复核 ≥ ' + judgeThresholdText('top3_review_pct', th.top3_review_pct)),
    item.message ? h('p', { class: 'lt-rule-msg' }, item.message) : null
  );
}

function judgmentRebalanceNodes(rr0) {
  const rr = rr0 && typeof rr0 === 'object' ? rr0 : {};
  const items = Array.isArray(rr.items) ? rr.items.filter(Boolean) : [];
  const sum = rr.summary && typeof rr.summary === 'object' ? rr.summary : {};
  const nodes = [];
  nodes.push(h('div', { class: 'lt-subhead' },
    h('h3', null, '复核规则提示（按指数） ',
      chip('触发增加敞口复核 ' + (isNum(sum.increase_review) ? sum.increase_review : 0), sum.increase_review ? JUDGMENT_REVIEW_FLAG_TONE : 'muted'),
      chip('触发降低敞口复核 ' + (isNum(sum.decrease_review) ? sum.decrease_review : 0), sum.decrease_review ? JUDGMENT_REVIEW_FLAG_TONE : 'muted'),
      chip('无规则触发 ' + (isNum(sum.none) ? sum.none : 0), 'muted'),
      chip('未配置目标 ' + (isNum(sum.not_configured_target) ? sum.not_configured_target : 0), 'muted'),
      chip('数据不足 ' + (isNum(sum.insufficient_data) ? sum.insufficient_data : 0), 'muted')
    ),
    h('span', { class: 'lt-submeta' }, '共 ' + (isNum(sum.total) ? sum.total : items.length) + ' 条 · 仅按你自设的目标、偏离容忍度与固定规则判定')
  ));
  nodes.push(h('details', { class: 'lt-details lt-judge-method', open: true }, h('summary', null, '此处采用的复核规则方法'), h('p', null, (rr.method && typeof rr.method === 'object' ? rr.method.rebalance_review : rr.method) || (items.length && items[0].method ? '方法标识：' + items[0].method : '此区的方法说明未返回；下列阈值来源仅按实际字段展示。'))));
  if (rr.note) nodes.push(h('p', { class: 'lt-rule-note lt-judge-note' }, rr.note));
  if (!items.length) {
    nodes.push(h('p', { class: 'lt-rule-note lt-judge-empty' }, '暂无可复核的已纳入持有指数（当前没有已解析的指数暴露）；未配置目标时不做方向性判定。'));
  } else {
    nodes.push(h('div', { class: 'lt-rule-list' }, items.map(buildJudgmentReviewCard)));
  }
  return h('div', { class: 'lt-subblock lt-judge-block', id: 'judgmentRebalance' }, nodes);
}

function judgmentMethodNodes(j) {
  const m = j.method && typeof j.method === 'object' ? { ...j.method } : j.method;
  const rows = [['valuation', '估值档位'], ['concentration', '集中度结论'], ['rebalance_review', '复核规则']]
    .filter(([key]) => typeof m[key] === 'string' && m[key])
    .map(([key, title]) => h('div', null, h('dt', null, title), h('dd', null, m[key])));
  if (!rows.length) return null;
  return h('details', { class: 'lt-details lt-judge-method', open: true },
    h('summary', null, '固定计算方法（方法与关键口径始终显示）'),
    h('dl', { class: 'lt-judge-method-list' }, rows)
  );
}

function renderJudgment(data) {
  setMeta('judgmentMeta', '固定规则 + 用户自设阈值 · 仅事实归纳与规则触发结果');
  const j = data && data.judgment;
  if (!j || typeof j !== 'object') {
    $('judgmentBody').replaceChildren(h('p', { class: 'lt-rule-note lt-judge-empty' }, '暂无判断支持数据（接口未返回 judgment 字段）；其余事实读数照常展示。'));
    return;
  }
  const disclaimer = typeof j.disclaimer === 'string' && j.disclaimer ? j.disclaimer : '以下档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议。';
  const nodes = [
    h('div', { class: 'lt-inline-warn lt-judge-disclaimer', role: 'note' }, disclaimer),
    judgmentThresholdsBar(j),
    judgmentValuationNodes(j.valuation),
    judgmentConcentrationNodes(j.concentration, j.method),
    judgmentRebalanceNodes(j.rebalance_review),
    judgmentMethodNodes(j)
  ];

  nodes.push(h('div', { class: 'lt-fineprint' },
    h('p', null, '以上档位、集中度结论与复核提示仅由公开数据与用户自设阈值按固定规则计算，是事实归纳与规则触发结果，不构成投资建议；页面不输出任何交易指令或收益预测。')
  ));
  $('judgmentBody').replaceChildren(...nodes);
}


/* write policies */
let sessionPromise = null;
const pendingWrite = { action: null, retry: false, auth: false, ticket: 0 };

function writeModeLabel() {
  const w = state.write;
  if (w.policy === 'off') return '只读模式';
  if (w.writable !== true) return w.policy === 'trusted_proxy' ? '未获写入入口' : '此入口只读 · 本机直连可写';
  return w.policy === 'trusted_proxy' ? (w.session ? '写会话已开启 · 仅此页内存' : '写会话锁定') : '本机直写';
}

function renderWriteMode() {
  if (state.historyReadonly) return;
  const w = state.write;
  const canWrite = w.writable === true && ['local', 'trusted_proxy'].includes(w.policy);
  const edit = $('editFundsBtn');
  const showEdit = canWrite && !state.historyReadonly;
  edit.disabled = !showEdit;
  edit.hidden = !showEdit;
  edit.classList.toggle('hidden', !showEdit);
  if (w.policy === 'off') state.write.session = null;
  const badge = $('writeModeBadge');
  if (badge) {
    badge.hidden = false;
    badge.textContent = writeModeLabel();
    badge.dataset.policy = w.policy || 'unknown';
  }
  if (!canWrite) {
    state.write.session = null;
    const closing = document.querySelector('#fundEditDrawer:not(.hidden)');
    if (closing && fundEditor.busy !== true) {
      fundEditor.open = false;
      closing.classList.add('hidden');
      closing.setAttribute('aria-hidden', 'true');
      $('fundEditMask').classList.add('hidden');
      closeWriteAuth(false);
    }
    if ($('fundEditMask')) $('fundEditMask').hidden = true;
  }
  updateRefreshButton();
  editorBusy(fundEditor.busy === true);
}

async function loadWriteMode() {
  try {
    const w = await longtermApiRequest(API + '/write_policy', { method: 'GET' }, 15000);
    if (!w || typeof w !== 'object') throw new Error('写策略接口未返回有效数据');
    state.write = { writable: w.writable === true && ['local', 'trusted_proxy'].includes(w.policy),
      policy: typeof w.policy === 'string' ? w.policy : '', session: null, password: null,
      passwordHeader: typeof w.password_header === 'string' ? w.password_header : '',
      sessionHeader: typeof w.session_header === 'string' ? w.session_header : '' };
  } catch (err) {
    state.write = { writable: false, policy: '', session: null, password: null };
    showToast('暂未确认写权限，读取不受影响。', 'info', 7000);
  }
  state.loading = false;
  renderWriteMode();
}

function writeHeaders() {
  const headers = {};
  const w = state.write;
  if (w.session && typeof w.sessionHeader === 'string' && w.sessionHeader && typeof w.session.lease === 'string') headers[w.sessionHeader] = w.session.lease;
  return headers;
}

function closeWriteAuth(focus = true) {
  const box = $('writeAuth');
  if (!box) return;
  box.classList.add('hidden');
  box.hidden = true;
  $('writeAuthEntry').replaceChildren();
  if (focus && fundEditor.open) $('fundEditDrawer').focus();
}

function writeAuthMessage(error) {
  if ($('writeAuthPolicy')) $('writeAuthPolicy').textContent = '当前写策略：' + state.write.policy + '（trusted_proxy 需要独立写口令；正文读取不需要此授权）。';
  $('writeAuthError').textContent = error || '';
  $('writeAuthError').hidden = !error;
  const canContinue = !sessionPromise && ((pendingWrite.action && pendingWrite.auth) || !!state.write.session);
  $('writeAuthContinue').disabled = !canContinue;
  $('writeAuthContinue').hidden = !pendingWrite.action;
  $('writeAuthContinue').textContent = sessionPromise ? '正在验证…' : state.write.session ? '继续原操作' : '重新验证并继续';
}

function showWriteAuth(retry, message) {
  const box = $('writeAuth');
  const old = $('fundWritePassword');
  const initialState = !!state.write.session || sessionPromise !== null;
  if (pendingWrite.action) retry = pendingWrite.retry || initialState || !$('writeAuthForm');
  if (retry || !$('writeAuthForm') || !pendingWrite.auth) {
    if (old) { old.value = ''; old.parentElement?.remove(); }
    pendingWrite.ticket += 1;
    pendingWrite.retry = retry;
    pendingWrite.auth = true;
    const input = h('input', { type: 'password', id: 'fundWritePassword', name: 'fund-write-password', autocomplete: 'off', 'aria-label': '独立写口令', placeholder: '独立写口令（仅保存在本页内存）' });
    const form = h('form', { class: 'fund-editor-actions', id: 'writeAuthForm' });
    form.append(h('label', null, '独立写口令 ', input), h('button', { type: 'submit', class: 'lt-btn lt-btn-accent', id: 'fundWriteAuthBtn' }, '验证并继续'));
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      if (sessionPromise) return;
      const secret = input.value;
      input.value = '';
      state.write.password = secret;
      if (!state.write.password) { input.value = ''; writeAuthMessage('请输入独立写口令。'); input.focus(); return; }
      retryPendingWrite(false, pendingWrite.retry);
    });
    $('writeAuthEntry').replaceChildren(form);
  }
  box.hidden = false;
  box.classList.remove('hidden');
  $('writeAuth').style.display = 'block';
  box.scrollIntoView({ block: 'nearest' });
  $('writeAuth').style.display = '';
  writeAuthMessage(message || (retry ? '写会话已过期或失效，请重新验证；原操作尚未执行。' : '此操作需要独立写口令，验证通过后会继续原操作。'));
  $('fundWritePassword').focus();
}

async function retryPendingWrite(forgetPassword = false, retry = true) {
  if (sessionPromise) return;
  if (forgetPassword) { state.write.session = null; state.write.password = null; }
  if (!pendingWrite.action) { closeWriteAuth(); return; }
  showWriteAuth(retry, retry ? '请重新验证独立写口令。' : '独立写口令验证与操作继续。');
  if (state.write.password) await ensureWriteSession(retry);
}

function finishPendingWrite() {
  const action = pendingWrite.action;
  if (pendingWrite.auth && $('fundWriteAuthBtn')?.disabled) return '';
  pendingWrite.action = null;
  pendingWrite.auth = false;
  pendingWrite.retry = false;
  closeWriteAuth();
  return action;
}

function credentialHeaders(secret) {
  const name = state.write.passwordHeader;
  if (!name || typeof name !== 'string' || typeof secret !== 'string' || !secret) return {};
  return { [name]: secret };
}

async function ensureWriteSession(retry = false) {
  if (state.write.writable !== true) return false;
  if (state.write.policy === 'local') return true;
  if (state.write.policy !== 'trusted_proxy') return false;
  if (state.write.session) return true;
  if (sessionPromise) return sessionPromise;
  const previousPromise = sessionPromise; let resumeAction = null;
  let resolveOwner = null;
  const myPromise = new Promise((resolve) => { resolveOwner = resolve; });
  sessionPromise = myPromise;
  const run = (async () => {
    if (typeof state.write.password !== 'string' || !state.write.password) {
      editorStatus(retry ? '短期写会话失效。草稿保留；请在页面授权框重新验证。' : '', 'is-run');
      showWriteAuth(retry);
      return false;
    }
    try {
      const lease = await longtermApiRequest(API + '/write_session', { method: 'POST',
        headers: { 'Content-Type': 'application/json', ...credentialHeaders(state.write.password) }, body: '{}' }, 15000);
      if (!lease || typeof lease.lease !== 'string' || !lease.lease
          || (typeof lease.session_header === 'string' && lease.session_header && lease.session_header !== state.write.sessionHeader)) throw new Error('未取得可用的短期写会话');
      state.write.session = { lease: lease.lease };
      renderWriteMode();
      editorStatus('写会话已开启；授权过期或页面刷新后需重新验证，草稿保留。', 'is-run');
      if (pendingWrite.action) resumeAction = finishPendingWrite();
      if (pendingWrite.action && !resumeAction) { resolveOwner(false); finish(); return false; }
      return true;
    } catch (err) {
      state.write.session = null;
      if (err.code === 'WRITE_AUTH_FAILED' || err.code === 'WRITE_DISABLED') state.write.password = null;
      renderWriteMode();
      const explanation = err.code === 'WRITE_DISABLED' ? '写权限不可用；核对 LONGTERM_WRITE_POLICY、独立写口令与可信入口设置。'
        : err.code === 'WRITE_AUTH_FAILED' ? '独立写口令错误，原操作未执行。' : err.message || '写入口不可用。';
      editorStatus('写入未获授权，草稿与版本保留。', 'is-err');
      showWriteAuth(retry, explanation);
      return false;
    }
  })();
  let finish = () => {};
  const settleOwn = new Promise((resolve) => { finish = resolve; });
  const owner = Promise.race([run.then((value) => ({value, resumed:false})), settleOwn.then(() => ({value:true, resumed:true}))]);
  owner.then(({value}) => { resolveOwner(value); });
  let outcome = null;
  try {
    outcome = await owner;
  } finally {
    if (sessionPromise === myPromise) {
      sessionPromise = previousPromise;
      if ($('writeAuth') && !$('writeAuth').hidden) writeAuthMessage($('writeAuthError') ? $('writeAuthError').textContent : '');
    }
  }
  if (outcome.resumed) return true;
  if (outcome.value === true && resumeAction) {
    if (resumeAction === 'refresh') await startRefresh();
    else if (resumeAction === 'save' && fundEditor.open) await saveFundEditor();
  }
  return outcome.value;
}

function writeModeUnavailable() {
  state.write.session = null;
  if (state.write.policy === 'off') state.write.password = null;
  renderWriteMode();
  if (state.write.policy === 'off' || state.write.writable !== true) {
    const why = state.write.policy === 'off' ? '当前为只读模式（off）。' : '此入口未获写权限，本机直连或可信入口配置以服务为准。';
    if (pendingWrite.action) { const action = pendingWrite.action; pendingWrite.action = null; pendingWrite.retry = false; pendingWrite.auth = false; closeWriteAuth(); showToast(why + '未执行写操作，原草稿保留。', 'error', 8000); return; }
    return why;
  }
  showWriteAuth(true, '写会话已失效或被拒绝，原操作未执行。请重新验证后继续。');
  return '写入被拒绝（' + (pendingWrite.action || 'unknown') + '），原操作尚未执行。';
}

function writeFailure(err) {
  state.write.session = null;
  if (err.code === 'WRITE_AUTH_FAILED') state.write.password = null;
  renderWriteMode();
  if (err.status === 401 || err.status === 403) {
    const why = err.code === 'WRITE_DISABLED' ? '服务只读或未启用写口令；需 LONGTERM_WRITE_POLICY=trusted_proxy、独立 LONGTERM_WRITE_PASSWORD 与可信网关配置。'
      : err.code === 'WRITE_AUTH_FAILED' ? '写口令验证失败。' : '写会话缺失或过期，或入口未受信任。';
    return why + ' 核对部署后重新验证；草稿与版本保留，不清空旧版本绕过。';
  }
  return err.message || '写操作失败';
}

const fundEditor = {
  open: false, config: null, draft: [], snapshot: '', snapshotBase: null,
  indexes: [], resolution: new Map(), revision: null, preview: null,
  busy: false, state: 'idle', loadSeq: 0, remote: null
};

function editorMsg(text, isErr) {
  const box = $('fundAddMsg');
  box.textContent = text || '';
  box.classList.toggle('is-err', !!isErr);
}

function editorStatus(text, tone) {
  const box = $('fundEditStatus');
  box.classList.remove('hidden', 'is-ok', 'is-err', 'is-run');
  if (tone) box.classList.add(tone);
  box.textContent = text || '';
  box.hidden = false;
  box.style.display = '';
}

function setDraftState(next, text) {
  fundEditor.state = next;
  const box = $('fundEditStatus');
  box.dataset.draftState = next;
  box.hidden = false;
  if (text) editorStatus(text, next === 'saved' ? 'is-ok' : ['invalid', 'load_failed', 'conflict'].includes(next) ? 'is-err' : 'is-run');
  box.querySelector('.draft-state-label')?.remove();
  const labels = { idle: '等待读取', loading: '读取配置中', dirty: '草稿未保存', saving: '正在保存', saved: '已保存', conflict: '版本冲突 · 草稿保留', invalid: '校验失败 · 草稿保留', load_failed: '读取失败 · 草稿不可写' };
  if (box.textContent.trim()) box.append(h('span', { class: 'draft-state-label' }, ' ｜ 状态：' + (labels[next] || next)));
  editorBusy(['loading', 'saving'].includes(next));
  $('fundSaveBtn').disabled = ['loading', 'saving', 'load_failed', 'conflict'].includes(next) || !state.write.writable;
}

function editorBusy(busy) {
  fundEditor.busy = busy === true;
  const locked = !!busy;
  ['fundLookupBtn', 'fundAddBtn', 'fundEditClose'].forEach((id) => { if ($(id)) $(id).disabled = locked; });
  $('fundEditDrawer').querySelectorAll('.fund-row select, .fund-row input, .fund-row button').forEach((el) => {
    el.disabled = locked || Boolean(el.id && el.id.startsWith('fundRestore-') && el.dataset.hasExplicit !== 'true');
  });
  $('fundSaveBtn').disabled = locked || !state.write.writable || ['loading', 'load_failed', 'conflict'].includes(fundEditor.state);
  $('fundResetBtn').disabled = locked || !fundEditor.snapshot || ['conflict', 'load_failed', 'loading'].includes(fundEditor.state);
  $('fundCodeInput').disabled = locked;
  $('fundResetBtn').title = '恢复本次读取的配置基线；不会改变配置修订号，也不等同服务端并发合并。';
}

function overviewFundOf(code) {
  const list = state.data && state.data.state === 'ready' && Array.isArray(state.data.funds) ? state.data.funds : [];
  return list.find((f) => f && f.code === code) || null;
}

function resolutionOf(code) {
  const r = fundEditor.resolution.get(code);
  if (r) return r;
  const ov = overviewFundOf(code);
  return ov ? { code, index_code: ov.index_code || '', index: ov.index || '', source: ov.index_source,
    status: ov.status, mapping_mode: ov.mapping_mode, warnings: ov.warnings, type: ov.type, supported: ov.supported } : null;
}

function explicitIndexOf(it) { return it.index_code || it.index || ''; }

function indexCodeOfDraft(it) {
  if (it.index_code) return it.index_code;
  if (typeof it.index === 'string' && it.index) {
    const hit = fundEditor.indexes.find((ix) => ix.name === it.index || ix.code === it.index);
    return hit ? hit.code : it.index;
  }
  return '';
}

function resolvedIndexForDraft(it) {
  const explicit = indexCodeOfDraft(it);
  if (explicit) return { code: explicit, source: 'config', explicit: true };
  const r = resolutionOf(it.code);
  return r ? { code: r.index_code || '', index: r.index || '', source: r.source || null, status: r.status || null, mapping: r.mapping_mode || null, explicit: false } : null;
}

function isIndexFund(it) {
  const r = resolutionOf(it.code);
  const ov = overviewFundOf(it.code);
  if (r && r.type && r.type !== 'unknown') {
    if (!it.index && (it.index_code === undefined || (r.mapping_mode === 'manual_proxy' && r.index_source === 'config'))) return String(r.type).includes('指数型-股票');
    return String(r.type).includes('指数型-股票');
  }
  const ovMeta = (state.data?.funds || []).find((f) => f.code === it.code);
  if (ovMeta && ovMeta.type && ovMeta.type !== 'unknown') return String(ovMeta.type).includes('指数型-股票');
  return it._kind ? it._kind === 'index' : true;
}

function hasWeight(it) { return it.weight !== null && it.weight !== undefined && it.weight !== ''; }

function editorSummary() {
  const box = $('fundEditSummary');
  const draft = fundEditor.draft;
  const n = draft.length;
  const filled = draft.filter(hasWeight).length;
  const indexes = new Set(draft.map(explicitIndexOf).filter(Boolean));
  let weightText = '—';
  if (n === 0) weightText = '未配置';
  else if (filled === 0) weightText = '等权（全部留空）';
  else if (filled === n) weightText = '按相对权重（归一化）';
  else weightText = '权重不完整';
  box.replaceChildren(
    h('span', null, '共 ', h('b', null, String(n)), ' 只'),
    h('span', null, '权重 ', h('b', null, String(filled === n && n > 0 ? n : filled)), filled === n && n > 0 ? ' 只已填' : ''),
    h('span', null, '权重口径 ', weightText),
    h('span', null, '手动指定 ', h('b', null, String(indexes.size)), ' 类指数'),
    fundEditor.revision ? h('span', { class: 'lt-judge-method-id', id: 'configRevisionLabel' }, '配置修订号：' + fundEditor.revision) : null
  );
}

function editorDirty() { return !!fundEditor.snapshot && JSON.stringify(fundEditor.draft) !== fundEditor.snapshot; }

function setEditorRevisionLabel(revision) {
  const current = $('configRevisionLabel');
  const label = `配置修订号：${revision}`;
  if (current) { current.textContent = label; return; }
  $('fundEditSummary')?.append(h('span', { class: 'lt-judge-method-id', id: 'configRevisionLabel' }, label));
}

function draftChanged() {
  if (!fundEditor.busy && fundEditor.open) {
    $('fundAuditBtn').style.display = 'none';
    setDraftState('dirty');
    editorSummary();
  }
}

function editorPayload() {
  return { version: 1, funds: fundEditor.draft.map((it) => ({ ...it })), ...(fundEditor.config && fundEditor.config.policy ? { policy: fundEditor.config.policy } : {}) };
}

function renderFundEditor() {
  const list = $('fundEditList');
  const focused = document.activeElement && list.contains(document.activeElement) ? document.activeElement.id : '';
  const scrollTop = $('fundEditDrawer').querySelector('.wd-body')?.scrollTop || 0;
  list.replaceChildren();
  const draft = fundEditor.draft;
  $('fundEditEmpty').hidden = draft.length !== 0;
  editorSummary();
  draft.forEach((it, index) => {
    const r = resolutionOf(it.code);
    const ov = overviewFundOf(it.code);
    const name = (ov && ov.name) || it.name || it.code;
    const typeText = (ov && ov.type) || it._type || '';
    const isIndex = isIndexFund(it);
    const manual = explicitIndexOf(it);
    const explicitCode = indexCodeOfDraft(it);
    const resolved = resolvedIndexForDraft(it);
    const row = h('div', { class: 'fund-row' });
    row.append(h('div', { class: 'fund-row-main' },
      h('div', { class: 'fund-row-name' }, name),
      h('div', { class: 'fund-row-sub' }, h('code', null, it.code), typeText ? h('span', null, '· ' + typeText) : null,
        r && r.mapping_mode === 'manual_proxy' ? chip('参考指数代理', 'warn') : null,
        r && r.mapping_mode === 'tracked_index' ? chip('按跟踪指数', 'accent') : null)
    ));
    const intent = h('select', { id: 'fundIntent-' + it.code, 'aria-label': name + ' 的显式指数配置' });
    intent.append(h('option', { value: 'auto' }, isIndex ? '自动跟踪（不写入显式指数）' : manual ? '不指定参考指数（取消代理）' : '未指定参考指数（不参与指数聚合）'));
    fundEditor.indexes.forEach((ix) => intent.append(h('option', { value: ix.code }, (isIndex ? '手动跟踪指定指数 ' : '手动参考指数 ') + ix.name + '（' + ix.code + '）')));
    if (explicitCode && !fundEditor.indexes.some((ix) => ix.code === explicitCode)) intent.append(h('option', { value: explicitCode }, '历史显式指数 ' + explicitCode + '（仅展示，不入聚合）'));
    intent.value = explicitCode || 'auto';
    intent.disabled = fundEditor.busy;
    const intentNote = (manual ? (isIndex ? '指定跟踪指数，权重修改不固化自动识别。' : '手动参考指数仅作代理，非真实持仓穿透或净值。') :
      (isIndex ? '不写入参考指数，后台识别与降级规则优先。' : '未指定参考指数：该非指数型基金不计入指数聚合（通常 unsupported、mapping_mode=null）。'));
    const shown = resolved && resolved.code ? (manual ? '手动配置 ' : '自动识别只读 ') + (resolved.index ? resolved.index + ' · ' : '') + resolved.code + '（' + indexSourceLabel(resolved.source) + '）' : '当前展示：' + (r && r.status === 'degraded' ? '待解析 / 降级' : '缺失 / 未指定') + '，仅来自后台解析';
    const intentFact = '配置：' + (manual ? (isIndex ? '手动跟踪指数 ' : '手动参考指数 ') + manual : (isIndex ? '自动跟踪' : '未指定参考指数（待解析）')) + ' · ' + shown + '。' + intentNote;
    const selectIntent = (value, confirm) => {
      const apply = () => {
        if (value === 'auto' || value === '') { delete it.index_code; delete it.index; }
        else { it.index_code = value; delete it.index; }
        draftChanged(); renderFundEditor();
        editorMsg(value === 'auto' || value === '' ? '已把本地草稿改为自动跟踪或未指定参考指数；此变更不影响后台解析的只读展示。' : '已指定本地草稿显式指数；核对后主动保存。', false);
      };
      const holder = row.querySelector('.fund-row-intent');
      holder.querySelector('.fund-restore-confirm')?.remove();
      if (!confirm) { apply(); return; }
      const warning = isIndex ? '「恢复自动」将清除本基金 index 与 index_code，保存后跟踪由后台识别。' : '「取消参考指数」将移除显式参考指数，非指数基金恢复未指定（通常不参与聚合），不凭缓存回退旧参考指数。';
      holder.append(h('div', { class: 'fund-restore-confirm' }, h('p', { role: 'note' }, warning),
        h('button', { id: 'fundRestoreConfirm-' + it.code, type: 'button', class: 'wd-btn wd-btn-accent', on: { click: apply } }, isIndex ? '确认恢复自动跟踪' : '确认取消参考指数'),
        h('button', { type: 'button', class: 'wd-btn', on: { click: () => { intent.value = explicitCode || 'auto'; holder.querySelector('.fund-restore-confirm')?.remove(); } } }, '取消')));
    };
    intent.addEventListener('change', () => {
      if (intent.value === explicitCode) return;
      if (intent.value === 'auto' && manual) selectIntent('auto', true); else selectIntent(intent.value);
    });
    const restore = h('button', { type: 'button', class: 'wd-btn', id: 'fundRestore-' + it.code, on: { click: () => selectIntent('auto', true) } }, isIndex ? '恢复自动跟踪' : '取消参考指数');
    restore.dataset.hasExplicit = explicitCode ? 'true' : 'false';
    restore.disabled = !manual || fundEditor.busy;
    const wInput = h('input', { type: 'number', min: '0', step: 'any', inputmode: 'decimal', 'aria-label': name + ' 的相对权重', placeholder: '留空=等权' });
    if (hasWeight(it)) wInput.value = String(it.weight);
    wInput.disabled = fundEditor.busy;
    wInput.addEventListener('input', () => {
      const raw = wInput.value.trim();
      if (raw === '') delete it.weight; else it.weight = Number(raw);
      draftChanged();
    });
    row.append(h('label', { class: 'fund-weight-wrap' }, '权重', wInput), restore, h('button', {
      type: 'button', class: 'wd-del', title: '从草稿移除', 'aria-label': '移除 ' + name, disabled: fundEditor.busy,
      on: { click: () => { draft.splice(index, 1); draftChanged(); renderFundEditor(); } }
    }, '×'));
    row.append(h('div', { class: 'fund-row-intent', dataset: { fundCode: it.code, manual: manual ? 'true' : 'false' } }, h('p', null, intentFact), intent));
    row.append(h('div', { class: 'fund-row-intent fund-readonly-resolve' }, r && r.status === 'unsupported' ? '此基金不参与聚合；可在上方主动指定受支持的参考指数。' : r && r.status === 'degraded' ? '元数据未确认；即使保留显式指数也仅展示，保存后可按提示刷新核对。' : '展示解析仅用于对照，不写回草稿。'));
    list.append(row);
  });
  if (focused) $(focused)?.focus({ preventScroll: true });
  if (scrollTop) { const body = $('fundEditDrawer').querySelector('.wd-body'); if (body) body.scrollTop = scrollTop; }
}

function renderFundPreview() {
  const box = $('fundPreview');
  const info = fundEditor.preview;
  if (!info) { box.hidden = true; box.classList.add('hidden'); return; }
  $('fundPreviewName').textContent = info.name + '（' + info.code + '）· ' + info.type + ' · 识别结果只用于预选展示，不写入配置';
  const sel = $('fundIndexSel');
  sel.replaceChildren();
  const indexFund = info.kind === 'index';
  sel.append(h('option', { value: 'auto' }, indexFund ? '自动跟踪（不写入参考指数）' : '不指定参考指数（不入指数聚合）'));
  fundEditor.indexes.forEach((ix) => sel.append(h('option', { value: ix.code }, (indexFund ? '显式跟踪指定指数 ' : '显式参考指数 ') + ix.name + '（' + ix.code + '）')));
  sel.value = 'auto';
  box.hidden = false;
  box.classList.remove('hidden');
}

function resetFundPreview() {
  fundEditor.preview = null;
  $('fundWeightInput').value = '';
  renderFundPreview();
}

function adoptConfig(data, recovery = false) {
  const cfg = data && data.config;
  if (!cfg || !Array.isArray(cfg.funds) || typeof data.config_revision !== 'string' || !data.config_revision) throw new Error('配置读取响应缺失 funds 或 config_revision；未写入任何空草稿');
  fundEditor.config = JSON.parse(JSON.stringify(cfg));
  fundEditor.config.version = 1;
  fundEditor.revision = data.config_revision;
  fundEditor.draft = fundEditor.config.funds.map((f) => ({ ...f }));
  fundEditor.snapshotBase = fundEditor.draft.map((f) => ({ ...f }));
  fundEditor.snapshot = JSON.stringify(fundEditor.draft);
  fundEditor.indexes = Array.isArray(data.indexes) ? data.indexes : [];
  fundEditor.resolution = new Map((Array.isArray(data.resolution) ? data.resolution : []).filter((r) => r && r.code).map((r) => [r.code, r]));
  fundEditor.remote = null;
  resetFundPreview();
  setDraftState(recovery ? 'dirty' : 'idle', recovery ? '已重新读取最新配置作为当前草稿基线，未自动保存。' : '');
  renderFundEditor();
}

async function loadEditableConfig() {
  const seq = ++fundEditor.loadSeq;
  editorMsg('', false);
  fundEditor.draft = [];
  $('fundEditList').replaceChildren(h('p', null, '配置读取中…'));
  $('configRevisionLabel')?.remove();
  $('fundEditEmpty').hidden = true;
  setDraftState('loading');
  editorSummary();
  try {
    const data = await longtermApiRequest(API + '/config', { method: 'GET' }, 15000);
    if (seq !== fundEditor.loadSeq) return;
    adoptConfig(data, false);
  } catch (err) {
    if (seq !== fundEditor.loadSeq) return;
    fundEditor.draft = [];
    $('fundEditList').replaceChildren();
    $('fundEditEmpty').hidden = true;
    setDraftState('load_failed', '配置读取失败：' + (err.message || '未取得有效响应') + '。草稿区禁用保存，不以空草稿或旧版本覆盖；可重试或复制/导出草稿。请先检查原文件。');
    $('fundEditStatus').append(h('div', { class: 'fund-editor-actions' }, h('button', { type: 'button', class: 'wd-btn', id: 'fundReloadBtn', on: { click: () => loadEditableConfig() } }, '重试读取配置')));
    editorSummary();
  }
}

function sameValue(a, b) { return JSON.stringify(a ?? null) === JSON.stringify(b ?? null); }
function policyEqual(a, b) { return JSON.stringify(a ?? null) === JSON.stringify(b ?? null) || JSON.stringify((a ?? null) && typeof a === 'object' && !Array.isArray(a) && Object.keys(a).length === 0 ? null : a ?? null) === JSON.stringify(b ?? null); }


function renderDiff(before, next) {
  const base = before, remote = next;
  const since = (list, code) => list.find((f) => f.code === code) || null;
  const changedCodes = [...new Set([...base, ...remote].map((f) => f.code))].filter((code) => !sameValue(since(base, code), since(remote, code)));
  const draftView = h('details', { class: 'fund-editor-diff', open: true },
    h('summary', null, '本地草稿（未保存）'),
    h('div', { class: 'lt-sr', id: 'draftPreserved' }, JSON.stringify(fundEditor.draft)),
    fundEditor.draft.map((f) => h('p', null, JSON.stringify(f))));
  return h('div', { class: 'fund-editor-diff', role: 'group', 'aria-label': '服务端变更差异', dataset: { draftCopy: JSON.stringify(fundEditor.draft) } },
    h('strong', null, '并发冲突：服务端已更新，您的草稿与版本均未改变。'),
    h('p', null, '请核对下列服务端改动与本地草稿；最新的值尚未应用。重新读取会丢弃草稿，须明确确认；合并须逐项选择，未自动保存。'),
    h('p', { class: 'lt-judge-method-id' }, '当前保留原修订号 ' + fundEditor.revision + ' · 最新响应 ' + (fundEditor.remote && fundEditor.remote.revision || '未返回')),
    h('dl', null, ...changedCodes.map((code) => h('div', null, h('dt', null, code),
      h('dd', null, h('strong', null, '打开时基线：'), h('pre', null, JSON.stringify(since(base, code))), h('strong', null, '最新快照：'), h('pre', null, JSON.stringify(since(remote, code))))))),
    draftView,
    h('div', { class: 'fund-editor-actions' },
      h('button', { type: 'button', class: 'wd-btn', id: 'fundReloadDiscardBtn', disabled: fundEditor.busy, on: { click: () => confirmReloadNewest() } }, '重新读取最新配置（确认后丢弃草稿）'),
      h('button', { type: 'button', class: 'wd-btn', on: { click: () => $('fundExportBtn').click() } }, '复制或导出草稿')));
}

function confirmReloadNewest() {
  if (fundEditor.busy) return;
  $('fundReloadDiscardBtn').disabled = true;
  $('fundEditList').append(h('div', { class: 'fund-editor-diff', role: 'alert' }, h('strong', null, '确认丢弃未保存的草稿？'),
    h('p', null, '请先导出或复制另一份修改。确认后重新读取服务端配置，不自动保存。'),
    h('div', { class: 'fund-editor-actions' },
      h('button', { type: 'button', class: 'wd-btn', id: 'fundCancelDiscardBtn', on: { click: () => { setConflictView(); editorStatus('已取消重新读取，草稿未变。', 'is-run'); } } }, '取消，保留草稿'),
      h('button', { type: 'button', class: 'wd-btn', id: 'fundConfirmDiscardBtn', on: { click: () => { fundEditor.busy = true; loadEditableConfig(); } } }, '确认丢弃当前草稿并读取最新配置'))));
}

function mergeFundRows(base, local, latest, choices) {
  const result = [];
  let unresolved = false;
  for (const row of local) {
    const code = row.code;
    const original = base.find((f) => f.code === code);
    const upper = latest.find((f) => f.code === code);
    if (original && !sameValue(row, original)) {
      if (!upper || sameValue(row, upper)) { result.push(row); continue; }
      const pick = choices.get(code);
      if (pick === 'local') result.push(row); else if (pick === 'remote') result.push(upper); else { unresolved = true; if (!result.some((x) => x.code === code)) result.push(row); }
    } else if (!original || (!upper ? !sameValue(original, upper) && !choices.has(code) : !sameValue(original, upper))) {
      if (upper) result.push(upper); else { unresolved = true; result.push(row); }
    } else if (upper && choices.get(code) === 'remote') result.push(upper);
  }
  for (const row of latest) if (!local.some((f) => f.code === row.code) && !base.some((f) => sameValue(f, row))) result.push(row);
  return { result, unresolved };
}

function renderMerge(latest) {
  const base = fundEditor.snapshotBase || [], local = fundEditor.draft;
  const codes = [...new Set([...base, ...local, ...latest].map((r) => r.code))];
  const choices = new Map();
  const rows = [];
  for (const code of codes) {
    const triple = [base, local, latest].map((list) => list.find((f) => f.code === code) || null);
    if (sameValue(triple[1], triple[2]) || sameValue(triple[0], triple[1])) continue;
    const select = h('select', { id: 'mergeChoice' + code, 'aria-label': code + ' 的冲突合并选项', on: { change: (ev) => choices.set(code, ev.target.value) } });
    select.append(h('option', { value: 'default' }, '请选择（保持未合并）'));
    select.append(h('option', { value: 'local' }, '采用本地草稿 ' + code));
    select.append(h('option', { value: 'remote' }, '采用最新快照 ' + code));
    select.disabled = fundEditor.busy;
    rows.push(h('dt', null, code));
    for (const [i, f] of triple.entries()) rows.push(h('dd', null, h('strong', null, ['打开时基线 ', '本地草稿 ', '最新快照 '][i]), h('pre', null, JSON.stringify(f || null))));
    rows.push(h('dd', null, select));
  }
  const policyDiff = !policyEqual(fundEditor.config?.policy, latest.policy);
  const rendered = h('div', { class: 'fund-editor-diff', role: 'group', 'aria-label': '三份配置对照与显式合并' },
    h('strong', null, '已重新读取最新配置：逐项选择保留值再应用'),
    h('p', null, '对比打开时基线、本地草稿及最新快照。整项冲突须显式选择，未选择不应用；应用仅改本地草稿，仍须主动保存。若改动同时涉及新增、移除或规则字段，请导出后人工核对。'),
    h('dl', null, ...rows),
    policyDiff ? h('div', { class: 'lt-inline-warn' }, 'policy 变化不能在基金表单无损合并；当前仅对照，未改本地规则值。') : null,
    h('div', { class: 'fund-editor-actions' },
      h('button', { type: 'button', class: 'wd-btn wd-btn-accent', id: 'fundApplyMergeBtn', on: { click: () => applyMerge(latest, choices) } }, '应用显式合并到草稿'),
      h('button', { type: 'button', class: 'wd-btn', on: { click: () => { setConflictView(); editorStatus('返回冲突概览，原草稿与版本不变。', 'is-run'); } } }, '返回冲突概览'),
      h('button', { type: 'button', class: 'wd-btn', on: { click: () => $('fundExportBtn').click() } }, '导出草稿'))
  );
  $('fundEditList').replaceChildren(rendered);
  $('fundAuditBtn').style.display = 'none';
}

function applyMerge(latest, choices) {
  const base = fundEditor.snapshotBase || [], local = fundEditor.draft;
  if (!policyEqual(fundEditor.config?.policy, latest.policy ?? fundEditor.config?.policy)) {
    editorStatus('policy 同时变化，本表单不自动合并规则；请导出本地草稿人工核对。当前草稿与版本未改。', 'is-err');
    return;
  }
  const changed = new Map(local.filter((r) => !sameValue(r, base.find((b) => b.code === r.code) || null)).map((r) => [r.code, r]));
  const addedRemote = latest.filter((f) => !base.some((b) => sameValue(b, f)) && !changed.has(f.code));
  const removedLocal = local.filter((f) => !latest.some((x) => x.code === f.code));
  const onlyFieldConflicts = addedRemote.length === 0 && removedLocal.length === 0 && latest.every((f) => local.some((x) => x.code === f.code));
  if (!onlyFieldConflicts) {
    const message='最新快照新增或移除了基金，只能在字段对照基础上人工核对；本地草稿与版本保留，请复制导出后人工确认，或明确丢弃后重新读取。';
    editorStatus(message, 'is-err');
    if ($('fundEditList').querySelector('.fund-editor-diff')) $('fundEditList').querySelector('.fund-editor-diff').dataset.draftCopy = JSON.stringify(fundEditor.draft);
    return;
  }
  const merged = mergeFundRows(base, local, latest, choices);
  if (merged.unresolved) { editorStatus('仍有未选择的冲突项，未改本地草稿。请逐项选择并重新应用，不静默覆盖。', 'is-err'); return; }
  fundEditor.revision = latest.revision;
  fundEditor.draft = merged.result;
  fundEditor.snapshot = JSON.stringify(merged.result);
  fundEditor.snapshotBase = merged.result.map((f) => ({ ...f }));
  fundEditor.config = { version: 1, funds: merged.result.map((f) => ({ ...f })) };
  if (latest.policy && typeof latest.policy === 'object') fundEditor.config.policy = JSON.parse(JSON.stringify(latest.policy));
  fundEditor.remote = null;
  renderFundEditor();
  setDraftState('dirty', '已按显式选择将对齐后的合并值列为待保存草稿（尚未提交），请最后核对并主动保存。');
}

async function fetchNewestConfig() {
  if (fundEditor.busy) return;
  editorStatus('正在重新读取最新配置（草稿仍保留）…', 'is-run');
  try {
    const data = await longtermApiRequest(API + '/config', { method: 'GET' }, 15000);
    const cfg = data && data.config;
    if (!cfg || !Array.isArray(cfg.funds) || typeof data.config_revision !== 'string' || !data.config_revision) throw new Error('最新读取未返回可用配置和版本');
    fundEditor.remote = { funds: cfg.funds, policy: cfg.policy, revision: data.config_revision };
    fundEditor.indexes = Array.isArray(data.indexes) ? data.indexes : fundEditor.indexes;
    fundEditor.resolution = new Map((Array.isArray(data.resolution) ? data.resolution : []).filter((r) => r && r.code).map((r) => [r.code, r]));
    editorStatus('已读取最新版本供三份对照，仅明确选择字段时才更新本地草稿；未保存。', 'is-run');
    renderMerge(cfg.funds);
  } catch (err) {
    $('fundEditList').replaceChildren(h('div', { class: 'fund-editor-diff' }, h('strong', null, '重新读取失败；请核对原文件后重试，草稿未变。'), h('p', null, '上次冲突差异仍保留快照。'), h('button', { type: 'button', class: 'wd-btn', on: { click: () => fetchNewestConfig() } }, '重试读取最新配置')));
    editorStatus('重新读取最新配置失败：' + (err.message || '未知错误') + '。原草稿未变，可复制或导出。请在修复原文件后重试。', 'is-err');
  }
}

function setConflictView() {
  setDraftState('conflict');
  const latest = fundEditor.remote;
  $('fundEditList').replaceChildren(renderDiff(fundEditor.snapshotBase || [], latest ? latest.funds : []));
  if ($('fundAuditBtn')) $('fundAuditBtn').style.display = latest ? '' : 'none';
  editorSummary();
}

function openFundEditor() {
  longtermHistory.view = null;
  if (state.historyReadonly) return;
  if (state.write.writable !== true) { showToast('当前入口只读，无法打开编辑；检查顶部写模式与部署配置。', 'info', 6000); return; }
  if (state.refreshing) { showToast('正在刷新长期数据，请稍候再编辑持仓。', 'info', 5000); return; }
  if (fundEditor.open) return;
  fundEditor.open = true;
  $('fundAuditBtn').style.display = 'none';
  $('fundEditEmpty').hidden = true;
  $('fundCodeInput').value = '';
  editorMsg('', false);
  editorStatus('', '');
  $('fundAuditBtn').style.display = 'none';
  $('fundEditMask').classList.remove('hidden');
  $('fundEditDrawer').classList.remove('hidden');
  $('fundEditDrawer').setAttribute('aria-hidden', 'false');
  renderFundEditor();
  loadEditableConfig();
}

function closeFundEditor() {
  longtermHistory.view = null;
  if (fundEditor.busy === true || pendingWrite.action || sessionPromise) return;
  if (fundEditor.open && editorDirty() && !window.confirm('草稿尚未保存，确认关闭并放弃本次页内草稿？可先取消并复制或导出。')) return;
  longtermHistory.view = null;
  fundEditor.open = false;
  $('fundEditMask').classList.add('hidden');
  $('fundEditDrawer').classList.add('hidden');
  $('fundEditDrawer').setAttribute('aria-hidden', 'true');
  fundEditor.preview = null;
}

async function lookupFundForEditor() {
  const input = $('fundCodeInput');
  const code = (input.value || '').replace(/\D/g, '');
  input.value = code;
  if (!/^\d{6}$/.test(code)) { editorMsg('请输入 6 位基金代码', true); return; }
  if (fundEditor.draft.some((f) => f.code === code)) { editorMsg('该基金已在持仓名单中，可直接修改权重或移除', true); return; }
  resetFundPreview();
  editorMsg('正在查询基金信息…', false);
  $('fundLookupBtn').disabled = true;
  try {
    const info = await longtermApiRequest(API + '/fund_lookup?code=' + encodeURIComponent(code), { method: 'GET' }, 30000);
    fundEditor.preview = info;
    if (fundEditor.draft.some(hasWeight)) $('fundWeightInput').value = '10';
    renderFundPreview();
    const hint = info.index_code ? ' 自动识别 ' + info.index_code + ' 只用于预选展示，未写入草稿。' : '';
    editorMsg((info.kind === 'index' ? '指数型基金：可选自动跟踪或显式指定指数。' : info.kind === 'active' ? '主动基金：不指定参考指数时不计入指数聚合；也可主动指定参考指数代理。' : '类型未确认：可不指定参考指数，或显式指定。') + hint, false);
  } catch (err) {
    fundEditor.preview = null;
    renderFundPreview();
    editorMsg('查询失败：' + (err.message || '未知错误'), true);
  } finally { $('fundLookupBtn').disabled = fundEditor.busy; }
}

function addLookupToDraft() {
  const info = fundEditor.preview;
  if (!info) { editorMsg('请先输入代码并查询', true); return; }
  const rawW = $('fundWeightInput').value.trim();
  const weight = rawW === '' ? null : Number(rawW);
  if (weight !== null && (!Number.isFinite(weight) || weight <= 0)) { editorMsg('权重必须是正数，或全部留空按等权', true); return; }
  if (fundEditor.draft.some((f) => f.code === info.code)) { editorMsg('该基金代码已在草稿中', true); return; }
  const anyFilled = fundEditor.draft.some(hasWeight);
  if (weight !== null && fundEditor.draft.some((f) => !hasWeight(f))) editorMsg('现有基金有留空权重：请全部留空按等权，或为每只都填写正数权重', true);
  else if (weight === null && anyFilled) editorMsg('现有基金已填写权重：请为新基金也填写一个正数权重', true);
  else {
    const item = { code: info.code, _type: info.type, _kind: info.kind };
    if (info.type && !info.type.includes('指数型-股票')) { item.name = info.name; delete item._kind; }
    const chosen = $('fundIndexSel').value;
    if (chosen && chosen !== 'auto') item.index_code = chosen;
    if (weight !== null) item.weight = weight;
    fundEditor.draft.push(item);
    renderFundEditor(); $('fundCodeInput').value = ''; resetFundPreview();
    editorMsg(chosen === 'auto' || !chosen ? '已加入草稿（不写参考指数，自动展示为只读）。保存后以后台解析为准。' : '已加入草稿（显式指数）。核对并主动保存。', false);
  }
}

function resetFundEditor() {
  if (fundEditor.busy || ['loading', 'load_failed', 'conflict', 'saving'].includes(fundEditor.state) || !fundEditor.snapshot) return;
  const latest = fundEditor.remote && fundEditor.remote.revision === fundEditor.revision ? fundEditor.remote : null;
  fundEditor.draft = JSON.parse(JSON.stringify(latest && latest.funds.length ? latest.funds : JSON.parse(fundEditor.snapshot)));
  if (latest) { fundEditor.snapshotBase = fundEditor.draft.map((f) => ({ ...f })); fundEditor.snapshot = JSON.stringify(fundEditor.draft); fundEditor.remote = null; }
  $('fundCodeInput').value = ''; resetFundPreview();
  renderFundEditor();
  editorBusy(false);
  editorStatus('已恢复本次读取的草稿基线；配置修订号不变。', 'is-run');
}

function editorCopyOrExport(exportFile) {
  const text = JSON.stringify(editorPayload(), null, 2) + '\n';
  if (exportFile) {
    const url = URL.createObjectURL(new Blob([text], { type: 'application/json;charset=utf-8' }));
    const a = h('a', { href: url, download: 'funds-draft-' + new Date().toISOString().replace(/[:.]/g, '-') + '.json' });
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    editorMsg('草稿已导出为独立副本，可用于人工核对；不会更改配置文件。', false);
    return;
  }
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(() => editorMsg('草稿副本已复制到剪贴板，未保存到配置文件。', false), () => editorMsg('复制失败，可使用导出草稿', true));
  else editorMsg('当前浏览器不可写剪贴板，请使用「导出草稿」', true);
}

async function saveFundEditor() {
  if (fundEditor.busy) return;
  if (!state.write.writable) { setDraftState(fundEditor.state, '当前只读且未保存，草稿保留；可导出或复制，核对写策略与部署。'); return; }
  if (!fundEditor.open || ['loading', 'load_failed', 'saving', 'conflict'].includes(fundEditor.state)) return;
  if (state.refreshing || state.loading) { editorStatus('数据正在刷新或加载，请完成后再保存。草稿保留。', 'is-err'); return; }
  const draftBeforeAuth = JSON.stringify(fundEditor.draft);
  const draft = fundEditor.draft;
  if (!draft.length) { setDraftState('invalid', '至少保留一只基金；草稿保留以便继续编辑。'); return; }
  const weights = draft.map((f) => f.weight);
  const allBlank = weights.every((w) => w === null || w === undefined || w === '');
  if (!allBlank && !weights.every((w) => typeof w === 'number' && Number.isFinite(w) && w > 0)) { setDraftState('invalid', '权重必须每只都填正数；或全部留空按等权。草稿保留。'); return; }
  if (state.write.policy === 'trusted_proxy' && !state.write.session) {
    pendingWrite.action = 'save';
    pendingWrite.retry = true;
    await ensureWriteSession(true);
    return;
  }
  if (!(await ensureWriteSession())) return;
  if (!fundEditor.revision || !fundEditor.open) return;
  const authTicket = pendingWrite.ticket;
  const before = JSON.stringify(editorPayload());
  const priorBase = JSON.stringify(fundEditor.snapshotBase);
  const resultMode = fundEditor.resolution;
  const previousState = fundEditor.state;
  $('fundAuditBtn').style.display = 'none';
  setDraftState('saving', '正在保存持仓配置…');
  try {
    const response = await longtermApiRequest(API + '/config', {
      method: 'PUT', headers: { 'Content-Type': 'application/json', Accept: 'application/json', ...writeHeaders() },
      body: JSON.stringify({ config_revision: fundEditor.revision, config: editorPayload() })
    }, 20000);
    if (!response || response.ok !== true || typeof response.config_revision !== 'string' || !response.config_revision || !response.config || !Array.isArray(response.config.funds)) throw new Error('保存响应缺失新版本或配置，请重新读取核对');
    fundEditor.revision = response.config_revision;
    fundEditor.config = response.config;
    fundEditor.draft = response.config.funds.map((f) => ({ ...f }));
    fundEditor.snapshotBase = fundEditor.draft.map((f) => ({ ...f }));
    fundEditor.snapshot = JSON.stringify(fundEditor.draft);
    setEditorRevisionLabel(fundEditor.revision);
    renderFundEditor();
    const freshText = '配置已保存，版本已更新为 ' + response.config_revision + '。刷新长期数据是独立操作，不会自动触发。';
    $('fundAuditBtn').style.display = 'none';
    setDraftState('saved', freshText);
    if (pendingWrite.action === 'save') { pendingWrite.action = null; pendingWrite.auth = false; pendingWrite.retry = false; }
    editorMsg('保存已确认；可点「刷新长期数据」获取新读数。', false);
  } catch (err) {
    if (!fundEditor.open || authTicket !== pendingWrite.ticket) return;
    if ((err.status === 401 || err.status === 403) && JSON.stringify(fundEditor.draft) === draftBeforeAuth) {
      setDraftState(previousState, '写入未获授权，草稿与版本保留；请重新验证后再保存。');
      pendingWrite.action = 'save';
      pendingWrite.retry = true;
      if (writeModeUnavailable() === '') return;
    } else if (err.status === 409 && JSON.stringify(editorPayload()) === before) {
      const p = err.payload && typeof err.payload === 'object' ? err.payload : {};
      const latest = p.config && Array.isArray(p.config.funds) ? { funds: p.config.funds, policy: p.config.policy, revision: p.config_revision || null } : null;
      fundEditor.remote = latest;
      if (JSON.stringify(fundEditor.snapshotBase) !== priorBase || fundEditor.resolution !== resultMode) {
        editorStatus('草稿未变但基线和解析已有更新；请人工核对最新版本后重新读取或导出。', 'is-run');
        setDraftState('conflict');
        return;
      }
      setConflictView();
      editorStatus('版本冲突（409）：' + (err.code === 'CONFIG_REVISION_REQUIRED' ? '缺少或无效的配置修订号。' : '配置在打开后已被修改。') + '草稿尚未保存。请先核对差异；重新读取或人工合并后再提交。', 'is-err');
    } else {
      if (pendingWrite.action === 'save') { pendingWrite.action = null; pendingWrite.auth = false; pendingWrite.retry = false; }
      setDraftState(err.status === 422 ? 'invalid' : previousState, '保存失败：' + writeFailure(err) + (err.status === 422 ? ' 服务端校验未通过，原配置未改；草稿与版本保留。' : ' 草稿与版本保留，核对后可重试或导出。'));
    }
  }
}

function bindEvents() {
  $('historyReturn').addEventListener('click', leaveLongtermHistory);
  $('historyBtn').addEventListener('click', openLongtermHistory);
  $('historyClose').addEventListener('click', () => { if (longtermHistory.atDay) { longtermHistory.compare = false; openLongtermHistory(); } else closeLongtermHistory(); });
  $('historyDaysReturn').addEventListener('click', () => { if (!longtermHistory.compare) closeLongtermDays(); });
  $('historyDaysMode').addEventListener('click', () => { longtermHistory.compare = !longtermHistory.compare; renderLongtermDays(); });
  $('historyMask').addEventListener('click', () => { if (!longtermHistory.switching) closeLongtermHistory(); });
  $('refreshBtn').addEventListener('click', startRefresh);
  $('editFundsBtn').addEventListener('click', openFundEditor);
  $('fundEditClose').addEventListener('click', closeFundEditor);
  $('fundEditMask').addEventListener('click', closeFundEditor);
  $('fundLookupBtn').addEventListener('click', lookupFundForEditor);
  $('fundCodeInput').addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); lookupFundForEditor(); } });
  $('fundAddBtn').addEventListener('click', addLookupToDraft);
  $('fundResetBtn').addEventListener('click', resetFundEditor);
  $('fundSaveBtn').addEventListener('click', saveFundEditor);
  $('fundExportBtn').addEventListener('click', () => editorCopyOrExport(true));
  $('fundCopyBtn').addEventListener('click', () => editorCopyOrExport(false));
  $('fundAuditBtn').addEventListener('click', fetchNewestConfig);
  $('writeAuthCancel').addEventListener('click', () => {
    if (sessionPromise) return;
    const cancelledAction = pendingWrite.action;
    pendingWrite.action = null; pendingWrite.auth = false; pendingWrite.retry = false;
    state.write.session = null; state.write.password = null; renderWriteMode(); closeWriteAuth();
  if (fundEditor.open) {
      editorStatus('已取消验证；草稿与版本未变，仍可导出或重试。', 'is-run');
    } else {
      showToast(cancelledAction === 'refresh' ? '已取消验证，未执行刷新。' : '已取消验证，未执行写操作。', 'info', 5000);
    }
  });
  $('writeAuthContinue').addEventListener('click', () => retryPendingWrite(false, !state.write.session));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && fundEditor.open) closeFundEditor();
    if (event.key === 'Escape' && longtermHistory.open) closeLongtermHistory();
  });
  $('retryBtn').addEventListener('click', () => {
    beginReload((err) => {
      if (!$('fundEditDrawer').classList.contains('hidden')) showError(err);
      else {
        showToast('重新加载失败：' + (err && err.message ? err.message : '未知错误') + '。仍显示上次成功读取的数据；现有草稿保留。', 'error', 9000);
      }
    });
  });
  window.addEventListener('resize', resizeProxy);
}

const longtermHistory = { open: false, selected: null, view: null, viewTimer: null, viewToken: 0, reading: false,
  days: [], atDay: null, compare: false, dayRecords: [], switching: false };

function markLongtermHistoryView() {
  clearTimeout(longtermHistory.viewTimer);
  longtermHistory.viewTimer = null;
  if (!longtermHistory.open || !state.historyReadonly || !longtermHistory.selected) return;
  const selectedId = longtermHistory.selected;
  const chosen = Array.from($('historyList').children).find((b) => b.dataset.id === selectedId);
  if (chosen) chosen.classList.add('is-active');
  if (longtermHistory.view && state.data === longtermHistory.view) {
    $('historyCurrent').classList.remove('hidden');
    $('historyEdit').classList.remove('hidden');
    $('historyMessage').textContent = '只读回看：保留原规则、数据时点和来源缺口，未重新计算。';
    longtermHistory.view = null;
  }
}

function closeLongtermHistory() {
  longtermHistory.open = false;
  longtermHistory.viewToken += 1;
  clearTimeout(longtermHistory.viewTimer);
  longtermHistory.viewTimer = null;
  $('historyDrawer').classList.add('hidden');
  $('historyDrawer').setAttribute('aria-hidden', 'true');
  $('historyMask').classList.add('hidden');
  $('historyBtn').setAttribute('aria-expanded', 'false');
  $('historyBtn').focus();
}

function closeLongtermDays() {
  closeLongtermHistory();
  longtermHistory.viewToken += 1;
  longtermHistory.atDay = null;
  longtermHistory.compare = false;
  longtermHistory.dayRecords = [];
  longtermHistory.switching = false;
  longtermHistory.reading = false;
  $('historyDays').classList.add('hidden');
  if (state.historyReadonly) {
    $('historyCurrent').classList.remove('hidden');
    $('historyButton')?.focus();
  }
}

function renderLongtermDays() {
  if (!longtermHistory.atDay || $('historyDays').classList.contains('hidden')) return;
  $('historyDaysTitle').textContent = '持仓与原规则对照 · ' + longtermHistory.atDay;
  $('historyDaysMode').textContent = longtermHistory.compare ? '收起不同口径' : '多日对照';
  $('historyDaysMode').setAttribute('aria-pressed', String(longtermHistory.compare));
  $('historyDaysMode').hidden = state.historyReadonly;
  $('historyDaysReturn').hidden = !state.historyReadonly;
  $('historyDaysReturn').disabled = !state.historyReadonly && longtermHistory.compare;
  const body = $('historyDaysBody');
  body.replaceChildren(h('p', { class: 'history-days-meta' }, '同一自然日可能保存了不同持仓、权重或规则；它们与真实估值日期不同，不能只因为归在同一天就当作相同口径。'));
  body.append(h('div', { class: 'history-days-times' }, ...longtermHistory.days.map((day) =>
    h('button', { type: 'button', class: 'wd-btn' + (day.day === longtermHistory.atDay ? ' is-active' : ''), 'aria-pressed': String(day.day === longtermHistory.atDay),
      on: { click: () => openLongtermDays(day.day).catch((err) => { $('historyMessage').textContent = '日期读取失败：' + err.message + ' 当前读数未变。'; }) } },
      day.day + ' · ' + day.snapshots.length + ' 份时点'))));
  if (!longtermHistory.dayRecords.length) body.append(h('p', { class: 'history-days-empty', text: '无当日留档，不会用当前持仓补造。' }));
  if (!longtermHistory.compare) {
    body.append(h('div', { class: 'history-days-times' }, ...longtermHistory.dayRecords.map((item) =>
      h('button', { type: 'button', class: 'wd-btn' + (item.id === longtermHistory.selected ? ' is-active' : ''), text: fDateTime(item.observed_at),
        on: { click: () => { $('historyList').classList.remove('hidden'); openLongtermSnapshot(item.id).catch((err) => { $('historyMessage').textContent = '该日记录无法打开：' + err.message; }); } } },
        ' · 版本 ' + String(item.id).slice(-4) + (item.context && item.context.refresh && item.context.refresh.outcome === 'partial' ? ' · 来源有缺口' : '')))));
    return;
  }
  const wrap = h('div', { class: 'history-day-table' });
  const table = h('table', null, h('thead', null, h('tr', null, ...['保存时点', '保存的到期日', '持仓与权重 · 原值', '估值 / 风险 · 保存口径', '来源与缺口'].map((label) => h('th', null, label)))));
  const tbody = h('tbody');
  table.append(tbody);
  wrap.append(table);
  body.append(wrap);
  const token = ++longtermHistory.viewToken;
  const compare = longtermHistory.compare;
  Promise.allSettled(longtermHistory.dayRecords.map((item) =>
    longtermApiRequest(API + '/history/' + encodeURIComponent(item.id), { method: 'GET' }, 30000).then((value) => {
      if (token !== longtermHistory.viewToken || !compare) return;
      const p = value.payload || {};
      if (!['ready', 'empty_config'].includes(p.state) || !Array.isArray(p.funds)) throw new Error('历史结构无法读取');
      const config = p.config || {};
      const policy = config.policy || {};
      const items = p.funds.map((f) => (f.code || '—') + ' ' + (f.name || '') + ' · ' + (isNum(f.weight_pct) ? fixed(f.weight_pct,2) + '%' : '权重未返回') + ' (' + (f.mapping_mode || f.status || '未返回') + ')');
      const policyText = ['targets', 'deviation_pp', 'drawdown_review_pct', 'valuation_low_pct', 'valuation_high_pct', 'duplicate_exposure_review_pct', 'top1_review_pct', 'top3_review_pct'].filter((key) => policy[key] !== undefined && policy[key] !== null).map((key) => key + ': ' + JSON.stringify(policy[key]));
      const thresholds = p.judgment && p.judgment.thresholds || {};
      const judgment = p.judgment || {};
      const trend = Array.isArray(p.risk?.portfolio_proxy?.series) ? p.risk.portfolio_proxy.series.slice(-1) : [];
      const context = value.snapshot?.context || {};
      const warnings = Array.isArray(p.warnings) ? p.warnings.map((w) => (typeof w === 'string' ? w : w.code || w.message || '')).filter(Boolean) : [];
      const gaps = [context.market_cache?.stale ? '当时来源有缺口或沿用缓存' : '', context.refresh?.outcome === 'partial' ? '刷新部分失败' : '', ...warnings.slice(0, 2)];
      tbody.append(h('tr', null,
        h('td', null, fDateTime(value.snapshot.observed_at)),
        h('td', null, p.as_of || '—'),
        h('td', null, p.state === 'empty_config' ? '当时为空配置' : items.length ? items.join('；') : '当时基金列表为空', policyText.length ? h('small', null, '保存的规则：' + policyText.join('；')) : h('small', null, '未设自定规则；使用保存时的默认阈值')),
        h('td', null, (judgment.valuation || []).map((row) => (row.index || row.index_code || '—') + '：' + [row.pe?.tier_label, row.pb?.tier_label].filter(Boolean).join('/') + ' → ' + (row.tier_label || '—')).join('；') || '无估值结果', h('small', null, trend.length ? '风险曲线末值 ' + JSON.stringify(trend[trend.length - 1]) : '保存时无可用代理风险曲线。'),
          Object.keys(thresholds).length ? h('small', null, '当时生效阈值：' + Object.entries(thresholds).map(([k, v]) => k + '=' + (v?.value ?? '—') + (v?.source ? '(' + v.source + ')' : '')).join('，')) : ''),
        h('td', null, gaps.filter(Boolean).join('；') || '无已知缺口；保留原档不作实时判断')));
    })
  )).then((results) => {
    results.filter((r) => r.status === 'rejected').forEach((r) => {
      if (token === longtermHistory.viewToken && compare) tbody.append(h('tr', null, h('td', null, '有一份原档未能读取，未用当前判断替代。'), h('td', null, String(r.reason?.message || '未知错误'))));
    });
  });
}

async function openLongtermDays(day) {
  if (longtermHistory.switching || state.refreshing || pendingWrite.action || sessionPromise || fundEditor.open) return;
  longtermHistory.atDay = day;
  longtermHistory.switching = true;
  $('historyDays').classList.remove('hidden');
  $('historyCurrent').classList.toggle('hidden', !state.historyReadonly);
  $('historyDrawer').classList.add('hidden');
  $('historyMask').classList.add('hidden');
  const token = ++longtermHistory.viewToken;
  try {
    const data = await longtermApiRequest(API + '/history/days/' + encodeURIComponent(day), { method: 'GET' }, 30000);
    if (token !== longtermHistory.viewToken || data.day !== day) return;
    if (!Array.isArray(data.snapshots)) throw new Error('日期读取失败或结构无法识别');
    longtermHistory.dayRecords = data.snapshots;
    longtermHistory.selected = (data.snapshots[0] || {}).id || '';
  } catch (err) {
    if (token === longtermHistory.viewToken) $('historyMessage').textContent = '日期读取失败：' + (err.message || '未知错误') + '；当前读数未变。';
  } finally {
    if (token === longtermHistory.viewToken) longtermHistory.switching = false;
  }
  if (token === longtermHistory.viewToken) { renderLongtermDays(); if (longtermHistory.dayRecords.length) longtermHistory.selected = longtermHistory.dayRecords[0].id; }
}

async function loadLongtermHistoryList() {
  $('historyList').replaceChildren();
  $('historyMessage').textContent = '正在读取本地记录…';
  try {
    const data = await longtermApiRequest(API + '/history', { method: 'GET' }, 15000);
    if (!Array.isArray(data.snapshots)) throw new Error('历史列表结构无法识别');
    if (!Array.isArray(data.days)) throw new Error('历史列表结构无法识别');
    longtermHistory.days = data.days;
    const snapshots = [];
    data.days.forEach((group) => {
      $('historyList').append(h('section', { class: 'history-day-group', dataset: { day: group.day } }, h('h4', null, group.day + ' · 留档时点'),
        h('button', { type: 'button', class: 'wd-btn', text: '对照本日', on: { click: () => { openLongtermDays(group.day); } } })));
      const day = $('historyList').lastChild;
      group.snapshots.forEach((entry) => {
      snapshots.push(entry);
      const context = entry.context || {};
      const btn = h('button', { type: 'button', class: 'history-item' + (entry.id === longtermHistory.selected ? ' is-active' : ''), dataset: { id: entry.id } },
        h('strong', null, fDateTime(entry.observed_at)),
        h('span', null, entry.identity?.[0] === 'config' ? '空配置快照' : '基金 ' + String(context.funds?.length || 0) + ' 只 · ' + (context.source === 'refresh' ? '刷新后留档' : '读取时留档')),
        h('span', null, ['cache_written', 'partial'].includes(context.refresh?.outcome) ? (context.refresh.outcome === 'partial' || context.market_cache?.stale || context.market_cache?.config_match === false ? '部分来源有缺口；按保存的原读数与提示查看' : '刷新完成后的结果') : '沿用已保存口径；不保证为最新'));
      btn.addEventListener('click', () => { if (!state.refreshing) openLongtermSnapshot(entry.id); });
      day.append(btn);
      });
    });
    if (!snapshots.length) {
      const empty = h('div', { class: 'history-empty' },
        h('strong', null, '暂时没有历史记录'),
        h('p', null, '本次服务启动后尚未留档。成功读取长期台会自动保存；服务重启或缓存载入失败时，也可能暂时为空。'),
        h('p', null, '仍打不开列表时，请把下方错误提示一起发给我。'));
      $('historyList').append(empty);
      $('historyMessage').textContent = '已查询本地历史，目前没有可回看的记录。当前读数不受影响。';
    }
    else if (!longtermHistory.selected) $('historyMessage').textContent = '按日期查看留档，或点「对照本日」比较当日的持仓与规则。';
  } catch (err) { $('historyMessage').textContent = '历史列表读取失败：' + (err.message || '未知错误') + '。当前读数不受影响。'; }
}

async function openLongtermHistory() {
  if (longtermHistory.reading || longtermHistory.switching) return;
  if (longtermHistory.open) { closeLongtermHistory(); return; }
  if (state.refreshing) { showToast('长期刷新进行中，完成后再打开历史快照。', 'info'); return; }
  if (pendingWrite.action || sessionPromise || fundEditor.open) { showToast('请先完成或关闭当前的持仓编辑、写入授权。', 'info'); return; }
  if (longtermHistory.atDay && state.historyReadonly) { closeLongtermDays(); return; }
  if (longtermHistory.view && longtermHistory.selected && $('historyList').children.length) {
    longtermHistory.open = true;
    $('historyDrawer').classList.remove('hidden');
    $('historyDrawer').setAttribute('aria-hidden', 'false');
    $('historyMask').classList.remove('hidden');
    $('historyBtn').setAttribute('aria-expanded', 'true');
    markLongtermHistoryView();
    $('historyClose').focus();
    return;
  }
  clearTimeout(longtermHistory.viewTimer);
  longtermHistory.viewTimer = null;
  longtermHistory.open = true;
  const token = ++longtermHistory.viewToken;
  longtermHistory.reading = true;
  $('historyDrawer').classList.remove('hidden');
  $('historyDrawer').setAttribute('aria-hidden', 'false');
  $('historyMask').classList.remove('hidden');
  $('historyBtn').setAttribute('aria-expanded', 'true');
  try { await loadLongtermHistoryList(); }
  finally { if (token === longtermHistory.viewToken) longtermHistory.reading = false; }
  if (token !== longtermHistory.viewToken || state.historyReadonly || !longtermHistory.open) return;
  $('historyClose').focus();
}

async function openLongtermSnapshot(id) {
  if (!longtermHistory.open && !longtermHistory.atDay || state.refreshing || pendingWrite.action || sessionPromise || fundEditor.open) return;
  longtermHistory.selected = id;
  if (state.historyReadonly) $('historyReturn').focus();
  $('historyMessage').textContent = '正在读取原始快照…';
  const token = ++longtermHistory.viewToken;
  longtermHistory.reading = true;
  try {
    const data = await longtermApiRequest(API + '/history/' + encodeURIComponent(id), { method: 'GET' }, 30000);
  if (token !== longtermHistory.viewToken || longtermHistory.selected !== id || state.refreshing || pendingWrite.action || sessionPromise || fundEditor.open) return;
  clearTimeout(longtermHistory.viewTimer);
  longtermHistory.viewTimer = null;
    const p = data.payload;
    if (!p || !['ready', 'empty_config'].includes(p.state) || !Array.isArray(p.funds) || typeof p.as_of !== 'string') throw new Error('快照内容不完整');
    const sameEmpty = state.data && state.data.state === 'empty_config' && state.data === longtermHistory.view && p.state === 'empty_config';
    const seq = ++state.loadSeq;
    vm.pending = null;
    state.historyReadonly = true;
    longtermHistory.open = false;
    $('historyList').classList.add('hidden');
    longtermHistory.reading = false;
    hideToast();
    state.loading = false;
    state.data = p;
    longtermHistory.view = p;
    state.carried = [];
    $('historyCurrentText').textContent = '回看 ' + fDateTime(data.snapshot.observed_at) + ' 的保存记录；不保证为最新。';
    $('historyCurrent').classList.remove('hidden');
    $('historyEdit').classList.remove('hidden');
    $('historyDrawer').classList.add('hidden');
    $('historyDrawer').setAttribute('aria-hidden', 'true');
    $('historyMask').classList.add('hidden');
    $('historyBtn').setAttribute('aria-expanded', 'false');
    updateRefreshButton();
    try { renderAll(p); }
    catch (err) {
      state.historyReadonly = false;
      longtermHistory.selected = null;
      updateRefreshButton();
      await loadOverview();
      await loadLongtermHistoryList();
      throw err;
    }
    if (p.state !== 'empty_config') longtermHistory.view = null;
    if (sameEmpty) {
      $('historyCurrent').classList.remove('hidden');
      $('historyEdit').classList.remove('hidden');
    }
    markLongtermHistoryView();
    renderLongtermDays();
  } catch (err) { $('historyMessage').textContent = '该快照无法读取：' + (err.message || '未知错误') + '。未替换当前持仓。'; }
  finally { if (token === longtermHistory.viewToken) longtermHistory.reading = false; }
}

async function leaveLongtermHistory() {
  if (state.refreshing) { showToast('请等待当前长期刷新完成。', 'info'); return; }
  if (pendingWrite.action || sessionPromise || fundEditor.open) { showToast('请先完成或关闭当前的持仓编辑、写入授权。', 'info'); return; }
  longtermHistory.viewToken += 1;
  longtermHistory.reading = false;
  longtermHistory.open = false;
  longtermHistory.atDay = null;
  longtermHistory.compare = false;
  longtermHistory.dayRecords = [];
  longtermHistory.switching = false;
  clearTimeout(longtermHistory.viewTimer);
  longtermHistory.viewTimer = null;
  longtermHistory.view = null;
  longtermHistory.selected = null;
  $('historyCurrent').classList.add('hidden');
  $('historyEdit').classList.add('hidden');
  $('historyDrawer').classList.add('hidden');
  $('historyDays').classList.add('hidden');
  $('historyDrawer').setAttribute('aria-hidden', 'true');
  $('historyMask').classList.add('hidden');
  $('historyBtn').setAttribute('aria-expanded', 'false');
  state.historyReadonly = false;
  state.data = null;
  state.overview = null;
  state.loadSeq += 1;
  updateRefreshButton();
  await loadWriteMode();
  await loadOverview();
  if (state.data && state.data.state === 'ready' && !state.historyReadonly) {
    $('factSec').classList.remove('hidden');
    $('faqSec').classList.remove('hidden');
    $('sections').classList.remove('hidden');
  }
}

initTheme();
bindEvents();
renderWriteMode();
loadWriteMode().then(loadOverview);
export { flowPresentation, summarizeFlow, policySummary, mergeFundRows };
