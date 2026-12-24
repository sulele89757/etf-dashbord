const API = '';

const state = {
  meta: null,
  overview: null,
  compare: null,
  indices: null,
  series: null,
  topup: null,
  daily: null,
  categories: null,
  review: null,
  selected: null,
  sort: { key: 'net_flow', dir: -1 }
};

const charts = new Map();
const failed = new Set();
let overviewFailed = false;
let historyReadonly = false;
let themeControl = null;
let tickerTimer = null;
const NF = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const STATE_LABEL = { pre: '盘前', open: '盘中', lunch: '午休', closed: '收盘' };

function n2(v) {
  return v === null || v === undefined || !isFinite(v) ? '—' : NF.format(v);
}

function num(v, d) {
  if (v === null || v === undefined || !isFinite(v)) return '—';
  return Number(v).toFixed(d === undefined ? 2 : d);
}

function signed(v, d) {
  if (v === null || v === undefined || !isFinite(v)) return '—';
  const s = Number(v).toFixed(d === undefined ? 2 : d);
  return (Number(v) > 0 ? '+' : '') + s;
}

function signClass(v) {
  if (v === null || v === undefined || !isFinite(v) || Number(v) === 0) return '';
  return Number(v) > 0 ? 'num-up' : 'num-down';
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

async function getJSON(path, timeoutMs = 12000) {
  const controller = new AbortController();
  const limit = setTimeout(function () { controller.abort(); }, timeoutMs);
  let res;
  try { res = await fetch(API + path, { cache: 'no-store', signal: controller.signal }); }
  catch (err) { throw new Error(controller.signal.aborted ? '请求超时' : '网络连接失败：' + err.message); }
  finally { clearTimeout(limit); }
  if (!res.ok) throw new Error(path + ' → HTTP ' + res.status);
  return res.json();
}

function isDark() {
  return document.documentElement.dataset.theme === 'dark';
}

function P() {
  const dark = isDark();
  return {
    dark: dark,
    text: dark ? '#eef1f5' : '#171b22',
    sub: dark ? '#a3adbb' : '#5f6a7a',
    faint: dark ? '#8c97a6' : '#7d8798',
    line: dark ? '#2a323d' : '#dfe3e9',
    soft: dark ? '#232a34' : '#eaeef2',
    panel: dark ? '#151a21' : '#ffffff',
    panelAlt: dark ? '#1a2029' : '#f7f8fa',
    accent: dark ? '#F5D06F' : '#9a7413',
    bar: dark ? '#55677e' : '#93a0b1',
    idx: dark ? '#9dc0e2' : '#2f5f8f',
    today: dark ? '#F5D06F' : '#9a7413',
    prev: dark ? '#79a9dd' : '#2f6da3',
    avg: dark ? '#8c97a6' : '#98a2b3',
    up: dark ? '#ff5c30' : '#ff4713',
    down: dark ? '#16a06b' : '#00875a',
    surge: dark ? '#ff7a45' : '#b4460f',
    normal: dark ? '#7d8ea6' : '#5c6b80',
    tip: dark ? '#1b222c' : '#ffffff'
  };
}

function axisBase(p) {
  return {
    axisLine: { lineStyle: { color: p.line } },
    axisTick: { show: false },
    axisLabel: { color: p.sub, fontSize: 10.5, hideOverlap: true },
    splitLine: { lineStyle: { color: p.soft, type: 'dashed' } }
  };
}

function tooltipBase(p, extra) {
  return Object.assign(
    {
      trigger: 'axis',
      axisPointer: {
        type: 'cross',
        crossStyle: { color: p.faint, width: 1, type: 'dashed' },
        lineStyle: { color: p.faint, width: 1, type: 'dashed' },
        label: {
          backgroundColor: p.dark ? '#2a323d' : '#3d4653',
          color: '#ffffff',
          fontSize: 10,
          padding: [2, 5]
        }
      },
      backgroundColor: p.tip,
      borderColor: p.line,
      borderWidth: 1,
      padding: [7, 10],
      confine: true,
      textStyle: { color: p.text, fontSize: 11.5 },
      extraCssText: 'border-radius:6px;max-width:290px;box-shadow:0 10px 28px -14px rgba(0,0,0,.45);'
    },
    extra || {}
  );
}

const LEGEND_SHORT = {
  '核心池成交额': '成交额',
  '上证综指': '上证',
  '上一交易日': '昨日',
  '20 日同时点均值': '20 日均',
  '1 分钟成交额': '1 分钟',
  '5 分钟桶成交额': '5 分钟桶',
  '同桶中位数': '20 日基准(右)',
  '指数分时': '指数'
};

function legendBase(p, data) {
  return {
    data: data,
    top: 0,
    left: 0,
    itemWidth: 10,
    itemHeight: 8,
    itemGap: 10,
    icon: 'roundRect',
    formatter: function (name) {
      return LEGEND_SHORT[name] || name;
    },
    textStyle: { color: p.sub, fontSize: 11 }
  };
}

function chart(id) {
  const dom = document.getElementById(id);
  if (!dom) return null;
  let inst = charts.get(id);
  if (inst && inst.isDisposed && inst.isDisposed()) inst = null;
  if (!inst) {
    inst = echarts.init(dom, null, { renderer: 'canvas' });
    charts.set(id, inst);
  }
  return inst;
}

function drawChart(id, option, replace) {
  const inst = chart(id);
  if (!inst) return;
  inst.setOption(option, replace);
  // Keep the canvas within the card when a refresh or a layout change resizes its host.
  inst.resize();
}

function disposeCharts() {
  if (historyReadonly) return;
  charts.forEach(function (inst) {
    if (inst && !inst.isDisposed()) inst.dispose();
  });
  charts.clear();
}

function sectionFailed(id) {
  return failed.has(id);
}

function failSection(id, message) {
  failed.add(id);
  const sec = document.getElementById(id);
  if (!sec) return;
  sec.classList.add('is-failed');
  const body = sec.querySelector('.panel-body');
  if (!body) return;
  const old = body.querySelector('.degraded');
  if (old) old.remove();
  const box = el('div', 'degraded', message);
  body.prepend(box);
  const note = sec.querySelector('.note');
  if (note) note.textContent = '该区块数据不可用，其余区块不受影响。';
}

function hourMinuteLabels(times) {
  return function (idx, value) {
    return idx === 0 || /:(00|30)$/.test(value);
  };
}

function renderStatus() {
  const m = state.meta;
  const o = state.overview;
  const badge = document.getElementById('modeBadge');
  if (historyReadonly && m) {
    document.getElementById('historyCurrentText').textContent = '正在回看 ' + historyTime(historyState.savedAt) + ' 的保存记录；不保证为最新。';
    const facts = document.getElementById('facts');
    const set = function (id, text) { const node = document.getElementById(id) || document.querySelector('[data-history-fact="' + id + '"] span'); if (node) node.textContent = text; };
    if (facts) {
      facts.classList.remove('hidden');
      const shown = state.overview || {};
      const s = shown.summary || {};
      set('factTotal', n2(s.today_total) + ' 亿');
      set('factRatio', n2(s.ratio_vs_avg20) + '×');
      set('factGen', historyTime(m.generated_at));
      set('factDate', m.trade_date || '—');
      set('factState', '当时读数');
      set('factCore', (m.core_etf_count ?? '—') + ' 只');
      set('factRefresh', '暂停');
    }
    badge.className = 'badge badge-review';
    badge.textContent = '历史快照 · 只读';
    document.getElementById('pulse').classList.add('is-idle');
    document.getElementById('modeSub').textContent = '保存于 ' + historyTime(historyState.savedAt);
    set('factDate', m.trade_date || '—');
    set('factState', '当时读数');
    set('factCore', (m.core_etf_count ?? '—') + ' 只');
    set('factGen', historyTime(m.generated_at));
    set('factRefresh', '暂停');
    document.getElementById('conclusion').textContent = '正在回看保存时的原始结果，不重新计算，不触发刷新。';
    return;
  }
  const pulse = document.getElementById('pulse');
  const modeSub = document.getElementById('modeSub');
  const factDate = document.getElementById('factDate');
  const factState = document.getElementById('factState');
  const factCore = document.getElementById('factCore');
  const factTotal = document.getElementById('factTotal');
  const factRatio = document.getElementById('factRatio');
  const factGen = document.getElementById('factGen');
  const conclusion = document.getElementById('conclusion');

  const lastTime =
    (m && m.last_data_time) ||
    (o && o.times && o.times.length ? o.times[o.times.length - 1] : '15:00');

  badge.className = 'badge';
  pulse.classList.remove('is-idle');
  modeSub.textContent = '';

  if (!m) {
    badge.textContent = 'OFFLINE';
    badge.classList.add('badge-degraded');
    pulse.classList.add('is-idle');
    factDate.textContent = '—';
    factState.textContent = '—';
    factCore.textContent = '—';
    factGen.textContent = '—';
    conclusion.textContent = '基础信息接口 /api/meta 不可用，以下区块按各自接口独立渲染。';
  } else {
    const metaState = marketState(m);
    const localState = localMarketState();
    // The badge, market state and refresh countdown must share one session state.
    // A stale /api/meta snapshot (server TTL cache or a boundary just crossed) yields to the local Beijing clock.
    const synced = metaState.value === localState;
    const st = synced ? metaState : { value: localState, inferred: true };
    const fallbackLabel = st.value === 'closed' ? '收盘复盘'
      : st.value === 'open' ? '盘中快照'
      : st.value === 'lunch' ? '午间休市' : '盘前';
    const modeLabel = (synced && m.mode_label) ? m.mode_label : fallbackLabel;
    badge.textContent = modeLabel;
    if (st.value === 'closed') {
      badge.classList.add('badge-review');
      pulse.classList.add('is-idle');
      modeSub.textContent = '数据截至 ' + lastTime;
    } else if (st.value === 'open') {
      badge.classList.add('badge-live');
      modeSub.textContent = '盘中';
    } else if (st.value === 'lunch') {
      badge.classList.add('badge-idle');
      pulse.classList.add('is-idle');
      modeSub.textContent = '数据截至 ' + lastTime;
    } else {
      badge.classList.add('badge-idle');
      pulse.classList.add('is-idle');
      modeSub.textContent = '数据截至 ' + lastTime;
    }
    factDate.textContent = m.trade_date || '—';
    factState.textContent = (STATE_LABEL[st.value] || '未知') + (st.inferred ? '（推断）' : '');
    factState.title = st.inferred
      ? '接口状态缺失或与本地时钟不一致，按北京时间推断'
      : '来自 /api/meta 的 market_state';
    factCore.textContent = (m.core_etf_count === null || m.core_etf_count === undefined ? '—' : m.core_etf_count) + ' 只';
    factGen.textContent = (m.generated_at || '').replace('T', ' ').slice(0, 16) || '—';
  }

  if (o && o.summary) {
    const s = o.summary;
    factTotal.textContent = n2(s.today_total) + ' 亿';
    factRatio.textContent = num(s.ratio_vs_avg20, 2) + ' ×';
    conclusion.innerHTML =
      '今日核心池成交额 <b>' + n2(s.today_total) + ' 亿</b>，为 20 日均额的 <b>' +
      num(s.ratio_vs_avg20, 2) + ' 倍</b>（上一交易日 ' + n2(s.prev_day_total) +
      ' 亿，20 日基准 ' + n2(s.avg20_total) + ' 亿，基准 ' + (s.baseline_days || 20) + ' 日）。';
  } else if (overviewFailed) {
    factTotal.textContent = '—';
    factRatio.textContent = '—';
    if (m) conclusion.textContent = '总览接口 /api/overview 不可用，成交额与倍数暂缺。';
  }
}

function marketState(meta) {
  if (historyReadonly && meta) return { value: meta.market_state || 'closed', inferred: false };
  const s = meta && meta.market_state;
  if (s === 'pre' || s === 'open' || s === 'lunch' || s === 'closed') {
    return { value: s, inferred: false };
  }
  const now = new Date();
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false
  }).formatToParts(now);
  const pick = function (type) {
    const hit = parts.find(function (p) {
      return p.type === type;
    });
    return hit ? hit.value : '';
  };
  const today = pick('year') + '-' + pick('month') + '-' + pick('day');
  const minute = Number(pick('hour')) * 60 + Number(pick('minute'));
  const weekday = new Date(now.toLocaleString('en-US', { timeZone: 'Asia/Shanghai' })).getDay();
  let value = 'closed';
  if (meta && meta.trade_date && meta.trade_date !== today) value = 'closed';
  else if (weekday === 0 || weekday === 6) value = 'closed';
  else if (minute < 570) value = 'pre';
  else if (minute > 690 && minute < 780) value = 'lunch';
  else if (minute <= 900) value = 'open';
  return { value: value, inferred: true };
}

