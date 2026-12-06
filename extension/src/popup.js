'use strict';

const $ = (id) => document.getElementById(id);
let current = null;

const CONN_TEXT = {
  connected: ['Relay connected', 'ok'],
  connecting: ['Connecting…', ''],
  disconnected: ['Disconnected', 'bad'],
  error: ['Error', 'bad'],
  off: ['Off', ''],
};

function render(s) {
  current = s;
  const [text, cls] = CONN_TEXT[s.conn] || [s.conn, ''];
  $('conn').textContent = text;
  $('conn').className = 'pill ' + cls;

  $('pairing').hidden = !s.code;
  if (s.code) {
    $('code').textContent = s.code;
    $('phone-url').value = s.phoneUrl || '';
    if (s.qrUrl && $('qr').dataset.src !== s.qrUrl) {
      $('qr').dataset.src = s.qrUrl;
      $('qr').src = s.qrUrl;
    }
    $('qr').hidden = s.conn !== 'connected';
  }
  $('peer').textContent = s.peer ? 'Phone connected' : 'Phone: not connected – scan the QR code';
  $('peer').className = 'peer' + (s.peer ? ' ok' : '');

  $('error').hidden = !s.error;
  $('error').textContent = s.error ? `${s.error} (${s.relayUrl})` : '';

  renderLocalRelay(s);

  const t = s.target;
  $('target').textContent = t ? `${t.title || 'Untitled'}${t.site ? ' · ' + t.site : ''}` : 'No video found yet';
  const pinnedHere = s.pinnedTabId != null && s.pinnedTabId === s.activeTabId;
  $('pin').hidden = pinnedHere;
  $('pin').disabled = s.activeTabId == null;
  $('unpin').hidden = s.pinnedTabId == null;

  if (document.activeElement !== $('relay-url')) $('relay-url').value = s.relayUrl || '';
  $('enabled').checked = !!s.enabled;
  $('auto-relay').checked = !!s.autoStartRelay;
}

const LOCAL_RELAY_TEXT = {
  starting: 'Local relay: starting…',
  running: 'Local relay: running on this computer',
  'already-running': 'Local relay: already running on this computer',
  stopped: 'Local relay stopped.',
  failed: 'Local relay failed to start',
  missing: 'Local relay not installed: run scripts/install-native-host.sh once, then restart the browser.',
};

function renderLocalRelay(s) {
  const box = $('local-relay');
  box.hidden = !s.autoStartRelay || s.localRelay === 'off';
  const bad = ['failed', 'missing', 'stopped'].includes(s.localRelay);
  box.className = 'local-relay' + (bad ? ' bad' : '');
  let text = LOCAL_RELAY_TEXT[s.localRelay] || '';
  if (s.localRelayError && s.localRelay === 'failed') text += `: ${s.localRelayError}`;
  // Running but we can't connect: almost always the self-signed certificate not accepted yet.
  const certIssue = ['running', 'already-running'].includes(s.localRelay) && s.conn !== 'connected';
  if (certIssue) text += '. Not connecting? Open the relay page once and accept the certificate.';
  $('local-relay-text').textContent = text;
  $('accept-cert').hidden = !certIssue;
}

async function action(name, extra = {}) {
  const s = await chrome.runtime.sendMessage({ type: 'popup-action', action: name, ...extra });
  if (s) render(s);
}

const port = chrome.runtime.connect({ name: 'popup' });
port.onMessage.addListener(render);

$('copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('phone-url').value);
    $('copy').textContent = 'Copied';
  } catch {
    $('phone-url').select();
    document.execCommand('copy');
  }
  setTimeout(() => { $('copy').textContent = 'Copy'; }, 1200);
});
$('pin').addEventListener('click', () => action('pin', { tabId: current?.activeTabId }));
$('unpin').addEventListener('click', () => action('pin', { tabId: null }));
$('save').addEventListener('click', () => action('save', {
  relayUrl: $('relay-url').value, enabled: $('enabled').checked, autoStartRelay: $('auto-relay').checked,
}));
$('accept-cert').addEventListener('click', () => action('open-relay-page'));
$('new-code').addEventListener('click', () => action('new-code'));
