/* Radio: Akashvani + My Stations. No inline code anywhere (CSP), station text is only ever set with textContent. */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var AUTO_GAP_MS = 10 * 60 * 1000;      // matches the server: one "station failed" refresh per 10 minutes
  var START_TIMEOUT_MS = 20000;
  var SWITCH_STALL_MS = 8000;            // buffering this long moves a station to its other source
  var SWITCH_GAP_MS = 15000;             // and not more often than this, so two weak sources do not flip-flop
  var STALL_TIMEOUT_MS = 45000;
  var RESUME_RELOAD_MS = 15000;          // after a longer pause, resuming jumps back to the live edge

  /* ---------- small helpers ---------- */
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function store(key, val) { try { localStorage.setItem('radio.' + key, JSON.stringify(val)); } catch (e) { /* private mode */ } }
  function load(key, dflt) {
    try { var v = localStorage.getItem('radio.' + key); return v == null ? dflt : JSON.parse(v); } catch (e) { return dflt; }
  }
  function fmtTime(sec) { return sec ? new Date(sec * 1000).toLocaleString() : 'never'; }
  var toastTimer;
  function toast(msg) {
    var t = $('toast'); t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.hidden = true; }, 3500);
  }
  function api(method, url, body) {
    var opts = { method: method, headers: { 'X-Radio': '1' } };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    return fetch(url, opts).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (data) {
        if (!r.ok) { var e = new Error((data && data.error) || ('HTTP ' + r.status)); e.status = r.status; e.data = data; throw e; }
        return data;
      });
    });
  }

  /* ---------- state ---------- */
  var S = {
    tab: load('tab', 'air'), air: [], my: [], meta: null, cur: null,
    favs: new Set(load('favs', [])),
    f: { state: load('state', 'West Bengal'), lang: load('lang', ''), q: '', fav: load('favOnly', false) },
    playing: false, src: 0, triedSrc: {}, switchedAt: 0, autoTried: {}, pausedAt: 0, np: ''
  };
  var audio = $('audio');

  /* ---------- engine: plays one URL on one <audio>, reports state and failures ---------- */
  function isHlsUrl(u) {
    try { var p = new URL(u, location.href); return /\.m3u8$/i.test(p.pathname) || p.pathname.indexOf('/hls/') === 0; }
    catch (e) { return false; }
  }
  function Engine(a, hooks) {
    var self = this, hls = null, startT = null, stallT = null, switchT = null, netRetries = 0, mediaRetried = false, active = false;
    this.audio = a; this.hlsMode = false;
    function clear() { clearTimeout(startT); clearTimeout(stallT); clearTimeout(switchT); }
    function fail(kind, detail) { if (!active) return; clear(); active = false; hooks.onFail(kind, detail || {}); }
    this.stop = function () {
      active = false; clear();
      if (hls) { hls.destroy(); hls = null; }
      try { a.pause(); a.removeAttribute('src'); a.load(); } catch (e) { /* ignore */ }
    };
    this.pause = function () { clear(); try { a.pause(); } catch (e) { /* ignore */ } };
    this.load = function (url) {
      this.stop(); active = true; netRetries = 0; mediaRetried = false;
      this.hlsMode = isHlsUrl(url);
      hooks.onState('loading');
      startT = setTimeout(function () { fail('timeout'); }, START_TIMEOUT_MS);
      if (this.hlsMode) {
        if (window.Hls && Hls.isSupported()) {
          /* Akashvani's live playlists sometimes stop moving for 20+ seconds. Playing about 28 s behind the live
             edge keeps that much audio in hand, so such a freeze is not heard. */
          hls = new Hls({ enableWorker: true, lowLatencyMode: false, maxBufferLength: 60, maxMaxBufferLength: 120,
                          liveSyncDurationCount: 10, liveMaxLatencyDurationCount: 20, backBufferLength: 30,
                          manifestLoadingMaxRetry: 3, levelLoadingMaxRetry: 4, fragLoadingMaxRetry: 4 });
          hls.on(Hls.Events.ERROR, function (ev, d) {
            if (!d || !d.fatal) return;
            if (d.type === Hls.ErrorTypes.NETWORK_ERROR && netRetries < 2) { netRetries++; hls.startLoad(); return; }
            if (d.type === Hls.ErrorTypes.MEDIA_ERROR && !mediaRetried) { mediaRetried = true; hls.recoverMediaError(); return; }
            fail('hls', { details: d.details, code: d.response && d.response.code });
          });
          hls.loadSource(url);
          hls.attachMedia(a);
        } else if (a.canPlayType('application/vnd.apple.mpegurl')) {
          a.src = url;
        } else { fail('unsupported'); return; }
      } else {
        a.src = url;
      }
      var p = a.play();
      if (p && p.catch) p.catch(function (e) {
        if (e && e.name === 'NotAllowedError') { clear(); hooks.onState('blocked'); }
        /* other errors arrive through the audio 'error' event */
      });
    };
    a.addEventListener('playing', function () { if (!active) return; clear(); hooks.onState('playing'); });
    a.addEventListener('waiting', function () {
      if (!active) return; hooks.onState('buffering');
      clearTimeout(stallT); stallT = setTimeout(function () { fail('timeout'); }, STALL_TIMEOUT_MS);
      clearTimeout(switchT); switchT = setTimeout(function () { if (active && hooks.onStall) hooks.onStall(); }, SWITCH_STALL_MS);
    });
    a.addEventListener('pause', function () { if (active) hooks.onState('paused'); });
    a.addEventListener('ended', function () { fail('ended'); });
    a.addEventListener('error', function () {
      if (!active || self.hlsMode && hls) return;       // hls.js reports its own errors
      var c = a.error && a.error.code;
      fail(c === 4 ? 'unsupported' : c === 2 ? 'network' : c === 3 ? 'decode' : 'error', { code: c });
    });
  }

  /* ---------- data ---------- */
  function applyAir(data) {
    if (!data || !data.stations) return;
    S.air = data.stations; S.meta = data.meta;
    buildFilters(); showBanner(); render();
  }
  function loadAir() {
    return api('GET', '/api/stations').then(applyAir).catch(function () {
      showBanner('Cannot reach the radio server. Check that the app is running.', true);
    });
  }
  function loadMy() {
    return api('GET', '/api/my').then(function (d) { S.my = d.stations || []; render(); }).catch(function () { /* banner shows server trouble */ });
  }
  function group(name) { return name === 'my' ? S.my : S.air; }
  function allStations() { return S.air.concat(S.my); }

  function showBanner(text, bad) {
    var b = $('banner'), w = S.meta && S.meta.warning;
    if (!text && w) {
      text = w.message + (w.last_success ? ' Last successful update: ' + fmtTime(w.last_success) + '.' : ' There has been no successful update yet.');
      bad = w.kind === 'parse' || w.kind === 'empty';
    }
    b.hidden = !text; b.classList.toggle('bad', !!bad);
    if (text) $('banner-text').textContent = text;
  }

  /* ---------- filters ---------- */
  function buildFilters() {
    var states = {}, langs = {};
    S.air.forEach(function (s) { states[s.state] = 1; (s.languages || []).forEach(function (l) { langs[l] = 1; }); });
    var sSel = $('f-state'), lSel = $('f-lang');
    fillSelect(sSel, 'All states', Object.keys(states).sort(), S.f.state);
    fillSelect(lSel, 'All languages', Object.keys(langs).sort(), S.f.lang);
    S.f.state = sSel.value; S.f.lang = lSel.value;
  }
  function fillSelect(sel, allLabel, values, current) {
    sel.textContent = '';
    var o = el('option', '', allLabel); o.value = ''; sel.appendChild(o);
    values.forEach(function (v) { var x = el('option', '', v); x.value = v; sel.appendChild(x); });
    sel.value = values.indexOf(current) >= 0 ? current : '';
  }
  function visible() {
    var q = S.f.q.trim().toLowerCase(), list = group(S.tab).slice();
    if (S.tab === 'my') list.sort(function (a, b) { return a.name.localeCompare(b.name); });
    return list.filter(function (s) {
      if (S.f.fav && !S.favs.has(s.id)) return false;
      if (S.tab === 'air') {
        if (S.f.state && s.state !== S.f.state) return false;
        if (S.f.lang && (s.languages || []).indexOf(S.f.lang) < 0) return false;
      }
      if (q && (s.name + ' ' + (s.state || '') + ' ' + (s.languages || []).join(' ')).toLowerCase().indexOf(q) < 0) return false;
      return true;
    });
  }

  /* ---------- rendering ---------- */
  /* Dashboards load the logo from their own page, so a path on this server is sent as a full address. */
  function absUrl(u) { try { return u ? new URL(u, location.href).href : ''; } catch (e) { return ''; } }
  function setLogo(img, st) {
    img.onerror = function () { img.onerror = null; img.src = '/icons/icon-192.png'; };
    img.src = (st && st.logo) || '/icons/icon-192.png';
  }
  function svgIcon(id) {
    var ns = 'http://www.w3.org/2000/svg', s = document.createElementNS(ns, 'svg'), u = document.createElementNS(ns, 'use');
    s.setAttribute('class', 'ic'); u.setAttribute('href', '#' + id); s.appendChild(u); return s;
  }
  function card(st) {
    var c = el('div', 'card'); c.setAttribute('role', 'button'); c.tabIndex = 0; c.dataset.id = st.id;
    if (!st.stream) c.classList.add('nostream');
    if (S.cur && S.cur.id === st.id) { c.classList.add('active'); if (S.playing) c.classList.add('live'); }
    var art = el('div', 'art');
    if (st.logo) {
      var img = el('img'); img.loading = 'lazy'; img.alt = ''; img.referrerPolicy = 'no-referrer';
      img.onerror = function () { img.remove(); art.appendChild(el('div', 'ph', st.name.charAt(0).toUpperCase())); };
      img.src = st.logo; art.appendChild(img);
    } else { art.appendChild(el('div', 'ph', st.name.charAt(0).toUpperCase())); }
    var eq = el('span', 'eq'); eq.appendChild(el('i')); eq.appendChild(el('i')); eq.appendChild(el('i')); art.appendChild(eq);
    c.appendChild(art);
    c.appendChild(el('div', 'name', st.name));
    var sub = st.kind === 'custom' ? hostOf(st.url) : [st.state].concat(st.languages || []).join(' · ');
    if (!st.stream) sub = 'No stream published';
    c.appendChild(el('div', 'sub', sub));
    var fav = el('button', 'fav' + (S.favs.has(st.id) ? ' on' : '')); fav.type = 'button';
    fav.setAttribute('aria-label', 'Favourite'); fav.dataset.act = 'fav'; fav.appendChild(svgIcon('i-heart')); c.appendChild(fav);
    if (st.kind === 'custom') {
      var ed = el('button', 'edit'); ed.type = 'button'; ed.setAttribute('aria-label', 'Edit station'); ed.dataset.act = 'edit';
      ed.appendChild(svgIcon('i-edit')); c.appendChild(ed);
    }
    return c;
  }
  function hostOf(u) { try { return new URL(u).host; } catch (e) { return ''; } }
  function render() {
    var list = visible(), grid = $('grid');
    grid.textContent = '';
    var frag = document.createDocumentFragment();
    list.forEach(function (s) { frag.appendChild(card(s)); });
    grid.appendChild(frag);
    var empty = $('empty');
    empty.hidden = list.length > 0;
    if (!list.length) {
      empty.textContent = S.tab === 'my' && !S.my.length ? 'No stations yet. Use "+ Add station".'
        : S.f.fav ? 'No favourites here yet. Tap the heart on a station.' : 'No stations match.';
    }
    $('tab-air').setAttribute('aria-selected', S.tab === 'air');
    $('tab-my').setAttribute('aria-selected', S.tab === 'my');
    $('air-filters').hidden = S.tab !== 'air';
    $('my-tools').hidden = S.tab !== 'my';
    $('chip-fav').setAttribute('aria-pressed', S.f.fav);
    $('btn-refresh').hidden = S.tab !== 'air';
    $('subtitle').textContent = S.tab === 'air' ? (S.meta ? S.meta.count + ' stations' + (S.meta.updated_at ? ' · updated ' + fmtTime(S.meta.updated_at) : '') : 'Loading…')
      : S.my.length + ' of your own stations';
    $('foot').textContent = S.tab === 'air' && S.meta ? 'Station list read from ' + S.meta.source_host : 'Saved on the server, shared by all your devices';
  }
  function markActive() {
    var cards = $('grid').children;
    for (var i = 0; i < cards.length; i++) {
      var on = S.cur && cards[i].dataset.id === S.cur.id;
      cards[i].classList.toggle('active', !!on); cards[i].classList.toggle('live', !!on && S.playing);
    }
  }

  /* ---------- main player ---------- */
  var engine = new Engine(audio, {
    onState: function (s) {
      if (s === 'loading') { setMsg('Connecting…'); live(false); hideErr(); }
      else if (s === 'buffering') { setMsg('Buffering…'); live(false); }
      else if (s === 'playing') { setMsg(S.np || 'Playing'); live(true); hideErr(); S.triedSrc = {}; }
      else if (s === 'paused') { setMsg('Paused'); live(false); S.pausedAt = Date.now(); }
      else if (s === 'blocked') { setMsg('Press play to start'); live(false); }
      S.playing = s === 'playing' || s === 'buffering' && S.playing;
      npSync(s === 'loading' || s === 'buffering' || s === 'playing');
      if (s === 'playing') repPlaying(); else if (s === 'paused') repPaused(); else if (s !== 'buffering') repStopped();
      $('u-play').setAttribute('href', S.playing || s === 'loading' || s === 'buffering' ? '#i-pause' : '#i-play');
      $('b-play').setAttribute('aria-label', S.playing ? 'Pause' : 'Play');
      markActive(); mediaState();
      document.title = S.cur && S.playing ? '▶ ' + S.cur.name : 'Radio';
    },
    onFail: function (kind, d) { handleFail(kind, d); },
    onStall: function () { switchSource(false); }
  });
  function setMsg(t) { $('p-msg').textContent = t; $('p-msg').title = t; }

  /* ---------- tell the server what is playing here (shown by dashboards) ---------- */
  var REPORT_MS = 20000;
  // A new id for every page, kept in memory only, so two tabs show as two players (a duplicated tab included).
  var playerId = Array.from(crypto.getRandomValues(new Uint8Array(16)), function (b) { return (b + 256).toString(16).slice(1); }).join('');
  var repTimer = null, repKey = '', repSent = false, repQueue = Promise.resolve();
  function repSend(body) {
    repSent = true;        // one after another, so a "stopped" cannot overtake an earlier report
    repQueue = repQueue.then(function () { return api('POST', '/api/now-playing', body); }).catch(function () { /* optional */ });
  }
  var repBody = null;
  function repBeat(body) {        // send now if something changed, then repeat so the entry does not expire
    var key = [body.station, body.song, body.logo, body.paused, body.muted].join('\n');
    if (repTimer && key === repKey) return;
    clearInterval(repTimer); repKey = key; repBody = body; repSend(body);
    repTimer = setInterval(function () { repSend(body); }, REPORT_MS);
  }
  function repPlaying() {
    if (S.cur) repBeat({ playerId: playerId, station: S.cur.name, song: S.np || '', logo: absUrl(S.cur.logo), paused: false, muted: isSilent() });
  }
  function repPaused() {          // stays listed, marked as paused, with the last station and song
    if (repTimer) repBeat(Object.assign({}, repBody, { paused: true }));
  }
  function isSilent() { return audio.muted || audio.volume === 0; }
  audio.addEventListener('volumechange', function () {   // mute button, volume at zero, or the browser's own control
    if (repTimer) repBeat(Object.assign({}, repBody, { muted: isSilent() }));
  });
  function repStopped() {
    if (!repTimer) return;
    clearInterval(repTimer); repTimer = null;
    repSend({ playerId: playerId, stopped: true });
  }

  // Closing or reloading the page: say so at once. keepalive lets the request outlive the page.
  window.addEventListener('pagehide', function () {
    if (!repSent) return;       // even if just stopped: that ordinary request may be cut off by the unload
    clearInterval(repTimer); repTimer = null;
    fetch('/api/now-playing', { method: 'POST', keepalive: true, headers: { 'X-Radio': '1', 'Content-Type': 'application/json' },
                                body: JSON.stringify({ playerId: playerId, stopped: true }) }).catch(function () { /* it expires anyway */ });
  });
  window.addEventListener('pageshow', function (e) { if (e.persisted && S.playing) repPlaying(); });

  /* ---------- now playing: Zeno stations publish the current song; read it straight from Zeno ---------- */
  var npES = null, npMount = '';
  var ZENO_PATH = /^\/([A-Za-z0-9]+)\/?$/;
  function zenoMount(st) {
    if (!st || st.kind !== 'custom') return '';
    try {
      var u = new URL(st.url), m = u.pathname.match(ZENO_PATH);
      return u.hostname === 'stream.zeno.fm' && m ? m[1] : '';
    } catch (e) { return ''; }
  }
  function npClose() { if (npES) { npES.close(); npES = null; } npMount = ''; }
  function npSet(t) {
    t = (t || '').replace(/\s+/g, ' ').trim();
    if (/^[-–—\s]*$/.test(t)) t = '';                 // Zeno sends " - " when a station has no title
    if (t === S.np) return;
    S.np = t;
    if (S.playing) setMsg(t || 'Playing');
    if (S.cur) mediaMeta(S.cur);
    if (repTimer) repPlaying();
  }
  function npSync(active) {
    var mount = active ? zenoMount(S.cur) : '';
    if (!mount) { npClose(); if (S.np) { S.np = ''; if (S.cur) mediaMeta(S.cur); } return; }
    if (npES && npMount === mount) return;
    npClose(); S.np = ''; npMount = mount;
    try {
      npES = new EventSource('https://api.zeno.fm/mounts/metadata/subscribe/' + mount);
      npES.onmessage = function (e) {
        try { var d = JSON.parse(e.data); if (d.mount === mount) npSet(d.streamTitle); } catch (x) { /* ignore */ }
      };
    } catch (e) { npES = null; }
  }
  function live(on) { $('p-live').hidden = !on; $('p-live').classList.toggle('pulse', on); }
  function hideErr() { $('p-err').hidden = true; }
  function showErr(t) { $('p-errtext').textContent = t; $('p-err').hidden = false; setMsg('Not playing'); live(false); S.playing = false; npSync(false); repStopped();
    $('u-play').setAttribute('href', '#i-play'); markActive(); mediaState(); }

  function isMixed(st) { return st.kind === 'custom' && location.protocol === 'https:' && /^http:/i.test(st.url); }
  var MIXED_MSG = 'This page is on https, but the stream address starts with http://. Browsers block that. Try the https:// version of the address.';

  function playerInfo(st) {
    $('p-name').textContent = st ? st.name : 'Pick a station';
    setLogo($('p-logo'), st);
  }
  /* Akashvani stations have up to two sources: [0] the app's list (first choice), [1] the website's link.
     A source that fails to start, or buffers for a while, hands over to the other one, and back again. */
  function sources(st) { return st.alt ? [st.url, st.alt] : [st.url]; }
  function srcUrl(st) { var l = sources(st); return l[S.src < l.length ? S.src : 0]; }
  function switchSource(failed) {
    var st = S.cur; if (!st || sources(st).length < 2) return false;
    if (failed) S.triedSrc[S.src] = true;
    var now = Date.now(), next = 1 - S.src;
    if (failed ? S.triedSrc[next] : now - S.switchedAt < SWITCH_GAP_MS) return false;
    S.switchedAt = now; S.src = next;
    playStation(st, true);
    setMsg(next === 0 ? 'Buffering. Switched to the app source…' : 'Buffering. Switched to the website source…');
    return true;
  }
  function playStation(st, keepSource) {
    if (!keepSource) { S.src = 0; S.triedSrc = {}; S.switchedAt = 0; }
    S.cur = st; store('last', st.id); playerInfo(st); hideErr(); mediaMeta(st); markActive();
    if (!st.stream || !srcUrl(st)) { engine.stop(); showErr('This station has no stream link on the Akashvani page.'); return; }
    if (isMixed(st)) { engine.stop(); showErr(MIXED_MSG); return; }
    engine.load(srcUrl(st));
  }
  function explain(st, kind, d) {
    if (st.kind === 'custom') {
      if (kind === 'hls' && (d.code === 0 || /manifestLoadError|levelLoadError/.test(d.details || '')))
        return 'The stream server did not allow the browser to read this HLS stream (CORS), or the address is wrong. Direct MP3/AAC streams do not have this limit.';
      if (kind === 'unsupported') return 'The browser cannot play this stream type. It needs MP3, AAC or HLS (.m3u8).';
      return 'The stream did not start. It may be offline, the address may be wrong, or the server may refuse browsers.';
    }
    return 'Station not responding.';
  }
  function diagnose(st, base) {
    if (st.kind === 'custom' || !st.url) return Promise.resolve(base);
    return fetch(srcUrl(st), { cache: 'no-store' }).then(function (r) {
      if (r.ok) return base;
      return r.text().then(function (t) {
        try { var j = JSON.parse(t); return base + ' ' + (j.error || ''); } catch (e) { return base; }
      });
    }).catch(function () { return base; });
  }
  function handleFail(kind, d) {
    var st = S.cur; if (!st) return;
    engine.stop(); repStopped();
    if (st.kind === 'akashvani' && switchSource(true)) return;
    var now = Date.now(), canAuto = st.kind === 'akashvani' && (!S.autoTried[st.id] || now - S.autoTried[st.id] > AUTO_GAP_MS);
    var done = function () {
      diagnose(st, explain(st, kind, d)).then(function (msg) { if (S.cur && S.cur.id === st.id) showErr(msg); });
    };
    if (!canAuto) return done();
    S.autoTried[st.id] = now; setMsg('Not responding. Checking for a new link…');
    api('POST', '/api/refresh?reason=playfail').then(function (r) {
      applyAir(r);
      var fresh = S.air.filter(function (x) { return x.id === st.id; })[0];
      if (!S.cur || S.cur.id !== st.id) return;
      if (fresh && fresh.url && fresh.url !== st.url) { S.cur = fresh; playStation(fresh); } else { done(); }
    }).catch(function () { done(); });
  }
  function togglePlay() {
    if (!S.cur) { var list = visible().filter(function (s) { return s.stream; }); if (list.length) playStation(list[0]); return; }
    if (S.playing || !audio.paused && audio.src) { engine.pause(); return; }
    if (audio.src && Date.now() - S.pausedAt < RESUME_RELOAD_MS) { audio.play().catch(function () { playStation(S.cur, true); }); }
    else playStation(S.cur, true);
  }
  function step(dir) {
    if (!S.cur) return;
    var grp = S.cur.kind === 'custom' ? 'my' : 'air';
    var list = (S.tab === grp ? visible() : group(grp)).filter(function (s) { return s.stream; });
    if (!list.some(function (s) { return s.id === S.cur.id; })) list = group(grp).filter(function (s) { return s.stream; });
    if (!list.length) return;
    var i = list.findIndex(function (s) { return s.id === S.cur.id; });
    playStation(list[(i + dir + list.length) % list.length]);
  }

  /* ---------- volume ---------- */
  var volSettable = (function () { var t = new Audio(); t.volume = 0.5; return t.volume === 0.5; })();
  function setVolume(v) {
    v = Math.max(0, Math.min(100, Math.round(v)));
    if (volSettable) audio.volume = v / 100;
    $('vol').value = v; $('vol').style.setProperty('--fill', v + '%');
    store('vol', v);
    if (v > 0 && audio.muted) setMuted(false);
  }
  function setMuted(m) {
    audio.muted = m; store('muted', m);
    $('u-mute').setAttribute('href', m || audio.volume === 0 ? '#i-mute' : '#i-vol');
    $('b-mute').setAttribute('aria-label', m ? 'Unmute' : 'Mute');
  }

  /* ---------- sleep timer ---------- */
  var sleepEnd = 0, sleepInt = null;
  function setSleep(min) {
    clearInterval(sleepInt); sleepInt = null; sleepEnd = 0; $('sleep-left').textContent = '';
    $('sleep-menu').hidden = true;
    if (!min) { toast('Sleep timer off'); return; }
    sleepEnd = Date.now() + min * 60000; toast('Sleep timer: ' + min + ' minutes');
    var tick = function () {
      var left = sleepEnd - Date.now();
      if (left <= 0) { clearInterval(sleepInt); sleepInt = null; $('sleep-left').textContent = ''; engine.pause(); setMsg('Sleep timer ended'); return; }
      $('sleep-left').textContent = Math.ceil(left / 60000) + 'm';
    };
    tick(); sleepInt = setInterval(tick, 1000);
  }

  /* ---------- media session (lock screen, notification, media keys) ---------- */
  function mediaMeta(st) {
    if (!('mediaSession' in navigator) || !window.MediaMetadata) return;
    var art = st.logo ? [{ src: st.logo, sizes: '512x512' }] : [{ src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png' }];
    navigator.mediaSession.metadata = new MediaMetadata({
      title: st.name, album: st.kind === 'custom' ? 'My Stations' : 'Akashvani',
      artist: S.np || (st.kind === 'custom' ? hostOf(st.url) : [st.state].concat(st.languages || []).join(' · ')), artwork: art });
  }
  function mediaState() { if ('mediaSession' in navigator) navigator.mediaSession.playbackState = S.playing ? 'playing' : (S.cur ? 'paused' : 'none'); }
  function initMediaSession() {
    if (!('mediaSession' in navigator)) return;
    var set = function (a, f) { try { navigator.mediaSession.setActionHandler(a, f); } catch (e) { /* not supported */ } };
    set('play', function () { if (!S.playing) togglePlay(); });
    set('pause', function () { engine.pause(); });
    set('stop', function () { engine.pause(); });
    set('previoustrack', function () { step(-1); });
    set('nexttrack', function () { step(1); });
  }

  /* ---------- My Stations editor, with Test ---------- */
  var editingId = null, tester = null, testAudio = null;
  function stopTest(msg) {
    if (tester) tester.stop();
    var b = $('e-test'); b.textContent = '▶ Test';
    if (msg !== undefined) { $('e-test-msg').textContent = msg; $('e-test-msg').className = 'test-msg'; }
  }
  function testResult(text, cls) { $('e-test-msg').textContent = text; $('e-test-msg').className = 'test-msg ' + (cls || ''); }
  function runTest() {
    if ($('e-test').textContent.indexOf('Stop') >= 0) { stopTest(''); return; }
    var url = $('e-url').value.trim();
    if (!/^https?:\/\/\S+$/i.test(url)) { testResult('Enter a stream address starting with http:// or https://', 'bad'); return; }
    var fake = { kind: 'custom', url: url };
    if (isMixed(fake)) { testResult(MIXED_MSG, 'bad'); return; }
    engine.pause();
    if (!tester) {
      testAudio = new Audio(); testAudio.preload = 'none';
      tester = new Engine(testAudio, {
        onState: function (s) {
          if (s === 'loading') testResult('Connecting…');
          else if (s === 'buffering') testResult('Buffering…');
          else if (s === 'playing') testResult('Works. You should hear it now.', 'ok');
          else if (s === 'blocked') testResult('Tap Test again to allow sound.', 'bad');
        },
        onFail: function (kind, d) { stopTest(); testResult(explain(fake, kind, d), 'bad'); }
      });
    }
    $('e-test').textContent = '■ Stop';
    tester.load(url);
  }
  function openEditor(st) {
    editingId = st ? st.id : null;
    $('edit-title').textContent = st ? 'Edit station' : 'Add station';
    $('e-name').value = st ? st.name : ''; $('e-url').value = st ? st.url : ''; $('e-logo').value = st ? (st.logo || '') : '';
    $('e-delete').hidden = !st; $('e-error').hidden = true; testResult('');
    $('e-test').textContent = '▶ Test';
    $('dlg-edit').showModal(); $('e-name').focus();
  }
  function closeEditor() { stopTest(''); $('dlg-edit').close(); }
  function saveEditor(ev) {
    ev.preventDefault();
    var body = { name: $('e-name').value, url: $('e-url').value, logo: $('e-logo').value };
    var req = editingId ? api('PUT', '/api/my/' + editingId, body) : api('POST', '/api/my', body);
    req.then(function (rec) {
      closeEditor(); toast(editingId ? 'Saved' : 'Station added');
      if (S.cur && S.cur.id === rec.id) { S.cur = Object.assign({}, S.cur, rec); playerInfo(S.cur); if (repTimer && S.playing) repPlaying(); }
      return loadMy();
    }).catch(function (e) { $('e-error').textContent = e.message; $('e-error').hidden = false; });
  }
  function deleteStation() {
    if (!editingId || !confirm('Delete this station?')) return;
    var id = editingId;
    api('DELETE', '/api/my/' + id).then(function () {
      closeEditor(); S.favs.delete(id); store('favs', Array.from(S.favs));
      if (S.cur && S.cur.id === id) { engine.stop(); repStopped(); S.cur = null; S.playing = false; npSync(false); playerInfo(null); setMsg('Nothing playing'); live(false); }
      toast('Deleted'); return loadMy();
    }).catch(function (e) { $('e-error').textContent = e.message; $('e-error').hidden = false; });
  }

  /* ---------- import / export ---------- */
  var pendingImport = null;
  function readImport(file) {
    if (!file) return;
    file.text().then(function (txt) {
      var data = JSON.parse(txt), rows = Array.isArray(data) ? data : data.stations;
      if (!Array.isArray(rows)) throw new Error('bad');
      pendingImport = data;
      $('import-info').textContent = 'The file holds ' + rows.length + ' station' + (rows.length === 1 ? '' : 's') +
        '. "Add" keeps your current stations and skips addresses you already have. "Replace" removes your current list first.';
      $('dlg-import').showModal();
    }).catch(function () { toast('That file is not a My Stations backup.'); });
    $('file-import').value = '';
  }
  function doImport(mode) {
    $('dlg-import').close();
    api('POST', '/api/my/import?mode=' + mode, pendingImport).then(function (r) {
      toast('Imported ' + r.added + ', skipped ' + r.skipped + '. Total ' + r.total + '.'); return loadMy();
    }).catch(function (e) { toast('Import failed: ' + e.message); });
    pendingImport = null;
  }

  /* ---------- refresh button ---------- */
  function refreshNow() {
    var b = $('btn-refresh'); b.classList.add('spin');
    api('POST', '/api/refresh').then(function (r) {
      applyAir(r);
      if (r.status === 'ok') toast('Updated: ' + r.count + ' stations');
      else if (r.status === 'busy') toast('A refresh is already running');
      else if (r.status === 'failed') toast('Could not update. Showing the last good list.');
    }).catch(function (e) {
      if (e.status === 429 && e.data) { applyAir(e.data); toast('Please wait ' + (e.data.retry_after || 30) + ' seconds.'); }
      else toast('Refresh failed: ' + e.message);
    }).then(function () { b.classList.remove('spin'); });
  }

  /* ---------- events ---------- */
  function setTab(t) { S.tab = t; store('tab', t); render(); }
  $('tab-air').addEventListener('click', function () { setTab('air'); });
  $('tab-my').addEventListener('click', function () { setTab('my'); });
  $('search').addEventListener('input', function (e) { S.f.q = e.target.value; render(); });
  $('f-state').addEventListener('change', function (e) { S.f.state = e.target.value; store('state', S.f.state); render(); });
  $('f-lang').addEventListener('change', function (e) { S.f.lang = e.target.value; store('lang', S.f.lang); render(); });
  $('chip-fav').addEventListener('click', function () { S.f.fav = !S.f.fav; store('favOnly', S.f.fav); render(); });
  $('btn-refresh').addEventListener('click', refreshNow);
  $('banner-refresh').addEventListener('click', refreshNow);
  $('btn-add').addEventListener('click', function () { openEditor(null); });
  $('btn-export').addEventListener('click', function () { window.location.href = '/api/my/export'; });
  $('btn-import').addEventListener('click', function () { $('file-import').click(); });
  $('file-import').addEventListener('change', function (e) { readImport(e.target.files[0]); });
  $('i-cancel').addEventListener('click', function () { $('dlg-import').close(); pendingImport = null; });
  $('i-merge').addEventListener('click', function () { doImport('merge'); });
  $('i-replace').addEventListener('click', function () { doImport('replace'); });
  $('e-test').addEventListener('click', runTest);
  $('e-cancel').addEventListener('click', closeEditor);
  $('e-delete').addEventListener('click', deleteStation);
  $('form-edit').addEventListener('submit', saveEditor);
  $('dlg-edit').addEventListener('cancel', function () { stopTest(''); });
  $('dlg-edit').addEventListener('close', function () { stopTest(''); });

  $('grid').addEventListener('click', function (e) {
    var c = e.target.closest('.card'); if (!c) return;
    var st = allStations().filter(function (s) { return s.id === c.dataset.id; })[0]; if (!st) return;
    var act = e.target.closest('[data-act]');
    if (act && act.dataset.act === 'fav') {
      if (S.favs.has(st.id)) S.favs.delete(st.id); else S.favs.add(st.id);
      store('favs', Array.from(S.favs)); render();
    } else if (act && act.dataset.act === 'edit') { openEditor(st); }
    else playStation(st);
  });
  $('grid').addEventListener('keydown', function (e) {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.classList.contains('card')) { e.preventDefault(); e.target.click(); }
  });

  $('b-play').addEventListener('click', togglePlay);
  $('b-prev').addEventListener('click', function () { step(-1); });
  $('b-next').addEventListener('click', function () { step(1); });
  $('b-mute').addEventListener('click', function () { setMuted(!audio.muted); });
  $('b-voldown').addEventListener('click', function () { setVolume(+$('vol').value - 10); });
  $('b-volup').addEventListener('click', function () { setVolume(+$('vol').value + 10); });
  $('vol').addEventListener('input', function (e) { setVolume(+e.target.value); });
  $('b-retry').addEventListener('click', function () { if (S.cur) playStation(S.cur); });
  $('b-sleep').addEventListener('click', function (e) { e.stopPropagation(); $('sleep-menu').hidden = !$('sleep-menu').hidden; });
  $('sleep-menu').addEventListener('click', function (e) { var m = e.target.dataset.min; if (m != null) setSleep(+m); });
  document.addEventListener('click', function (e) { if (!e.target.closest('#sleep-menu')) $('sleep-menu').hidden = true; });

  document.addEventListener('keydown', function (e) {
    var t = e.target.tagName;
    if (t === 'INPUT' && e.target.type !== 'range' || t === 'TEXTAREA' || t === 'SELECT' || e.ctrlKey || e.metaKey || e.altKey) return;
    if (document.querySelector('dialog[open]')) return;
    var k = e.key;
    if (k === ' ' && t !== 'BUTTON' && !e.target.classList.contains('card')) { e.preventDefault(); togglePlay(); }
    else if (k === 'm' || k === 'M') { setMuted(!audio.muted); }
    else if (k === 'ArrowUp' && t !== 'INPUT') { e.preventDefault(); setVolume(+$('vol').value + 10); }
    else if (k === 'ArrowDown' && t !== 'INPUT') { e.preventDefault(); setVolume(+$('vol').value - 10); }
    else if (k === 'ArrowLeft' && t !== 'INPUT') { step(-1); }
    else if (k === 'ArrowRight' && t !== 'INPUT') { step(1); }
  });
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && (!S.meta || Date.now() / 1000 - (S.meta.updated_at || 0) > 1800)) loadAir();
  });

  /* ---------- start ---------- */
  function restoreLast() {
    var id = load('last', null); if (!id) return;
    var st = allStations().filter(function (s) { return s.id === id; })[0];
    if (st && !S.cur) { S.cur = st; playerInfo(st); setMsg('Ready'); mediaMeta(st); markActive(); }
  }
  function boot() {
    setVolume(load('vol', 80)); setMuted(!!load('muted', false));
    if (!volSettable) $('vol-group').classList.add('hidden');   // iPhone: only the device buttons set volume
    initMediaSession();
    render();
    Promise.all([loadAir(), loadMy()]).then(function () {
      var last = load('last', null);
      if (last && String(last).indexOf('my-') === 0 && !load('tab', null)) S.tab = 'my';
      restoreLast(); render();
    });
    if ('serviceWorker' in navigator && (location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1')) {
      navigator.serviceWorker.register('/sw.js').catch(function () { /* optional */ });
    }
  }
  boot();
})();