function localMarketState() {
  const now = new Date();
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false
  }).formatToParts(now);
  const pick = function (type) {
    const hit = parts.find(function (p) {
      return p.type === type;
    });
    return hit ? hit.value : '0';
  };
  const minute = Number(pick('hour')) * 60 + Number(pick('minute'));
  const weekday = new Date(now.toLocaleString('en-US', { timeZone: 'Asia/Shanghai' })).getDay();
  if (weekday === 0 || weekday === 6) return 'closed';
  if (minute < 570) return 'pre';
  if (minute > 690 && minute < 780) return 'lunch';
  if (minute <= 900) return 'open';
  return 'closed';
}

const RV_CLASS = {
  hot: 'rv-hot',
  mid: 'rv-mid',
  index_only: 'rv-index',
  no_direction: 'rv-nodir',
  bid_only: 'rv-bid',
  cool: 'rv-cool'
};
const RV_ALL = ['rv-hot', 'rv-mid', 'rv-index', 'rv-nodir', 'rv-bid', 'rv-cool'];

function reviewMetric(k, v, sub, cls) {
  const box = el('div', 'review-metric');
  box.appendChild(el('div', 'review-metric-k', k));
  box.appendChild(el('div', 'review-metric-v ' + (cls || ''), v));
  if (sub) box.appendChild(el('div', 'review-metric-s', sub));
  return box;
}

function renderReview() {
  const block = document.getElementById('reviewBlock');
  if (!block) return;
  if (historyReadonly && state.review) {
    RV_ALL.forEach(function (c) { block.classList.remove(c); });
    block.classList.remove('hidden');
    block.classList.add(RV_CLASS[(state.review.conclusion || {}).key] || 'rv-cool');
    document.getElementById('reviewTag').textContent = '当时保存的结论 · ' + (state.review.trade_date || '—');
    document.getElementById('reviewHeadline').textContent = (state.review.conclusion || {}).headline || '—';
    document.getElementById('reviewReason').textContent = (state.review.conclusion || {}).reason || '';
    const rvMetrics = state.review.metrics || {};
    document.getElementById('reviewRatio').textContent = num(rvMetrics.ratio_vs_avg20, 2);
    document.getElementById('reviewRatioSub').textContent = n2(rvMetrics.today_total) + ' / ' + n2(rvMetrics.avg20_total) + ' 亿';
    const cards = document.getElementById('reviewMetrics');
    cards.innerHTML = '';
    if (typeof rvMetrics.today_total === 'number' && isFinite(rvMetrics.today_total)) cards.appendChild(reviewMetric('今日成交额', n2(rvMetrics.today_total) + ' 亿', '快照原读数'));
    if (typeof rvMetrics.avg20_total === 'number' && isFinite(rvMetrics.avg20_total)) cards.appendChild(reviewMetric('20 日均额', n2(rvMetrics.avg20_total) + ' 亿', '当时使用的基线'));
    cards.appendChild(reviewMetric('放量指数', String((rvMetrics.alerted_indices || []).length), '原结论列出'));
    const list = document.getElementById('reviewHlList');
    list.innerHTML = '';
    (state.review.highlights || []).forEach(function (h) {
      const li = el('li', '');
      li.appendChild(el('span', 'review-hl-name', h.index_name || '—'));
      li.appendChild(el('span', 'review-hl-mult', num(h.max_multiple, 2) + '×'));
      li.appendChild(el('span', 'review-hl-tag', h.same_direction ? '同向' : '未同向'));
      li.appendChild(el('span', 'review-hl-net ' + (h.same_direction ? 'num-up' : ''), '主动净买入 ' + signed(h.net_buy, 2) + ' 亿'));
      list.appendChild(li);
    });
    const next = document.getElementById('reviewNext');
    next.innerHTML = '';
    (state.review.next_day || []).forEach(function (item) { next.appendChild(el('li', '', typeof item === 'string' ? item : JSON.stringify(item))); });
    document.getElementById('reviewNextBox').classList.toggle('hidden', !(state.review.next_day || []).length);
    return;
  }
  const st = marketState(state.meta);
  const rv = state.review;
  const isReview = rv ? rv.mode_label === '收盘复盘' : st.value === 'closed';

  if (!isReview) {
    block.classList.add('hidden');
    return;
  }
  block.classList.remove('hidden');
  RV_ALL.forEach(function (c) {
    block.classList.remove(c);
  });

  const tag = document.getElementById('reviewTag');
  const headline = document.getElementById('reviewHeadline');
  const reason = document.getElementById('reviewReason');
  const ratio = document.getElementById('reviewRatio');
  const ratioSub = document.getElementById('reviewRatioSub');
  const metrics = document.getElementById('reviewMetrics');
  const nextBox = document.getElementById('reviewNextBox');
  const next = document.getElementById('reviewNext');

  if (!rv) {
    block.classList.add('rv-cool');
    tag.textContent = '收盘复盘' + (state.meta && state.meta.trade_date ? ' · ' + state.meta.trade_date : '');
    headline.textContent = '复盘接口不可用';
    reason.textContent = '/api/review 请求失败，仅展示下方原始数据。';
    ratio.textContent = '—';
    ratioSub.textContent = '';
    metrics.innerHTML = '';
    nextBox.classList.add('hidden');
    return;
  }

  const c = rv.conclusion || {};
  const mt = rv.metrics || {};
  block.classList.add(RV_CLASS[c.key] || 'rv-cool');

  tag.textContent = (rv.mode_label || '收盘复盘') + ' · ' + (rv.trade_date || '—');
  headline.textContent = c.headline || '—';
  reason.textContent = c.reason || '';

  ratio.textContent = num(mt.ratio_vs_avg20, 2);
  ratioSub.textContent = n2(mt.today_total) + ' / ' + n2(mt.avg20_total) + ' 亿';

  metrics.innerHTML = '';
  metrics.appendChild(
    reviewMetric('今日成交额', n2(mt.today_total) + ' 亿', (mt.baseline_days || 20) + ' 日均额 ' + n2(mt.avg20_total) + ' 亿')
  );
  const thMetric = reviewMetric(
    (mt.baseline_days || 20) + ' 日均额倍数',
    num(mt.ratio_vs_avg20, 2) + '×',
    '阈值 ' + num(mt.multiple_threshold, 1) + '× / z ' + num(mt.z_threshold, 2)
  );
  if (mt.threshold_source) {
    thMetric.title =
      mt.threshold_source + (mt.calibrated_at ? '（校准于 ' + String(mt.calibrated_at).replace('T', ' ').slice(0, 16) + '）' : '');
  }
  metrics.appendChild(thMetric);
  metrics.appendChild(
    reviewMetric(
      '主动净买入合计',
      (mt.net_buy_total > 0 ? '+' : '') + num(mt.net_buy_total, 2) + ' 亿',
      '大盘 ' + signed(mt.large_net_buy, 2) + ' · 中小盘 ' + signed(mt.small_net_buy, 2),
      signClass(mt.net_buy_total)
    )
  );
  const alerted = (mt.alerted_indices || []).join('、');
  metrics.appendChild(
    reviewMetric(
      '触发指数',
      alerted || '无',
      '当日触发 ' + (mt.alert_count === null || mt.alert_count === undefined ? '—' : mt.alert_count) + ' 次',
      alerted ? 'num-up' : ''
    )
  );

  const hlList = document.getElementById('reviewHlList');
  const hlBox = document.getElementById('reviewHighlights');
  const highlights = rv.highlights || [];
  if (hlList && hlBox) {
    hlList.innerHTML = '';
    if (!highlights.length) {
      hlBox.classList.add('hidden');
    } else {
      hlBox.classList.remove('hidden');
      highlights.forEach(function (h) {
        const li = el('li');
        li.appendChild(el('span', 'review-hl-name', h.index_name));
        li.appendChild(el('span', 'review-hl-mult', num(h.max_multiple, 2) + '×'));
        li.appendChild(
          el('span', 'review-hl-net', '净买入 ' + (h.net_buy === null || h.net_buy === undefined ? '—' : signed(h.net_buy, 2) + ' 亿'))
        );
        li.appendChild(
          el(
            'span',
            'review-hl-tag' + (h.same_direction ? '' : ' against'),
            h.same_direction ? '同向' : '方向相反'
          )
        );
        hlList.appendChild(li);
      });
    }
  }

  const list = rv.next_day || [];
  next.innerHTML = '';
  if (!list.length) {
    nextBox.classList.add('hidden');
  } else {
    nextBox.classList.remove('hidden');
    list.forEach(function (text) {
      next.appendChild(el('li', null, text));
    });
  }
}

function renderNotes() {
  const m = state.meta;
  const map = {
    overview: 'note-overview',
    cards: 'note-cards',
    topup: 'note-topup',
    daily: 'note-daily',
    categories: 'note-categories'
  };
  Object.keys(map).forEach(function (key) {
    const node = document.getElementById(map[key]);
    if (!node) return;
    const sec = node.closest('.panel');
    if (sec && sec.classList.contains('is-failed')) return;
    const text = m && m.explanations ? m.explanations[key] : null;
    node.textContent = text || '说明文案由 /api/meta 的 explanations 提供，当前不可用。';
  });
}

function renderOverview() {
  if (sectionFailed('sec-overview')) return;
  const o = state.overview;
  const p = P();
  const meta = document.getElementById('overviewMeta');
  meta.textContent = '交易日 ' + (o.trade_date || '—') + ' · ' + o.times.length + ' 个 1 分钟点';

  drawChart('chartOverview', 
    {
      animation: false,
      grid: { left: 6, right: 6, top: 58, bottom: 2, containLabel: true },
      legend: legendBase(p, ['核心池成交额', '上证综指']),
      tooltip: tooltipBase(p),
      xAxis: Object.assign({}, axisBase(p), {
        type: 'category',
        data: o.times,
        boundaryGap: true,
        splitLine: { show: false },
        axisLabel: Object.assign({}, axisBase(p).axisLabel, { interval: hourMinuteLabels(o.times) })
      }),
      yAxis: [
        Object.assign({}, axisBase(p), {
          type: 'value',
          name: '亿元',
          nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
          nameGap: 12,
          scale: false,
          splitLine: { lineStyle: { color: p.soft, type: 'dashed' } }
        }),
        Object.assign({}, axisBase(p), {
          type: 'value',
          name: '点',
          nameTextStyle: { color: p.faint, fontSize: 10, align: 'right' },
          nameGap: 12,
          scale: true,
          splitLine: { show: false }
        })
      ],
      series: [
        {
          name: '核心池成交额',
          type: 'bar',
          yAxisIndex: 0,
          data: o.minute_amount,
          barWidth: '66%',
          itemStyle: { color: p.bar },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          },
          markLine: {
            silent: true,
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: p.line, type: 'dashed', width: 1 },
            data: [{ xAxis: '11:30' }]
          }
        },
        {
          name: '上证综指',
          type: 'line',
          yAxisIndex: 1,
          data: o.index_close,
          showSymbol: false,
          lineStyle: { width: 1.5, color: p.idx },
          itemStyle: { color: p.idx },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 点';
            }
          }
        }
      ]
    }
  , true);

  const c = o.cumulative || {};
  drawChart('chartCumulative', 
    {
      animation: false,
      grid: { left: 6, right: 26, top: 58, bottom: 2, containLabel: true },
      legend: legendBase(p, ['今日', '上一交易日', '20 日同时点均值']),
      tooltip: tooltipBase(p),
      xAxis: Object.assign({}, axisBase(p), {
        type: 'category',
        data: o.times,
        boundaryGap: false,
        splitLine: { show: false },
        axisLabel: Object.assign({}, axisBase(p).axisLabel, { interval: hourMinuteLabels(o.times) })
      }),
      yAxis: Object.assign({}, axisBase(p), {
        type: 'value',
        name: '亿元',
        nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
        nameGap: 12
      }),
      series: [
        {
          name: '今日',
          type: 'line',
          data: c.today || [],
          showSymbol: false,
          lineStyle: { width: 2, color: p.today },
          itemStyle: { color: p.today },
          areaStyle: { color: p.today, opacity: p.dark ? 0.1 : 0.07 },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '上一交易日',
          type: 'line',
          data: c.prev_day || [],
          showSymbol: false,
          lineStyle: { width: 1.4, color: p.prev },
          itemStyle: { color: p.prev },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '20 日同时点均值',
          type: 'line',
          data: c.avg20 || [],
          showSymbol: false,
          lineStyle: { width: 1.3, color: p.avg, type: 'dashed' },
          itemStyle: { color: p.avg },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        }
      ]
    }
  , true);
}

function to15(buckets, values) {
  const labels = [];
  const out = [];
  for (let i = 0; i < buckets.length; i += 3) {
    const group = values.slice(i, i + 3);
    const sum = group.reduce(function (acc, v) {
      return acc + (isFinite(v) ? Number(v) : 0);
    }, 0);
    labels.push(buckets[Math.min(i + 2, buckets.length - 1)]);
    out.push(Number(sum.toFixed(3)));
  }
  return { labels: labels, values: out };
}

