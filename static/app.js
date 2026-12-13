(() => {
  'use strict';

  const STORE = {history: 'faln99.listen-history.v1', queue: 'faln99.listen-queue.v1', volume: 'faln99.volume.v1', shuffle: 'faln99.shuffle.v1', repeat: 'faln99.repeat.v1'};
  const readStore = (key, fallback) => { try { const value = localStorage.getItem(key); return value === null ? fallback : JSON.parse(value); } catch (_) { return fallback; } };
  const writeStore = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) {} };

  const state = {
    site: {}, tracks: [], releases: [], collections: [], queue: [], genre: 'all', search: '', selectedMood: '', currentId: null,
    audioContext: null, gain: null, decoded: new Map(), source: null,
    playing: false, offset: 0, startedAt: 0, duration: 0, raf: 0,
    loadingId: null, toastTimer: 0, playRequest: 0,
    listenedSeconds: 0, lastListenTickAt: 0, analyticsReported: false, completionReported: false,
    history: Array.isArray(readStore(STORE.history, [])) ? readStore(STORE.history, []) : [],
    shuffle: Boolean(readStore(STORE.shuffle, false)),
    repeat: ['off', 'all', 'one'].includes(readStore(STORE.repeat, 'off')) ? readStore(STORE.repeat, 'off') : 'off',
    drawer: ''
  };

  const el = (id) => document.getElementById(id);
  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const formatTime = (seconds) => {
    if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
    return `${Math.floor(seconds / 60)}:${Math.floor(seconds % 60).toString().padStart(2, '0')}`;
  };
  const currentTrack = () => state.tracks.find(track => track.id === state.currentId) || null;

  function sendAnalytics(event, payload = {}) {
    // Fire-and-forget: analytics must never be awaited by the audio/player path.
    try {
      fetch('/api/analytics/event', {
        method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({event, ...payload})
      }).catch(() => {});
    } catch (_) {}
  }

  function trackPageAnalytics() {
    const mode = document.body.dataset.pageMode || 'home';
    const slug = document.body.dataset.pageSlug || '';
    if (mode === 'track' && slug) sendAnalytics('track_view', {track_id: slug});
    else if (mode === 'release' && slug) sendAnalytics('release_view', {slug});
    else if (mode === 'collection' && slug) sendAnalytics('collection_view', {slug});
  }

  function accumulateListenProgress() {
    if (!state.playing || !state.audioContext) return;
    const now = state.audioContext.currentTime;
    if (state.lastListenTickAt > 0) state.listenedSeconds += Math.max(0, now - state.lastListenTickAt);
    state.lastListenTickAt = now;
    const threshold = Math.min(30, Math.max(3, state.duration * 0.5));
    if (!state.analyticsReported && state.currentId && state.listenedSeconds >= threshold) {
      state.analyticsReported = true;
      sendAnalytics('qualified_play', {track_id: state.currentId});
    }
  }

  function reportCompletionIfQualified() {
    if (state.completionReported || !state.currentId || !state.duration) return;
    if (state.listenedSeconds >= state.duration * 0.9) {
      state.completionReported = true;
      sendAnalytics('completed', {track_id: state.currentId});
    }
  }

  function showToast(message) {
    const toast = el('toast');
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.remove('show'), 3400);
  }

  function getAudioContext() {
    if (!state.audioContext) {
      const AudioContextClass = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextClass) throw new Error('Browser ini belum mendukung pemutar audio modern. Coba gunakan Chrome atau Edge terbaru.');
      state.audioContext = new AudioContextClass();
      state.gain = state.audioContext.createGain();
      const savedVolume = Number(readStore(STORE.volume, 0.8));
      state.gain.gain.value = Number.isFinite(savedVolume) ? Math.max(0, Math.min(1, savedVolume)) : 0.8;
      state.gain.connect(state.audioContext.destination);
      const volume = el('volume-bar');
      if (volume) volume.value = String(state.gain.gain.value);
    }
    return state.audioContext;
  }

  function setPlayerStatus(message, loading = false) {
    const node = el('player-status');
    if (node) { node.textContent = message; node.classList.toggle('loading', loading); }
  }

  async function fetchJson(url, options = {}) {
    const response = await fetch(url, {credentials: 'same-origin', ...options});
    if (!response.ok) {
      let message = `Permintaan gagal (${response.status}).`;
      try { const data = await response.json(); if (data.error) message = data.error; } catch (_) {}
      throw new Error(message);
    }
    return response.json();
  }

  function bytesFromBase64(value) {
    const raw = atob(value);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  async function loadAndDecode(track) {
    if (state.decoded.has(track.id)) return state.decoded.get(track.id);
    if (!window.crypto || !crypto.subtle) throw new Error('Pemutaran aman membutuhkan koneksi HTTPS (atau localhost saat pengujian).');

    state.loadingId = track.id;
    setPlayerStatus('LOADING', true);
    const playback = await fetchJson(`/api/playback/${encodeURIComponent(track.id)}`, {method: 'POST', headers: {'Content-Type':'application/json'}});
    const keyData = await fetchJson(`/api/playback/${encodeURIComponent(playback.token)}/key`);
    const key = await crypto.subtle.importKey('raw', bytesFromBase64(keyData.key), {name: 'AES-GCM'}, false, ['decrypt']);
    const parts = new Array(playback.chunks);
    let loaded = 0;
    const concurrency = 4;

    for (let start = 0; start < playback.chunks; start += concurrency) {
      const batch = [];
      for (let index = start; index < Math.min(start + concurrency, playback.chunks); index++) {
        batch.push((async () => {
          const response = await fetch(`/api/playback/${encodeURIComponent(playback.token)}/chunk/${index}`, {credentials: 'same-origin', cache: 'no-store'});
          if (!response.ok) {
            let msg = 'Data audio tidak dapat dimuat.';
            try { const data = await response.json(); if (data.error) msg = data.error; } catch (_) {}
            throw new Error(msg);
          }
          const encrypted = new Uint8Array(await response.arrayBuffer());
          if (encrypted.length < 29) throw new Error('Data audio tidak lengkap.');
          const nonce = encrypted.slice(0, 12);
          const ciphertext = encrypted.slice(12);
          const aad = new TextEncoder().encode(`${track.id}:${index}`);
          parts[index] = new Uint8Array(await crypto.subtle.decrypt({name: 'AES-GCM', iv: nonce, additionalData: aad, tagLength: 128}, key, ciphertext));
          loaded++;
          setPlayerStatus(`LOADING ${Math.round((loaded / playback.chunks) * 100)}%`, true);
        })());
      }
      await Promise.all(batch);
    }

    const totalLength = parts.reduce((sum, part) => sum + part.length, 0);
    const audioBytes = new Uint8Array(totalLength);
    let position = 0;
    for (const part of parts) { audioBytes.set(part, position); position += part.length; }
    const audioBuffer = await getAudioContext().decodeAudioData(audioBytes.buffer.slice(0));
    state.decoded.set(track.id, audioBuffer);
    state.loadingId = null;
    setPlayerStatus('READY');
    return audioBuffer;
  }

  function paintPlayer(track) {
    const title = el('player-title');
    const artist = el('player-artist');
    if (title) title.textContent = track ? track.title : 'Belum ada lagu diputar';
    if (artist) artist.textContent = track ? `${track.artist}${track.album ? ' · ' + track.album : ''}` : 'Pilih lagu dari Music Archive';
    const cover = el('player-cover');
    if (cover) cover.innerHTML = track && track.cover ? `<img src="${escapeHtml(track.cover)}" alt="">` : '<span>F/99</span>';
    const play = el('play-button');
    if (play) play.disabled = !track;
    document.querySelectorAll('.track-row').forEach(row => row.classList.toggle('is-playing', row.dataset.id === state.currentId));
    updatePlayButton();
    updateModeButtons();
    updateUtilityCounts();
  }

  function updatePlayButton() {
    const button = el('play-button');
    if (!button) return;
    button.textContent = state.playing ? 'Ⅱ' : '▶';
    button.setAttribute('aria-label', state.playing ? 'Jeda' : 'Putar');
  }

  function updateModeButtons() {
    const shuffle = el('shuffle-button');
    const repeat = el('repeat-button');
    if (shuffle) { shuffle.classList.toggle('active', state.shuffle); shuffle.setAttribute('aria-pressed', String(state.shuffle)); shuffle.title = state.shuffle ? 'Matikan acak' : 'Putar acak'; }
    if (repeat) {
      repeat.classList.toggle('active', state.repeat !== 'off');
      repeat.dataset.mode = state.repeat;
      repeat.setAttribute('aria-pressed', String(state.repeat !== 'off'));
      repeat.title = state.repeat === 'one' ? 'Ulangi lagu ini' : state.repeat === 'all' ? 'Ulangi antrean' : 'Ulangi: mati';
      repeat.textContent = state.repeat === 'one' ? '↻¹' : '↻';
    }
  }

  function updateUtilityCounts() {
    const queueButton = el('queue-button');
    const historyButton = el('history-button');
    const queueCount = el('queue-count');
    const historyCount = el('history-count');
    if (queueCount) queueCount.textContent = String(state.queue.length);
    if (historyCount) historyCount.textContent = String(state.history.length);
    if (queueButton) queueButton.setAttribute('aria-label', `Antrean, ${state.queue.length} lagu`);
    if (historyButton) historyButton.setAttribute('aria-label', `Riwayat dengar, ${state.history.length} lagu`);
  }

  function stopSource() {
    if (state.source) {
      try { state.source.onended = null; state.source.stop(); } catch (_) {}
      try { state.source.disconnect(); } catch (_) {}
      state.source = null;
    }
    cancelAnimationFrame(state.raf);
  }

  function currentPosition() {
    if (state.playing && state.audioContext) return Math.min(state.duration, state.offset + (state.audioContext.currentTime - state.startedAt));
    return Math.min(state.duration, state.offset);
  }

  function updateTimeline() {
    if (state.playing) accumulateListenProgress();
    const position = currentPosition();
    const current = el('current-time');
    const duration = el('duration-time');
    const seek = el('seek-bar');
    if (current) current.textContent = formatTime(position);
    if (duration) duration.textContent = formatTime(state.duration);
    if (seek) { seek.value = state.duration ? Math.round((position / state.duration) * 1000) : 0; seek.disabled = !state.duration; }
    if (state.playing) state.raf = requestAnimationFrame(updateTimeline);
  }

  function recordListen(trackId) {
    state.history = [trackId, ...state.history.filter(id => id !== trackId)].slice(0, 30);
    writeStore(STORE.history, state.history);
    updateUtilityCounts();
    renderDrawerIfOpen();
  }

  function startSource(offset = 0) {
    const buffer = state.decoded.get(state.currentId);
    if (!buffer) return;
    const context = getAudioContext();
    stopSource();
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(state.gain);
    state.source = source;
    state.offset = Math.max(0, Math.min(offset, buffer.duration));
    state.duration = buffer.duration;
    state.startedAt = context.currentTime;
    state.lastListenTickAt = context.currentTime;
    state.playing = true;
    source.onended = () => {
      if (state.source !== source) return;
      accumulateListenProgress();
      reportCompletionIfQualified();
      state.lastListenTickAt = 0;
      state.source = null;
      state.playing = false;
      state.offset = 0;
      updatePlayButton();
      updateTimeline();
      handleTrackEnded();
    };
    source.start(0, state.offset);
    updatePlayButton();
    updateTimeline();
    paintPlayer(currentTrack());
    setPlayerStatus('PLAYING');
  }

  function pausePlayback() {
    if (!state.playing) return;
    accumulateListenProgress();
    state.offset = currentPosition();
    stopSource();
    state.playing = false;
    state.lastListenTickAt = 0;
    updatePlayButton();
    updateTimeline();
    setPlayerStatus('PAUSED');
  }

  async function playTrack(trackId, options = {}) {
    const track = state.tracks.find(item => item.id === trackId);
    if (!track) return;
    if (state.loadingId === trackId) return;
    if (!state.queue.includes(trackId)) { state.queue.unshift(trackId); writeStore(STORE.queue, state.queue); updateUtilityCounts(); }
    const playRequest = ++state.playRequest;
    try {
      const context = getAudioContext();
      await context.resume();
      if (!options.restart && state.currentId === trackId && state.playing) { pausePlayback(); return; }
      const changed = state.currentId !== trackId;
      if (changed) {
        pausePlayback();
        stopSource();
        state.currentId = trackId;
        state.offset = 0;
        state.duration = 0;
        state.listenedSeconds = 0;
        state.lastListenTickAt = 0;
        state.analyticsReported = false;
        state.completionReported = false;
        paintPlayer(track);
      } else if (options.restart || (state.duration > 0 && state.offset >= state.duration - 0.05)) {
        // Allow a finished track to be replayed from the beginning.
        state.offset = 0;
        state.listenedSeconds = 0;
        state.lastListenTickAt = 0;
        state.analyticsReported = false;
        state.completionReported = false;
      }
      const buffer = await loadAndDecode(track);
      if (playRequest !== state.playRequest || state.currentId !== trackId) return;
      state.duration = buffer.duration;
      startSource(options.restart ? 0 : state.offset);
      paintPlayer(track);
      if (changed || options.recordAgain) recordListen(trackId);
    } catch (error) {
      state.loadingId = null;
      setPlayerStatus('ERROR');
      showToast(error.message || 'Terjadi kesalahan saat memutar lagu.');
    }
  }

  function setQueue(trackIds, persist = true) {
    const valid = new Set(state.tracks.map(track => track.id));
    const seen = new Set();
    state.queue = (trackIds || []).filter(id => valid.has(id) && !seen.has(id) && seen.add(id));
    if (state.currentId && valid.has(state.currentId) && !state.queue.includes(state.currentId)) state.queue.unshift(state.currentId);
    if (persist) writeStore(STORE.queue, state.queue);
    updateUtilityCounts();
    renderDrawerIfOpen();
  }

  function enqueueTrack(trackId) {
    if (!state.tracks.some(track => track.id === trackId)) return;
    if (!state.queue.includes(trackId)) {
      state.queue.push(trackId);
      writeStore(STORE.queue, state.queue);
      updateUtilityCounts();
      renderDrawerIfOpen();
      showToast(`Ditambahkan ke antrean: ${state.tracks.find(track => track.id === trackId).title}`);
    } else showToast('Lagu sudah ada di antrean.');
  }

  function chooseNextTrack() {
    const queue = state.queue.filter(id => state.tracks.some(track => track.id === id));
    if (!queue.length) return null;
    if (state.shuffle) {
      const choices = queue.filter(id => id !== state.currentId);
      if (choices.length) return choices[Math.floor(Math.random() * choices.length)];
      return state.repeat === 'all' ? state.currentId : null;
    }
    const index = queue.indexOf(state.currentId);
    if (index >= 0 && index < queue.length - 1) return queue[index + 1];
    if (state.repeat === 'all') return queue[0];
    return null;
  }

  function nextTrack(manual = true) {
    const nextId = chooseNextTrack();
    if (nextId) { playTrack(nextId); return true; }
    if (manual) showToast('Tidak ada lagu berikutnya dalam antrean.');
    return false;
  }

  function previousTrack() {
    if (state.currentId && currentPosition() > 4) { playTrack(state.currentId, {restart: true}); return; }
    const previousId = state.history.find((id, index) => index > 0 && id !== state.currentId && state.tracks.some(track => track.id === id));
    if (previousId) { playTrack(previousId); return; }
    const index = state.queue.indexOf(state.currentId);
    if (index > 0) playTrack(state.queue[index - 1]);
    else if (state.currentId) playTrack(state.currentId, {restart: true});
  }

  function handleTrackEnded() {
    if (state.repeat === 'one' && state.currentId) { state.listenedSeconds = 0; state.analyticsReported = false; state.completionReported = false; startSource(0); return; }
    setPlayerStatus('ENDED');
    if (!nextTrack(false)) {
      state.playing = false;
      state.offset = state.duration;
      updatePlayButton();
      updateTimeline();
    }
  }

  function visibleTracks() {
    return state.tracks.filter(track => {
      const genreMatch = state.genre === 'all' || track.genre === state.genre;
      const query = state.search.toLocaleLowerCase('id');
      const release = state.releases.find(item => item.id === track.release_id);
      const searchable = [track.title, track.artist, track.album, track.genre, track.year,
        track.description, track.story, track.credits, ...(track.themes || []), ...(track.moods || []),
        release?.title, release?.theme].filter(Boolean).join(' ').toLocaleLowerCase('id');
      return genreMatch && (!query || searchable.includes(query));
    });
  }

  function updateSearchSummary(resultCount) {
    const summary = el('search-context');
    const clear = el('search-clear');
    if (clear) clear.hidden = !state.search;
    if (!summary) return;
    summary.textContent = state.search
      ? `${resultCount} hasil ditemukan untuk “${state.search}” di seluruh arsip FALN99.`
      : 'Pencarian mencakup judul, artist, rilisan, genre, mood, tema, deskripsi, dan cerita lagu.';
  }

  function renderTracks(trackItems = visibleTracks(), options = {}) {
    const tracks = trackItems;
    if (options.updateQueue === true) setQueue(tracks.map(track => track.id));
    const count = el('track-count');
    if (count) count.textContent = String(state.tracks.length).padStart(2, '0');
    const list = el(options.containerId || 'track-list');
    if (!list) return;
    if (!tracks.length) {
      list.innerHTML = `<div class="empty-state"><div class="empty-mark">◈</div><h3>${state.tracks.length ? 'Belum ada lagu dalam bagian ini.' : 'Arsip FALN99 masih kosong.'}</h3><p>${state.tracks.length ? 'Coba tema atau genre lain.' : 'Tambahkan lagu melalui Owner Control Panel.'}</p></div>`;
      return;
    }
    list.innerHTML = tracks.map((track, index) => `
      <article class="track-row ${state.currentId === track.id ? 'is-playing' : ''}" data-id="${escapeHtml(track.id)}">
        <span class="track-number">${String(track.track_number || index + 1).padStart(2, '0')}</span>
        <div class="track-cover">${track.cover ? `<img src="${escapeHtml(track.cover)}" alt="Artwork ${escapeHtml(track.title)}" loading="lazy">` : '◈'}</div>
        <div class="track-main"><a class="track-title track-title-link" href="/track/${encodeURIComponent(track.id)}">${escapeHtml(track.title)}</a><div class="track-subtitle">${escapeHtml(track.artist)}${track.year ? ' · ' + escapeHtml(track.year) : ''}${track.recommendation_reason ? ` <span class="track-reason">· ${escapeHtml(track.recommendation_reason)}</span>` : ''}</div></div>
        <div class="track-album">${escapeHtml(track.album)}</div>
        <span class="track-genre">${escapeHtml(track.genre)}</span>
        <div class="track-actions"><button class="track-queue" data-enqueue="${escapeHtml(track.id)}" aria-label="Tambahkan ${escapeHtml(track.title)} ke antrean" title="Tambahkan ke antrean">＋</button><button class="track-play" data-play="${escapeHtml(track.id)}" aria-label="Putar ${escapeHtml(track.title)}">${state.currentId === track.id && state.playing ? 'Ⅱ' : '▶'}</button></div>
      </article>`).join('');
  }

  function renderFeatured() {
    const section = el('featured-section');
    const grid = el('featured-tracks');
    if (!section || !grid) return;
    const featured = state.tracks.filter(track => track.featured);
    section.hidden = featured.length === 0;
    if (!featured.length) { grid.innerHTML = ''; return; }
    grid.innerHTML = featured.slice(0, 6).map((track, index) => `
      <article class="featured-card">
        <a class="featured-art" href="/track/${encodeURIComponent(track.id)}"><img src="${escapeHtml(track.cover)}" alt="Artwork ${escapeHtml(track.title)}" loading="lazy"><span>FEATURED Nº ${String(index + 1).padStart(2, '0')}</span></a>
        <div class="featured-copy"><span>${escapeHtml(track.genre)}${track.year ? ' · ' + escapeHtml(track.year) : ''}</span><a href="/track/${encodeURIComponent(track.id)}"><strong>${escapeHtml(track.title)}</strong></a><div class="featured-actions"><button class="featured-play" data-play="${escapeHtml(track.id)}">▶ Dengarkan</button><button class="featured-add" data-enqueue="${escapeHtml(track.id)}" aria-label="Tambahkan ke antrean">＋ Antrean</button></div></div>
      </article>`).join('');
  }

  const MOOD_DESCRIPTIONS = {
    fear: 'Ancaman yang terasa dekat, bahkan ketika sumbernya belum terlihat.',
    dread: 'Kegelisahan yang tumbuh sebelum sesuatu benar-benar terjadi.',
    despair: 'Saat harapan terasa semakin jauh dan ruang gerak menyempit.',
    melancholy: 'Kesedihan yang menetap, sunyi, dan sulit diberi nama.',
    anger: 'Tekanan, amarah, benturan, dan dorongan untuk melawan.',
    obsession: 'Pikiran yang mengikat dan terus kembali tanpa diminta.',
    isolation: 'Kesendirian di tengah keramaian atau jarak dari dunia.',
    anxiety: 'Kecemasan dan tekanan yang tidak kunjung mereda.',
    grief: 'Kehilangan dan jejak yang masih tertinggal setelahnya.',
    defiance: 'Perlawanan terhadap keadaan, kuasa, atau diri sendiri.',
    unease: 'Rasa tidak nyaman yang perlahan membayangi kesadaran.',
    'inner conflict': 'Pertarungan yang berlangsung di dalam diri manusia.'
  };

  function renderRecentlyAdded() {
    const node = el('recent-tracks');
    if (!node) return;
    const recent = [...state.tracks].sort((a, b) => Number(b.added_at || 0) - Number(a.added_at || 0) || a.title.localeCompare(b.title)).slice(0, 5);
    renderDiscoveryTracks(node, recent, 'Belum ada lagu di arsip.');
  }

  function renderHiddenGems() {
    const section = el('hidden-gems');
    const node = el('hidden-gem-tracks');
    if (!section || !node) return;
    const gems = state.tracks.filter(track => track.hidden_gem).sort((a, b) => a.title.localeCompare(b.title)).slice(0, 5);
    section.hidden = gems.length === 0;
    if (gems.length) renderDiscoveryTracks(node, gems, '');
  }

  function renderDiscoveryTracks(node, tracks, emptyMessage) {
    if (!tracks.length) {
      node.innerHTML = `<div class="discovery-empty"><span>F/99</span><p>${escapeHtml(emptyMessage)}</p></div>`;
      return;
    }
    node.innerHTML = tracks.map((track, index) => `
      <article class="discovery-track">
        <span class="discovery-number">${String(index + 1).padStart(2, '0')}</span>
        <a class="discovery-cover" href="/track/${encodeURIComponent(track.id)}"><img src="${escapeHtml(track.cover)}" alt="Artwork ${escapeHtml(track.title)}" loading="lazy"></a>
        <div class="discovery-copy"><a href="/track/${encodeURIComponent(track.id)}"><strong>${escapeHtml(track.title)}</strong></a><small>${escapeHtml(track.genre)}${track.moods?.length ? ' · ' + escapeHtml(track.moods.slice(0, 2).join(' / ')) : ''}</small></div>
        <div class="discovery-actions"><button type="button" data-enqueue="${escapeHtml(track.id)}" aria-label="Tambahkan ${escapeHtml(track.title)} ke antrean">＋</button><button type="button" data-play="${escapeHtml(track.id)}" aria-label="Putar ${escapeHtml(track.title)}">▶</button></div>
      </article>`).join('');
  }

  function moodMatches(track, mood) {
    return (track.moods || []).some(value => String(value).toLocaleLowerCase('id') === String(mood).toLocaleLowerCase('id'));
  }

  function getMoodJourney(mood) {
    const matches = state.tracks.filter(track => moodMatches(track, mood));
    if (matches.length < 2) return matches;
    const remaining = [...matches];
    const firstIndex = remaining.findIndex(track => track.featured);
    const journey = [remaining.splice(firstIndex >= 0 ? firstIndex : 0, 1)[0]];
    while (remaining.length) {
      const previous = journey[journey.length - 1];
      remaining.sort((a, b) => {
        const score = (track) => {
          const sharedThemes = (track.themes || []).filter(theme => (previous.themes || []).some(value => value.toLowerCase() === theme.toLowerCase())).length;
          const sharedMoods = (track.moods || []).filter(value => (previous.moods || []).some(m => m.toLowerCase() === value.toLowerCase())).length;
          const sameRelease = previous.release_id && previous.release_id === track.release_id ? 1 : 0;
          const sameGenrePenalty = previous.genre.toLowerCase() === track.genre.toLowerCase() ? 0.4 : 0;
          return sharedThemes * 3 + sharedMoods * 2 + sameRelease - sameGenrePenalty;
        };
        return score(b) - score(a) || Number(a.added_at || 0) - Number(b.added_at || 0) || a.title.localeCompare(b.title);
      });
      journey.push(remaining.shift());
    }
    return journey;
  }

  function renderMoodExplorer() {
    const grid = el('mood-grid');
    if (!grid) return;
    const counts = new Map();
    state.tracks.forEach(track => (track.moods || []).forEach(mood => {
      const clean = String(mood).trim();
      if (!clean) return;
      const key = clean.toLocaleLowerCase('id');
      if (!counts.has(key)) counts.set(key, {label: clean, count: 0});
      counts.get(key).count++;
    }));
    const moods = [...counts.values()].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    if (!moods.length) {
      grid.innerHTML = '<div class="collection-placeholder"><span>F/99 — MOOD ARCHIVE</span><p>Belum ada mood yang ditandai. Tambahkan suasana seperti Dread, Isolation, Melancholy, atau Inner Conflict melalui Owner Control Panel.</p></div>';
      const journey = el('mood-journey');
      if (journey) journey.hidden = true;
      state.selectedMood = '';
      return;
    }
    grid.innerHTML = moods.map((item, index) => {
      const description = MOOD_DESCRIPTIONS[item.label.toLowerCase()] || 'Masuki suasana ini melalui lagu-lagu yang telah dikurasi dari arsip FALN99.';
      const selected = state.selectedMood.toLowerCase() === item.label.toLowerCase();
      return `<button type="button" class="mood-card ${selected ? 'selected' : ''}" data-mood="${escapeHtml(item.label)}" aria-pressed="${selected}">
        <span class="mood-card-index">MOOD Nº ${String(index + 1).padStart(2, '0')}</span><strong>${escapeHtml(item.label)}</strong><p>${escapeHtml(description)}</p><span class="mood-card-foot"><b>${item.count} ${item.count === 1 ? 'TRACK' : 'TRACKS'}</b><i>EXPLORE ↗</i></span>
      </button>`;
    }).join('');
    if (state.selectedMood && counts.has(state.selectedMood.toLowerCase())) renderMoodJourney(state.selectedMood);
  }

  function renderMoodJourney(mood) {
    const section = el('mood-journey');
    const button = el('start-mood-journey');
    if (!section || !button) return;
    const tracks = getMoodJourney(mood);
    state.selectedMood = mood;
    section.hidden = tracks.length === 0;
    setDetailText('mood-journey-title', `Through ${mood.toLowerCase()}.`);
    setDetailText('mood-journey-description', `${tracks.length} lagu dengan suasana “${mood}”. Urutan mengutamakan kedekatan tema dan memberi ruang bagi warna genre yang berbeda.`);
    button.dataset.startMood = mood;
    button.disabled = tracks.length === 0;
    renderTracks(tracks.map(track => ({...track, recommendation_reason: `MOOD JOURNEY · ${mood.toUpperCase()}`})), {containerId: 'mood-journey-track-list'});
    document.querySelectorAll('[data-mood]').forEach(card => {
      const active = card.dataset.mood.toLowerCase() === mood.toLowerCase();
      card.classList.toggle('selected', active);
      card.setAttribute('aria-pressed', String(active));
    });
  }

  function startMoodJourney(mood) {
    const tracks = getMoodJourney(mood);
    if (!tracks.length) { showToast('Belum ada lagu untuk mood ini.'); return; }
    state.queue = tracks.map(track => track.id);
    writeStore(STORE.queue, state.queue);
    updateUtilityCounts();
    renderDrawerIfOpen();
    playTrack(tracks[0].id);
    showToast(`Listening journey dimulai: ${mood}.`);
  }

  function renderReleases() {
    const grid = el('release-grid');
    if (!grid) return;
    if (!state.releases.length) {
      grid.innerHTML = `<div class="empty-state compact-empty"><div class="empty-mark">F/99</div><h3>Belum ada rilisan.</h3><p>Tambahkan lagu dan metadata melalui Owner Control Panel untuk membangun diskografi.</p></div>`;
      return;
    }
    const typeLabel = {album:'ALBUM', ep:'EP', single:'SINGLE', compilation:'COMPILATION'};
    grid.innerHTML = state.releases.map((release, index) => `
      <a class="release-card ${release.type === 'album' ? 'release-card-featured' : ''}" href="${escapeHtml(release.href)}">
        <div class="release-card-art"><img src="${escapeHtml(release.cover)}" alt="Artwork ${escapeHtml(release.title)}" loading="lazy"><span class="release-open">↗</span><span class="release-index">${String(index + 1).padStart(2, '0')}</span></div>
        <div class="release-card-copy"><div class="release-card-meta"><span>${typeLabel[release.type] || 'RELEASE'}</span><span>${escapeHtml(release.year || 'FALN99')}</span></div><h3>${escapeHtml(release.title)}</h3><p>${release.track_count} ${release.track_count === 1 ? 'track' : 'tracks'}${release.genres?.length ? ' · ' + escapeHtml(release.genres.slice(0, 2).join(' / ')) : ''}</p></div>
      </a>`).join('');
  }

  function renderCollections() {
    const grid = el('collection-grid');
    if (!grid) return;
    if (!state.collections.length) {
      grid.innerHTML = `<div class="collection-placeholder"><span>F/99 — THEMATIC COLLECTIONS</span><p>Koleksi tematik akan muncul di sini saat dikurasi melalui Owner Control Panel. Tema dapat menghubungkan karya lintas genre.</p></div>`;
      return;
    }
    grid.innerHTML = state.collections.map((collection, index) => `
      <a class="collection-card" href="${escapeHtml(collection.href)}">
        <img class="collection-card-backdrop" src="${escapeHtml(collection.cover)}" alt="" loading="lazy">
        <div class="collection-card-top"><span>COLLECTION Nº ${String(index + 1).padStart(2, '0')}</span><span>↗</span></div>
        <div class="collection-card-copy"><span>${escapeHtml(collection.theme)}</span><h3>${escapeHtml(collection.title)}</h3><p>${escapeHtml(collection.description || 'A selection from the FALN99 archive.')} </p><small>${collection.track_count} TRACKS</small></div>
      </a>`).join('');
  }

  function setDetailText(id, value) { const node = el(id); if (node) node.textContent = value || ''; }

  function getRecommendations(track, limit = 6) {
    const themes = new Set((track.themes || []).map(value => String(value).toLowerCase()));
    const moods = new Set((track.moods || []).map(value => String(value).toLowerCase()));
    return state.tracks.filter(item => item.id !== track.id).map(item => {
      const sharedThemes = (item.themes || []).filter(theme => themes.has(String(theme).toLowerCase()));
      const sharedMoods = (item.moods || []).filter(mood => moods.has(String(mood).toLowerCase()));
      const sameRelease = Boolean(track.release_id && item.release_id === track.release_id);
      const sameGenre = Boolean(track.genre && item.genre.toLowerCase() === track.genre.toLowerCase());
      const score = sharedMoods.length * 8 + sharedThemes.length * 6 + (sameRelease ? 3 : 0) + (sameGenre ? 2 : 0);
      const reason = sharedMoods.length ? `SUASANA SERUPA · ${sharedMoods.slice(0, 2).join(' / ')}` : sharedThemes.length ? `TEMA SERUPA · ${sharedThemes.slice(0, 2).join(' / ')}` : sameRelease ? 'SATU RILISAN' : 'WARNA SUARA SERUPA';
      return {...item, recommendation_score: score, recommendation_reason: reason};
    }).filter(item => item.recommendation_score > 0).sort((a, b) => b.recommendation_score - a.recommendation_score || a.title.localeCompare(b.title)).slice(0, limit);
  }

  function startRelatedJourney(trackId) {
    const track = state.tracks.find(item => item.id === trackId);
    if (!track) return;
    const related = getRecommendations(track, 10);
    const journeyIds = [track.id, ...related.map(item => item.id)];
    state.queue = journeyIds;
    writeStore(STORE.queue, state.queue);
    updateUtilityCounts();
    renderDrawerIfOpen();
    playTrack(track.id);
    showToast(`Related listening journey dimulai dari ${track.title}.`);
  }

  function renderDetailPage() {
    const mode = document.body.dataset.pageMode || 'home';
    const slug = document.body.dataset.pageSlug || '';
    const image = el('detail-cover');
    const meta = el('detail-meta');
    const play = el('detail-play');
    const story = el('detail-story');
    const journeyButton = el('detail-journey-start');
    if (journeyButton) { journeyButton.hidden = true; journeyButton.dataset.trackJourney = ''; }
    let items = [];

    if (mode === 'release') {
      const release = state.releases.find(item => item.slug === slug);
      if (!release) { setDetailText('detail-title', 'Rilisan tidak ditemukan'); setDetailText('detail-description', 'Rilisan ini belum tersedia di arsip FALN99.'); renderTracks([]); return; }
      document.title = `${release.title} — FALN99`;
      setDetailText('detail-eyebrow', `${release.type.toUpperCase()} / FALN99 DISCOGRAPHY`);
      setDetailText('detail-title', release.title);
      setDetailText('detail-description', release.description || 'Sebuah rilisan dari arsip musik FALN99. Dengarkan melalui pemutar resmi di halaman ini.');
      if (image) { image.src = release.cover; image.alt = `Artwork ${release.title}`; }
      if (meta) meta.innerHTML = [release.type.toUpperCase(), release.year, release.theme, `${release.track_count} TRACKS`, ...(release.genres || [])].filter(Boolean).map(value => `<span>${escapeHtml(value)}</span>`).join('');
      items = state.tracks.filter(track => release.tracks.includes(track.id));
      if (play && items.length) { play.hidden = false; play.dataset.play = items[0].id; }
      setDetailText('detail-track-kicker', 'THE TRACKLIST');
      setDetailText('detail-track-heading', 'Inside this release.');
      setQueue(items.map(track => track.id));
      renderTracks(items, {updateQueue: false});
      if (story) story.hidden = true;
      return;
    }

    if (mode === 'track') {
      const track = state.tracks.find(item => item.id === slug);
      if (!track) { setDetailText('detail-title', 'Lagu tidak ditemukan'); setDetailText('detail-description', 'Lagu ini belum tersedia di arsip FALN99.'); renderTracks([]); return; }
      document.title = `${track.title} — FALN99`;
      setDetailText('detail-eyebrow', `TRACK / ${track.genre.toUpperCase()}`);
      setDetailText('detail-title', track.title);
      setDetailText('detail-description', track.description || 'Sebuah karya dari arsip musik FALN99.');
      if (image) { image.src = track.cover; image.alt = `Artwork ${track.title}`; }
      if (meta) meta.innerHTML = [track.genre, track.year, track.album].filter(Boolean).map(value => `<span>${escapeHtml(value)}</span>`).join('');
      if (play) { play.hidden = false; play.dataset.play = track.id; }
      if (story) {
        story.hidden = !(track.story || track.themes?.length || track.moods?.length || track.credits);
        setDetailText('detail-story-text', track.story || '');
        setDetailText('detail-credits', track.credits ? `CREDITS · ${track.credits}` : '');
        const themes = el('detail-themes');
        if (themes) themes.innerHTML = [...(track.moods || []).map(mood => `MOOD · ${mood}`), ...(track.themes || []).map(theme => `THEME · ${theme}`)].map(value => `<span>${escapeHtml(value)}</span>`).join('');
      }
      setDetailText('detail-track-kicker', 'RELATED LISTENING');
      setDetailText('detail-track-heading', 'More from this world.');
      items = getRecommendations(track);
      const journeyButton = el('detail-journey-start');
      if (journeyButton) { journeyButton.hidden = items.length === 0; journeyButton.dataset.trackJourney = track.id; }
      if (items.length) renderTracks(items, {updateQueue: false});
      else { const list = el('track-list'); if (list) list.innerHTML = '<div class="empty-state compact-empty"><div class="empty-mark">F/99</div><h3>Belum ada kecocokan tematik.</h3><p>Tambahkan tema atau suasana pada metadata lagu agar rekomendasi lintas genre dapat dibangun dengan lebih akurat.</p></div>'; }
      setQueue([track.id, ...items.map(item => item.id)]);
      return;
    }

    if (mode === 'collection') {
      const collection = state.collections.find(item => item.slug === slug);
      if (!collection) { setDetailText('detail-title', 'Koleksi tidak ditemukan'); setDetailText('detail-description', 'Koleksi ini belum tersedia di arsip FALN99.'); renderTracks([]); return; }
      document.title = `${collection.title} — FALN99`;
      setDetailText('detail-eyebrow', `CURATED COLLECTION / ${collection.theme.toUpperCase()}`);
      setDetailText('detail-title', collection.title);
      setDetailText('detail-description', collection.description);
      if (image) { image.src = collection.cover; image.alt = `Artwork ${collection.title}`; }
      if (meta) meta.innerHTML = [`THEMATIC COLLECTION`, `${collection.track_count} TRACKS`, collection.theme].map(value => `<span>${escapeHtml(value)}</span>`).join('');
      items = state.tracks.filter(track => collection.tracks.includes(track.id));
      if (play && items.length) { play.hidden = false; play.dataset.play = items[0].id; }
      setDetailText('detail-track-kicker', 'A JOURNEY THROUGH THE ARCHIVE');
      setDetailText('detail-track-heading', 'Selected works.');
      setQueue(items.map(track => track.id));
      renderTracks(items, {updateQueue: false});
      if (story) story.hidden = true;
    }
  }

  function renderGenres() {
    const filter = el('genre-filters');
    if (!filter) return;
    const genreRank = (genre) => {
      const value = String(genre).toLowerCase();
      if (value.includes('horror') || value.includes('horor')) return 0;
      if (value.includes('rock')) return 1;
      if (value.includes('metal')) return 2;
      if (value.includes('blues')) return 3;
      return 4;
    };
    const genres = [...new Set(state.tracks.map(track => track.genre).filter(Boolean))].sort((a, b) => genreRank(a) - genreRank(b) || a.localeCompare(b));
    const all = [{name:'Semua karya', value:'all'}, ...genres.map(genre => ({name:genre, value:genre}))];
    filter.innerHTML = all.map(item => `<button class="filter-chip ${state.genre === item.value ? 'selected' : ''}" data-genre="${escapeHtml(item.value)}">${escapeHtml(item.name)}</button>`).join('');
  }

  function renderHome() {
    renderGenres();
    const search = el('search-input');
    if (search) search.value = state.search;
    const filtered = visibleTracks();
    renderTracks(filtered);
    updateSearchSummary(filtered.length);
    renderFeatured();
    renderMoodExplorer();
    renderRecentlyAdded();
    renderHiddenGems();
    renderReleases();
    renderCollections();
    document.title = `${state.site.artist_name || 'FALN99'} — Official Music`;
  }

  function initCurrentPage() {
    const mode = document.body.dataset.pageMode || 'home';
    trackPageAnalytics();
    if (mode === 'home') renderHome();
    else renderDetailPage();
    updateNavigation();
    updateUtilityCounts();
    paintPlayer(currentTrack());
    updateTimeline();
  }

  function updateNavigation() {
    const mode = document.body.dataset.pageMode || 'home';
    document.querySelectorAll('.main-nav .nav-link').forEach(link => {
      const hash = new URL(link.href, location.href).hash;
      link.classList.toggle('active', mode === 'home' && (hash === location.hash || (!location.hash && hash === '#home')));
    });
  }

  function updateHeadFromDocument(parsed) {
    document.title = parsed.title || document.title;
    const selectors = [
      ['meta[name="description"]', 'content'], ['meta[property="og:title"]', 'content'],
      ['meta[property="og:description"]', 'content'], ['meta[property="og:image"]', 'content'],
      ['meta[name="twitter:title"]', 'content'], ['meta[name="twitter:description"]', 'content'],
      ['meta[name="twitter:image"]', 'content']
    ];
    selectors.forEach(([selector, attr]) => {
      const incoming = parsed.querySelector(selector);
      const current = document.head.querySelector(selector);
      if (incoming && current) current.setAttribute(attr, incoming.getAttribute(attr) || '');
    });
  }

  async function loadPageContent(url, push = true) {
    const target = new URL(url, location.href);
    if (target.origin !== location.origin) { location.href = target.href; return; }
    const response = await fetch(target.pathname + target.search, {credentials: 'same-origin', headers: {'X-FALN99-Navigation': '1'}});
    if (!response.ok) { location.href = target.href; return; }
    const html = await response.text();
    const parsed = new DOMParser().parseFromString(html, 'text/html');
    const nextMain = parsed.querySelector('main');
    const currentMain = document.querySelector('main');
    if (!nextMain || !currentMain) { location.href = target.href; return; }
    currentMain.replaceWith(nextMain);
    document.body.dataset.pageMode = parsed.body.dataset.pageMode || 'home';
    document.body.dataset.pageSlug = parsed.body.dataset.pageSlug || '';
    updateHeadFromDocument(parsed);
    if (push) history.pushState({}, '', target.pathname + target.search + target.hash);
    updateNavigation();
    initCurrentPage();
    requestAnimationFrame(() => {
      if (target.hash) {
        const anchor = document.getElementById(decodeURIComponent(target.hash.slice(1)));
        if (anchor) anchor.scrollIntoView({behavior: 'smooth', block: 'start'});
        else window.scrollTo({top: 0, behavior: 'smooth'});
      } else window.scrollTo({top: 0, behavior: 'smooth'});
    });
  }

  function navigate(url) {
    const target = new URL(url, location.href);
    if (target.origin !== location.origin) { location.href = target.href; return; }
    if (target.pathname === location.pathname && target.search === location.search) {
      if (target.hash) {
        history.pushState({}, '', target.pathname + target.search + target.hash);
        const anchor = document.getElementById(decodeURIComponent(target.hash.slice(1)));
        if (anchor) anchor.scrollIntoView({behavior: 'smooth', block: 'start'});
        updateNavigation();
      }
      return;
    }
    loadPageContent(target.href).catch(() => { location.href = target.href; });
  }

  function openDrawer(type) {
    state.drawer = type;
    const drawer = el('listener-drawer');
    const backdrop = el('drawer-backdrop');
    if (!drawer || !backdrop) return;
    drawer.hidden = false;
    backdrop.hidden = false;
    document.body.classList.add('drawer-open');
    renderDrawer();
  }

  function closeDrawer() {
    state.drawer = '';
    const drawer = el('listener-drawer');
    const backdrop = el('drawer-backdrop');
    if (drawer) drawer.hidden = true;
    if (backdrop) backdrop.hidden = true;
    document.body.classList.remove('drawer-open');
  }

  function renderDrawerIfOpen() { if (state.drawer) renderDrawer(); }

  function renderDrawer() {
    const drawer = el('listener-drawer');
    if (!drawer) return;
    const queueTab = state.drawer === 'queue';
    const title = el('drawer-title');
    const subtitle = el('drawer-subtitle');
    const list = el('drawer-list');
    const clear = el('drawer-clear');
    if (!list || !title || !subtitle) return;
    title.textContent = queueTab ? 'Listening queue.' : 'Recently heard.';
    subtitle.textContent = queueTab ? `${state.queue.length} TRACKS IN LINE` : 'TERSIMPAN HANYA DI BROWSER INI';
    clear.textContent = queueTab ? 'Kosongkan antrean' : 'Hapus riwayat';
    document.querySelectorAll('.drawer-tabs [data-drawer]').forEach(button => button.classList.toggle('active', button.dataset.drawer === state.drawer));
    const ids = queueTab ? state.queue : state.history;
    const tracks = ids.map(id => state.tracks.find(track => track.id === id)).filter(Boolean);
    if (!tracks.length) {
      list.innerHTML = `<div class="drawer-empty"><span>F/99</span><p>${queueTab ? 'Antrean masih kosong. Tambahkan lagu dari arsip musik.' : 'Lagu yang pernah diputar akan tercatat di sini pada browser ini.'}</p></div>`;
      clear.disabled = true;
      return;
    }
    clear.disabled = false;
    list.innerHTML = tracks.map((track, index) => `
      <article class="drawer-track ${track.id === state.currentId ? 'is-current' : ''}">
        <button class="drawer-track-play" data-play="${escapeHtml(track.id)}" aria-label="Putar ${escapeHtml(track.title)}">${track.id === state.currentId && state.playing ? 'Ⅱ' : '▶'}</button>
        <img src="${escapeHtml(track.cover)}" alt="" loading="lazy">
        <div><strong>${escapeHtml(track.title)}</strong><small>${escapeHtml(track.artist)} · ${escapeHtml(track.genre)}</small></div>
        ${queueTab ? `<button class="drawer-remove" data-remove-queue="${escapeHtml(track.id)}" aria-label="Hapus dari antrean">×</button>` : `<span class="drawer-index">${String(index + 1).padStart(2, '0')}</span>`}
      </article>`).join('');
  }

  async function loadSite() {
    try {
      const [siteData, trackData, catalogData] = await Promise.all([fetchJson('/api/site'), fetchJson('/api/tracks'), fetchJson('/api/catalog')]);
      state.site = siteData;
      state.tracks = trackData.tracks || [];
      state.releases = catalogData.releases || [];
      state.collections = catalogData.collections || [];
      state.history = state.history.filter(id => state.tracks.some(track => track.id === id));
      const savedQueue = readStore(STORE.queue, null);
      setQueue(Array.isArray(savedQueue) ? savedQueue : state.tracks.map(track => track.id), false);
      writeStore(STORE.history, state.history);
      writeStore(STORE.queue, state.queue);
      const name = siteData.artist_name || 'FALN99';
      setDetailText('brand-name', name.toUpperCase());
      const heroName = el('hero-name');
      if (heroName) heroName.innerHTML = `${escapeHtml(siteData.hero_title || 'THE DARK')}<br><em>${escapeHtml(siteData.hero_title_em || 'WITHIN US.')}</em>`;
      setDetailText('hero-kicker', siteData.hero_kicker || 'INDEPENDENT MUSIC PROJECT');
      setDetailText('hero-tagline', siteData.tagline || '');
      setDetailText('library-description', siteData.library_description || '');
      setDetailText('artist-bio', siteData.bio || '');
      setDetailText('artist-location', (siteData.location || 'INDEPENDENT ARTIST').toUpperCase());
      setDetailText('footer-name', name.toUpperCase());
      setDetailText('footer-note', siteData.footer_note || '');
      setDetailText('current-year', new Date().getFullYear());
      if (siteData.accent) document.documentElement.style.setProperty('--accent', siteData.accent);
      initCurrentPage();
      if (!state.tracks.length) setPlayerStatus('NO TRACKS');
      updateNavigation();
    } catch (error) {
      showToast(error.message || 'Website tidak dapat memuat data.');
      setPlayerStatus('OFFLINE');
    }
  }

  document.addEventListener('click', (event) => {
    const playButton = event.target.closest('[data-play]');
    if (playButton && playButton.dataset.play) {
      event.preventDefault();
      playTrack(playButton.dataset.play);
      return;
    }
    const addButton = event.target.closest('[data-enqueue]');
    if (addButton && addButton.dataset.enqueue) {
      event.preventDefault();
      enqueueTrack(addButton.dataset.enqueue);
      return;
    }
    if (event.target.closest('#search-clear')) {
      const search = el('search-input');
      if (search) { search.value = ''; state.search = ''; const filtered = visibleTracks(); renderTracks(filtered); updateSearchSummary(filtered.length); search.focus(); }
      return;
    }
    const removeQueue = event.target.closest('[data-remove-queue]');
    if (removeQueue) {
      state.queue = state.queue.filter(id => id !== removeQueue.dataset.removeQueue);
      writeStore(STORE.queue, state.queue);
      updateUtilityCounts();
      renderDrawer();
      return;
    }
    const navLink = event.target.closest('a[href]');
    if (navLink && event.button === 0 && !event.defaultPrevented && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && navLink.target !== '_blank') {
      const target = new URL(navLink.href, location.href);
      if (target.origin === location.origin && !target.pathname.startsWith('/admin') && (target.pathname === '/' || target.pathname.startsWith('/track/') || target.pathname.startsWith('/release/') || target.pathname.startsWith('/collection/'))) {
        event.preventDefault();
        navigate(target.href);
        return;
      }
    }
  });

  document.addEventListener('click', (event) => {
    const genreButton = event.target.closest('[data-genre]');
    if (genreButton) {
      state.genre = genreButton.dataset.genre;
      renderGenres();
      const filtered = visibleTracks();
      setQueue(filtered.map(track => track.id));
      renderTracks(filtered, {updateQueue: false});
      updateSearchSummary(filtered.length);
      return;
    }
    const moodCard = event.target.closest('[data-mood]');
    if (moodCard) {
      sendAnalytics('mood_explore', {mood: moodCard.dataset.mood});
      renderMoodJourney(moodCard.dataset.mood);
      el('mood-journey')?.scrollIntoView({behavior: 'smooth', block: 'start'});
      return;
    }
    const moodStart = event.target.closest('[data-start-mood]');
    if (moodStart) { startMoodJourney(moodStart.dataset.startMood); return; }
    const relatedStart = event.target.closest('[data-track-journey]');
    if (relatedStart && relatedStart.dataset.trackJourney) { startRelatedJourney(relatedStart.dataset.trackJourney); return; }
    const drawerButton = event.target.closest('[data-drawer]');
    if (drawerButton) { openDrawer(drawerButton.dataset.drawer); return; }
    if (event.target.closest('[data-close-drawer]') || event.target.id === 'drawer-backdrop') { closeDrawer(); return; }
  });

  document.addEventListener('input', (event) => {
    if (event.target.id === 'search-input') {
      state.search = event.target.value.trim();
      const filtered = visibleTracks();
      setQueue(filtered.map(track => track.id));
      renderTracks(filtered, {updateQueue: false});
      updateSearchSummary(filtered.length);
    }
  });

  const playButton = el('play-button');
  if (playButton) playButton.addEventListener('click', () => { if (state.currentId) playTrack(state.currentId); });
  el('previous-button')?.addEventListener('click', previousTrack);
  el('next-button')?.addEventListener('click', () => nextTrack(true));
  el('shuffle-button')?.addEventListener('click', () => {
    state.shuffle = !state.shuffle;
    writeStore(STORE.shuffle, state.shuffle);
    updateModeButtons();
    showToast(state.shuffle ? 'Shuffle aktif.' : 'Shuffle nonaktif.');
  });
  el('repeat-button')?.addEventListener('click', () => {
    state.repeat = state.repeat === 'off' ? 'all' : state.repeat === 'all' ? 'one' : 'off';
    writeStore(STORE.repeat, state.repeat);
    updateModeButtons();
    showToast(state.repeat === 'off' ? 'Repeat nonaktif.' : state.repeat === 'all' ? 'Repeat antrean aktif.' : 'Repeat lagu aktif.');
  });
  el('seek-bar')?.addEventListener('input', (event) => {
    if (!state.duration || !state.currentId) return;
    const nextOffset = (Number(event.target.value) / 1000) * state.duration;
    if (state.playing) startSource(nextOffset);
    else { state.offset = nextOffset; updateTimeline(); }
  });
  el('volume-bar')?.addEventListener('input', (event) => {
    const volume = Number(event.target.value);
    if (state.gain) state.gain.gain.value = volume;
    writeStore(STORE.volume, volume);
  });
  el('drawer-close')?.addEventListener('click', closeDrawer);
  el('drawer-clear')?.addEventListener('click', () => {
    if (state.drawer === 'queue') { state.queue = []; writeStore(STORE.queue, []); }
    else { state.history = []; writeStore(STORE.history, []); }
    updateUtilityCounts();
    renderDrawer();
  });
  window.addEventListener('popstate', () => loadPageContent(location.href, false).catch(() => location.reload()));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && state.drawer) { closeDrawer(); return; }
    if (((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') || (event.key === '/' && !['INPUT','TEXTAREA'].includes(document.activeElement.tagName))) {
      const search = el('search-input');
      if (search) { event.preventDefault(); search.focus(); }
    }
    if (event.code === 'Space' && !['INPUT','TEXTAREA','BUTTON'].includes(document.activeElement.tagName) && state.currentId) {
      event.preventDefault(); playTrack(state.currentId);
    }
  });

  loadSite();
})();
