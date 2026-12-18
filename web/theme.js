(function (global) {
  'use strict';

  var KEY = 'ntd-theme';
  var MODES = ['auto', 'light', 'dark'];
  var LABELS = { auto: '主题：跟随系统', light: '主题：浅色', dark: '主题：深色' };
  var darkQuery = global.matchMedia ? global.matchMedia('(prefers-color-scheme: dark)') : null;

  function isMode(value) {
    return MODES.indexOf(value) !== -1;
  }

  function readMode() {
    try {
      var stored = global.localStorage.getItem(KEY);
      if (isMode(stored)) return stored;
    } catch (e) {
      /* storage can be unavailable or throw in private mode */
    }
    return 'auto';
  }

  function writeMode(mode) {
    if (!isMode(mode)) return false;
    try {
      global.localStorage.setItem(KEY, mode);
      return true;
    } catch (e) {
      /* keep the in-memory choice when persistence is denied */
      return false;
    }
  }

  function resolve(mode) {
    if (mode === 'light' || mode === 'dark') return mode;
    return darkQuery && darkQuery.matches ? 'dark' : 'light';
  }

  function label(mode) {
    return LABELS[isMode(mode) ? mode : 'auto'];
  }

  // Apply the resolved theme to <html data-theme> and report whether it changed.
  function apply(mode) {
    var root = global.document.documentElement;
    var resolved = resolve(mode);
    var changed = root.dataset.theme !== resolved;
    root.dataset.theme = resolved;
    return { resolved: resolved, changed: changed };
  }

  function create(options) {
    var opts = options || {};
    var state = { mode: readMode() };
    var labelEl = opts.labelId ? global.document.getElementById(opts.labelId) : null;
    var onChange = typeof opts.onChange === 'function' ? opts.onChange : null;

    function renderLabel() {
      if (labelEl) labelEl.textContent = label(state.mode);
    }

    function refresh(notify) {
      var res = apply(state.mode);
      renderLabel();
      if (notify && res.changed && onChange) onChange(res.resolved);
    }

    function setMode(next) {
      state.mode = isMode(next) ? next : 'auto';
      writeMode(state.mode);
      refresh(true);
    }

    function cycle() {
      var index = MODES.indexOf(state.mode);
      setMode(MODES[(index + 1) % MODES.length]);
    }

    if (darkQuery) {
      var onSystemChange = function () {
        if (state.mode === 'auto') refresh(true);
      };
      if (darkQuery.addEventListener) darkQuery.addEventListener('change', onSystemChange);
      else if (darkQuery.addListener) darkQuery.addListener(onSystemChange);
    }

    var toggle = opts.toggleId ? global.document.getElementById(opts.toggleId) : null;
    if (toggle) toggle.addEventListener('click', cycle);

    refresh(false);

    return {
      mode: function () { return state.mode; },
      setMode: setMode,
      cycle: cycle,
      refresh: function () { refresh(true); }
    };
  }

  global.NTDTheme = {
    KEY: KEY,
    MODES: MODES,
    readMode: readMode,
    writeMode: writeMode,
    resolve: resolve,
    label: label,
    apply: apply,
    create: create
  };
})(window);