function renderCompare() {
  if (sectionFailed('sec-overview')) return;
  const s = state.compare || {};
  const p = P();
  if (!s || !s.buckets || !s.buckets.length) return;

  const amountSurge = to15(s.buckets, s.surge.avg_amount);
  const amountNormal = to15(s.buckets, s.normal.avg_amount);
  const pctSurge = to15(s.buckets, s.surge.avg_index_pct);
  const pctNormal = to15(s.buckets, s.normal.avg_index_pct);
  const labels = amountSurge.labels;

  const barPair = function (a, b, unit, digits) {
    return [
      {
        name: '放量日',
        type: 'bar',
        data: a,
        barGap: '12%',
        barWidth: '34%',
        itemStyle: { color: p.surge },
        tooltip: {
          valueFormatter: function (v) {
            return num(v, digits) + ' ' + unit;
          }
        }
      },
      {
        name: '常态日',
        type: 'bar',
        data: b,
        barWidth: '34%',
        itemStyle: { color: p.normal },
        tooltip: {
          valueFormatter: function (v) {
            return num(v, digits) + ' ' + unit;
          }
        }
      }
    ];
  };

  const compareAxis = function () {
    return Object.assign({}, axisBase(p), {
      type: 'category',
      data: labels,
      splitLine: { show: false },
      axisLabel: Object.assign({}, axisBase(p).axisLabel, {
        interval: 0,
        fontSize: 10
      })
    });
  };

  drawChart('chartCompareAmount', 
    {
      animation: false,
      grid: { left: 6, right: 22, top: 58, bottom: 2, containLabel: true },
      legend: legendBase(p, ['放量日', '常态日']),
      tooltip: tooltipBase(p),
      xAxis: compareAxis(),
      yAxis: Object.assign({}, axisBase(p), {
        type: 'value',
        name: '亿元',
        nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
        nameGap: 12
      }),
      series: barPair(amountSurge.values, amountNormal.values, '亿元', 2)
    }
  , true);

  drawChart('chartComparePct', 
    {
      animation: false,
      grid: { left: 6, right: 22, top: 58, bottom: 2, containLabel: true },
      legend: legendBase(p, ['放量日', '常态日']),
      tooltip: tooltipBase(p),
      xAxis: compareAxis(),
      yAxis: Object.assign({}, axisBase(p), {
        type: 'value',
        name: '%',
        nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
        nameGap: 12,
        axisLabel: {
          color: p.sub,
          fontSize: 10.5,
          formatter: function (v) {
            return Number(v).toFixed(2);
          }
        }
      }),
      series: barPair(pctSurge.values, pctNormal.values, '%', 3).map(function (ser) {
        ser.markLine = {
          silent: true,
          symbol: 'none',
          label: { show: false },
          lineStyle: { color: p.line, width: 1 },
          data: [{ yAxis: 0 }]
        };
        return ser;
      })
    }
  , true);

  const box = document.getElementById('compareSamples');
  box.innerHTML =
    '放量日样本（近 20 日成交额最高 5 天）：<b>' + (s.surge.dates || []).join(' / ') + '</b>' +
    ' ｜ 常态日样本（最低 5 天）：<b>' + (s.normal.dates || []).join(' / ') + '</b>' +
    ' ｜ 15 分钟桶 = 相邻 3 个 5 分钟桶合计';
}

function directionChip(card, threshold) {
  const vol = threshold !== null && isFinite(card.max_multiple) && card.max_multiple >= threshold;
  const nb = card.net_buy;
  if (!vol) return { text: '未放量', cls: 'chip-flat' };
  if (nb === null || nb === undefined || !isFinite(nb)) return { text: '放量·方向未知', cls: 'chip-against' };
  if (Number(nb) > 0) return { text: '放量·同向', cls: 'chip-co' };
  return { text: '放量·方向不对', cls: 'chip-against' };
}

function renderCards() {
  if (sectionFailed('sec-cards')) return;
  const d = state.indices;
  const p = P();
  const st = marketState(state.meta);
  const closed = st.value === 'closed';
  const host = document.getElementById('cards');
  host.innerHTML = '';

  const rules = (state.meta && state.meta.rules) || {};
  const multThreshold = isFinite(rules.multiple_threshold) ? Number(rules.multiple_threshold) : null;
  const zThreshold = isFinite(rules.z_threshold) ? Number(rules.z_threshold) : null;

  const cards = d.cards || [];
  let alerts = 0;
  let triggeredCount = 0;

  cards.forEach(function (c) {
    const triggered = !c.alert_state && c.alert_today === true;
    if (c.alert_state) alerts += 1;
    if (triggered) triggeredCount += 1;
    const btn = el('button', 'card');
    btn.type = 'button';
    btn.dataset.code = c.index_code;
    if (c.alert_state) btn.classList.add('is-alert');
    else if (triggered) btn.classList.add('is-triggered');
    if (c.scope === 'watch_only') btn.classList.add('is-watch');
    if (state.selected === c.index_code) btn.classList.add('is-active');

    const top = el('div', 'card-top');
    top.appendChild(el('span', 'card-name', c.index_name));
    const tags = el('span', 'card-tags');
    if (c.scope === 'watch_only') tags.appendChild(el('span', 'chip chip-watch', '仅观察池'));
    tags.appendChild(el('span', 'card-etfs', (c.etf_count || 0) + ' 只 ETF'));
    top.appendChild(tags);

    const main = el('div', 'card-main');
    const primary = closed ? c.max_multiple : c.multiple;
    main.appendChild(el('span', 'card-mult', num(primary, 2)));
    main.appendChild(el('span', 'card-unit', '×'));
    main.appendChild(el('span', 'card-tag', closed ? '峰值' : '最新桶'));

    const rows = el('div', 'card-rows');
    const row = function (k, v, cls) {
      const line = el('div');
      line.appendChild(el('span', null, k));
      const val = el('b', cls || null, v);
      line.appendChild(val);
      rows.appendChild(line);
    };
    row('5 分钟桶', n2(c.bucket_amount) + ' 亿');
    row('z 值', num(closed ? c.max_z : c.z, 2));
    row('报警次数', (c.alert_count === null || c.alert_count === undefined ? '—' : c.alert_count) + ' 次');
    row('净申赎', c.latest_net_flow === null || c.latest_net_flow === undefined
      ? (c.net_flow_status === 'insufficient' ? '样本不足' : (c.net_flow_status === 'stale' ? '份额源未日更' : '—'))
      : signed(c.latest_net_flow, 2) + ' 亿', signClass(c.latest_net_flow));

    const foot = el('div', 'card-foot');
    const lampText = c.alert_state ? '亮灯' : triggered ? '今日触发' : '未触发';
    foot.appendChild(el('span', 'lamp', lampText));
    const time =
      c.alert_state || triggered
        ? (c.last_alert_time ? '触发 ' + c.last_alert_time : '已回落')
        : '最新桶 ' + (c.latest_time || '—');
    foot.appendChild(el('span', 'card-time', time));

    btn.appendChild(top);
    btn.appendChild(main);

    const dir = directionChip(c, multThreshold);
    const dirRow = el('div', 'card-dir');
    dirRow.appendChild(el('span', 'chip ' + dir.cls, dir.text));
    dirRow.appendChild(
      el(
        'span',
        'dir-val ' + signClass(c.net_buy),
        '净买入 ' + (c.net_buy === null || c.net_buy === undefined ? '—' : signed(c.net_buy, 2) + ' 亿')
      )
    );
    btn.appendChild(dirRow);

    btn.appendChild(rows);
    btn.appendChild(foot);
    btn.addEventListener('click', function () {
      selectIndex(c.index_code);
    });
    host.appendChild(btn);
  });

  const ruleText =
    (multThreshold === null ? '—' : num(multThreshold, 1) + '×') + ' / z ' +
    (zThreshold === null ? '—' : num(zThreshold, 2));

  document.getElementById('cardsMeta').textContent =
    cards.length + ' 个指数 · 亮灯 ' + alerts + ' 个 · 今日触发 ' + triggeredCount + ' 个 · 阈值 ' +
    ruleText + ' · ' + (closed ? '收盘后显示当日峰值倍数' : '盘中显示最新桶倍数');

  const footNote = document.getElementById('cardsFootnote');
  if (footNote) {
    footNote.textContent =
      '主动净买入 =（外盘 − 内盘）÷（外盘 + 内盘）× 成交额，是逐笔成交方向的推算，不是资金净流入，' +
      '也不等于 ETF 申赎；一二级套利对冲会稀释该值，只用来看方向。方向 chip 以当日峰值倍数 ≥ ' +
      (multThreshold === null ? '—' : num(multThreshold, 1) + '×') + ' 判定「放量」。';
  }

  if (!state.selected && cards.length) {
    const hit = cards.find(function (c) {
      return c.index_code === '000300';
    });
    selectIndex((hit || cards[0]).index_code);
  }
}

function selectIndex(code) {
  if (state.selected === code && state.series && state.series.index_code === code) return;
  state.selected = code;
  Array.prototype.forEach.call(document.querySelectorAll('.card'), function (node) {
    node.classList.toggle('is-active', node.dataset.code === code);
  });
  loadSeries(code);
}

async function loadSeries(code) {
  if (sectionFailed('sec-cards')) return;
  if (historyReadonly) {
    state.series = state.history?.payload?.series?.[code] || null;
    document.getElementById('detailTitle').textContent = state.series ? '指数明细 · ' + state.series.index_name : '指数明细 · 该快照未保存';
    renderIndexChart();
    return;
  }
  const p = P();
  const title = document.getElementById('detailTitle');
  if (title) title.textContent = '指数明细 · 加载中…';
  try {
    const s = await getJSON('/api/series/' + encodeURIComponent(code));
    if (historyReadonly || state.selected !== code) return;
    state.series = s;
    renderIndexChart();
  } catch (err) {
    state.series = null;
    const inst = charts.get('chartIndex');
    if (inst) inst.clear();
    if (title) title.textContent = '指数明细 · ' + code + ' 分时接口不可用';
  }
}

function renderIndexChart() {
  if (sectionFailed('sec-cards')) return;
  const s = state.series;
  if (!s) return;
  const p = P();
  const title = document.getElementById('detailTitle');
  if (title) {
    title.textContent = '指数明细 · ' + s.index_name + '（' + s.index_code + '）' +
      (s.alert_today ? ' · 今日曾触发' : '');
  }

  const bucketIndex = new Map();
  const minuteIndex = new Map();
  s.times.forEach(function (t, i) {
    minuteIndex.set(t, i);
  });
  const bucketLine = new Array(s.times.length).fill(null);
  const medianLine = new Array(s.times.length).fill(null);
  const medians = s.bucket_median || [];
  s.bucket_times.forEach(function (t, i) {
    const at = minuteIndex.get(t);
    bucketIndex.set(t, s.bucket_amount[i]);
    if (at === undefined) return;
    bucketLine[at] = s.bucket_amount[i];
    if (isFinite(medians[i])) medianLine[at] = medians[i];
  });

  const markers = (s.markers || []).map(function (m) {
    const v = bucketIndex.has(m.time) ? bucketIndex.get(m.time) : null;
    return {
      name: m.time + ' · ' + num(m.multiple, 2) + '×',
      coord: [m.time, v === null ? 0 : v],
      value: m.multiple
    };
  });

  drawChart('chartIndex', 
    {
      animation: false,
      grid: { left: 48, right: 106, top: 58, bottom: 24, containLabel: false },
      legend: legendBase(p, ['1 分钟成交额', '5 分钟桶成交额', '同桶中位数', '指数分时']),
      tooltip: tooltipBase(p),
      xAxis: Object.assign({}, axisBase(p), {
        type: 'category',
        data: s.times,
        splitLine: { show: false },
        axisLabel: Object.assign({}, axisBase(p).axisLabel, { interval: hourMinuteLabels(s.times) })
      }),
      yAxis: [
        Object.assign({}, axisBase(p), {
          type: 'value',
          name: '亿元',
          nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
          nameGap: 12
        }),
        Object.assign({}, axisBase(p), {
          type: 'value',
          name: '点',
          nameTextStyle: { color: p.faint, fontSize: 10, align: 'right' },
          nameGap: 12,
          scale: true,
          splitLine: { show: false }
        }),
        Object.assign({}, axisBase(p), {
          type: 'value',
          position: 'right',
          offset: 56,
          axisLabel: { color: p.faint, fontSize: 10, hideOverlap: true },
          splitLine: { show: false }
        })
      ],
      series: [
        {
          name: '1 分钟成交额',
          type: 'bar',
          yAxisIndex: 0,
          data: s.amount,
          barWidth: '66%',
          itemStyle: { color: p.bar },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '5 分钟桶成交额',
          type: 'line',
          yAxisIndex: 0,
          data: bucketLine,
          showSymbol: false,
          connectNulls: true,
          smooth: true,
          lineStyle: { width: 1.7, color: p.accent },
          itemStyle: { color: p.accent },
          markPoint: {
            symbol: 'pin',
            symbolSize: 40,
            itemStyle: { color: p.up, borderColor: p.dark ? '#2a0b06' : '#ffffff', borderWidth: 1 },
            label: {
              show: true,
              formatter: '{b}',
              color: '#ffffff',
              backgroundColor: p.up,
              padding: [3, 6],
              borderRadius: 4,
              fontSize: 9.5,
              fontWeight: 600,
              position: 'top',
              distance: 6
            },
            data: markers
          },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '同桶中位数',
          type: 'line',
          yAxisIndex: 2,
          data: medianLine,
          showSymbol: false,
          connectNulls: true,
          smooth: false,
          lineStyle: { width: 1.1, color: p.faint, type: 'dashed' },
          itemStyle: { color: p.faint },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '指数分时',
          type: 'line',
          yAxisIndex: 1,
          data: s.index_close,
          showSymbol: false,
          lineStyle: { width: 1.4, color: p.idx },
          itemStyle: { color: p.idx },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 点';
            }
          }
        }
      ]
    }
  , true);
}

