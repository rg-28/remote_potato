// Remote Potato background (MV3 service worker in Chrome/Edge, event page in Firefox).
// Keeps an outbound WebSocket to the relay, picks the tab/frame whose video should be
// controlled, forwards phone commands to it and pushes player status back.
'use strict';

const DEFAULTS = { relayUrl: 'wss://localhost:8080', enabled: true, autoStartRelay: true };
const NATIVE_HOST = 'com.remotepotato.relay';  // registered by scripts/install-native-host.*
const ALLOWED_CMDS = new Set(['play_pause', 'play', 'pause', 'volume_up', 'volume_down', 'mute',
  'seek', 'seek_to', 'next', 'prev', 'fullscreen', 'set_volume', 'skip']);
const FRAME_TTL_MS = 20000;   // content scripts heartbeat every 5 s while they have a video

const state = { conn: 'disconnected', code: null, phoneUrl: null, peer: false, error: null,
  localRelay: 'off', localRelayError: null };
const frames = new Map();     // "tabId:frameId" -> { tabId, frameId, score, status, ts, lastActive }
let ws = null;
let nativePort = null;        // open while the browser-started local relay should run
let connecting = null;
let pingTimer = 0;
let retryTimer = 0;
let retryDelay = 1000;
let lastStatusJson = '';
let statusTimer = 0;
const popupPorts = new Set();

// ---------- settings & helpers ----------

async function getSettings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get(['relayUrl', 'enabled', 'autoStartRelay', 'code', 'secret'])) };
}

function normalizeRelay(url) {
  url = String(url || '').trim().replace(/\/+$/, '');
  if (/^https?:\/\//i.test(url)) url = url.replace(/^http/i, 'ws');
  if (!/^wss?:\/\//i.test(url)) url = 'wss://' + url;
  return url;
}

function httpBase(relayUrl) {
  return normalizeRelay(relayUrl).replace(/^ws/i, 'http');
}

function setState(patch) {
  Object.assign(state, patch);
  const badge = state.conn !== 'connected' ? '' : state.peer ? 'ON' : '';
  chrome.action.setBadgeText({ text: badge }).catch(() => {});
  chrome.action.setBadgeBackgroundColor({ color: '#2e9e5b' }).catch(() => {});
  if (popupPorts.size) {
    popupState().then((s) => { for (const p of popupPorts) p.postMessage(s); });
  }
}

function sendRelay(msg) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(msg));
    return true;
  }
  return false;
}

// ---------- relay connection ----------

function connect() {
  if (ws && ws.readyState <= WebSocket.OPEN) return Promise.resolve();
  if (!connecting) connecting = doConnect().finally(() => { connecting = null; });
  return connecting;
}

