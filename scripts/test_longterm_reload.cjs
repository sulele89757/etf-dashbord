const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const reports = new Set();

const root = path.resolve(__dirname, '..');
const script = fs.readFileSync(path.join(root, 'web', 'longterm.js'), 'utf8');
const carried = fs.readFileSync(path.join(root, 'web', 'carried.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'web', 'longterm.html'), 'utf8');
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);

class ClassList {
  constructor(names = []) { this.names = new Set(names); }
  add(...names) { names.forEach((n) => this.names.add(n)); }
  remove(...names) { names.forEach((n) => this.names.delete(n)); }
  contains(name) { return this.names.has(name); }
  toggle(name, force) {
    const on = force === undefined ? !this.contains(name) : force;
    if (on) this.add(name); else this.remove(name);
    return on;
  }
}

function createHarness(fetchImpl) {
  const calls = [];
  const nodes = new Map();
  const node = (tag, id = '') => ({
    tag, id, attrs: {}, children: [], value: '', style: {}, dataset: {},
    textContent: '', className: '', hidden: false, disabled: false,
    classList: new ClassList(['errorSec', 'loadingSec', 'emptySec', 'faqSec', 'factSec', 'writeAuth', 'toast',
      'fundEditDrawer', 'fundEditMask', 'fundEditEmpty'].includes(id) ? ['hidden'] : []),
    setAttribute(k, v) { this[k] = String(v); },
    getAttribute(k) { return this[k]; },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    querySelector() { return this.children.find((item) => item.classList?.contains('fund-row')) || null; },
    querySelectorAll() { return []; },
    listeners: {}, addEventListener(name, fn) { this.listeners[name] = fn; }, focus() {}
  });
  for (const id of ids) nodes.set(id, node('div', id));
  nodes.get('fundEditSummary').textContent = '未读取';
  for (const id of ['holdingsBody', 'valuationBody', 'riskBody', 'flowsBody', 'disciplineBody', 'judgmentBody']) {
    nodes.get(id).textContent = 'OLD-' + id;
  }
  const document = {
    documentElement: node('html'), body: node('body'),
    getElementById: (id) => nodes.get(id),
    createElement: (tag) => node(tag),
    createTextNode: (text) => ({ textContent: text }),
    querySelector: (query) => query === '#fundEditDrawer:not(.hidden)' && !nodes.get('fundEditDrawer').classList.contains('hidden')
      ? nodes.get('fundEditDrawer') : null,
    addEventListener() {}
  };
  const timers = new Map();
  let lastTimer = 0;
  const context = {
    document, console, AbortController, DOMException, URL, Blob, navigator: {}, confirm: () => false,
    Date: new Proxy(Date, { get(target, prop, receiver) { return prop === 'now' ? () => Number(context.__now || 1800000000100) : Reflect.get(target, prop, target); } }),
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    setTimeout: (fn, ms) => { timers.set(++lastTimer, { fn, ms }); return lastTimer; },
    clearTimeout: (id) => timers.delete(id), requestAnimationFrame: () => 0,
    page: Object.assign(node('window'), { document })
  };
  context.window = context.page;
  context.fetch = fetchImpl;
  vm.createContext(context);
  const deferred = `\nconst boot = [];\n`
    + 'function bindEvents() {}\nfunction renderWriteMode() {}\nfunction loadWriteMode() {}\nconst NTDTheme = { create() {} };\n'
    + 'var loadWriteModeThen = (fn) => boot.push(fn);\n';
  vm.runInContext(deferred + carried + '\n' + script.replace(/^\s*export .*$/m, '')
    .replace(/^initTheme\(\);[\s\S]*loadWriteMode\(\)\.then\(loadOverview\);/m, '')
    + `\nObject.assign(window, { NTDCarried: { key: carriedKey, line: carriedLine },`
    + ' renderHoldings: (d) => renderAll(d) });\ninitTheme(); renderWriteMode(); loadWriteModeThen(loadOverview);', context);
  const product = vm.runInContext('({ state, request: longtermApiRequest, loadOverview, pollRefresh, showError, showToast, setLoadingUI, startRefresh, openFundEditor, closeFundEditor, fundEditor, editorDirty, editorPayload, pendingWrite, vm })', context);
  context.window.api = product;
  let driver = {};
  const { state, loadOverview, showError } = product;
  const pollFresh = product.pollRefresh;
  const poll = () => { if (state.refreshing) { state.pollUrl = '/api/longterm/refresh/status'; } return pollFresh(); };
  const h = { api: product, context, state, nodes, document, timers, poll, pollRefresh: pollFresh, loadOverview, showError };
  const fetchCalls = [];
  h.calls = fetchCalls;
  context.fetch = (url, options) => {
    const entry = { url, options };
    fetchCalls.push(entry);
    if (driver.before) driver.before(url, options);
    return fetchImpl(url, options, h, entry);
  };
  h.lastTimer = () => lastTimer;
  h.contextTypeError = vm.runInContext('TypeError', context);
  h.seed = () => {
    timers.clear();
    lastTimer = 0;
    h.context.__now = 1800000000100;
    h.context.Date.now = () => 1800000000100;
    h.context.clearTimeout = (id) => timers.delete(id);
    fetchCalls.length = 0;
    driver = {};
    h.state.data = h.old();
    h.state.loading = false; h.state.refreshing = false;
    h.state.pollTimer = null; h.state.pollUrl = ''; h.state.refreshStartedAt = 1800000000100;
    h.state.loadSeq = 0; h.state.toastTimer = null;
    h.state.carried = h.old().meta.market_cache.carried; h.state.carriedError = null; h.state.failedAsOf = undefined;
    h.state.overviewRetryPending = false; h.state.overviewFailures = {};
    h.api.vm.pending = null;
    h.state.write = { writable: true, policy: 'local', session: null, password: null };
    h.api.pendingWrite.action = null; h.api.pendingWrite.auth = false; h.api.pendingWrite.ticket = 0;
    h.api.fundEditor.open = false; h.api.fundEditor.draft = []; h.api.fundEditor.snapshot = '[]';
    h.api.fundEditor.revision = null; h.api.fundEditor.resolution = {};
    h.api.fundEditor.busy = false; h.api.fundEditor.remote = null;
    for (const id of ['fundEditDrawer', 'fundEditMask', 'toast', 'errorSec', 'loadingSec', 'emptySec', 'faqSec', 'writeAuth']) h.nodes.get(id).classList.add('hidden');
    for (const id of ['sections', 'factSec']) h.nodes.get(id).classList.remove('hidden');
    for (const id of ['holdingsBody', 'valuationBody', 'riskBody', 'flowsBody', 'disciplineBody', 'judgmentBody']) h.nodes.get(id).textContent = 'OLD-' + id;
    h.nodes.get('asOfBadge').textContent = '数据截至 2026-12-17';
    h.nodes.get('ltMain').setAttribute('aria-busy', 'false');
    h.nodes.get('retryBtn').disabled = false; h.nodes.get('refreshBtn').disabled = false;
    h.nodes.get('topNotices').replaceChildren();
  };
  h.view = (id) => !nodes.get(id).classList.contains('hidden');
  h.text = (id) => nodes.get(id).textContent;
  h.toast = () => h.text('toast');
  h.toastTone = () => nodes.get('toast').className;
  h.errors = () => nodes.get('topNotices').children.filter((n) => n.id === 'overviewErrorNotice');
  h.old = () => ({ state: 'ready', as_of: '2026-12-17', funds: [{ code: '510300', name: 'OLD' }],
    meta: { market_cache: { carried: [{ partition: 'funds', key: '510300', carried_from: '2026-12-16', used_for: ['name'] }] } },
    sources: [{ name: 'OLD-SOURCE' }], warnings: [], discipline: [], judgment: {} });
  h.fresh = (freshTime = '2026-12-18') => ({ ...h.old(), as_of: freshTime, funds: [{ code: '510300', name: 'NEW-' + freshTime }],
    meta: { market_cache: { carried: [] } }, sources: [{ name: 'NEW-SOURCE-' + freshTime }] });
  h.setup = (nextCalls, nextDriver = {}) => {
    h.seed();
    h.calls = fetchCalls;
    h.driver = nextDriver;
    driver = nextDriver;
    h.state.data = h.old(); h.state.carried = h.old().meta.market_cache.carried;
    // Patch only the heavy leaf renderers and the network boundary. loadOverview, renderAll,
    // renderNotices, showError, showToast and pollRefresh stay the product implementation.
    h.context.setLoadingUI = () => {
      if (h.driver.onLoadingUi) h.driver.onLoadingUi();
      nodes.get('loadingSec').classList.remove('hidden');
      nodes.get('errorSec').classList.add('hidden');
      nodes.get('topNotices').replaceChildren();
      nodes.get('asOfBadge').textContent = '数据截至 —';
    };
    h.context.disposeCharts = () => {};
    h.context.renderFooterSources = (data) => nodes.get('footerSources').replaceChildren({ textContent: data.sources[0].name });
    h.context.renderFacts = () => {};
    h.context.renderHoldings = (data) => {
      nodes.get('holdingsBody').textContent = data.funds[0].name + '-holdingsBody';
      if (h.driver.onRender) h.driver.onRender(data);
    };
    for (const name of ['renderValuation', 'renderRisk', 'renderFlows', 'renderDiscipline', 'renderJudgment']) {
      const hook = 'on' + name[0].toUpperCase() + name.slice(1);
      h.context[name] = (data) => { if (driver[hook]) driver[hook](data); };
    }
  };
  return h;
}

const res = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const drain = () => new Promise((resolve) => setTimeout(resolve, 0));
async function settle(h) {
  for (let i = 0; i < 12; i++) {
    await new Promise((resolve) => setImmediate(resolve));
    await drain();
    if (!h.state.loading && !h.state.refreshing) { await drain(); return; }
  }
  assert.fail('pending work did not settle');
}
const statusFor = (partial) => partial
  ? { running: false, ok: false, partial: true, cache_written: true, errors_count: 2, message: '合成两源失败' }
  : { running: false, ok: true, message: '合成已更新' };
const isSuccess = (text) => text.startsWith('刷新完成：');
const isStatusError = (text) => text.startsWith('无法获取刷新状态：');

async function main() {
  const results = [];
  let passed = 0;
  const unhandled = [];
  process.on('unhandledRejection', (err) => unhandled.push(err));
  process.on('uncaughtException', (err) => unhandled.push(err));
  const reportFile = process.env.RELOAD_TEST_REPORT || path.join(root, '.playwright', 'reload-current.log');
  fs.writeFileSync(reportFile, 'running\n');
  const save = (error) => {
    results.push('FAIL - ' + error.message);
    fs.writeFileSync(reportFile, results.join('\n') + '\n');
    return { ok: false, results, error };
  };
  const testCase = async (name, body) => {
    try {
      await body();
      await drain();
      console.warn('END', name, unhandled.length, passed, process.exitCode);
      if (unhandled.length) throw unhandled[0];
      console.warn('AFTER', name);
      results.push('ok ' + (++passed) + ' - ' + name);
      console.warn(results.at(-1));
    } catch (error) {
      results.push('FAIL - ' + name + ': ' + (error && error.stack || error));
      fs.writeFileSync(reportFile, results.join('\n') + '\n');
      process.exitCode = 1;
    }
  };
  const cases = [
    ['ordinary first overview renders a ready page', async () => {
      const h = createHarness(async (url) => url === '/api/longterm/overview' ? res(h.fresh()) : res({}));
      h.setup([]); h.state.data = null; h.state.carried = []; h.state.write.writable = true;
      await h.loadOverview(); await settle(h);
      assert.equal(h.state.data.as_of, '2026-12-18');
      assert.equal(h.text('holdingsBody'), 'NEW-2026-12-18-holdingsBody');
      assert.equal(h.view('errorSec'), false);
      assert.equal(h.state.loading, false);
      assert.equal(h.state.refreshing, false);
    }],
    ['visible editor blocks reload and reports deferred reading', async () => {
      let h;
      h = createHarness(async (url) => {
        if (url === '/api/longterm/refresh/status') return res(statusFor(true));
        assert.fail('should not reload while editor is open: ' + url);
      });
      h.setup([]); h.seed();
      h.api.fundEditor.open = true;
      h.api.fundEditor.draft = [{ code: '510300', name: 'DRAFT' }];
      h.api.fundEditor.snapshot = JSON.stringify(h.api.fundEditor.draft);
      h.nodes.get('fundEditDrawer').classList.remove('hidden');
      h.state.refreshing = true;
      await h.poll(); await settle(h);
      assert.equal(h.calls.length, 1);
      assert.equal(h.state.refreshing, false); assert.equal(h.state.loading, false);
      assert.equal(h.state.pollTimer, null);
      assert.equal(h.state.data.as_of, '2026-12-17');
      assert.equal(h.text('holdingsBody'), 'OLD-holdingsBody');
      assert.ok(h.toast().includes('部分源失败，新缓存已写入'));
      assert.ok(h.toast().includes('当前未自动重新加载本页，旧读数仍保留'));
      assert.ok(h.toast().includes('关闭编辑'));
      assert.ok(!h.toast().includes('正在重新加载'));
      assert.equal(h.view('fundEditDrawer'), true);
      assert.equal(h.api.fundEditor.open, true);
      assert.equal(h.api.editorPayload().funds[0].name, 'DRAFT');
    }],
    ['closed editor: partial reload failure keeps old data and shows reload error', async () => {
      let h;
      h = createHarness(async (url) => {
        if (url === '/api/longterm/refresh/status') return res(statusFor(true));
        if (url === '/api/longterm/overview') return { ok: true, status: 200, json: async () => { throw new Error('body parse failed'); } };
        assert.fail('unexpected ' + url);
      });
      h.setup([]); h.seed();
      h.state.toastTimer = 777;
      h.timers.set(777, { fn() { h.timers.delete(777); h.nodes.get('toast').classList.add('hidden'); }, ms: 9000 });
      h.state.refreshing = true;
      await h.poll(); await settle(h);
      assert.equal(h.calls.length, 2);
      assert.equal(h.state.refreshing, false); assert.equal(h.state.loading, false);
      assert.equal(h.view('errorSec'), true); assert.equal(h.view('loadingSec'), false);
      assert.equal(h.state.data.as_of, '2026-12-17');
      assert.equal(h.text('holdingsBody'), 'OLD-holdingsBody');
      assert.equal(h.text('asOfBadge'), '数据截至 2026-12-17');
      assert.equal(h.state.carried.length, 0);
      assert.ok(!isStatusError(h.toast())); assert.ok(h.toast().includes('新缓存已写入'));
      assert.ok(h.text('errorHint').includes('部分源失败，新缓存已保存'));
      assert.ok(h.text('errorHint').includes('上次成功读取的数据'));
      assert.ok(h.text('errorHint').includes('重新加载失败'));
      assert.ok(h.text('errorHint').includes('仍显示上次成功读取的数据'), h.text('errorHint'));
      assert.equal(h.timers.has(777), false);
      assert.equal(h.timers.has(h.state.toastTimer), true);
      assert.equal(h.timers.get(h.state.toastTimer).ms, 12000);
      h.timers.get(h.state.toastTimer).fn(); assert.equal(h.view('toast'), false);
      assert.equal(h.nodes.get('ltMain').getAttribute('aria-busy'), 'false');
      assert.equal(h.nodes.get('retryBtn').disabled, false); assert.equal(h.nodes.get('refreshBtn').disabled, false);
    }],
    ['optional status failures do not trigger reload and explain retention', async () => {
      for (const status of [{ running: false, ok: false, partial: true },
        { running: false, ok: false, partial: true, cache_written: false },
        { running: false, ok: false, partial: false, cache_written: true }, { running: false, ok: null, message: '尚未刷新' }]) {
        let h;
        let cancels = 0;
        h = createHarness(async (url) => {
          assert.equal(url, '/api/longterm/refresh/status');
          cancels++;
          if (status.ok === null) {
            return res(status);
          }
          return res(status);
        });
        h.setup([]); h.seed(); h.state.refreshing = true; h.state.refreshStartedAt = 1800000000000;
        await h.poll(); await settle(h);
        assert.equal(cancels, 1, h.toast()); assert.equal(h.view('errorSec'), false);
        assert.equal(h.state.data.as_of, '2026-12-17'); assert.equal(h.state.loading, false);
        assert.ok(!isSuccess(h.toast())); assert.ok(!isStatusError(h.toast()));
        assert.ok(h.toast().includes('旧缓存与当前页面数据保留'));
      }
    }],
    ['status network failures remain unable to fetch refresh status', async () => {
      let h;
      const calls = [];
      h = createHarness(async (url) => {
        if (url === '/api/longterm/overview') return res(h.old());
        if (url === '/api/longterm/refresh/status') throw new h.contextTypeError('network unavailable');
        assert.fail(url);
      });
      h.setup([]); await h.loadOverview(); await settle(h);
      assert.equal(h.state.refreshing, false, 'ordinary initial load is idle');
      h.state.refreshing = true; const prev = h.state.data;
      await h.poll(); await settle(h);
      assert.equal(h.state.data, prev); assert.equal(h.state.refreshing, false);
      assert.ok(isStatusError(h.toast()), h.toast());
      assert.ok(h.toast().includes('网络异常，无法连接服务'), h.toast());
      assert.equal(h.view('errorSec'), false);
    }],
    ['overview 422 and timeout produce reload feedback not status feedback', async () => {
      for (const mode of ['422', 'timeout']) {
        let h;
        h = createHarness(async (url) => {
          if (url === '/api/longterm/refresh/status') return res(statusFor(false));
          if (url === '/api/longterm/overview') {
            if (!h.armed) return res(h.old());
            return mode === '422' ? res({ detail: '配置校验失败' }, 422) : Promise.reject(Object.assign(new Error('请求超时请稍后重试'), { timeout: true }));
          }
          assert.fail(url);
        });
        h.setup([]); await h.loadOverview(); await settle(h);
        assert.equal(h.state.refreshing, false, 'initial load must not bypass refresh guard');
        h.state.refreshing = true; h.armed = true;
        await h.poll(); await settle(h);
        assert.equal(h.view('errorSec'), true); assert.equal(h.state.loading, false);
        assert.equal(h.text('asOfBadge'), '数据截至 2026-12-17'); assert.ok(h.state.data.as_of === '2026-12-17');
        assert.ok(!isStatusError(h.toast())); assert.ok(!h.toast().includes('无法获取刷新状态'));
        assert.equal(h.text('errorMsg').includes('无法获取刷新状态'), false);
        assert.equal(h.text('errorTitle'), mode === '422' ? '配置校验失败' : '请求超时');
        assert.ok(h.text('errorHint').includes('本页重新加载失败'));
      }
    }],
    ['generic error/body failure stays visible when toast renderer is broken', async () => {
      let h;
      h = createHarness(async (url) => url.endsWith('/status') ? res(statusFor(false))
        : { ok: true, status: 200, json: async () => { throw new Error('body parse failed'); } });
      h.setup([]); h.state.data = h.old();
      let toastCalls = 0, errorCalls = 0;
      h.context.showError = () => { errorCalls++; throw new Error('DOM unavailable'); };
      h.context.showToast = (...args) => { toastCalls++; return h.api.showToast(...args); };
      driver = h.driver;
      h.state.refreshing = true;
        await h.poll(); await settle(h);
      assert.equal(h.view('errorSec'), false);
      assert.match(h.toast(), /错误信息显示失败：接口返回的数据无法解析/);
      assert.ok(!isStatusError(h.toast())); assert.equal(h.state.loading, false);
      assert.equal(errorCalls, 2, 'onFailure and fallback renderer are both attempted');
      assert.ok(toastCalls > 1, 'initial success followed by actual reload failure');
    }],
    ['ordinary initial 422 uses original full-page error UI without old data', async () => {
      let h;
      h = createHarness(async () => res({ detail: '配置校验失败' }, 422));
      h.setup([]); h.state.data = null; h.state.carried = [];
      await h.loadOverview(); await settle(h);
      assert.equal(h.view('errorSec'), true); assert.equal(h.view('sections'), false);
      assert.equal(h.text('errorTitle'), '配置校验失败'); assert.equal(h.text('asOfBadge'), '数据截至 —');
      assert.ok(h.text('errorHint').includes('请修正 config/funds.json'));
      assert.equal(h.state.loading, false);
    }],
    ['stale synchronous rejection cannot erase a newer load error', async () => {
      const gates = []; let h;
      h = createHarness(async (url) => new Promise((resolve, reject) => gates.push({ resolve, reject })));
      h.setup([]); h.state.data = null; h.state.carried = [];
      const a = h.api.loadOverview(), b = h.api.loadOverview();
      gates[1].reject(new Error('newest failed')); await b; await settle(h);
      assert.equal(h.view('errorSec'), true); assert.equal(h.text('errorMsg'), 'newest failed');
      gates[0].resolve(res(h.fresh())); await a; await settle(h);
      assert.equal(h.view('errorSec'), true); assert.equal(h.state.data, null); assert.equal(h.state.loading, false);
    }],
    ['render failure rolls back state and restores original snapshot cleanly', async () => {
      let h;
      h = createHarness(async (url) => url.endsWith('/status') ? res(statusFor(false)) : res(h.fresh()));
      h.setup([]); h.driver.onRenderValuation = () => { throw new Error('render failed'); };
      h.state.refreshing = true; const prev = h.state.data;
      await h.poll(); await settle(h);
      assert.equal(h.state.data, prev); assert.equal(h.state.carried.length, 1); assert.equal(h.state.loading, false);
      assert.equal(h.view('errorSec'), true);
      assert.match(h.text('errorHint'), /本页重新加载失败/); assert.ok(!isStatusError(h.toast()));
      assert.equal(h.text('asOfBadge'), '数据截至 2026-12-17');
    }],
    ['refresh still polling schedules the timer; edits block a retry of their loading state', async () => {
      let h;
      h = createHarness(async (url) => url.endsWith('/status') ? res({ running: true }) : assert.fail(url));
      h.setup([]); h.seed(); h.state.refreshing = true;
      await h.poll();
      assert.equal(h.state.refreshing, true); assert.equal(h.state.loading, false);
      assert.equal(h.timers.get(h.state.pollTimer).ms, 2000);
      h.state.refreshing = false;
      h.state.data = null; h.nodes.get('fundEditDrawer').classList.remove('hidden');
      h.state.loading = true;
      const callsBefore = h.state.loadSeq;
      await h.poll();
      assert.equal(h.state.loadSeq, callsBefore);
    }],
  ];
  for (const entry of cases) {
    console.warn('ENTER', entry[0]);
    await testCase(entry[0], entry[1]);
  }
  console.warn('CASE COUNT', cases.length, results.length, passed);
  return { ok: passed === cases.length, results, passed, unhandled };
}
function report(outcome) {
  if (!outcome.ok) {
    const detail = outcome.error ? (outcome.error.stack || String(outcome.error)) : outcome.results.join('\n');
    console.warn(detail);
    fs.appendFileSync(process.env.RELOAD_TEST_REPORT || path.join(root, '.playwright', 'reload-current.log'), detail + '\n');
    process.exitCode = 1;
    return;
  }
  assert.equal(outcome.unhandled.length, 0);
  assert.equal(outcome.passed, outcome.results.length);
  const lines = outcome.results;
  console.warn(`passed ${outcome.passed} test groups; no unhandled errors`);
  fs.writeFileSync(process.env.RELOAD_TEST_REPORT || path.join(root, '.playwright', 'reload-current.log'),
    [`passed ${outcome.passed} test groups`, ...lines].join('\n') + '\n');
}
main().then(report).catch((err) => {
  process.stderr.write(String(err.stack || err) + '\n');
  fs.appendFileSync(process.env.RELOAD_TEST_REPORT || path.join(root, '.playwright', 'reload-current.log'), `ERROR ${err.stack || err}\n`);
  process.exitCode = 1;
});