function trustStale(trust) {
  const out = [];
  if (!trust || !trust.markets) return out;
  Object.keys(trust.markets).forEach(function (k) {
    if (trust.markets[k] === 'stale') out.push(k);
  });
  return out;
}

function staleLabel(codes) {
  return codes.map(function (c) {
    return c === 'sh' ? '沪市' : c === 'sz' ? '深市' : c;
  });
}

function renderTopup() {
  if (sectionFailed('sec-topup')) return;
  const t = state.topup;
  const p = P();
  const stale = trustStale(t.trust);
  const sec = document.getElementById('sec-topup');
  sec.classList.toggle('is-stale', stale.length > 0);

  const warn = document.getElementById('trustWarn');
  if (stale.length) {
    warn.classList.remove('hidden');
    warn.textContent = staleLabel(stale).join('、') + '份额源未日更，本期净申赎不可用。份额快照停留在 ' +
      (t.trust.today || '—') + '，无法确认当日申赎方向。';
  } else {
    warn.classList.add('hidden');
  }

  const snapToday = t.trust && t.trust.today ? t.trust.today : '—';
  const lag = t.trust && isFinite(t.trust.lag_days) ? Number(t.trust.lag_days) : null;
  document.getElementById('topupMeta').textContent =
    '份额快照 ' + snapToday +
    (t.trust && t.trust.prev ? '（前值 ' + t.trust.prev + '）' : '') +
    ' · 快照滞后 ' + (lag === null ? '—' : lag) + ' 个交易日';

  const stats = document.getElementById('topupStats');
  stats.innerHTML =
    '托底日样本 <b>' + (t.sample_count === null || t.sample_count === undefined ? '—' : t.sample_count) + '</b> 天' +
    '<span class="sep"></span>门槛 <b>' + n2(t.threshold) + ' 亿</b>' +
    '<span class="sep"></span>覆盖 <b>' + (t.days ? t.days.length : 0) + '</b> 个交易日' +
    (t.scope ? '<span class="sep"></span>口径 <b>' + t.scope + '</b>' : '') +
    (t.excluded && t.excluded.length ? '<span class="sep"></span>剔除 <b>' + t.excluded.length + '</b> 只' : '');

  const days = t.days || [];
  const bridged = t.bridged || [];
  const bridgedLine = document.getElementById('topupBridged');
  if (bridgedLine) {
    const parts = [];
    if (bridged.length) {
      const items = bridged.map(function (b) {
        const from = b.from_date ? b.from_date.slice(5) + ' → ' : '';
        return from + b.trade_date.slice(5) + '（跨 ' + b.span_days + ' 个交易日）';
      });
      parts.push(
        '另有 ' + bridged.length + ' 个跨期样本 ' + items.join('、') + ' 因快照缺口不计入托底日，也不进柱状图'
      );
    }
    parts.push('净申赎估值：' + (t.valuation_label || '按收盘价近似净值（valuation=' + (t.valuation || '—') + '）'));
    const cov = t.share_coverage;
    if (cov && cov.missing && cov.missing.length) {
      parts.push('份额覆盖 ' + cov.covered + '/' + cov.total + ' 只，缺 ' + cov.missing.join('、') +
        ' 的份额历史（新纳入标的需收盘后逐日累积）');
    }
    const periods = t.excluded_periods || [];
    parts.push(
      periods.length
        ? '托底日剔除 ' +
            periods
              .map(function (e) {
                return (e.start || '') + ' ~ ' + (e.end || '') + (e.reason ? '（' + e.reason + '）' : '');
              })
              .join('、')
        : '无剔除区间'
    );
    bridgedLine.textContent = parts.join(' ｜ ');
  }
  drawChart('chartTopup', 
    {
      animation: false,
      grid: { left: 6, right: 10, top: 30, bottom: 2, containLabel: true },
      tooltip: tooltipBase(p),
      xAxis: Object.assign({}, axisBase(p), {
        type: 'category',
        data: days.map(function (d) {
          return d.trade_date.slice(5);
        }),
        splitLine: { show: false },
        axisLabel: Object.assign({}, axisBase(p).axisLabel, { interval: 0, fontSize: 10 })
      }),
      yAxis: Object.assign({}, axisBase(p), {
        type: 'value',
        name: '亿元',
        nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
        nameGap: 12
      }),
      series: [
        {
          name: '净申赎',
          type: 'bar',
          barWidth: '54%',
          data: days.map(function (d) {
            const topup = d.is_topup;
            const base = stale.length ? p.faint : d.net_flow >= 0 ? p.up : p.down;
            return {
              value: d.net_flow,
              itemStyle: {
                color: base,
                opacity: stale.length ? 0.45 : 1,
                borderColor: topup && !stale.length ? p.accent : 'transparent',
                borderWidth: topup && !stale.length ? 2 : 0
              },
              label: {
                position: d.net_flow >= 0 ? 'top' : 'bottom',
                color: d.net_flow >= 0 ? p.sub : p.down
              }
            };
          }),
          label: {
            show: true,
            fontSize: 9.5,
            formatter: function (item) {
              return num(item.value, 0);
            }
          },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          },
          markLine: {
            silent: true,
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: p.accent, type: 'dashed', width: 1 },
            data: [{ yAxis: t.threshold }]
          }
        }
      ]
    }
  , true);
  renderTopupTable(t, stale);
}

const TOPUP_COLS = [
  { key: 'ts_code', label: '代码', kind: 'text', cls: 'code' },
  { key: 'name', label: '名称', kind: 'text', cls: 'name' },
  { key: 'index_name', label: '跟踪指数', kind: 'text' },
  { key: 'share_chg', label: '份额变化', unit: '亿份', kind: 'num', d: 4, signed: true },
  { key: 'net_flow', label: '净申赎', unit: '亿元', kind: 'num', d: 2, signed: true },
  { key: 'aum', label: '规模', unit: '亿元', kind: 'num', d: 2 }
];