async function doConnect() {
  clearTimeout(retryTimer);
  const s = await getSettings();
  if (!s.enabled) {
    setState({ conn: 'off', peer: false });
    return;
  }
  let sock;
  try {
    sock = new WebSocket(normalizeRelay(s.relayUrl) + '/ws/ext');
  } catch (err) {
    setState({ conn: 'error', error: 'Invalid relay URL' });
    return;
  }
  ws = sock;
  setState({ conn: 'connecting', error: null });

  sock.onopen = () => {
    sock.send(JSON.stringify({ t: 'register', code: s.code, secret: s.secret, version: 1 }));
  };
  sock.onmessage = (e) => {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    onRelayMessage(msg);
  };
  sock.onclose = (e) => {
    if (ws !== sock) return;
    ws = null;
    clearInterval(pingTimer);
    setState({ conn: 'disconnected', peer: false, error: e.reason || (e.code === 1006 ? 'Relay unreachable' : null) });
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  clearTimeout(retryTimer);
  retryTimer = setTimeout(connect, retryDelay);
  retryDelay = Math.min(retryDelay * 2, 30000);
}

function disconnect() {
  const sock = ws;
  ws = null;
  clearInterval(pingTimer);
  clearTimeout(retryTimer);
  if (sock) sock.close(1000, 'settings changed');
}

async function onRelayMessage(msg) {
  switch (msg.t) {
    case 'registered':
      retryDelay = 1000;
      await chrome.storage.local.set({ code: msg.code, secret: msg.secret });
      setState({ conn: 'connected', code: msg.code, phoneUrl: msg.phoneUrl, peer: !!msg.peer, error: null });
      clearInterval(pingTimer);
      // Regular traffic keeps NATs/proxies open.
      pingTimer = setInterval(() => sendRelay({ t: 'ping' }), 20000);
      if (msg.peer) refreshStatus(true);
      break;
    case 'peer':
      setState({ peer: !!msg.connected });
      if (msg.connected) refreshStatus(true);
      break;
    case 'cmd':
      await handleCommand(msg);
      break;
  }
}

// ---------- local relay (native messaging) ----------
// The browser starts relay/native_host.py when we connect to it and stops it when the port
// closes, so the relay lives exactly as long as the browser.

async function startLocalRelay() {
  if (nativePort) return;
  const s = await getSettings();
  if (!s.autoStartRelay || nativePort) return;
  let port;
  try {
    port = chrome.runtime.connectNative(NATIVE_HOST);
  } catch (err) {
    setState({ localRelay: 'missing', localRelayError: String(err?.message || err) });
    return;
  }
  nativePort = port;
  setState({ localRelay: 'starting', localRelayError: null });
  port.onMessage.addListener((msg) => {
    if (msg?.t !== 'relay') return;
    setState({ localRelay: msg.state, localRelayError: msg.error || null });
    if ((msg.state === 'running' || msg.state === 'already-running') && state.conn !== 'connected') {
      retryDelay = 1000;
      clearTimeout(retryTimer);
      connect();
    }
  });
  port.onDisconnect.addListener(() => {
    // Chrome reports through runtime.lastError, Firefox through port.error.
    const err = chrome.runtime.lastError?.message || port.error?.message || '';
    if (nativePort === port) nativePort = null;
    const missing = state.localRelay === 'starting' || /not found|no such native/i.test(err);
    setState({ localRelay: missing ? 'missing' : 'stopped', localRelayError: err || null });
  });
}

function stopLocalRelay() {
  const port = nativePort;
  nativePort = null;
  if (port) port.disconnect();
  setState({ localRelay: 'off', localRelayError: null });
}

// Extension API calls reset the background's idle timer: without this Firefox unloads the event
// page (closing the relay socket and the native port, i.e. stopping the relay) about every minute.
setInterval(() => {
  if (ws || nativePort) chrome.runtime.getPlatformInfo().catch(() => {});
}, 20000);

// ---------- target selection ----------

const frameKey = (tabId, frameId) => `${tabId}:${frameId}`;

async function requestReports() {
  const tabs = await chrome.tabs.query({});
  await Promise.all(tabs.map((t) => chrome.tabs.sendMessage(t.id, { type: 'report-now' }).catch(() => {})));
  await new Promise((r) => setTimeout(r, 300));
}

async function pickTarget() {
  if (!frames.size) await requestReports();
  const now = Date.now();
  const live = [...frames.values()].filter((f) => now - f.ts < FRAME_TTL_MS);
  if (!live.length) return null;
  const byScore = (list) => list.sort((a, b) => (b.score - a.score) || (b.lastActive - a.lastActive))[0];
  const byRecent = (list) => list.sort((a, b) => (b.lastActive - a.lastActive) || (b.score - a.score))[0];

  const { pinnedTabId } = await chrome.storage.session.get('pinnedTabId');
  if (pinnedTabId != null) {
    const pinned = live.filter((f) => f.tabId === pinnedTabId);
    if (pinned.length) return byScore(pinned);
  }
  const playing = live.filter((f) => f.status && !f.status.paused);
  if (playing.length) return byRecent(playing);
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (active) {
    const inActive = live.filter((f) => f.tabId === active.id);
    if (inActive.length) return byScore(inActive);
  }
  return byRecent(live);
}

function onReport(msg, sender) {
  const key = frameKey(sender.tab.id, sender.frameId);
  if (!msg.hasVideo) {
    frames.delete(key);
  } else {
    const prev = frames.get(key);
    const playing = msg.status && !msg.status.paused;
    frames.set(key, {
      tabId: sender.tab.id,
      frameId: sender.frameId,
      windowId: sender.tab.windowId,
      tabTitle: sender.tab.title || '',
      score: Number(msg.score) || 0,
      status: msg.status,
      ts: Date.now(),
      lastActive: playing ? Date.now() : (prev ? prev.lastActive : 0),
    });
  }
  refreshStatus(false);
}

// Push the target's status to the phone (deduplicated, at most ~2/s).
function refreshStatus(force) {
  if (force) lastStatusJson = '';
  if (statusTimer) return;
  statusTimer = setTimeout(async () => {
    statusTimer = 0;
    if (!state.peer) return;
    const target = await pickTarget();
    const status = target ? target.status : { paused: undefined, title: '' };
    const json = JSON.stringify(status);
    if (json !== lastStatusJson && sendRelay({ t: 'status', ...status })) lastStatusJson = json;
  }, force ? 0 : 400);
}

// ---------- commands ----------

async function handleCommand(msg) {
  if (!ALLOWED_CMDS.has(msg.cmd)) return;
  const cmd = { cmd: msg.cmd };
  for (const k of ['delta', 'value']) if (typeof msg[k] === 'number' && Number.isFinite(msg[k])) cmd[k] = msg[k];

  const target = await pickTarget();
  if (!target) {
    sendRelay({ t: 'error', code: 'no_video' });
    return;
  }
  let res;
  try {
    res = await chrome.tabs.sendMessage(target.tabId, { type: 'cmd', cmd }, { frameId: target.frameId });
  } catch {
    frames.delete(frameKey(target.tabId, target.frameId));
    sendRelay({ t: 'error', code: 'no_tab' });
    return;
  }
  if (!res) return;
  target.lastActive = Date.now();
  if (res.window === 'fullscreen') await setWindowFullscreen(target.windowId, true);
  if (res.window === 'restore') await setWindowFullscreen(target.windowId, false);
  if (!res.ok) sendRelay({ t: 'error', code: res.error || 'failed' });
  if (res.status) {
    target.status = res.status;
    target.ts = Date.now();
    refreshStatus(true);
  }
}

async function setWindowFullscreen(windowId, on) {
  try {
    const win = await chrome.windows.get(windowId);
    const key = `restore:${windowId}`;
    if (on && win.state !== 'fullscreen') {
      await chrome.storage.session.set({ [key]: win.state });
      await chrome.windows.update(windowId, { state: 'fullscreen' });
    } else if (!on && win.state === 'fullscreen') {
      const saved = (await chrome.storage.session.get(key))[key];
      await chrome.windows.update(windowId, { state: saved || 'maximized' });
      await chrome.storage.session.remove(key);
    }
  } catch {
    // window closed or state change refused; nothing useful to do
  }
}

// ---------- popup ----------

async function popupState() {
  const s = await getSettings();
  const { pinnedTabId } = await chrome.storage.session.get('pinnedTabId');
  const target = state.conn === 'connected' ? await pickTarget() : null;
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return {
    ...state,
    relayUrl: s.relayUrl,
    enabled: s.enabled,
    autoStartRelay: s.autoStartRelay,
    relayPage: httpBase(s.relayUrl) + '/',
    qrUrl: state.code ? `${httpBase(s.relayUrl)}/qr.svg?code=${state.code}` : null,
    pinnedTabId: pinnedTabId ?? null,
    activeTabId: active ? active.id : null,
    target: target ? { tabId: target.tabId, title: target.status?.title || target.tabTitle, site: target.status?.site } : null,
  };
}

async function popupAction(msg) {
  switch (msg.action) {
    case 'save': {
      const prev = await getSettings();
      const relayUrl = String(msg.relayUrl || '').trim() || DEFAULTS.relayUrl;
      const patch = { relayUrl, enabled: !!msg.enabled, autoStartRelay: !!msg.autoStartRelay };
      await chrome.storage.local.set(patch);
      if (patch.autoStartRelay) await startLocalRelay(); else stopLocalRelay();
      if (normalizeRelay(relayUrl) !== normalizeRelay(prev.relayUrl)) {
        await chrome.storage.local.remove(['code', 'secret']);  // codes are per relay
        setState({ code: null, phoneUrl: null });
      }
      disconnect();
      retryDelay = 1000;
      if (patch.enabled) await connect(); else setState({ conn: 'off', peer: false });
      break;
    }
    case 'new-code':
      sendRelay({ t: 'new_code' });
      break;
    case 'pin':
      if (msg.tabId == null) await chrome.storage.session.remove('pinnedTabId');
      else await chrome.storage.session.set({ pinnedTabId: msg.tabId });
      refreshStatus(true);
      break;
    case 'open-relay-page':  // to accept a self-signed certificate
      await chrome.tabs.create({ url: httpBase((await getSettings()).relayUrl) + '/' });
      break;
    case 'reconnect':
      disconnect();
      retryDelay = 1000;
      await connect();
      break;
  }
  return popupState();
}

// ---------- wiring ----------

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id || !msg) return false;
  if (msg.type === 'report' && sender.tab) {
    connect();  // a report may be what woke us up
    onReport(msg, sender);
    return false;
  }
  if (msg.type === 'pseudo-exited' && sender.tab) {
    setWindowFullscreen(sender.tab.windowId, false);
    return false;
  }
  if (msg.type === 'popup-action') {
    popupAction(msg).then(sendResponse);
    return true;
  }
  return false;
});

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== 'popup' || port.sender?.id !== chrome.runtime.id) return;
  popupPorts.add(port);
  port.onDisconnect.addListener(() => popupPorts.delete(port));
  popupState().then((s) => port.postMessage(s));
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  for (const [k, f] of frames) if (f.tabId === tabId) frames.delete(k);
  const { pinnedTabId } = await chrome.storage.session.get('pinnedTabId');
  if (pinnedTabId === tabId) await chrome.storage.session.remove('pinnedTabId');
  refreshStatus(false);
});

chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status === 'loading') {
    for (const [k, f] of frames) if (f.tabId === tabId) frames.delete(k);
  }
});

chrome.runtime.onInstalled.addListener(async () => {
  // Declared content scripts only reach pages loaded after install; inject into open tabs too.
  const tabs = await chrome.tabs.query({ url: ['http://*/*', 'https://*/*'] });
  for (const tab of tabs) {
    const target = { tabId: tab.id, allFrames: true };
    // Handlers a page registered before this point aren't seen; most sites re-register on the
    // next track, and a reload fixes the rest.
    chrome.scripting.executeScript({ target, files: ['mainworld.js'], world: 'MAIN' }).catch(() => {});
    chrome.scripting.executeScript({ target, files: ['content.js'] }).catch(() => {});
  }
  startLocalRelay();
  connect();
});

chrome.runtime.onStartup.addListener(() => {
  startLocalRelay();
  connect();
});
chrome.alarms.create('keepalive', { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== 'keepalive') return;
  if (state.localRelay !== 'missing') startLocalRelay();
  connect();
});

startLocalRelay();
connect();
