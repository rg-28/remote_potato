// Remote Potato phone UI. Works with both the local server (?token=...) and the relay (?code=...).
// Protocol: docs/PROTOCOL.md
'use strict';

(() => {
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(location.search);

  const state = {
    mode: null,          // 'local' | 'relay'
    cred: null,          // token or pairing code
    ws: null,
    open: false,
    stopped: false,      // true when reconnecting would be pointless (wrong PIN, replaced, ...)
    retryDelay: 500,
    retryTimer: 0,
    caps: new Set(),
    status: {},
    peer: true,
    scrubbing: false,
    draggingVolume: false,
  };

  // ---------- connection ----------

  function baseUrl() {
    const override = params.get('server');
    const base = override || ((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host);
    return base.replace(/\/+$/, '');
  }

  function wsUrl() {
    const c = encodeURIComponent(state.cred);
    return state.mode === 'relay' ? `${baseUrl()}/ws/phone?code=${c}` : `${baseUrl()}/ws?token=${c}`;
  }

  function checkUrl() {
    const http = baseUrl().replace(/^ws/, 'http');
    const c = encodeURIComponent(state.cred);
    return state.mode === 'relay' ? `${http}/pair-check?code=${c}` : `${http}/auth?token=${c}`;
  }

  function connect() {
    clearTimeout(state.retryTimer);
    if (state.stopped || (state.ws && state.ws.readyState <= WebSocket.OPEN)) return;
    setConn('warn', 'Connecting…');
    let ws;
    try {
      ws = new WebSocket(wsUrl());
    } catch (err) {
      setConn('bad', 'Bad server address');
      return;
    }
    state.ws = ws;
    ws.onopen = () => {
      state.open = true;
      state.retryDelay = 500;
      try { localStorage.setItem('rp.last.' + state.mode, state.cred); } catch {}
      renderConn();
    };
    ws.onmessage = (e) => {
      let msg;
      try { msg = JSON.parse(e.data); } catch { return; }
      onMessage(msg);
    };
    ws.onclose = (e) => {
      const wasOpen = state.open;
      state.open = false;
      if (state.ws === ws) state.ws = null;
      if (state.stopped) return;
      if (e.code === 4000) {  // relay: another phone took over
        stop('Another phone connected with this code.');
        return;
      }
      if (wasOpen) {
        setConn('warn', 'Reconnecting…');
        scheduleReconnect();
      } else {
        diagnose().then(() => { if (!state.stopped) scheduleReconnect(); });
      }
    };
  }

  function scheduleReconnect() {
    clearTimeout(state.retryTimer);
    state.retryTimer = setTimeout(connect, state.retryDelay);
    state.retryDelay = Math.min(state.retryDelay * 2, 8000);
  }

  // A WebSocket that fails during the handshake doesn't tell us why; ask over plain HTTP.
  async function diagnose() {
    let res;
    try {
      res = await fetch(checkUrl(), { cache: 'no-store' });
    } catch {
      setConn('bad', 'Server unreachable – same Wi-Fi? firewall?');
      return;
    }
    const isRelay = state.mode === 'relay';
    if (res.status === 401 || (isRelay && res.status === 404)) {
      stop(isRelay ? 'Unknown pairing code.' : 'Wrong PIN.');
      showPair(isRelay ? 'Unknown pairing code – check the extension popup.' : 'Wrong PIN – check the terminal.');
    } else if (res.status === 429) {
      setConn('bad', 'Too many attempts – waiting a minute…');
      state.retryDelay = 60000;
    } else if (res.status === 403) {
      stop('Server refused this network (LAN only).');
    } else if (res.status === 503) {
      setConn('bad', 'Server busy (too many connections)');
    } else {
      setConn('bad', 'Connection failed – retrying…');
    }
  }

  function stop(text) {
    state.stopped = true;
    clearTimeout(state.retryTimer);
    if (state.ws) state.ws.close();
    setConn('bad', text);
  }

  function send(cmd, extra = {}, haptic = true) {
    if (!state.open) {
      toast('Not connected');
      return false;
    }
    state.ws.send(JSON.stringify({ t: 'cmd', cmd, ...extra }));
    if (haptic && navigator.vibrate) navigator.vibrate(12);
    return true;
  }

  setInterval(() => {
    if (state.open) state.ws.send('{"t":"ping"}');
  }, 25000);

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && !state.open && state.mode) {
      state.retryDelay = 500;
      connect();
    }
  });

  // ---------- messages ----------

  function onMessage(msg) {
    switch (msg.t) {
      case 'hello':
        state.caps = new Set(msg.caps || []);
        if (msg.mode === 'relay') state.peer = !!msg.peer;
        applyCaps();
        if (msg.profile) renderProfile(msg.profile);
        renderConn();
        break;
      case 'profile':
        renderProfile(msg.profile);
        break;
      case 'peer':
        state.peer = !!msg.connected;
        if (!state.peer) state.status = {};
        renderConn();
        renderStatus();
        break;
      case 'status':
        // The extension always sends a complete status; the local server only volume/muted.
        if (state.mode === 'relay') state.status = { ...msg }; else Object.assign(state.status, msg);
        renderStatus();
        break;
      case 'error':
        if (msg.code === 'replaced') stop('Another phone connected with this code.');
        else if (msg.code === 'rate_limited') toast('Slow down a little');
        else if (msg.code === 'no_video') toast('No video found on the tab');
        else if (msg.code === 'no_peer') toast('Extension not connected');
        else toast(`Error: ${msg.detail || msg.code}`);
        break;
    }
  }

  // ---------- rendering ----------

  function setConn(level, text) {
    $('dot').className = 'dot ' + level;
    $('conn-text').textContent = text;
  }

  function renderConn() {
    if (!state.open) return;
    if (state.mode === 'relay' && !state.peer) {
      setConn('warn', 'Paired – waiting for the browser extension…');
    } else {
      const s = state.status;
      setConn('ok', state.mode === 'relay' ? (s.site ? `Connected · ${s.site}` : 'Connected · browser') : 'Connected · laptop');
    }
  }

  function applyCaps() {
    const has = (c) => state.caps.has(c);
    $('mode-badge').hidden = false;
    $('mode-badge').textContent = state.mode === 'relay' ? 'extension' : 'local';
    $('profile').hidden = !has('profile');
    $('touchpad-section').hidden = !has('mouse');
    $('volume-row').hidden = !has('set_volume');
    $('now').hidden = !has('status');
    for (const el of document.querySelectorAll('[data-cmd]')) {
      const cmd = el.dataset.cmd;
      const needed = cmd.startsWith('mouse_') ? 'mouse' : cmd;
      el.disabled = state.caps.size > 0 && !has(needed);
    }
  }

  function renderProfile(profile) {
    for (const b of $('profile').querySelectorAll('button')) {
      b.setAttribute('aria-checked', String(b.dataset.profile === profile));
    }
  }

  function fmt(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '–:––';
    sec = Math.floor(sec);
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const mm = h ? String(m).padStart(2, '0') : String(m);
    return (h ? h + ':' : '') + mm + ':' + String(s).padStart(2, '0');
  }

  function renderStatus() {
    const s = state.status;
    const known = typeof s.paused === 'boolean';
    $('play-icon').setAttribute('href', !known ? '#i-playpause' : s.paused ? '#i-play' : '#i-pause');
    $('mute').classList.toggle('on', !!s.muted);
    if (state.caps.has('status')) {
      $('title').textContent = s.title || (state.peer ? 'No video on the controlled tab' : 'Waiting for the browser…');
      const dur = Number(s.duration);
      const live = !Number.isFinite(dur) || dur <= 0;
      $('progress').disabled = live;
      $('duration').textContent = live ? (s.title ? 'live' : '') : fmt(dur);
      if (!state.scrubbing) {
        $('time').textContent = fmt(s.time);
        $('progress').value = live ? 0 : Math.round(((Number(s.time) || 0) / dur) * 1000);
      }
    }
    if (typeof s.volume === 'number' && !state.draggingVolume) {
      const pct = Math.round(s.volume * 100);
      $('volume').value = pct;
      $('volume-value').textContent = s.muted ? 'muted' : pct;
    }
    renderConn();
  }

  let toastTimer = 0;
  function toast(text) {
    const el = $('toast');
    el.textContent = text;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 1800);
  }

  // ---------- buttons (with hold-to-repeat) ----------

  function commandFor(el) {
    const extra = {};
    if (el.dataset.delta) extra.delta = Number(el.dataset.delta);
    if (el.dataset.button) extra.button = el.dataset.button;
    return [el.dataset.cmd, extra];
  }

  let repeat = { timer: 0, el: null };
  let lastPointerDown = 0;
  function endRepeat() {
    clearTimeout(repeat.timer);
    clearInterval(repeat.timer);
    if (repeat.el) repeat.el.classList.remove('pressed');
    repeat = { timer: 0, el: null };
  }

  document.addEventListener('pointerdown', (e) => {
    const el = e.target.closest('[data-cmd]');
    if (!el || el.disabled) return;
    e.preventDefault();
    lastPointerDown = performance.now();
    endRepeat();
    const [cmd, extra] = commandFor(el);
    send(cmd, extra);
    el.classList.add('pressed');
    repeat.el = el;
    if ('repeat' in el.dataset) {
      repeat.timer = setTimeout(() => {
        repeat.timer = setInterval(() => send(cmd, extra, false), 140);
      }, 420);
    }
  });
  for (const ev of ['pointerup', 'pointercancel', 'blur']) window.addEventListener(ev, endRepeat);
  document.addEventListener('pointerout', (e) => { if (e.target === repeat.el) endRepeat(); });
  // Keyboard activation (Enter/Space on a focused button) only produces a click. Touch taps
  // produce pointerdown *and* a click (Android WebView even reports detail 0), so ignore clicks
  // that follow a pointerdown.
  document.addEventListener('click', (e) => {
    const el = e.target.closest('[data-cmd]');
    if (el && !el.disabled && performance.now() - lastPointerDown > 1000) send(...commandFor(el));
  });

  $('profile').addEventListener('click', (e) => {
    const b = e.target.closest('[data-profile]');
    if (b && state.open) state.ws.send(JSON.stringify({ t: 'profile', profile: b.dataset.profile }));
  });

  // ---------- sliders ----------

  const progress = $('progress');
  progress.addEventListener('input', () => {
    state.scrubbing = true;
    $('time').textContent = fmt((progress.value / 1000) * state.status.duration);
  });
  progress.addEventListener('change', () => {
    state.scrubbing = false;
    const dur = Number(state.status.duration);
    if (dur > 0) send('seek_to', { value: (progress.value / 1000) * dur });
  });

  const volume = $('volume');
  let volTimer = 0, volPending = null;
  volume.addEventListener('input', () => {
    state.draggingVolume = true;
    $('volume-value').textContent = volume.value;
    volPending = Number(volume.value);
    if (!volTimer) {
      volTimer = setTimeout(() => {
        volTimer = 0;
        if (volPending !== null) send('set_volume', { value: volPending }, false);
        volPending = null;
      }, 120);
    }
  });
  volume.addEventListener('change', () => {
    send('set_volume', { value: Number(volume.value) });
    volPending = null;
    setTimeout(() => { state.draggingVolume = false; }, 400);
  });

  // ---------- touchpad ----------

  const sens = $('sensitivity');
  try { sens.value = localStorage.getItem('rp.sensitivity') || sens.value; } catch {}
  sens.addEventListener('change', () => { try { localStorage.setItem('rp.sensitivity', sens.value); } catch {} });

  $('touchpad-toggle').addEventListener('click', () => {
    const body = $('touchpad-body');
    body.hidden = !body.hidden;
    $('touchpad-toggle').textContent = body.hidden ? 'Show touchpad' : 'Hide touchpad';
  });

  const pad = $('touchpad');
  const pointers = new Map();
  let gesture = null;            // { start, moved, maxPointers }
  const acc = { x: 0, y: 0, s: 0 };
  let rafPending = false;

  function flush() {
    rafPending = false;
    const dx = Math.trunc(acc.x), dy = Math.trunc(acc.y), s = Math.trunc(acc.s);
    acc.x -= dx; acc.y -= dy; acc.s -= s;
    if (dx || dy) send('mouse_move', { dx, dy }, false);
    if (s) send('scroll', { dy: s }, false);
  }

  pad.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    pad.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (!gesture) gesture = { start: performance.now(), moved: 0, maxPointers: 0 };
    gesture.maxPointers = Math.max(gesture.maxPointers, pointers.size);
  });
  pad.addEventListener('pointermove', (e) => {
    const p = pointers.get(e.pointerId);
    if (!p || !gesture) return;
    const dx = e.clientX - p.x, dy = e.clientY - p.y;
    p.x = e.clientX; p.y = e.clientY;
    gesture.moved += Math.abs(dx) + Math.abs(dy);
    if (pointers.size === 1) {
      const gain = Number(sens.value) * (1 + Math.min(Math.hypot(dx, dy), 40) / 25);  // mild acceleration
      acc.x += dx * gain;
      acc.y += dy * gain;
    } else if (e.pointerId === pointers.keys().next().value) {
      acc.s -= dy / 14;  // natural scrolling: fingers up => content up (scroll down)
    }
    if (!rafPending) { rafPending = true; requestAnimationFrame(flush); }
  });
  function padUp(e) {
    if (!pointers.delete(e.pointerId) || pointers.size || !gesture) return;
    if (performance.now() - gesture.start < 250 && gesture.moved < 12) {
      send('mouse_click', { button: gesture.maxPointers >= 2 ? 'right' : 'left' });
    }
    gesture = null;
  }
  pad.addEventListener('pointerup', padUp);
  pad.addEventListener('pointercancel', padUp);

  // ---------- pairing / startup ----------

  function showPair(error) {
    $('pair').hidden = false;
    $('remote').hidden = true;
    const err = $('pair-error');
    err.hidden = !error;
    err.textContent = error || '';
    const input = $('pair-input');
    if (!input.value && !error) {
      try { input.value = localStorage.getItem('rp.last.' + state.mode) || ''; } catch {}
    }
    input.focus();
  }

  function start(mode, cred) {
    state.mode = mode;
    state.cred = cred.trim().toUpperCase();
    state.stopped = false;
    state.retryDelay = 500;
    $('pair').hidden = true;
    $('remote').hidden = false;
    if ('wakeLock' in navigator) {
      // Keeps the screen on while the remote is open; only available on HTTPS.
      const lock = () => navigator.wakeLock.request('screen').catch(() => {});
      lock();
      document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') lock(); });
    }
    connect();
  }

  $('pair-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const value = $('pair-input').value.trim();
    if (!value) return;
    const mode = state.mode || (await detectMode());
    const url = new URL(location.href);
    url.searchParams.delete('token');
    url.searchParams.delete('code');
    url.searchParams.set(mode === 'relay' ? 'code' : 'token', value.toUpperCase());
    history.replaceState(null, '', url);
    start(mode, value);
  });

  async function detectMode() {
    try {
      const res = await fetch(baseUrl().replace(/^ws/, 'http') + '/info.json', { cache: 'no-store' });
      const info = await res.json();
      return info.mode === 'relay' ? 'relay' : 'local';
    } catch {
      return 'local';
    }
  }

  async function init() {
    const code = params.get('code'), token = params.get('token');
    if (code) return start('relay', code);
    if (token) return start('local', token);
    state.mode = await detectMode();
    setConn('', 'Not connected');
    $('pair-label').textContent = state.mode === 'relay' ? 'Pairing code' : 'PIN';
    $('pair-hint').textContent = state.mode === 'relay'
      ? 'Shown in the Remote Potato extension popup.'
      : 'Shown in the terminal where the server is running.';
    showPair();
  }

  // Hook for the Android app (hardware volume keys) and for debugging from the console.
  window.remote = {
    send: (cmd, extra) => send(cmd, extra || {}),
    get connected() { return state.open; },
  };

  init();
})();