function renderTopupTable(t, stale) {
  const table = document.getElementById('topupTable');
  const thead = table.querySelector('thead');
  const tbody = table.querySelector('tbody');
  thead.innerHTML = '';
  tbody.innerHTML = '';

  const headRow = el('tr');
  TOPUP_COLS.forEach(function (col) {
    const th = el('th', 'sortable');
    th.appendChild(document.createTextNode(col.label));
    const arrow = el('span', 'arrow', state.sort.dir > 0 ? '▲' : '▼');
    th.appendChild(arrow);
    if (col.unit) th.appendChild(el('span', 'th-u', col.unit));
    if (state.sort.key === col.key) th.classList.add('sorted');
    th.addEventListener('click', function () {
      if (state.sort.key === col.key) state.sort.dir = -state.sort.dir;
      else {
        state.sort.key = col.key;
        state.sort.dir = col.kind === 'text' ? 1 : -1;
      }
      renderTopupTable(t, stale);
    });
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);

  const rows = (t.products || []).slice().sort(function (a, b) {
    const av = a[state.sort.key];
    const bv = b[state.sort.key];
    if (av === null || av === undefined) return 1;
    if (bv === null || bv === undefined) return -1;
    if (typeof av === 'string') return av.localeCompare(bv, 'zh-CN') * state.sort.dir;
    return (av - bv) * state.sort.dir;
  });

  rows.forEach(function (r) {
    const tr = el('tr');
    TOPUP_COLS.forEach(function (col) {
      const td = el('td', col.cls || null);
      const v = r[col.key];
      if (col.kind === 'text') {
        td.textContent = v === null || v === undefined ? '—' : v;
      } else {
        td.textContent = col.signed ? signed(v, col.d) : num(v, col.d);
        const cls = signClass(v);
        if (cls) td.classList.add(cls);
        if (stale.length && (r.market ? stale.indexOf(r.market) >= 0 : true)) td.classList.add('dim-num');
      }
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });

  if (!rows.length) {
    const tr = el('tr');
    const td = el('td', null, '接口未返回产品明细');
    td.colSpan = TOPUP_COLS.length;
    tr.appendChild(td);
    tbody.appendChild(tr);
  }
}

function renderDaily() {
  if (sectionFailed('sec-daily')) return;
  const d = state.daily;
  const p = P();
  const rows = d.rows || [];
  const dates = rows.map(function (r) {
    return r.trade_date;
  });

  document.getElementById('dailyMeta').textContent =
    (d.from || '—') + ' 起 · ' + rows.length + ' 个交易日';

  const netDays = rows.filter(function (r) {
    return r.net_flow !== null && r.net_flow !== undefined;
  }).length;
  const unit = document.getElementById('dailyUnit');
  if (unit) {
    unit.textContent =
      '柱 · 成交额（亿元/左轴） 线 · 净流入（亿元/左轴） 点 · 上证综指（右轴） · 净流入仅 ' +
      netDays + ' 个交易日有份额快照';
  }

  const months = [];
  dates.forEach(function (dt) {
    const m = dt.slice(0, 7);
    if (months[months.length - 1] !== m) months.push(m);
  });
  const dailyDom = document.getElementById('chartDaily');
  const maxTicks = Math.max(4, Math.floor((dailyDom ? dailyDom.clientWidth : 1200) / 84));
  const monthStep = Math.max(1, Math.ceil(months.length / maxTicks));

  drawChart('chartDaily', 
    {
      animation: false,
      grid: { left: 6, right: 8, top: 58, bottom: 40, containLabel: true },
      legend: legendBase(p, ['核心池成交额', '净流入', '上证综指']),
      tooltip: tooltipBase(p),
      xAxis: Object.assign({}, axisBase(p), {
        type: 'category',
        data: dates,
        splitLine: { show: false },
        axisLabel: Object.assign({}, axisBase(p).axisLabel, {
          fontSize: 10,
          interval: function (idx) {
            if (idx === 0) return true;
            const m = dates[idx].slice(0, 7);
            if (m === dates[idx - 1].slice(0, 7)) return false;
            return months.indexOf(m) % monthStep === 0;
          },
          formatter: function (v) {
            return v.slice(0, 7);
          }
        })
      }),
      yAxis: [
        Object.assign({}, axisBase(p), {
          type: 'value',
          name: '亿元',
          nameTextStyle: { color: p.faint, fontSize: 10, align: 'left' },
          nameGap: 12
        }),
        Object.assign({}, axisBase(p), {
          type: 'value',
          name: '点',
          nameTextStyle: { color: p.faint, fontSize: 10, align: 'right' },
          nameGap: 12,
          scale: true,
          splitLine: { show: false }
        })
      ],
      dataZoom: [
        { type: 'inside', throttle: 40, start: 0, end: 100, minValueSpan: 20 },
        {
          type: 'slider',
          height: 16,
          bottom: 6,
          borderColor: p.line,
          backgroundColor: p.panelAlt,
          fillerColor: p.dark ? 'rgba(245,208,111,0.14)' : 'rgba(154,116,19,0.10)',
          dataBackground: {
            lineStyle: { color: p.faint, opacity: 0.75, width: 1 },
            areaStyle: { color: p.faint, opacity: 0.22 }
          },
          selectedDataBackground: {
            lineStyle: { color: p.accent, opacity: 0.95, width: 1 },
            areaStyle: { color: p.accent, opacity: 0.22 }
          },
          handleStyle: { color: p.panel, borderColor: p.accent },
          moveHandleStyle: { color: p.accent, opacity: 0.5 },
          textStyle: { color: p.faint, fontSize: 9.5 },
          labelFormatter: function (v) {
            return String(v).slice(0, 10);
          }
        }
      ],
      series: [
        {
          name: '核心池成交额',
          type: 'bar',
          yAxisIndex: 0,
          data: rows.map(function (r) {
            return r.amount;
          }),
          itemStyle: { color: p.bar },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '净流入',
          type: 'line',
          yAxisIndex: 0,
          data: rows.map(function (r) {
            const v = r.net_flow;
            if (v === null || v === undefined || !isFinite(v)) return null;
            return {
              value: v,
              itemStyle: { color: v >= 0 ? p.up : p.down, borderColor: p.panel, borderWidth: 1 }
            };
          }),
          showSymbol: true,
          symbol: 'circle',
          symbolSize: 5,
          connectNulls: true,
          lineStyle: { width: 1.4, color: p.accent, opacity: 0.9 },
          itemStyle: { color: p.accent },
          z: 4,
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 亿元';
            }
          }
        },
        {
          name: '上证综指',
          type: 'line',
          yAxisIndex: 1,
          data: rows.map(function (r) {
            return r.index_close;
          }),
          showSymbol: false,
          lineStyle: { width: 1.3, color: p.idx },
          itemStyle: { color: p.idx },
          tooltip: {
            valueFormatter: function (v) {
              return num(v, 2) + ' 点';
            }
          }
        }
      ]
    }
  , true);
}

function renderMatrix() {
  if (sectionFailed('sec-daily')) return;
  const c = state.categories;
  const p = P();
  const days = c.days || [];
  const rows = c.rows || [];
  const table = document.getElementById('matrixTable');
  const thead = table.querySelector('thead');
  const tbody = table.querySelector('tbody');
  const tfoot = table.querySelector('tfoot');
  thead.innerHTML = '';
  tbody.innerHTML = '';
  tfoot.innerHTML = '';

  let maxAbs = 1;
  rows.forEach(function (r) {
    (r.cells || []).forEach(function (cell) {
      if (cell.net_flow !== null && isFinite(cell.net_flow)) {
        maxAbs = Math.max(maxAbs, Math.abs(cell.net_flow));
      }
    });
  });

  const headRow = el('tr');
  headRow.appendChild(el('th', null, '跟踪指数'));
  days.forEach(function (d) {
    headRow.appendChild(el('th', null, d.slice(5)));
  });
  headRow.appendChild(el('th', 'total', '月合计'));
  thead.appendChild(headRow);

  const cellColor = function (v) {
    if (v === null || v === undefined || !isFinite(v) || v === 0) return { background: 'transparent', color: '' };
    const t = Math.pow(Math.abs(v) / maxAbs, 0.55);
    const alpha = (p.dark ? 0.12 : 0.07) + t * (p.dark ? 0.55 : 0.33);
    const base = v > 0 ? (p.dark ? '255,92,48' : '255,71,19') : (p.dark ? '22,160,107' : '0,135,90');
    return { background: 'rgba(' + base + ',' + alpha.toFixed(3) + ')', color: '' };
  };

  rows.forEach(function (r) {
    const tr = el('tr');
    const nameCell = el('td', null, r.index_name);
    nameCell.title = r.index_code;
    tr.appendChild(nameCell);
    const map = new Map();
    (r.cells || []).forEach(function (cell) {
      map.set(cell.trade_date, cell.net_flow);
    });
    days.forEach(function (d) {
      const v = map.has(d) ? map.get(d) : null;
      const td = el('td', 'cell', v === null || v === undefined ? '—' : num(v, 1));
      const style = cellColor(v);
      if (style.background !== 'transparent') td.style.background = style.background;
      td.title = d + ' ' + (v === null || v === undefined ? '无数据' : signed(v, 2) + ' 亿元');
      tr.appendChild(td);
    });
    const totalCell = el('td', 'total', signed(r.month_net_flow, 2));
    const tcls = signClass(r.month_net_flow);
    if (tcls) totalCell.classList.add(tcls);
    tr.appendChild(totalCell);
    tbody.appendChild(tr);
  });

  const footRow = el('tr');
  footRow.appendChild(el('td', null, '当日合计'));
  const totals = days.map(function (d) {
    let sum = 0;
    let has = false;
    rows.forEach(function (r) {
      const hit = (r.cells || []).find(function (cell) {
        return cell.trade_date === d;
      });
      if (hit && hit.net_flow !== null && isFinite(hit.net_flow)) {
        sum += hit.net_flow;
        has = true;
      }
    });
    return has ? sum : null;
  });
  totals.forEach(function (v) {
    const td = el('td', null, v === null ? '—' : num(v, 1));
    const cls = signClass(v);
    if (cls) td.classList.add(cls);
    footRow.appendChild(td);
  });
  const grand = totals.reduce(function (acc, v) {
    return acc + (v === null ? 0 : v);
  }, 0);
  const grandCell = el('td', 'total', signed(grand, 2));
  const gcls = signClass(grand);
  if (gcls) grandCell.classList.add(gcls);
  footRow.appendChild(grandCell);
  tfoot.appendChild(footRow);

  const stale = trustStale(c.trust);
  document.getElementById('matrixSub').textContent =
    '基于已有 ' + days.length + ' 天份额快照' +
    (days.length ? ' · ' + days[0] + ' 至 ' + days[days.length - 1] : '');
  const warn = document.getElementById('matrixWarn');
  if (stale.length) {
    warn.classList.remove('hidden');
    warn.textContent = staleLabel(stale).join('、') + '份额源未日更，矩阵中的净申赎不可用。';
    table.classList.add('is-stale');
  } else {
    warn.classList.add('hidden');
    table.classList.remove('is-stale');
  }
}

function renderFooter() {
  const m = state.meta;
  const disclaimer = document.getElementById('disclaimer');
  const sources = document.getElementById('sources');
  if (!m) {
    disclaimer.textContent = '免责声明：基础信息接口不可用。';
    sources.textContent = '';
    return;
  }
  disclaimer.textContent = '免责声明：' + (m.disclaimer || '—');
  sources.textContent = '数据来源：' + (m.sources || '—') +
    ' ｜ 数据时间 ' + (m.generated_at || '—').replace('T', ' ').slice(0, 19) +
    ' ｜ 全部行情推算，不构成投资建议';
}

function renderAll() {
  renderStatus();
  renderReview();
  renderFooter();
  renderNotes();
  if (state.overview) renderOverview();
  if (state.compare) renderCompare();
  if (state.indices) renderCards();
  if (state.series) renderIndexChart();
  if (state.topup) renderTopup();
  if (state.daily) renderDaily();
  if (state.categories) renderMatrix();
}

const REFRESH_PERIOD_MS = 60 * 1000;
let nextRefreshAt = nextMinuteBoundary(Date.now());
let refreshBusy = false;
let tickerSession = null;
let sessionRefreshPending = false;

function nextMinuteBoundary(ms) {
  // Align to the next Beijing minute boundary. Beijing is UTC+8 (whole-hour offset),
  // so its minute boundaries coincide with Unix epoch minute boundaries regardless of browser timezone.
  return Math.floor(ms / REFRESH_PERIOD_MS) * REFRESH_PERIOD_MS + REFRESH_PERIOD_MS;
}

function pad2(n) {
  return n < 10 ? '0' + n : String(n);
}

function renderCountdown() {
  const box = document.getElementById('factRefresh');
  if (!box) return;
  const host = box.parentNode;
  if (historyReadonly) {
    box.textContent = '历史只读';
    if (host) host.title = '原始快照不参与当前行情自动刷新';
    return;
  }
  const st = localMarketState();
  if (st !== 'open') {
    box.textContent = refreshBusy ? '刷新中' : '休市暂停';
    if (host) host.title = '盘前 / 午休 / 收盘期间自动刷新暂停；开盘后自动恢复（按北京时间整分钟判定：11:31 起午休，15:01 起休市）';
    return;
  }
  if (host) host.title = '交易时段每个北京时间整分钟（:00）自动刷新一次；按整分钟判定：11:30 与 15:00 分钟段仍计入盘中（15:00 分钟段含收盘竞价后的整分切换），11:31 / 15:01 起暂停；盘中采集器每 5 分钟更新一次数据库；休市自动暂停';
  if (refreshBusy) {
    box.textContent = '刷新中';
    return;
  }
  const remain = Math.max(0, Math.ceil((nextRefreshAt - Date.now()) / 1000));
  box.textContent = pad2(Math.floor(remain / 60)) + ':' + pad2(remain % 60);
}

async function refreshData() {
  if (historyReadonly) return;
  if (watchState.open) return;
  if (refreshBusy) return;
  if (failed.size > 0 || document.querySelector('.degraded')) {
    window.location.reload();
    return;
  }
  refreshBusy = true;
  renderCountdown();
  try {
    await loadMeta();
    await Promise.all([
      loadReview(),
      loadOverview(),
      loadCompare(),
      loadIndices(),
      loadTopup(),
      loadDaily(),
      loadCategories()
    ]);
    if (state.selected) {
      const prevSeries = state.series;
      state.series = null;
      await loadSeries(state.selected);
      if (!state.series && prevSeries) {
        state.series = prevSeries;
        renderIndexChart();
      }
    }
    renderFooter();
    renderNotes();
    renderStatus();
  } finally {
    refreshBusy = false;
    nextRefreshAt = nextMinuteBoundary(Date.now());
    if (sessionRefreshPending) {
      sessionRefreshPending = false;
      refreshData();
    }
    renderCountdown();
  }
}

function requestSessionRefresh() {
  // One refresh per session boundary; if a minute refresh is in flight, run the boundary refresh right after it.
  if (refreshBusy) {
    sessionRefreshPending = true;
    return;
  }
  refreshData();
}

function metaSessionStale() {
  const m = state.meta;
  const s = m && m.market_state;
  if (s !== 'pre' && s !== 'open' && s !== 'lunch' && s !== 'closed') return false;
  return s !== localMarketState();
}

function handleSessionTick() {
  if (historyReadonly) return;
  const st = localMarketState();
  if (st !== tickerSession) {
    // open -> lunch/closed: final refresh keeps the last snapshot and pulls the new market state.
    // lunch/closed/pre -> open or a jump across states: refresh and restart the minute countdown.
    tickerSession = st;
    nextRefreshAt = nextMinuteBoundary(Date.now());
    renderStatus();
    renderCountdown();
    requestSessionRefresh();
    return;
  }
  if (st !== 'open') {
    renderCountdown();
    return;
  }
  if (refreshBusy) return;
  if (Date.now() >= nextRefreshAt) {
    refreshData();
    return;
  }
  renderCountdown();
}

function startRefreshTicker() {
  if (tickerTimer) window.clearInterval(tickerTimer);
  const st = localMarketState();
  nextRefreshAt = nextMinuteBoundary(Date.now());
  tickerSession = st;
  // A boot whose requests straddle a session boundary leaves an older meta snapshot behind the header.
  // Sync the header to the local session first, then run one final refresh when the snapshot belongs to another session.
  renderStatus();
  renderCountdown();
  if (metaSessionStale()) requestSessionRefresh();
  tickerTimer = window.setInterval(handleSessionTick, 250);
}

async function loadMeta() {
  if (historyReadonly) return;
  try {
    state.meta = await getJSON('/api/meta');
  } catch (err) {
    if (refreshBusy && state.meta) return;
    state.meta = null;
    const badge = document.getElementById('modeBadge');
    badge.textContent = 'offline';
    badge.classList.remove('badge-live');
    badge.classList.add('badge-degraded');
  }
}

async function loadOverview() {
  if (historyReadonly) return;
  try {
    state.overview = await getJSON('/api/overview');
    overviewFailed = false;
    renderStatus();
    renderOverview();
  } catch (err) {
    overviewFailed = true;
    if (refreshBusy && state.overview) return;
    failSection('sec-overview', '/api/overview 请求失败（' + err.message + '），盘中总览无法渲染。');
  }
}

async function loadCompare() {
  if (historyReadonly) return;
  try {
    state.compare = await getJSON('/api/session-compare');
    renderCompare();
  } catch (err) {
    if (refreshBusy) return;
    const box = document.getElementById('compareSamples');
    if (box) box.textContent = '分桶对照接口 /api/session-compare 不可用（' + err.message + '），主图仍可用。';
    const ids = ['chartCompareAmount', 'chartComparePct'];
    ids.forEach(function (id) {
      const dom = document.getElementById(id);
      if (dom) dom.innerHTML = '<div class="degraded">分桶对照数据不可用</div>';
    });
  }
}

async function loadIndices() {
  if (historyReadonly) return;
  try {
    state.indices = await getJSON('/api/indices');
    renderCards();
  } catch (err) {
    if (refreshBusy) return;
    failSection('sec-cards', '/api/indices 请求失败（' + err.message + '），分指数异动无法渲染。');
  }
}

async function loadTopup() {
  if (historyReadonly) return;
  try {
    state.topup = await getJSON('/api/topup');
    renderTopup();
  } catch (err) {
    if (refreshBusy) return;
    failSection('sec-topup', '/api/topup 请求失败（' + err.message + '），托底信号无法渲染。');
  }
}

async function loadDaily() {
  if (historyReadonly) return;
  try {
    state.daily = await getJSON('/api/daily');
    renderDaily();
  } catch (err) {
    if (refreshBusy) return;
    failSection('sec-daily', '/api/daily 请求失败（' + err.message + '），日度资金全景无法渲染。');
  }
}

async function loadReview() {
  if (historyReadonly) return;
  try {
    state.review = await getJSON('/api/review');
  } catch (err) {
    if (refreshBusy && state.review) return;
    state.review = null;
  }
  renderReview();
  renderStatus();
}

async function loadCategories() {
  if (historyReadonly) return;
  try {
    state.categories = await getJSON('/api/categories');
    renderMatrix();
  } catch (err) {
    if (refreshBusy) return;
    const sub = document.getElementById('matrixSub');
    if (sub) sub.textContent = '分类矩阵接口 /api/categories 不可用';
    const table = document.getElementById('matrixTable');
    const wrap = table ? table.closest('.table-wrap') : null;
    if (wrap) {
      wrap.classList.add('hidden');
      if (!wrap.parentNode.querySelector('.degraded')) {
        wrap.parentNode.insertBefore(
          el('div', 'degraded', '/api/categories 请求失败（' + err.message + '），分类矩阵不可用，上方日度图不受影响。'),
          wrap
        );
      }
    }
  }
}

function bindTheme() {
  if (themeControl) return;
  // Theme persistence, cycling and system-mode fallback live in the shared theme module.
  themeControl = NTDTheme.create({
    labelId: 'themeLabel',
    toggleId: 'themeToggle',
    onChange: function () {
      disposeCharts();
      renderAll();
    }
  });
}

let resizeTimer = null;
window.addEventListener('resize', function () {
  if (resizeTimer) window.clearTimeout(resizeTimer);
  resizeTimer = window.setTimeout(function () {
    if (historyReadonly && state.history) drawHistoryCharts();
    charts.forEach(function (inst) {
      if (inst && !inst.isDisposed()) inst.resize();
    });
  }, 120);
});

const WATCH_API = '/api/watchlist';
const watchState = { open: false, draft: [], indexes: [], busy: false, preview: null };

const historyState = { open: false, loading: false, selected: null, days: [], savedAt: '', view: null, viewTimer: null, reading: false, viewToken: 0,
  atDay: null, compare: false, day: '', dayRecords: [], daySelected: '', busy: false,
  compareDays: {}, compareLoading: false, compareToken: 0, compareRenders: {} };

function historyTime(iso) {
  const raw = String(iso || '—');
  const date = new Date(raw);
  if (!Number.isFinite(date.getTime()) || !/T.*(?:Z|[+-]\d\d:\d\d)$/.test(raw)) return raw.replace('T', ' ').replace(/([+-]\d\d:\d\d|Z)$/, '');
  return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(date);
}

function historyHint(text) {
  if (typeof text !== 'string') return;
  const box = document.getElementById('history-message');
  box.textContent = text;
  box.classList.toggle('hidden', !text);
}

function historyViewChanged() {
  if (!historyState.atDay) historyHint('只读回看：按原快照呈现，不重新计算、不触发刷新。');
  historyState.viewTimer = setTimeout(function () { historyState.viewTimer = null; }, 1600);
}

async function loadHistoryList() {
  const list = document.getElementById('historyList');
  historyHint('正在读取本地记录…');
  list.replaceChildren();
  try {
    const data = await getJSON('/api/history/market', 15000);
    if (!Array.isArray(data.days)) throw new Error('历史列表结构无法识别');
    historyState.days = data.days;
    list.replaceChildren();
    const entries = [];
    data.days.forEach(function (group) {
      const day = el('section', 'history-day-group');
      day.dataset.day = group.day;
      const heading = el('h4', '', group.day + ' · 本次运行留档');
      const compare = el('button', 'btn-theme', '对照本日');
      compare.type = 'button';
      compare.addEventListener('click', function () { openHistoryDays(group.day); });
      day.append(heading, compare);
      group.snapshots.forEach(function (entry) {
        entries.push(entry);
      const btn = el('button', 'history-item' + (entry.id === historyState.selected ? ' is-active' : ''));
      btn.type = 'button';
      btn.dataset.id = entry.id;
      btn.appendChild(el('strong', '', historyTime(entry.observed_at)));
      const daily = (entry.identity || [])[0] === 'review';
      const sameDay = group.review_ids.includes(entry.id) && group.snapshots.length > 1;
      btn.appendChild(el('span', '', (daily ? '收盘复盘（原档）' : '行情快照') + (sameDay ? ' · 收盘时另记原结论' : '')));
      const refresh = entry.refresh || {};
      btn.appendChild(el('span', '', refresh.outcome === 'partial' ? '部分来源有失败，当时读数已留档' : refresh.outcome === 'refresh_failed' ? '刷新失败 · 当前读数原样保留' : refresh.outcome === 'unavailable' ? '入口获取失败 · 原始结论保留' : refresh.outcome === 'rebuild_failed' ? '采集失败 · 当前读数原样保留' : '来源状态见记录说明'));
      btn.addEventListener('click', function () { openHistorySnapshot(entry.id); });
        day.appendChild(btn);
      });
      list.appendChild(day);
    });
    if (!entries.length) {
      const empty = el('div', 'history-empty');
      empty.append(el('strong', '', '暂时没有历史记录'), el('p', '', '本次服务启动后尚未留档。成功读取看板会自动保存；服务重启或缓存载入失败时，也可能暂时为空。'), el('p', '', '仍打不开列表时，请把下方错误提示一起发给我。'));
      list.appendChild(empty);
      historyHint('已查询本地历史，目前没有可回看的记录。当前看板不受影响。');
    }
    else if (!historyState.selected) historyHint('按日期选择一条快照；也可点「对照本日」查看同一天的变化。');
  } catch (err) {
    historyState.days = [];
    historyHint('本地历史读取失败：' + (err && err.message ? err.message : '未知错误') + '。当前行情不受影响；请确认服务已启动本版历史接口，然后重试。');
  }
}

function closeHistory() {
  historyState.open = false;
  historyState.loading = false;
  clearTimeout(historyState.viewTimer);
  historyState.viewTimer = null;
  document.getElementById('historyDrawer').classList.add('hidden');
  document.getElementById('historyDrawer').setAttribute('aria-hidden', 'true');
  document.getElementById('historyMask').classList.add('hidden');
  document.getElementById('historyBtn').setAttribute('aria-expanded', 'false');
  document.getElementById('historyBtn').focus();
}

async function closeHistoryDays() {
  const token = ++historyState.viewToken;
  historyState.reading = false;
  historyState.atDay = null;
  historyState.compare = false;
  historyState.switching = false;
  document.getElementById('historyDays').classList.add('hidden');
  const live = !document.getElementById('historyReturn').hidden;
  if (live) {
    document.getElementById('historyCurrentText').textContent = '正在回看 ' + historyTime(historyState.view.snapshot.observed_at) + ' 的保存记录；不保证为最新。';
    if (historyState.compare) historyHint('还在看保存的历史快照；收起跨日对照后可返回当前看板重读。'); else historyHint('仍在查看保存的历史快照；本页不随实时刷新。');
    historyState.reading = false;
    return;
  }
  historyReadonly = false;
  historyState.view = null;
  historyState.selected = null;
  historyState.loading = false;
  historyState.reading = false;
  document.getElementById('historyBtn').textContent = '历史回看';
  document.getElementById('historyBtn').setAttribute('aria-expanded','false');
  document.getElementById('historyReturn').hidden = true;
  document.getElementById('historyReturn').style.display = 'none';
  document.getElementById('historyCurrent').classList.add('hidden');
  document.getElementById('facts').classList.add('hidden');
  try {
    await boot();
    if (historyState.viewToken !== token) return;
  } catch (err) { document.getElementById('conclusion').textContent = '当前页重读失败：' + err.message; }
}

function renderHistoryDayDays() {
  if (!historyState.atDay || document.getElementById('historyDays').classList.contains('hidden')) return;
  const body = document.getElementById('historyDaysBody');
  const active = historyReadonly;
  document.getElementById('historyDaysTitle').textContent = '行情与复盘对照 · ' + historyState.atDay;
  document.getElementById('historyDaysMode').hidden = active;
  document.getElementById('historyDaysReturn').hidden = !active;
  document.getElementById('historyDaysMode').setAttribute('aria-pressed', String(historyState.compare));
  document.getElementById('historyDaysMode').textContent = historyState.compare ? '收起跨日对照' : '多日对照';
  document.getElementById('historyDaysReturn').textContent = active ? '返回当前看板' : '关闭对照';
  document.getElementById('historyDaysReturn').disabled = false;
  body.replaceChildren();
  const note = el('p', 'history-days-meta', '只读：日期对照不重新计算、不补写历史；价格、估值和结论各按保存时点展示，不混用当前值。返回后会重新读取当前数据。');
  const nav = el('div', 'history-days-times');
  historyState.days.forEach(function (g) {
    const b = el('button', 'wd-btn' + (g.day === historyState.atDay ? ' is-active' : ''), g.day);
    b.type = 'button'; b.setAttribute('aria-pressed', String(g.day === historyState.atDay));
    b.addEventListener('click', function () { openHistoryDays(g.day).catch(function (e) { historyHint('日期切换失败：' + e.message); }); });
    nav.appendChild(b);
  });
  body.append(note, nav);
  const game = el('div', 'history-days-times', '本日记录时点：');
  if (!historyState.compare) {

    historyState.dayRecords.filter(function (r) { return !historyState.compare; }).forEach(function (r) {
    const b = el('button', 'wd-btn' + (r.id === historyState.daySelected ? ' is-active' : ''), historyTime(r.observed_at) + ((r.identity || [])[0] === 'review' ? ' 收盘复盘' : ' 时点行情'));
    b.type = 'button'; b.setAttribute('aria-pressed', String(r.id === historyState.daySelected));
    b.addEventListener('click', function () { historyState.daySelected = r.id; openHistorySnapshot(r.id); });
    game.appendChild(b);
  });
  }
  body.appendChild(game);
  if (!historyState.compare) return;
  if (!historyState.dayRecords.length) { body.append(el('p', 'history-days-empty', '本日没有可用记录。请选择其他日期；不会补齐未保存的数据。')); return; }
  const ref = historyState.compareToken;
  const records = historyState.compareDays;
  if (!historyState.compareLoading) {
    historyState.compareLoading = true;
    Promise.all(historyState.days.map(async g => {
      try { return await getJSON('/api/history/market/days/' + encodeURIComponent(g.day)); }
      catch (e) { return { day: g.day, error: e.message }; }
    })).then(result => {
      historyState.compareLoading = false;
      if (ref !== historyState.compareToken || !historyState.compare) return;
      historyState.compareDays = Object.fromEntries(result.map(x => [x.day, x]));
      historyState.compareRenders = {}; ++historyState.compareToken;
      renderHistoryDayDays();
    });
  }
  body.append(el('p', 'history-days-empty', '对照已留档的业务日，同时保留同日多个时点。各行独立呈现当时口径；未留档则不补算，也不沿用当前数据。'));
  historyState.days.forEach(function (group) {
    const section = el('section', 'history-day-compare');
    section.dataset.day = group.day;
    section.append(el('h5', '', group.day + ' · 本次运行留档'));
    const buttons = el('div', 'history-days-times');
    const table = el('div', 'history-day-table');
    section.append(buttons, table);
    body.appendChild(section);
    function draw(records) {
      buttons.replaceChildren();
      records.forEach(function (r) {
        const btn = el('button', 'wd-btn' + (r.id === historyState.compareRenders[group.day]?.id ? ' is-active' : ''), historyTime(r.observed_at) + ((r.identity || [])[0] === 'review' ? ' 收盘复盘' : ' 行情'));
        btn.type = 'button';
        btn.addEventListener('click', function () {
          historyState.compareRenders[group.day] = { ...r };
          draw(records);
        });
        buttons.appendChild(btn);
      });
      const r = historyState.compareRenders[group.day];
      table.replaceChildren();
      if (!r) return;
      const raw = historyState.compareRaw && historyState.compareRaw[group.day + ':' + r.id];
      if (raw === undefined) {
        table.append(el('p', 'history-days-empty', '正在读取该时点原档…'));
        historyState.compareRaw = historyState.compareRaw || {};
        historyState.compareRaw[group.day + ':' + r.id] = new Promise(async function (resolve) {
          try {
            const res = await getJSON('/api/history/market/' + encodeURIComponent(r.id), 15000);
            if (!res || !res.payload || !res.snapshot) throw new Error('原档结构无法识别');
            resolve({ value: res });
          } catch (e) { resolve({ error: e.message }); }
        }).then(function (value) {
          historyState.compareRaw[group.day + ':' + r.id] = value;
          if (historyState.compareRenders[group.day]?.id === r.id && historyState.compare) draw(records);
        });
        return;
      }
      if (raw && raw.error) { table.append(el('p', 'history-days-empty', '该时点读取失败：' + raw.error + '；不会用另一个时点替代。')); return; }
      if (!raw.value) { table.append(el('p', 'history-days-empty', '正在读取该时点原档…')); return; }
      const data = raw.value;
      function sectionData(title, items) {
        const g = el('section'); g.append(el('h6', '', title));
        const dl = el('dl', 'history-compare-grid');
        items.forEach(function ([label, value]) { dl.append(el('dt', '', label), el('dd', '', value == null || value === '' ? '未记' : String(value))); });
        g.append(dl); table.append(g);
      }
      const p = data.payload, ov = p.overview || {}, sum = ov.summary || {}, s = data.snapshot || r;
      sectionData('保存位置', [['记录保存于', s.observed_at], ['行情原交易日', ov.trade_date], ['原始口径', s.record_kind || s.identity?.[0]]]);
      sectionData('原始成交量', [['成交额（亿元）', sum.today_total], ['20 日同时点基准（亿元）', sum.avg20_total], ['原比值', sum.ratio_vs_avg20], ['保存时业务日', ov.trade_date]]);
      const c = p.review || {}, cm = c.metrics || {};
      const conclusion = c.conclusion;
      sectionData('原结论', [['结论', typeof conclusion === 'string' ? conclusion : conclusion?.headline || '未保存复盘结论'], ['解释', typeof conclusion === 'string' ? '未记' : conclusion?.reason || '未记'], ['原收盘/复盘指标', cm.ratio_vs_avg20 ?? cm.core_ratio_vs_avg20], ['原采样时点', r.observed_at]]);
      sectionData('原指数卡片', (p.indices?.cards || []).map(row => [row.index_name || row.index_code, [['涨跌%', row.pct], ['成交倍数', row.multiple], ['净买入', row.net_buy]].map(([a, v]) => a + ' ' + (v ?? '未记')).join('；')]));
      sectionData('原分指数判断', (p.indices?.indices || []).map(row => [row.index_name || row.index_code, [['评分/分位', row.score ?? row.percentile], ['成交额', row.amount], ['净买入', row.net_buy]].map(([a, v]) => a + ' ' + (v ?? '未记')).join('；')]));
    }
    if (Object.keys(historyState.compareRenders).length < historyState.days.length) {
      historyState.days.forEach(function (g) {
        if (historyState.compareRenders[g.day]) return;
        const available = records[g.day] && records[g.day].snapshots;
        const selected = available?.find(x => x.id === historyState.selected) || available?.find(x => x.is_review) || available?.[0] || g.snapshots[0];
        if (selected) historyState.compareRenders[g.day] = { ...selected };
      });
    }
    const result = historyState.compareDays[group.day];
    if (!result) { table.append(el('p', 'history-days-meta', '正在读取该日留档…')); return; }
    if (result.error) { table.append(el('p', 'history-days-empty', '该日读取失败：' + result.error)); return; }
    draw(result.snapshots || []);
  });
}

async function openHistoryDays(day, keep = false) {
  if (historyState.busy) return;
  historyState.busy = true;
  const token = ++historyState.viewToken;
  const previousDay = historyState.atDay;
  const previousCompare = historyState.compare;
  const previousRecords = historyState.dayRecords;
  const previousRenders = historyState.compareRenders;
  try {
    historyState.atDay = day;
    historyState.compareToken = (historyState.compareToken || 0) + 1;
    historyState.daySelected = '';
    historyState.dayRecords = [];
    if (!keep) historyState.compare = false;
    historyState.reading = true;
    const data = await getJSON('/api/history/market/days/' + encodeURIComponent(day), 15000);
    if (!data || data.day !== day || !Array.isArray(data.snapshots)) throw new Error('日期对照结构无法识别');
    if (token !== historyState.viewToken || !historyState.atDay) return;
    historyState.dayRecords = data.snapshots;
    historyState.compareRenders = {};
    historyState.comparePending = {};
    const records = data.snapshots.filter(function (r) { return r.identity?.[0] === 'review'; });
    historyState.dayRecords = records.length ? records : data.snapshots.slice(0, 1);
    historyState.daySelected = '';
    if (!data.snapshots.length) throw new Error('该日没有可读取的原档');
  } catch (err) {
    historyState.dayRecords = previousRecords;
    historyState.compareRenders = previousRenders;
    if (token === historyState.viewToken) historyHint('日期读取失败：' + err.message + ' 当前页未替换。');
  } finally {
    if (token === historyState.viewToken) historyState.reading = false;
    historyState.busy = false;
    if (historyState.atDay === day) document.getElementById('historyDays').classList.remove('hidden');
  }
  if (token !== historyState.viewToken) return;
  renderHistoryDayDays();
  if (historyState.atDay) historyState.daySelected = '';
  if (historyState.atDay) historyHint('已打开 ' + day + ' 的留档对照；同日保留不同时点，不重新计算。');
  if (historyState.atDay && historyState.daySelected) await openHistorySnapshot(historyState.daySelected);
  if (token !== historyState.viewToken || previousDay !== historyState.atDay || previousCompare !== historyState.compare) {
    document.getElementById('historyDrawer').classList.remove('hidden');
    document.getElementById('historyMask').classList.remove('hidden');
  }
}

async function openHistory() {
  if (refreshBusy) { alert('当前行情刷新尚未完成；请等待完成后打开历史快照，避免把不同时刻的结果混在一起。'); return; }
  if (watchState.open) { alert('请先关闭自选管理，再回看历史。'); return; }
  historyState.open = true;
  const token = ++historyState.viewToken;
  document.getElementById('historyDrawer').classList.remove('hidden');
  document.getElementById('historyDrawer').setAttribute('aria-hidden', 'false');
  document.getElementById('historyMask').classList.remove('hidden');
  document.getElementById('historyBtn').setAttribute('aria-expanded', 'true');
  historyState.loading = true;
  historyHint('正在查询本地历史记录…');
  await loadHistoryList();
  if (historyState.viewToken !== token || historyReadonly || !historyState.open || historyState.loading === false) return;
  historyState.loading = false;
  document.getElementById('historyClose').focus();
}

function drawHistoryCharts() {
  disposeCharts();
  renderOverview();
  renderCompare();
  renderCards();
  renderIndexChart();
  renderTopup();
  renderDaily();
  renderMatrix();
  renderStatus();
  renderReview();
  renderCountdown();
}

async function openHistorySnapshot(id) {
  const fromDays = !!historyState.atDay;
  if ((!fromDays && !historyState.open) || refreshBusy || historyState.switching) return;
  const dayToken = historyState.viewToken;
  if (fromDays && historyState.atDay && !historyState.dayRecords.some(function (item) { return item.id === id; })) return;
  historyState.selected = id;
  historyState.switching = true;
  let restoreFocus = false;
  try {
    if (!fromDays && !historyState.open) return;
    const token = fromDays ? historyState.viewToken : historyState.viewToken = (historyState.viewToken || 0) + 1;
    historyState.reading = true;
    historyState.open = false;
    if (fromDays) historyState.compareToken = (historyState.compareToken || 0) + 1;
    document.getElementById('historyDrawer').classList.add('hidden');
    document.getElementById('historyDrawer').setAttribute('aria-hidden', 'true');
    document.getElementById('historyMask').classList.add('hidden');
    historyHint('正在读取原始快照…');
    try {
      const data = await getJSON('/api/history/market/' + encodeURIComponent(id));
      if (token !== historyState.viewToken || (fromDays && (dayToken !== token || !historyState.atDay))) return;
      const p = data.payload;
      if (!p || !p.overview || !p.meta || !p.review || !p.indices || !p.categories || !p.daily || !p.topup || !p.compare || !p.series) throw new Error('快照内容不完整');
      if (p.overview.times && !Array.isArray(p.overview.times)) throw new Error('快照内容不完整');
      clearTimeout(historyState.viewTimer);
      historyState.viewTimer = null;
      const rows = Array.isArray(p.indices.indices) ? p.indices.indices : [];
    const picked = p.meta.series_index_code ? rows.find(function (i) { return i.index_code === p.meta.series_index_code; }) : null;
    const chosen = picked || rows.find(function (i) { return i.alert_today; }) || rows[0] || {};
    historyReadonly = true;
    state.history = data;
    state.meta = p.meta;
    state.overview = p.overview; state.compare = p.compare; state.indices = p.indices;
    state.topup = p.topup; state.daily = p.daily; state.categories = p.categories; state.review = p.review;
    state.series = p.series[chosen.index_code] || null;
    state.selected = state.series ? state.series.index_code : null;
    overviewFailed = false;
    failed.clear();
    document.querySelectorAll('.panel.is-failed').forEach(function (s) { s.classList.remove('is-failed'); });
    document.querySelectorAll('.degraded').forEach(function (n) { n.remove(); });
    document.getElementById('matrixTable').closest('.table-wrap').classList.remove('hidden');
    document.getElementById('historyBtn').textContent = '返回当前';
    document.getElementById('historyCurrent').classList.remove('hidden');
    document.getElementById('historyCurrentText').textContent = '正在回看 ' + historyTime(data.snapshot.observed_at) + ' 的保存记录；不保证为最新。';
    document.getElementById('facts').classList.remove('hidden');
    document.getElementById('historyReturn').hidden = false;
    document.getElementById('historyReturn').style.display = 'inline-flex';
      historyState.view = data;
      if (historyState.atDay) {
        historyState.daySelected = id;
        renderHistoryDayDays();
      }
    renderFooter();
    renderNotes();
    drawHistoryCharts();
    const activeItem = Array.from(document.querySelectorAll('.history-item')).find(function (b) { return b.dataset.id === id; });
    if (activeItem) activeItem.classList.add('is-active');
    if (!historyState.atDay) {
      historyState.open = true;
      restoreFocus = true;
      document.getElementById('historyDrawer').classList.remove('hidden');
      document.getElementById('historyDrawer').setAttribute('aria-hidden', 'false');
      document.getElementById('historyMask').classList.remove('hidden');
    }
    historyViewChanged();
  } catch (err) {
    historyHint('该快照无法读取：' + err.message + '。当前页未替换；可重试读取或点返回查看当前。');
    } finally {
      if (historyState.viewToken === token) historyState.reading = false;
    }
    if (!historyState.atDay) restoreFocus = true;
    if (!historyState.atDay && historyState.viewToken === token) historyState.open = true;
  } finally {
    if (token === historyState.viewToken) historyState.switching = false;
    if (restoreFocus && token === historyState.viewToken) document.getElementById('historyClose').focus();
  }
}

async function leaveHistory() {
  historyState.viewToken = (historyState.viewToken || 0) + 1;
  historyState.reading = false;
  historyState.open = false;
  document.getElementById('historyDrawer').classList.add('hidden');
  document.getElementById('historyDrawer').setAttribute('aria-hidden', 'true');
  document.getElementById('historyMask').classList.add('hidden');
  clearTimeout(historyState.viewTimer);
  historyState.viewTimer = null;
  historyState.view = null;
  historyState.atDay = null;
  historyState.compare = false;
  historyState.compareToken = (historyState.compareToken || 0) + 1;
  document.getElementById('historyDays').classList.add('hidden');
  historyReadonly = false;
  historyState.selected = null;
  historyState.switching = false;
  historyState.loading = false;
  document.getElementById('historyBtn').textContent = '历史回看';
  document.getElementById('historyReturn').hidden = true;
  document.getElementById('historyReturn').style.display = 'none';
  document.getElementById('historyCurrent').classList.add('hidden');
  document.getElementById('facts').classList.add('hidden');
  // 返回时即使在读取历史期间已有请求返回，也要以当前数据重新渲染。
  try {
    await boot();
  } catch (err) {
    const conclusion = document.getElementById('conclusion');
    if (conclusion) conclusion.textContent = '当前页重读失败：' + err.message;
  }
}

function bindHistory() {
  document.getElementById('historyBtn').addEventListener('click', function () {
    if (historyState.open || historyState.loading) { closeHistory(); return; }
    openHistory();
  });
  document.getElementById('historyReturn').addEventListener('click', function () {
    if (historyState.loading) {
      historyState.viewToken += 1;
      historyState.loading = false;
      closeHistory();
    }
    leaveHistory();
  });
  document.getElementById('historyDaysReturn').addEventListener('click', function () {
    closeHistoryDays().then(function () {
      if (historyReadonly) document.getElementById('historyBtn').focus();
    }).catch(function (err) { historyHint('当前页重读失败：' + err.message); });
  });
  document.getElementById('historyDaysMode').addEventListener('click', function () {
    historyState.compare = !historyState.compare;
    historyState.compareDays = {};
    historyState.compareRaw = {};
    historyState.compareRenders = {};
    ++historyState.compareToken;
    if (historyReadonly) document.getElementById('historyReturn').hidden = true;
    renderHistoryDayDays();
  });
  document.getElementById('historyDays').addEventListener('click', function (ev) {
    if (ev.target.closest('button.wd-btn') && historyState.compare) {
      document.getElementById('historyDrawer').classList.add('hidden');
      document.getElementById('historyMask').classList.add('hidden');
    }
  });
  document.getElementById('historyClose').addEventListener('click', closeHistory);
  document.getElementById('historyMask').addEventListener('click', closeHistory);
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && historyState.open) {
      if (historyState.atDay && historyState.compare) {
        historyState.compare = false;
        historyState.compareToken += 1;
        historyState.compareDays = {};
        historyState.compareRaw = {};
        historyState.compareRenders = {};
        renderHistoryDayDays();
        historyHint('已收起跨日对照。');
        return;
      }
      if (historyState.reading || historyState.switching) return;
      closeHistory();
      if (historyReadonly) { historyState.atDay = null; document.getElementById('historyDays').classList.add('hidden'); }
      document.getElementById('historyBtn').focus();
    }
  });
}

