// Remote Potato content script: finds the main <video> in this frame, reports its state to the
// background worker and executes commands on it. Injected into every frame.
'use strict';

(() => {
  if (window.__remotePotato) return;  // guard against double injection (manifest + scripting API)
  window.__remotePotato = true;

  const VOLUME_STEP = 0.05;
  const PSEUDO_CLASS = 'rp-pseudo-fs';

  // Site-specific bits that HTML5 can't express (fallback next/previous buttons, nicer titles,
  // player container). Next/previous first go through the page's Media Session (see mainworld.js).
  const SITES = [
    {
      match: /^music\.youtube\.com$/,
      next: ['ytmusic-player-bar .next-button'],
      prev: ['ytmusic-player-bar .previous-button'],
      skip: ['.ytp-skip-ad-button', '.ytp-ad-skip-button-modern', '.ytp-ad-skip-button'],
      container: ['#movie_player', '.html5-video-player'],
      title: (t) => t.replace(/\s+-\s+YouTube Music$/, ''),
    },
    {
      match: /(^|\.)youtube\.com$/,
      next: ['.ytp-next-button'],
      prev: ['.ytp-prev-button'],
      skip: ['.ytp-skip-ad-button', '.ytp-ad-skip-button-modern', '.ytp-ad-skip-button'],
      container: ['#movie_player', '.html5-video-player'],
      title: (t) => t.replace(/^\(\d+\)\s*/, '').replace(/\s+-\s+YouTube$/, ''),
      historyPrev: true,
      artwork: () => {  // when the page hasn't set Media Session artwork yet
        const id = new URLSearchParams(location.search).get('v');
        return id && /^[\w-]{6,20}$/.test(id) ? `https://i.ytimg.com/vi/${id}/hqdefault.jpg` : '';
      },  // outside playlists, YouTube's "previous video" is the browser's Back
    },
    {
      match: /(^|\.)(primevideo\.com|amazon\.[a-z.]+)$/,
      next: ['.atvwebplayersdk-nexttitle-button', '[class*="nexttitle-button"]'],
      prev: [],
      skip: ['.atvwebplayersdk-skipelement-button', '[class*="skipelement-button"]'],  // intro / recap
      container: ['.webPlayerSDKContainer', '[id^="dv-web-player"]', '.webPlayerContainer'],
      title: (t) => t.replace(/^(Prime Video:|Amazon\.[a-z.]+:)\s*/i, '').replace(/\s*[|-]\s*Prime Video$/i, ''),
    },
  ];
  const site = SITES.find((s) => s.match.test(location.hostname)) || { next: [], prev: [], skip: [], container: [] };

  // ---------- finding the main video ----------

  function collectVideos() {
    const found = Array.from(document.querySelectorAll('video'));
    if (found.length) return found;
    // Some players hide the element in (open) shadow roots.
    const stack = [document];
    while (stack.length && found.length === 0) {
      const root = stack.pop();
      for (const el of root.querySelectorAll('*')) {
        if (el.shadowRoot) {
          found.push(...el.shadowRoot.querySelectorAll('video'));
          stack.push(el.shadowRoot);
        }
      }
    }
    return found;
  }

  function visibleArea(v) {
    const r = v.getBoundingClientRect();
    const w = Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
    return w * h;
  }

  function score(v) {
    if (!v.isConnected) return -Infinity;
    const area = visibleArea(v);
    const viewport = innerWidth * innerHeight || 1;
    // Looping or small muted videos are previews/backgrounds (hover trailers, hero banners).
    const decorative = v.loop || (v.muted && area / viewport < 0.25);
    let s = area / viewport;                         // 0..1, bigger is better
    if (!v.paused && !v.ended && !decorative) s += 2; // playing beats anything paused
    if (v.readyState >= 2) s += 0.5;                 // has data
    if (v.currentTime > 0 && !decorative) s += 0.25; // has been played
    if (area === 0) s -= 3;                          // hidden
    if (decorative) s -= 2;
    return s;
  }

  let current = null;
  function pickVideo() {
    let best = null, bestScore = -Infinity;
    for (const v of collectVideos()) {
      const s = score(v);
      if (s > bestScore) { best = v; bestScore = s; }
    }
    current = best;
    return best ? { video: best, score: bestScore } : null;
  }

  // ---------- status ----------

  function cleanTitle() {
    let t = '';
    try { t = navigator.mediaSession?.metadata?.title || ''; } catch {}
    if (!t) t = (site.title ? site.title(document.title) : document.title) || '';
    if (window !== top && !t) t = location.hostname;
    return t.trim().slice(0, 200);
  }

  // Largest image the page published through the Media Session API (what OS media widgets show).
  function artwork() {
    try {
      const images = navigator.mediaSession?.metadata?.artwork || [];
      let best = null, bestSize = -1;
      for (const img of images) {
        const size = parseInt(String(img.sizes || '').split(/[x\s]/i)[0], 10) || 0;
        if (size > bestSize) { best = img; bestSize = size; }
      }
      if (best?.src) {
        const url = new URL(best.src, location.href).href;
        if (url.startsWith('https://')) return url.slice(0, 600);
      }
    } catch {}
    return site.artwork ? site.artwork() : '';
  }

  function artist() {
    try { return String(navigator.mediaSession?.metadata?.artist || '').slice(0, 200); } catch { return ''; }
  }

  function statusOf(v) {
    const dur = Number.isFinite(v.duration) ? v.duration : 0;
    return {
      paused: v.paused,
      volume: Math.round(v.volume * 100) / 100,
      muted: v.muted,
      time: Math.round(v.currentTime * 10) / 10,
      duration: Math.round(dur * 10) / 10,
      title: cleanTitle(),
      site: location.hostname.replace(/^www\./, ''),
      fullscreen: !!document.fullscreenElement || pseudo !== null,
      canSkip: findSkipButton() !== null,
      artwork: artwork(),
      artist: artist(),
    };
  }

  let lastReport = 0, reportTimer = 0, alive = true, hadVideo = false;
  function report(urgent = false) {
    if (!alive) return;
    const now = Date.now();
    if (!urgent && now - lastReport < 1000) {
      if (!reportTimer) reportTimer = setTimeout(() => { reportTimer = 0; report(true); }, 1000 - (now - lastReport));
      return;
    }
    lastReport = now;
    const picked = pickVideo();
    const msg = picked
      ? { type: 'report', hasVideo: true, score: picked.score, status: statusOf(picked.video) }
      : { type: 'report', hasVideo: false };
    if (!picked && !hadVideo) return;  // nothing to say
    hadVideo = !!picked;
    try {
      chrome.runtime.sendMessage(msg).catch(() => {});
    } catch {
      // Extension was reloaded/updated: this content script is orphaned.
      alive = false;
      clearInterval(heartbeat);
    }
  }

  // Media events don't bubble, but they can be captured at the document.
  for (const ev of ['play', 'pause', 'volumechange', 'seeked', 'durationchange', 'loadedmetadata', 'emptied', 'ended']) {
    document.addEventListener(ev, () => report(true), true);
  }
  document.addEventListener('timeupdate', () => report(false), true);
  document.addEventListener('fullscreenchange', () => report(true));
  const heartbeat = setInterval(() => { if (hadVideo || document.querySelector('video')) report(true); }, 5000);
  setTimeout(() => report(true), 500);

  // ---------- commands ----------

  function clamp(x, lo, hi) { return Math.min(hi, Math.max(lo, x)); }

  function seekTo(v, t) {
    if (Number.isFinite(v.duration)) {
      v.currentTime = clamp(t, 0, Math.max(0, v.duration - 0.25));
    } else if (v.seekable.length) {  // live stream / MSE with unknown duration
      const end = v.seekable.end(v.seekable.length - 1);
      v.currentTime = clamp(t, v.seekable.start(0), end);
    }
  }

  function setVolume(v, x) {
    v.volume = clamp(Math.round(x * 100) / 100, 0, 1);
    if (v.volume > 0 && v.muted) v.muted = false;
  }

  // Sites often keep these buttons in the DOM but hidden (YouTube's current player hides its next
  // button), and a hidden button still works when clicked; only skip disabled ones.
  function clickFirst(selectors) {
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && !el.disabled && el.getAttribute('aria-disabled') !== 'true') {
        el.click();
        return true;
      }
    }
    return false;
  }

  // ----- skip (ads, intros, recaps) -----
  // Site selectors first, then any visible, short "Skip …" control (Skip Ad, Skip Intro, Skip Recap).
  const SKIP_TEXT = /^skip\b/i;
  const NOT_SKIP = /skip (to )?(navigation|nav|main|content)|skip in \d/i;  // accessibility links, countdowns

  function isShown(el) {
    if (!el.getClientRects().length) return false;
    const style = getComputedStyle(el);
    return style.visibility !== 'hidden' && Number(style.opacity) > 0.05;
  }

  function findSkipButton() {
    for (const sel of site.skip) {
      const el = document.querySelector(sel);
      if (el && isShown(el) && !el.disabled) return el;
    }
    for (const el of document.querySelectorAll('button, [role="button"], a, [class*="skip" i]')) {
      const label = (el.getAttribute('aria-label') || el.textContent || '').trim();
      if (label.length <= 30 && SKIP_TEXT.test(label) && !NOT_SKIP.test(label) && !el.disabled && isShown(el)) {
        return el;
      }
    }
    return null;
  }

  function clickSkip() {
    const el = findSkipButton();
    if (!el) return false;
    el.click();
    return true;
  }

  // Invoke the page's own Media Session handler (what the keyboard's media keys do).
  // mainworld.js cancels the event when the page has a handler for the action.
  function mediaSessionAction(action) {
    const event = new CustomEvent('remote-potato:action', { detail: action, cancelable: true });
    return !document.dispatchEvent(event);
  }

  // ----- fullscreen -----
  // Element.requestFullscreen() needs a user gesture, which a remote command never has, so it
  // usually rejects. Fallback: stretch the player over the viewport ("pseudo fullscreen") and let
  // the background make the browser window fullscreen (like F11).
  // Two escalations for players nested deep in the page (YouTube), applied only when needed:
  //  * the video doesn't fill the player -> stretch the wrappers between player and video;
  //  * page content still paints over the player (stacking contexts) -> move the player into the
  //    top layer with the Popover API, which, unlike requestFullscreen, needs no user gesture.

  let pseudo = null;  // { el, ancestors, fills, popover }
  function ensureStyle() {
    if (document.getElementById('rp-style')) return;
    const style = document.createElement('style');
    style.id = 'rp-style';
    style.textContent = `
      .${PSEUDO_CLASS} { position: fixed !important; inset: 0 !important; width: 100vw !important;
        height: 100vh !important; max-width: none !important; max-height: none !important; margin: 0 !important;
        z-index: 2147483647 !important; background: #000 !important; transform: none !important; }
      .${PSEUDO_CLASS} video, video.${PSEUDO_CLASS} { width: 100% !important; height: 100% !important;
        left: 0 !important; top: 0 !important; object-fit: contain !important; }
      .rp-pseudo-fs-ancestor { transform: none !important; filter: none !important; contain: none !important;
        will-change: auto !important; overflow: visible !important; }
      .rp-pseudo-fs-fill { width: 100% !important; height: 100% !important; max-width: none !important;
        max-height: none !important; left: 0 !important; top: 0 !important; transform: none !important; }
      .${PSEUDO_CLASS}[popover] { border: 0 !important; padding: 0 !important; overflow: hidden !important;
        color: inherit !important; }
      html.rp-pseudo-fs-root, html.rp-pseudo-fs-root body { overflow: hidden !important; }`;
    (document.head || document.documentElement).appendChild(style);
  }

  function playerContainer(v) {
    for (const sel of site.container) {
      const el = v.closest(sel);
      if (el) return el;
    }
    // Generic: climb while the parent is about the same size as the video (the player box).
    const vr = v.getBoundingClientRect();
    let el = v;
    while (el.parentElement && el.parentElement !== document.body) {
      const pr = el.parentElement.getBoundingClientRect();
      if (pr.width > vr.width * 1.15 || pr.height > vr.height * 1.3) break;
      el = el.parentElement;
    }
    return el;
  }

  function enterPseudo(v) {
    ensureStyle();
    const el = playerContainer(v);
    const ancestors = [];
    for (let a = el.parentElement; a && a !== document.documentElement; a = a.parentElement) {
      a.classList.add('rp-pseudo-fs-ancestor');
      ancestors.push(a);
    }
    el.classList.add(PSEUDO_CLASS);
    document.documentElement.classList.add('rp-pseudo-fs-root');
    pseudo = { el, ancestors, fills: [], popover: false };

    const vr = v.getBoundingClientRect();
    if (v !== el && (vr.width < innerWidth * 0.9 || vr.height < innerHeight * 0.9)) {
      for (let a = v.parentElement; a && a !== el; a = a.parentElement) {
        a.classList.add('rp-pseudo-fs-fill');
        pseudo.fills.push(a);
      }
    }
    if (isCovered(el) && typeof el.showPopover === 'function') {
      el.setAttribute('popover', 'manual');
      try {
        el.showPopover();
        pseudo.popover = true;
      } catch {
        el.removeAttribute('popover');
      }
    }
    window.dispatchEvent(new Event('resize'));  // let the player re-layout its controls
  }

  // True if something outside the player is painted on top of it somewhere on screen.
  function isCovered(el) {
    const points = [[0.5, 0.5], [0.03, 0.03], [0.97, 0.03], [0.5, 0.97], [0.97, 0.97]];
    return points.some(([fx, fy]) => {
      const hit = document.elementFromPoint(innerWidth * fx, innerHeight * fy);
      return hit !== null && !el.contains(hit);
    });
  }

  function exitPseudo() {
    if (!pseudo) return;
    if (pseudo.popover) {
      try { pseudo.el.hidePopover(); } catch {}
      pseudo.el.removeAttribute('popover');
    }
    for (const a of pseudo.fills) a.classList.remove('rp-pseudo-fs-fill');
    pseudo.el.classList.remove(PSEUDO_CLASS);
    for (const a of pseudo.ancestors) a.classList.remove('rp-pseudo-fs-ancestor');
    document.documentElement.classList.remove('rp-pseudo-fs-root');
    pseudo = null;
    window.dispatchEvent(new Event('resize'));
  }

  async function toggleFullscreen(v) {
    if (document.fullscreenElement) {
      await document.exitFullscreen().catch(() => {});
      return {};
    }
    if (pseudo) {
      exitPseudo();
      return { window: 'restore' };
    }
    // Without a fresh user gesture the request is bound to fail, and the failure fires a
    // 'fullscreenerror' that some sites surface (YouTube: "Full screen is unavailable").
    if (!navigator.userActivation || navigator.userActivation.isActive) {
      try {
        await playerContainer(v).requestFullscreen();
        return {};
      } catch {
        // fall through to pseudo fullscreen
      }
    }
    enterPseudo(v);
    return { window: 'fullscreen' };
  }

  async function run(cmd) {
    const picked = pickVideo();
    if (!picked) return { ok: false, error: 'no_video' };
    const v = picked.video;
    let extra = {};
    switch (cmd.cmd) {
      case 'play_pause':
        if (v.paused || v.ended) await v.play(); else v.pause();
        break;
      case 'play': await v.play(); break;
      case 'pause': v.pause(); break;
      case 'volume_up': setVolume(v, v.volume + VOLUME_STEP); break;  // also unmutes
      case 'volume_down': setVolume(v, v.volume - VOLUME_STEP); break;
      case 'set_volume': setVolume(v, cmd.value / 100); break;
      case 'mute': v.muted = !v.muted; break;
      case 'seek': seekTo(v, v.currentTime + cmd.delta); break;
      case 'seek_to': seekTo(v, cmd.value); break;
      case 'fullscreen': extra = await toggleFullscreen(v); break;
      case 'next':
        if (!mediaSessionAction('nexttrack') && !clickFirst(site.next)) {
          return { ok: false, error: 'unsupported', status: statusOf(v) };
        }
        break;
      case 'skip':
        if (!clickSkip()) return { ok: false, error: 'no_skip', status: statusOf(v) };
        break;
      case 'prev':
        // A site handler decides itself between "restart" and "previous", like its own button.
        if (mediaSessionAction('previoustrack')) break;
        // Otherwise behave like most players: restart unless we're already at the beginning.
        if (v.currentTime > 3) seekTo(v, 0);
        else if (clickFirst(site.prev)) break;
        else if (site.historyPrev && history.length > 1) history.back();
        else seekTo(v, 0);
        break;
      default:
        return { ok: false, error: 'unsupported' };
    }
    return { ok: true, status: statusOf(v), ...extra };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === 'report-now') {
      report(true);
      return false;
    }
    if (msg?.type === 'exit-pseudo') {
      exitPseudo();
      report(true);
      return false;
    }
    if (msg?.type !== 'cmd') return false;
    run(msg.cmd)
      .then(sendResponse)
      .catch((err) => sendResponse({ ok: false, error: 'failed', detail: String(err?.message || err) }));
    return true;  // async response
  });

  // Esc leaves pseudo fullscreen, like real fullscreen.
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && pseudo) {
      exitPseudo();
      try { chrome.runtime.sendMessage({ type: 'pseudo-exited' }).catch(() => {}); } catch {}
      report(true);
    }
  }, true);
})();