function watchEl(id) {
  return document.getElementById(id);
}

function watchMsg(text, isErr) {
  const box = watchEl('watchAddMsg');
  if (!box) return;
  box.textContent = text || '';
  box.classList.toggle('is-err', !!isErr);
}

async function sendJSON(path, method, body) {
  const res = await fetch(API + path, {
    method: method || 'GET',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store'
  });
  let data = null;
  try {
    data = await res.json();
  } catch (err) {
    data = null;
  }
  if (!res.ok) {
    const msg = data && data.detail
      ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))
      : (path + ' → HTTP ' + res.status);
    throw new Error(msg);
  }
  return data;
}

function renderWatchSummary() {
  const core = watchState.draft.filter(function (x) { return x.group === 'core'; }).length;
  const watch = watchState.draft.length - core;
  const idxCount = new Set(watchState.draft.map(function (x) { return x.index; })).size;
  const box = watchEl('watchSummary');
  if (box) {
    box.innerHTML = '<span>共 <b>' + watchState.draft.length + '</b> 只</span>' +
      '<span>核心池 <b>' + core + '</b></span><span>观察池 <b>' + watch + '</b></span>' +
      '<span>覆盖 <b>' + idxCount + '</b> 类指数</span><span>改动在保存前不生效</span>';
  }
}

function renderWatchGroups() {
  const host = watchEl('watchGroups');
  if (!host) return;
  host.innerHTML = '';
  const map = new Map();
  watchState.draft.forEach(function (it) {
    if (!map.has(it.index)) map.set(it.index, []);
    map.get(it.index).push(it);
  });
  if (!map.size) {
    host.appendChild(el('div', 'wd-empty', '名单为空：请恢复默认名单，或在下方添加 ETF。'));
    return;
  }
  map.forEach(function (list, indexName) {
    const group = el('div', 'wd-group');
    const head = el('div', 'wd-group-h');
    head.appendChild(el('span', 'wd-ic', list[0].index_code || '——'));
    head.appendChild(el('span', null, indexName));
    head.appendChild(el('span', 'wd-cnt', list.length + ' 只'));
    group.appendChild(head);
    list.forEach(function (it) {
      const row = el('div', 'wd-row');
      row.appendChild(el('span', 'wd-row-name', it.name || it.code));
      row.appendChild(el('span', 'wd-row-code', it.code));
      if (it.huijin_yi) row.appendChild(el('span', 'wd-tag is-huijin', '汇金历史'));
      const tag = el('span', 'wd-tag ' + (it.group === 'core' ? 'is-core' : 'is-watch'), it.group === 'core' ? '核心' : '观察');
      tag.title = '点击切换 核心 / 观察';
      tag.style.cursor = 'pointer';
      tag.addEventListener('click', function () {
        it.group = it.group === 'core' ? 'watch' : 'core';
        renderWatchGroups();
        renderWatchSummary();
      });
      row.appendChild(tag);
      const del = el('button', 'wd-del', '×');
      del.type = 'button';
      del.title = '移除';
      del.addEventListener('click', function () {
        watchState.draft = watchState.draft.filter(function (x) { return x.code !== it.code; });
        renderWatchGroups();
        renderWatchSummary();
      });
      row.appendChild(del);
      group.appendChild(row);
    });
    host.appendChild(group);
  });
}

function renderWatchPreview(preview) {
  const box = watchEl('watchPreview');
  const nameBox = watchEl('watchPreviewName');
  const sel = watchEl('watchIndexSel');
  if (!box || !nameBox || !sel) return;
  watchState.preview = preview || null;
  if (!preview) {
    box.classList.add('hidden');
    return;
  }
  nameBox.textContent = preview.name + '（' + preview.code + '）' +
    (preview.aum !== null && preview.aum !== undefined ? ' · 规模 ' + num(preview.aum, 1) + ' 亿' : '');
  sel.innerHTML = '';
  watchState.indexes.forEach(function (ix) {
    const opt = el('option', null, ix.name + '（' + ix.code + '）');
    opt.value = ix.name;
    if (ix.name === preview.index_guess) opt.selected = true;
    sel.appendChild(opt);
  });
  box.classList.remove('hidden');
}

async function openWatchlist() {
  if (historyReadonly) { alert('当前为历史只读模式。请先返回当前看板，再修改自选名单。'); return; }
  if (historyReadonly) { alert('当前为历史只读模式。请先返回当前看板，再修改自选名单。'); return; }
  watchEl('watchCode').value = '';
  renderWatchPreview(null);
  watchMsg('', false);
  watchEl('watchMask').classList.remove('hidden');
  watchEl('watchDrawer').classList.remove('hidden');
  watchEl('watchDrawer').setAttribute('aria-hidden', 'false');
  watchState.open = true;
  watchEl('watchSummary').textContent = '加载中…';
  watchEl('watchGroups').innerHTML = '';
  try {
    const data = await sendJSON(WATCH_API, 'GET');
    watchState.draft = (data.items || []).map(function (x) { return Object.assign({}, x); });
    watchState.indexes = data.indexes || [];
    renderWatchSummary();
    renderWatchGroups();
    watchMsg('输入 6 位代码后点「查询」，会从实时行情取回名称并猜一个跟踪指数；保存只改监测池，不动汇金历史池。', false);
  } catch (err) {
    watchEl('watchSummary').textContent = '加载失败：' + err.message;
  }
}

function closeWatchlist() {
  watchEl('watchDrawer').classList.add('hidden');
  watchEl('watchMask').classList.add('hidden');
  watchEl('watchDrawer').setAttribute('aria-hidden', 'true');
  watchState.open = false;
}

async function watchLookup() {
  const code = (watchEl('watchCode').value || '').replace(/\D/g, '');
  watchEl('watchCode').value = code;
  if (code.length !== 6) {
    watchMsg('请输入 6 位 ETF 代码', true);
    return;
  }
  if (watchState.draft.some(function (x) { return x.code === code; })) {
    watchMsg('该代码已在当前名单中', true);
    return;
  }
  watchMsg('查询中…', false);
  try {
    const info = await sendJSON(WATCH_API + '/lookup?code=' + encodeURIComponent(code), 'GET');
    const guess = watchState.indexes.some(function (ix) { return ix.name === info.index_guess; }) ? info.index_guess : '';
    renderWatchPreview(Object.assign({}, info, { index_guess: guess }));
    watchMsg(guess ? '已猜出跟踪指数，可手动改；确认后点「加入名单」。' : '未能从名称猜出跟踪指数，请手动选择。', false);
  } catch (err) {
    renderWatchPreview(null);
    watchMsg('查询失败：' + err.message, true);
  }
}

function watchAddFromPreview() {
  const p = watchState.preview;
  if (!p) return;
  const indexName = watchEl('watchIndexSel').value;
  const group = watchEl('watchGroupSel').value;
  const ix = watchState.indexes.find(function (x) { return x.name === indexName; });
  if (!ix) {
    watchMsg('请选择跟踪指数', true);
    return;
  }
  watchState.draft.push({
    code: p.code, name: p.name, index: ix.name, index_code: ix.code, group: group,
    huijin_yi: null, aum: p.aum, building: false
  });
  renderWatchSummary();
  renderWatchGroups();
  renderWatchPreview(null);
  watchEl('watchCode').value = '';
  watchMsg('已加入草稿；点右下角「保存并重新采集」才会生效。', false);
}

function setWatchStatus(text, cls) {
  const box = watchEl('watchStatus');
  if (!box) return;
  box.classList.remove('hidden', 'is-ok', 'is-err', 'is-run');
  if (cls) box.classList.add(cls);
  box.textContent = text;
}

function setWatchButtons(disabled) {
  ['watchSave', 'watchReset', 'watchAddBtn', 'watchLookupBtn'].forEach(function (id) {
    const node = watchEl(id);
    if (node) node.disabled = disabled;
  });
}

function pollWatchRebuild() {
  return new Promise(function (resolve) {
    let tries = 0;
    const tick = async function () {
      tries += 1;
      try {
        const st = await sendJSON(WATCH_API + '/status', 'GET');
        if (st.running) {
          setWatchStatus((st.message || '正在重新采集…') + ' 已等待 ' + (tries * 2) + ' 秒', 'is-run');
        } else if (st.ok !== null && st.ok !== undefined) {
          if (st.ok) {
            setWatchStatus((st.message || '新名单已生效') + ' · 即将刷新页面', 'is-ok');
            window.setTimeout(function () { window.location.reload(); }, 1500);
          } else {
            setWatchStatus(st.message || '采集失败', 'is-err');
            watchState.busy = false;
            setWatchButtons(false);
          }
          resolve();
          return;
        }
        if (tries > 150) {
          setWatchStatus('等待超时：请查看容器日志，或稍后手动刷新页面。', 'is-err');
          resolve();
          return;
        }
      } catch (err) {
        setWatchStatus('查询进度失败：' + err.message, 'is-err');
      }
      window.setTimeout(tick, 2000);
    };
    window.setTimeout(tick, 1200);
  });
}

async function watchSave() {
  if (watchState.busy) return;
  if (!watchState.draft.length) {
    watchMsg('名单为空，无法保存', true);
    return;
  }
  watchState.busy = true;
  setWatchButtons(true);
  setWatchStatus('正在保存名单…', 'is-run');
  try {
    const body = {
      items: watchState.draft.map(function (x) {
        return { code: x.code, name: x.name, index: x.index, group: x.group };
      })
    };
    const res = await sendJSON(WATCH_API, 'POST', body);
    setWatchStatus(res.message || '已保存，正在重新采集…', 'is-run');
    await pollWatchRebuild();
  } catch (err) {
    setWatchStatus('保存失败：' + err.message, 'is-err');
    watchState.busy = false;
    setWatchButtons(false);
  }
}

async function watchResetDefault() {
  try {
    const data = await sendJSON(WATCH_API + '?default=1', 'GET');
    watchState.draft = (data.items || []).map(function (x) { return Object.assign({}, x); });
    renderWatchSummary();
    renderWatchGroups();
    renderWatchPreview(null);
    watchMsg('已载入默认名单（尚未保存）。', false);
  } catch (err) {
    watchMsg('恢复默认失败：' + err.message, true);
  }
}

function bindWatchlist() {
  const bind = function (id, event, handler) {
    const node = watchEl(id);
    if (node) node.addEventListener(event, handler);
  };
  bind('watchBtn', 'click', openWatchlist);
  bind('watchClose', 'click', closeWatchlist);
  bind('watchMask', 'click', closeWatchlist);
  bind('watchLookupBtn', 'click', watchLookup);
  bind('watchCode', 'keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      watchLookup();
    }
  });
  bind('watchAddBtn', 'click', watchAddFromPreview);
  bind('watchSave', 'click', watchSave);
  bind('watchReset', 'click', watchResetDefault);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && watchState.open) closeWatchlist();
  });
}

async function boot() {
  if (historyReadonly) return;
  bindTheme();
  if (!boot.listened) { boot.listened = true; bindWatchlist(); }
  await loadMeta();
  renderStatus();
  renderFooter();
  renderNotes();
  await Promise.all([
    loadReview(),
    loadOverview(),
    loadCompare(),
    loadIndices(),
    loadTopup(),
    loadDaily(),
    loadCategories()
  ]);
  if (!state.meta) {
    const conclusion = document.getElementById('conclusion');
    conclusion.textContent = '基础信息接口 /api/meta 不可用，区块按各自接口独立渲染。';
  }
  if (!historyReadonly) startRefreshTicker();
  window.__dshReady = true;
}

bindHistory();
boot().catch(function (err) {
  const conclusion = document.getElementById('conclusion');
  if (conclusion) conclusion.textContent = '页面初始化异常：' + err.message;
  window.__dshReady = true;
});

// Updated by the browser regression harness for its explicit wait on this page.
window.__dshReady = true;
