/* ReadAloud frontend. Plain JS, no build step, no dependencies. */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  doc: null,
  units: [],
  index: 0,
  mode: 'full',
  sentenceToUnit: new Map(),
  voiceOptions: [],
  playing: false,
  token: 0,
  sleepAt: 0,
  sleepTimerId: null,
  autoScroll: true,
  settings: null,
  presets: {},
  activePreset: 'teacher',
  unitStartedAt: 0,
  teacher: null,
  aside: null,
  asideUrls: new Map(),
  playMode: 'readalong', // 'silent' | 'readalong' | 'explain'
  guide: null, // whole-book study guide: parts, current part, build state
};

const audio = new Audio();
audio.preload = 'auto';

const audioCache = new Map();
const pendingAudio = new Map();

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/* ------------------------------------------------------------------ toasts */

function toast(message, kind = '') {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = message;
  $('#toasts').appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity .25s';
    setTimeout(() => el.remove(), 260);
  }, kind === 'error' ? 6500 : 3600);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail || body.error || detail;
    } catch {
      /* not json */
    }
    throw new Error(detail || `Request failed (${res.status})`);
  }
  return res.json();
}

/* ------------------------------------------------------------------ status */

function setStatus(ok, text, level) {
  const pill = $('#statusPill');
  pill.classList.remove('ok', 'warn', 'bad');
  pill.classList.add(level || (ok ? 'ok' : 'bad'));
  $('#statusText').textContent = text;
}

async function refreshStatus() {
  try {
    const status = await api('/api/status');
    state.status = status;
    const ready = status.readiness || {};
    const provider = status.provider === 'elevenlabs' ? 'elevenlabs' : 'voicestudio';
    const note = $('#privacyNote');
    if (note) {
      note.textContent =
        provider === 'elevenlabs'
          ? 'Text is sent to ElevenLabs for speech; everything else stays on this machine.'
          : 'Everything runs on this machine. No cloud, no keys.';
    }
    if (!status.connected) {
      if (provider === 'elevenlabs') {
        if (ready.state === 'no_key') setStatus(false, 'ElevenLabs · add API key', 'warn');
        else if (ready.state === 'bad_key') setStatus(false, 'ElevenLabs · key rejected');
        else setStatus(false, 'ElevenLabs unreachable');
      } else if (ready.practice_mode) setStatus(true, 'practice mode · VoiceStudio offline', 'warn');
      else setStatus(false, 'VoiceStudio offline');
      renderCapabilities(status);
      renderReadiness(status.readiness);
      fillVoices(status.voices || []);
      return;
    }
    const model = status.model || {};
    const caps = status.capabilities || {};
    const busy = model.loading ? 'loading model…' : model.loaded ? 'model ready' : model.status || 'idle';
    if (provider === 'elevenlabs') {
      const left = status.characters_left;
      if (!ready.can_generate) setStatus(false, 'ElevenLabs · no voices', 'warn');
      else if (typeof left === 'number') setStatus(true, `ElevenLabs · ${left.toLocaleString()} chars left`);
      else setStatus(true, 'ElevenLabs · ready');
    } else if (ready.state === 'starting') {
      setStatus(false, 'VoiceStudio starting…', 'warn');
    } else if (!ready.practice_mode && !ready.can_generate) {
      setStatus(false, `${caps.engine || 'engine'} · model not downloaded`, 'warn');
    } else if (ready.practice_mode) {
      setStatus(true, 'practice mode · silent audio', 'warn');
    } else {
      setStatus(true, `${caps.engine || 'engine'} · ${busy}`);
    }
    renderCapabilities(status);
    renderReadiness(status.readiness);
    if (provider === 'voicestudio') {
      const current = $('#setEngine')?.value || state.settings?.config?.voice_studio?.engine || '';
      fillEngineSelect(status.engines || [], current);
    }
    fillVoices(status.voices || []);
    renderMetrics(status.metrics);
  } catch (err) {
    setStatus(false, 'Reader server not responding');
    renderReadiness(null);
  }
}

function renderMetrics(metrics) {
  const box = $('#metricsCallout');
  if (!box) return;
  if (!metrics || !metrics.samples) {
    box.textContent = 'Generation speed appears here after the first chunks.';
    return;
  }
  const x = metrics.x;
  const parts = [
    x ? `≈ ${x}× realtime` : 'measuring…',
    `${metrics.audio_s}s of audio in ${metrics.gen_s}s`,
    `queue: ${metrics.queued} waiting, ${metrics.running} running`,
  ];
  if (metrics.silent) parts.push('practice mode (silent)');
  box.textContent = parts.join(' · ');
}

/* ------------------------------------------------------- model readiness */

let readinessState = null;
let modelPollTimer = null;

function humanGb(bytes) {
  if (!bytes) return '0 GB';
  return `${(bytes / 1e9).toFixed(2)} GB`;
}

function renderReadiness(ready) {
  if (!ready) return;
  readinessState = ready;
  const practice = Boolean(ready.practice_mode);
  const isEl = ready.provider === 'elevenlabs';
  const downloading = ready.state === 'downloading';
  const blocked = !ready.can_generate;
  const pct = typeof ready.progress === 'number' ? Math.max(0, Math.min(100, ready.progress)) : 0;

  const banner = $('#modelBanner');
  if (banner) {
    const show = (blocked || practice || downloading) && !(ready.state === 'ready' && !practice);
    banner.classList.toggle('hidden', !show);
    banner.classList.remove('ok', 'bad');
    if (!ready.connected) banner.classList.add('bad');
    else if (practice) banner.classList.add('ok');

    let title = 'Voice model';
    if (!ready.connected) {
      title = isEl
        ? ready.state === 'no_key'
          ? 'Add your ElevenLabs API key'
          : 'ElevenLabs is not available'
        : 'VoiceStudio is not running';
    } else if (ready.state === 'starting') title = 'VoiceStudio is starting';
    else if (practice) title = 'Practice mode is on';
    else if (downloading) title = 'Downloading the voice model';
    else if (blocked) title = isEl ? 'ElevenLabs cannot read yet' : 'Voice model not downloaded yet';

    $('#modelBannerTitle').textContent = title;
    let message = ready.message || '';
    if (practice && !ready.connected && !isEl) {
      message = 'VoiceStudio is offline, but practice mode is on, so the reader still works. Start VoiceStudio, then press Check again.';
    } else if (practice && blocked) {
      message = 'Silent audio is on, so the reader works without the model. Turn it off once the download finishes.';
    }
    $('#modelBannerMessage').textContent = message;

    const barWrap = $('#modelBannerBarWrap');
    const bar = $('#modelBannerBar');
    barWrap.classList.toggle('hidden', isEl || !(downloading || blocked));
    bar.style.width = `${pct}%`;

    const practiceBtn = $('#btnModelPractice');
    practiceBtn.textContent = practice ? 'Turn off practice mode' : 'Use practice mode';
    practiceBtn.classList.toggle('hidden', !blocked && !practice);
    $('#btnModelCheck').classList.toggle('hidden', !blocked && !practice);
  }

  const cardState = $('#modelCardState');
  const cardMsg = $('#modelCardMessage');
  if (cardState && cardMsg) {
    const label = ready.label || ready.model || 'Voice model';
    const names = {
      ready: 'Ready',
      cold: 'Downloaded, not loaded',
      loading: 'Loading',
      downloading: 'Downloading',
      partial: 'Partly downloaded',
      not_installed: 'Not downloaded',
      starting: 'Starting',
      offline: 'VoiceStudio offline',
      unknown: 'Unknown',
    };
    cardState.textContent = `${label} · ${names[ready.state] || ready.state || 'unknown'}`;
    cardState.style.color = ready.can_generate ? 'var(--green)' : ready.state === 'offline' ? 'var(--red)' : 'var(--amber)';
    $('#modelCardBar').style.width = `${pct}%`;
    $('#modelCardBarWrap').style.color = ready.can_generate ? 'var(--green)' : 'var(--accent)';
    cardMsg.textContent = `${ready.message || ''}${ready.installed_bytes != null && ready.required_bytes ? ` (${humanGb(ready.installed_bytes)} of ${humanGb(ready.required_bytes)})` : ''}`;
  }

  if (modelPollTimer) {
    clearTimeout(modelPollTimer);
    modelPollTimer = null;
  }
  if (downloading || ready.state === 'loading') {
    modelPollTimer = setTimeout(() => refreshModel(true), 5000);
  }
}

async function refreshModel(force = false) {
  try {
    const ready = await api(`/api/model${force ? '?refresh=true' : ''}`);
    renderReadiness(ready);
    return ready;
  } catch (err) {
    renderReadiness({
      state: 'offline',
      connected: false,
      can_generate: false,
      message: err.message,
    });
    return null;
  }
}

async function togglePracticeMode() {
  const wanted = !(readinessState && readinessState.practice_mode);
  try {
    await api('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dev: { silent_audio: wanted } }),
    });
    toast(
      wanted ? 'Practice mode on: silent audio, no model needed.' : 'Practice mode off: real voice.',
      wanted ? '' : 'ok'
    );
    await refreshModel(true);
    await refreshStatus();
  } catch (err) {
    toast(err.message, 'error');
  }
}

function renderCapabilities(status) {
  const box = $('#capabilitiesCallout');
  if (!box) return;
  const provider = status?.provider === 'elevenlabs' ? 'elevenlabs' : 'voicestudio';
  const conn = $('#connCallout');
  if (status && conn) {
    conn.className = status.connected ? 'callout soft' : 'callout';
    conn.textContent =
      status.message ||
      (status.connected ? 'Connected.' : 'Not connected yet. Check the settings below.');
  }
  if (!status) {
    box.className = 'callout bad';
    box.textContent = 'The reader server is not answering.';
    return;
  }
  if (provider === 'elevenlabs') {
    box.className = status.connected ? 'callout soft' : 'callout bad';
    const el = status.capabilities || {};
    const ready = status.readiness || {};
    if (!status.connected) {
      box.textContent = ready.message || 'ElevenLabs is not connected. Add the API key in Connection.';
      return;
    }
    const bits = [`Provider: ElevenLabs (${el.model || 'eleven_multilingual_v2'}) — cloud, not local`];
    if (status.quota?.tier) bits.push(`plan: ${status.quota.tier}`);
    if (typeof status.characters_left === 'number') {
      bits.push(`${status.characters_left.toLocaleString()} characters left this month`);
      if (status.characters_left < 1500) {
        bits.push('running low — eleven_flash_v2_5 uses half the credits per character');
      }
    }
    box.className = 'callout soft';
    box.textContent = bits.join(' · ');
    return;
  }
  if (!status.connected) {
    box.className = 'callout bad';
    box.textContent =
      'VoiceStudio is not reachable. Open VoiceStudio and wait for its window, then press Check connection.';
    return;
  }
  if (status.starting) {
    box.className = 'callout';
    box.textContent = status.message || 'VoiceStudio is starting…';
    return;
  }
  const caps = status.capabilities || {};
  const model = status.model || {};
  const lines = [];
  lines.push(`Engine: ${caps.engine || 'unknown'}${caps.model ? ` (${caps.model})` : ''}`);
  if (caps.device) lines.push(`device: ${caps.device}${caps.routing_status ? ` · ${caps.routing_status}` : ''}`);
  if (model.status) lines.push(`model: ${model.status}${model.loaded ? ' · loaded' : ' · not loaded yet'}`);
  if (caps.output_sample_rate) lines.push(`output: ${Math.round(caps.output_sample_rate / 1000)} kHz mono`);
  lines.push(
    caps.supports_emotion
      ? 'Real controls: speed, seed, steps, guidance, plus native emotion.'
      : 'Real controls: speed, seed, steps, guidance. Expression is emulated (speed + pauses + punctuation).'
  );
  box.className = 'callout soft';
  box.innerHTML = '';
  for (const line of lines) {
    const div = document.createElement('div');
    div.textContent = line;
    box.appendChild(div);
  }
}

function fillVoices(voices) {
  const select = $('#voiceSelect');
  const setVoice = $('#setVoice');
  const options = [{ value: 'default', label: 'Default voice (engine)' }];
  for (const voice of voices || []) {
    const value = voice.voice_id || voice.id || voice.name;
    if (!value) continue;
    const label = voice.name || voice.label || value;
    const kind = voice.type ? ` · ${voice.type}` : '';
    options.push({ value, label: `${label}${kind}` });
  }
  state.voiceOptions = options;
  const cfg = state.settings?.config || {};
  const cfgVoice = cfg.tts?.provider === 'elevenlabs'
    ? cfg.elevenlabs?.voice_id
    : cfg.voice?.voice_id;
  for (const target of [select, setVoice]) {
    if (!target) continue;
    const current = target.value;
    target.innerHTML = '';
    for (const option of options) {
      const el = document.createElement('option');
      el.value = option.value;
      el.textContent = option.label;
      target.appendChild(el);
    }
    const want = current || cfgVoice || 'default';
    if (options.some((o) => o.value === want)) target.value = want;
  }
  fillAsideVoices();
}

/* -------------------------------------------------------------- documents */

function currentDocumentId() {
  return state.doc?.id || null;
}

async function loadLibrary() {
  try {
    const data = await api('/api/documents');
    const select = $('#docSelect');
    const list = data.documents || [];
    select.innerHTML = '';
    if (!list.length) {
      const el = document.createElement('option');
      el.value = '';
      el.textContent = 'No documents yet';
      select.appendChild(el);
      return;
    }
    for (const doc of list) {
      const el = document.createElement('option');
      el.value = doc.id;
      el.textContent = `${doc.title || 'Untitled'}${doc.words ? ` · ${doc.words} words` : ''}`;
      select.appendChild(el);
    }
    if (state.doc) select.value = state.doc.id;
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function openDocument(docId, options = {}) {
  try {
    stopPlayback();
    if (state.guide?.docId !== docId) state.guide = null;
    const data = await api(`/api/documents/${docId}?mode=${encodeURIComponent(state.mode)}`);
    state.doc = data.document;
    state.doc.summary = data.summary;
    applyPlayback(data.playback, { keep: false });
    renderDocument();
    renderSections();
    renderBookmarks();
    renderMeta();
    $('#emptyState').classList.add('hidden');
    $('#content').classList.remove('hidden');
    $('#docSub').textContent = state.doc.title || 'Untitled';
    $('#docSelect').value = docId;

    const resumeSentence = Number(state.doc.position || 0);
    const unit = state.sentenceToUnit.get(resumeSentence);
    if (unit !== undefined && options.autoplay) {
      playUnit(unit);
    } else if (unit !== undefined) {
      setActiveSentence(resumeSentence, { scroll: false });
    }
    if (state.playMode === 'explain') await openGuide();
    await loadLibrary();
  } catch (err) {
    toast(err.message, 'error');
  }
}

function applyPlayback(playback, { keep = true } = {}) {
  const currentSentence = keep ? activeSentenceIndex() : null;
  state.units = playback?.units || [];
  state.mode = playback?.mode || 'full';
  state.sentenceToUnit = new Map();
  state.units.forEach((unit, unitIndex) => {
    for (const sid of unit.sentence_ids || []) state.sentenceToUnit.set(sid, unitIndex);
  });
  if (keep && currentSentence !== null) {
    const idx = state.sentenceToUnit.get(currentSentence);
    state.index = idx === undefined ? 0 : idx;
  } else {
    state.index = 0;
  }
}

function activeSentenceIndex() {
  const unit = state.units[state.index];
  if (!unit || !unit.sentence_ids?.length) return null;
  return unit.sentence_ids[0];
}

function renderMeta() {
  const summary = state.doc?.summary || {};
  const bits = [];
  if (summary.words) bits.push(`${summary.words.toLocaleString()} words`);
  if (summary.minutes) bits.push(`≈ ${summary.minutes} min`);
  if (state.units.length) bits.push(`${state.units.length} parts`);
  if (state.mode === 'skim') bits.push('skim mode');
  $('#sideMeta').textContent = bits.join(' · ');
  $('#docSub').textContent = state.doc?.title || 'Local reader for VoiceStudio';
}

function renderDocument() {
  const content = $('#content');
  content.innerHTML = '';
  if (!state.doc) return;
  const sentences = state.doc.sentences || [];
  let group = null;
  let groupKind = null;
  let groupPara = null;

  const closeGroup = () => {
    group = null;
    groupKind = null;
  };

  const makeSpan = (sentence) => {
    const span = document.createElement('span');
    span.className = 'sent';
    span.dataset.sentence = String(sentence.i);
    const flags = sentence.flags || {};
    if (flags.definition) span.classList.add('def');
    if (flags.warning) span.classList.add('warn');
    if (flags.emphasis || flags.key_term) span.classList.add('emp');
    if (!state.sentenceToUnit.has(sentence.i)) span.classList.add('dim');
    span.textContent = sentence.text;
    span.title = flags.definition
      ? 'Definition — read slower'
      : flags.question
        ? 'Question'
        : 'Click to play from here';
    return span;
  };

  for (const sentence of sentences) {
    const kind = sentence.kind || 'paragraph';
    if (kind === 'heading') {
      closeGroup();
      const level = Math.min(4, Math.max(1, Number(sentence.level) || 2));
      const h = document.createElement(`h${level}`);
      h.appendChild(makeSpan(sentence));
      content.appendChild(h);
      continue;
    }
    if (kind === 'caption') {
      closeGroup();
      const fig = document.createElement('p');
      fig.style.fontSize = '14px';
      fig.style.color = 'var(--ink-faint)';
      fig.style.fontStyle = 'italic';
      fig.appendChild(makeSpan(sentence));
      content.appendChild(fig);
      continue;
    }
    if (kind === 'bullet') {
      if (groupKind !== 'bullet' || groupPara !== sentence.para) {
        closeGroup();
        group = document.createElement('ul');
        content.appendChild(group);
        groupKind = 'bullet';
        groupPara = sentence.para;
      }
      const li = document.createElement('li');
      li.appendChild(makeSpan(sentence));
      group.appendChild(li);
      continue;
    }
    if (groupKind !== 'paragraph' || groupPara !== sentence.para) {
      closeGroup();
      group = document.createElement('p');
      content.appendChild(group);
      groupKind = 'paragraph';
      groupPara = sentence.para;
    }
    // Sentences are separate spans so each can be highlighted; without a
    // literal space between them the paragraph reads "model.Baddeley".
    if (group.childNodes.length) group.appendChild(document.createTextNode(' '));
    group.appendChild(makeSpan(sentence));
  }

  content.onclick = (event) => {
    const span = event.target.closest('.sent');
    if (!span) return;
    const sentence = Number(span.dataset.sentence);
    const unit = state.sentenceToUnit.get(sentence);
    if (unit === undefined) {
      toast('This sentence is skipped in the current mode.');
      return;
    }
    playUnit(unit);
  };
}

function renderSections() {
  const toc = $('#toc');
  toc.innerHTML = '';
  const sections = state.doc?.sections || [];
  $('#contentsEmpty').classList.toggle('hidden', sections.length > 1);
  sections.forEach((section) => {
    const button = document.createElement('button');
    button.className = `toc-item level-${Math.min(3, Number(section.level) || 1)}`;
    button.textContent = section.title || 'Untitled section';
    button.dataset.sentence = String(section.sentence_start || 0);
    button.onclick = () => {
      const unit = state.sentenceToUnit.get(section.sentence_start);
      if (unit === undefined) {
        toast('That section has no readable sentences in this mode.');
        return;
      }
      playUnit(unit);
    };
    toc.appendChild(button);
  });
}

function renderBookmarks() {
  const list = $('#bookmarkList');
  list.innerHTML = '';
  const bookmarks = state.doc?.bookmarks || [];
  $('#bookmarksEmpty').classList.toggle('hidden', bookmarks.length > 0);
  bookmarks.forEach((bookmark) => {
    const row = document.createElement('div');
    row.className = 'bookmark';
    const jump = document.createElement('button');
    jump.className = 'jump';
    jump.textContent = bookmark.label || `Sentence ${bookmark.sentence_index + 1}`;
    jump.onclick = () => {
      const unit = state.sentenceToUnit.get(bookmark.sentence_index);
      if (unit === undefined) {
        toast('That bookmark points to a skipped sentence.');
        return;
      }
      playUnit(unit);
    };
    const del = document.createElement('button');
    del.className = 'del';
    del.textContent = '×';
    del.title = 'Remove bookmark';
    del.onclick = async () => {
      try {
        const data = await api(
          `/api/documents/${state.doc.id}/bookmarks/${bookmark.id}`,
          { method: 'DELETE' }
        );
        state.doc.bookmarks = data.bookmarks;
        renderBookmarks();
      } catch (err) {
        toast(err.message, 'error');
      }
    };
    row.append(jump, del);
    list.appendChild(row);
  });
}

/* --------------------------------------------------------------- playback */

function setActiveUnit(unitIndex) {
  state.index = unitIndex;
  const unit = state.units[unitIndex];
  if (!unit) return;
  const first = unit.sentence_ids?.[0];
  if (first !== undefined) setActiveSentence(first, { scroll: state.autoScroll });
  const total = state.units.length || 1;
  $('#nowIndex').textContent = `${unitIndex + 1}/${total}`;
  const raw = unit.raw || unit.text || '';
  $('#nowText').textContent = raw.length > 160 ? `${raw.slice(0, 157)}…` : raw;
  $('#progressBar').style.width = `${((unitIndex + 1) / total) * 100}%`;
  updateSectionHighlight(unit.section);
}

function updateSectionHighlight(sectionIndex) {
  const sections = state.doc?.sections || [];
  $$('.toc-item').forEach((el) => el.classList.remove('active'));
  const items = $$('.toc-item');
  let best = 0;
  for (let i = 0; i < items.length; i += 1) {
    const start = Number(items[i].dataset.sentence);
    if (start <= (activeSentenceIndex() ?? 0)) best = i;
  }
  if (items[best]) items[best].classList.add('active');
}

function setActiveSentence(sentenceIndex, { scroll = true } = {}) {
  $$('.sent.active').forEach((el) => el.classList.remove('active'));
  const target = $(`.sent[data-sentence="${sentenceIndex}"]`);
  if (!target) return;
  target.classList.add('active');
  if (scroll) {
    const reader = $('#reader');
    const rect = target.getBoundingClientRect();
    const readerRect = reader.getBoundingClientRect();
    const outside = rect.top < readerRect.top + 90 || rect.bottom > readerRect.bottom - 90;
    if (outside) target.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
}

function markPlayed(upToUnitIndex) {
  $$('.sent').forEach((el) => el.classList.remove('played'));
  const lastSentence = state.units[upToUnitIndex]?.sentence_ids?.slice(-1)[0];
  if (lastSentence === undefined) return;
  $$('.sent').forEach((el) => {
    if (Number(el.dataset.sentence) <= lastSentence) el.classList.add('played');
  });
}

function setPlaying(isPlaying) {
  state.playing = isPlaying;
  $('#btnPlay').textContent = isPlaying ? '❚❚' : '▶';
  $('#btnPlay').title = isPlaying ? 'Pause (Space)' : 'Play (Space)';
}

function stopPlayback() {
  state.token += 1;
  audio.pause();
  audio.removeAttribute('src');
  audio.load();
  asideAudio.pause();
  state.aside = null;
  setPlaying(false);
  $('#generating').hidden = true;
}

async function ensureAudio(unitIndex, token) {
  const unit = state.units[unitIndex];
  if (!unit) throw new Error('Nothing to read.');
  const cacheKey = `${state.doc.id}/${unit.key}`;
  if (audioCache.has(cacheKey)) return audioCache.get(cacheKey);
  if (pendingAudio.has(cacheKey)) return pendingAudio.get(cacheKey);

  const job = (async () => {
    const started = Date.now();
    let waited = 0;
    for (;;) {
      if (token !== state.token) throw new Error('cancelled');
      const res = await fetch(`/api/audio/${state.doc.id}/${unit.key}`);
      if (res.status === 202) {
        waited = Date.now() - started;
        if (waited > 900000) {
          throw new Error(
            'This sentence is still generating after 15 minutes. On CPU the first chunk loads the model; try a shorter passage or lower the quality steps.'
          );
        }
        const seconds = Math.round(waited / 1000);
        $('#generatingText').textContent =
          seconds < 3 ? 'Preparing this sentence…' : `Generating… ${seconds}s (CPU)`;
        $('#generating').hidden = false;
        await sleep(700);
        continue;
      }
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const body = await res.json();
          detail = body.detail || detail;
        } catch {
          /* ignore */
        }
        throw new Error(detail || `Generation failed (${res.status}).`);
      }
      const blob = await res.blob();
      if (!blob.size) throw new Error('VoiceStudio returned an empty audio file.');
      const url = URL.createObjectURL(blob);
      audioCache.set(cacheKey, url);
      return url;
    }
  })().finally(() => {
    pendingAudio.delete(cacheKey);
    $('#generating').hidden = true;
  });

  pendingAudio.set(cacheKey, job);
  return job;
}

async function playUnit(unitIndex, { restart = true } = {}) {
  if (!state.doc) return;
  if (state.aside) {
    // Moving through the book cancels the teacher's planned return.
    asideAudio.pause();
    state.aside = null;
  }
  if (unitIndex < 0 || unitIndex >= state.units.length) {
    stopPlayback();
    toast('Reached the end of the document.', 'ok');
    return;
  }
  const token = ++state.token;
  state.index = unitIndex;
  setActiveUnit(unitIndex);
  setPlaying(true);
  $('#generating').hidden = false;
  $('#generatingText').textContent = 'Preparing this sentence…';

  try {
    const url = await ensureAudio(unitIndex, token);
    if (token !== state.token) return;
    if (audio.src !== url) audio.src = url;
    if (restart) audio.currentTime = 0;
    audio.playbackRate = Number($('#rateRange').value) || 1;
    state.unitStartedAt = performance.now();
    await audio.play();
    setPlaying(true);
    savePosition();
    prefetchAhead(unitIndex);
  } catch (err) {
    if (err.message === 'cancelled') return;
    setPlaying(false);
    $('#generating').hidden = true;
    toast(err.message, 'error');
  }
}

async function prefetchAhead(fromUnitIndex) {
  if (!state.doc) return;
  const count = Number($('#setPrefetch')?.value || state.settings?.config?.playback?.prefetch || 2);
  if (!count) return;
  try {
    await api('/api/prefetch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        doc_id: state.doc.id,
        mode: state.mode,
        start: fromUnitIndex + 1,
        count: Math.min(6, count),
      }),
    });
  } catch {
    /* prefetch is best-effort */
  }
}

function savePosition() {
  if (!state.doc) return;
  const sentence = activeSentenceIndex();
  if (sentence === null) return;
  api(`/api/documents/${state.doc.id}/position`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sentence_index: sentence }),
  }).catch(() => {});
}

audio.addEventListener('ended', () => {
  if (state.index + 1 < state.units.length) {
    playUnit(state.index + 1);
  } else {
    setPlaying(false);
    markPlayed(state.index);
  }
});

audio.addEventListener('timeupdate', () => {
  if (!audio.duration) return;
  const within = audio.currentTime / audio.duration;
  const total = state.units.length || 1;
  const overall = (state.index + within) / total;
  $('#progressBar').style.width = `${Math.min(100, overall * 100)}%`;
});

audio.addEventListener('error', () => {
  if (audio.src) toast('Could not play that audio. Try the next sentence.', 'error');
});

function togglePlay() {
  if (!state.doc) {
    toast('Open a document first.');
    return;
  }
  if (state.playMode === 'silent') {
    toast('Silent mode: no audio. Choose Read-along or Explain to listen.', 'ok');
    return;
  }
  // The teacher's voice owns the transport whenever it is speaking: a sentence
  // explanation and the whole-book lecture behave the same way here.
  if (state.aside?.active) {
    if (asideAudio.paused) asideAudio.play().then(() => setPlaying(true)).catch(() => {});
    else {
      asideAudio.pause();
      setPlaying(false);
    }
    return;
  }
  if (state.playMode === 'explain') {
    const guide = state.guide;
    if (!guide?.parts.length) {
      openGuide().then(() => playGuideFrom(0));
      return;
    }
    if (guide.current >= 0) {
      playGuideFrom(guide.current);
      return;
    }
    const next = guide.parts.findIndex((part) => !part.played);
    playGuideFrom(next < 0 ? 0 : next);
    return;
  }
  if (audio.paused) {
    if (audio.src && audio.currentTime > 0 && audio.currentTime < (audio.duration || 0) - 0.2) {
      audio.play().then(() => setPlaying(true)).catch(() => playUnit(state.index));
    } else {
      playUnit(state.index);
    }
  } else {
    audio.pause();
    setPlaying(false);
  }
}

/* ------------------------------------------------------------ sleep timer */

function setSleepTimer(minutes) {
  if (state.sleepTimerId) {
    clearInterval(state.sleepTimerId);
    state.sleepTimerId = null;
  }
  const badge = $('#sleepTimer');
  if (!minutes) {
    state.sleepAt = 0;
    badge.classList.add('hidden');
    return;
  }
  state.sleepAt = Date.now() + minutes * 60000;
  badge.classList.remove('hidden');
  const tick = () => {
    const left = state.sleepAt - Date.now();
    if (left <= 0) {
      clearInterval(state.sleepTimerId);
      state.sleepTimerId = null;
      badge.classList.add('hidden');
      audio.pause();
      setPlaying(false);
      toast('Sleep timer finished. Playback stopped.', 'ok');
      return;
    }
    const mins = Math.floor(left / 60000);
    const secs = Math.floor((left % 60000) / 1000);
    badge.textContent = `⏱ ${mins}:${String(secs).padStart(2, '0')}`;
  };
  tick();
  state.sleepTimerId = setInterval(tick, 1000);
}

/* ------------------------------------------------------------------ teacher */

const asideAudio = new Audio();
asideAudio.preload = 'auto';

function renderTeacher(status) {
  state.teacher = status || null;
  const box = $('#teacherCallout');
  if (box) {
    box.className = status?.connected ? 'callout soft' : 'callout';
    box.textContent = status?.message || 'Teacher status unknown.';
  }
  const enabled = $('#setTeacherEnabled');
  if (enabled) enabled.checked = status?.enabled !== false;
  fillTeacherModels(status?.models || []);
  fillAsideVoices();
  const btn = $('#btnExplain');
  if (btn) btn.classList.toggle('hidden', status?.enabled === false);
}

async function refreshTeacher(force = false) {
  try {
    const status = await api(`/api/teacher${force ? '?refresh=true' : ''}`);
    renderTeacher(status);
    return status;
  } catch (err) {
    const box = $('#teacherCallout');
    if (box) box.textContent = err.message;
    return null;
  }
}

function fillTeacherModels(models) {
  const select = $('#setTeacherModel');
  if (!select) return;
  const cfgModel =
    state.settings?.config?.teacher?.model || 'google/gemma-4-26b-a4b-it:free';
  const current = select.value || cfgModel;
  select.innerHTML = '';
  const rows = models.length
    ? models
    : [{ id: cfgModel, name: `${cfgModel} (not verified)` }];
  for (const model of rows) {
    const el = document.createElement('option');
    el.value = model.id;
    const bits = [model.name && model.name !== model.id ? model.name : model.id];
    if (model.context) bits.push(`${Math.round(model.context / 1000)}k ctx`);
    el.textContent = bits.join(' · ');
    select.appendChild(el);
  }
  if (current && !rows.some((m) => m.id === current)) {
    const el = document.createElement('option');
    el.value = current;
    el.textContent = `${current} (not in the free list)`;
    select.appendChild(el);
  }
  select.value = current;
}

function fillAsideVoices() {
  const select = $('#setAsideVoice');
  if (!select) return;
  const current = state.settings?.config?.teacher?.voice_id || '';
  select.innerHTML = '';
  const same = document.createElement('option');
  same.value = '';
  same.textContent = 'Same voice as the book';
  select.appendChild(same);
  for (const option of state.voiceOptions || []) {
    if (!option.value || option.value === 'default') continue;
    const el = document.createElement('option');
    el.value = option.value;
    el.textContent = option.label;
    select.appendChild(el);
  }
  if (current && !Array.from(select.options).some((o) => o.value === current)) {
    const el = document.createElement('option');
    el.value = current;
    el.textContent = current;
    select.appendChild(el);
  }
  select.value = current;
}

function showAside(data) {
  const panel = $('#teacherAside');
  if (!panel) return;
  $('#asideText').textContent = data.text || '';
  const label = state.teacher?.styles?.find((s) => s.id === (data.style || 'explain'))?.label;
  const heading = data.heading ? `${data.heading} · ` : '';
  $('#asideWhat').textContent = `${heading}${data.sentence || ''}`;
  const bits = [];
  if (label) bits.push(label);
  if (data.model) bits.push(data.model.replace(':free', ' · free'));
  if (data.cached) bits.push('from cache');
  else if (data.took_s) bits.push(`${data.took_s}s`);
  $('#asideMeta').textContent = bits.join(' · ');
  panel.classList.remove('hidden');
}

function hideAside() {
  $('#teacherAside')?.classList.add('hidden');
}

function stopAside({ resume = true } = {}) {
  const info = state.aside;
  asideAudio.pause();
  if (!info) return;
  info.active = false;
  state.aside = null;
  if (info.guide) {
    // A paused lecture never resumes the book behind it.
    setPlaying(false);
    return;
  }
  if (!resume || !info.wasPlaying) return;
  if (state.index !== info.resumeIndex) {
    playUnit(info.resumeIndex);
    return;
  }
  audio.currentTime = info.resumeAt || 0;
  audio.play().then(() => setPlaying(true)).catch(() => playUnit(info.resumeIndex));
}

async function fetchAsideAudio(docId, key) {
  const cacheKey = `${docId}/${key}`;
  if (state.asideUrls?.has(cacheKey)) return state.asideUrls.get(cacheKey);
  const started = Date.now();
  for (;;) {
    const res = await fetch(`/api/teacher/audio/${docId}/${key}`);
    if (res.status === 202) {
      if (Date.now() - started > 180000) {
        throw new Error('The teacher audio is still generating. Try again in a moment.');
      }
      await sleep(500);
      continue;
    }
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const body = await res.json();
        detail = body.detail || detail;
      } catch {
        /* ignore */
      }
      throw new Error(detail || `Could not play the explanation (${res.status}).`);
    }
    const blob = await res.blob();
    if (!blob.size) throw new Error('The teacher returned an empty audio file.');
    const url = URL.createObjectURL(blob);
    state.asideUrls = state.asideUrls || new Map();
    state.asideUrls.set(cacheKey, url);
    return url;
  }
}

async function playAside(data) {
  const docId = state.doc.id;
  const url = await fetchAsideAudio(docId, data.key);
  const wasPlaying = !audio.paused;
  const resumeAt = audio.currentTime;
  const resumeIndex = state.index;
  audio.pause();
  state.aside = {
    ...data,
    url,
    wasPlaying,
    resumeAt,
    resumeIndex,
    active: true,
  };
  if (asideAudio.src !== url) asideAudio.src = url;
  asideAudio.currentTime = 0;
  asideAudio.playbackRate = Number($('#rateRange').value) || 1;
  setPlaying(true);
  await asideAudio.play().catch(() => {});
}

async function requestExplanation({ style = 'explain', force = false } = {}) {
  if (!state.doc) {
    toast('Open a document first, then press Explain.');
    return;
  }
  if (state.playMode === 'explain') {
    // Explanations in this mode are the whole-book lecture, part by part.
    const index = state.guide?.current >= 0 ? state.guide.current : 0;
    return playGuideFrom(index);
  }
  const sentenceIndex = activeSentenceIndex();
  if (sentenceIndex === null) {
    toast('There is no sentence to explain here.');
    return;
  }
  const btn = $('#btnExplain');
  btn?.classList.add('busy');
  try {
    const data = await api('/api/teacher/explain', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        doc_id: state.doc.id,
        sentence_index: sentenceIndex,
        style,
        force,
      }),
    });
    showAside(data);
    if (state.playMode === 'silent') {
      hideAside();
      toast('Silent mode: the explanation is ready, but audio is off. Choose Read-along to hear it.', 'ok');
    } else {
      await playAside(data);
    }
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn?.classList.remove('busy');
  }
}

asideAudio.addEventListener('ended', () => {
  const info = state.aside;
  if (!info) return;
  info.active = false;
  if (info.guide) {
    const guide = state.guide;
    const body = $('#teacherAside');
    if (body) body.classList.add('hidden');
    if (guide?.parts[info.partIndex]) guide.parts[info.partIndex].played = true;
    state.aside = null;
    const next = info.partIndex + 1;
    if (guide && next < guide.parts.length && state.playMode === 'explain') {
      playGuideFrom(next);
    } else {
      setPlaying(false);
      if (guide && next >= guide.parts.length) toast('That is the whole book explained.', 'ok');
    }
    return;
  }
  if (!info.wasPlaying) {
    setPlaying(false);
    return;
  }
  state.aside = null;
  if (state.index !== info.resumeIndex) {
    playUnit(info.resumeIndex);
    return;
  }
  audio.currentTime = info.resumeAt || 0;
  audio.play().then(() => setPlaying(true)).catch(() => playUnit(info.resumeIndex));
});

asideAudio.addEventListener('error', () => {
  if (asideAudio.src) toast('Could not play the explanation audio.', 'error');
});


/* ------------------------------------------- listening modes + study guide */

const PLAY_MODES = ['silent', 'readalong', 'explain'];
const PLAY_MODE_LABELS = { silent: 'Silent', readalong: 'Read-along', explain: 'Explain' };
const PLAY_MODE_KEY = 'readaloud.playMode';
const GUIDE_STATUS = {
  idle: 'Not explained',
  working: 'Explaining…',
  ready: 'Ready',
  error: 'Failed',
};

function storedPlayMode() {
  try {
    const saved = localStorage.getItem(PLAY_MODE_KEY);
    if (PLAY_MODES.includes(saved)) return saved;
  } catch {
    /* private mode */
  }
  return 'readalong';
}

function setPlayMode(mode, { quiet = false } = {}) {
  if (!PLAY_MODES.includes(mode)) return;
  state.playMode = mode;
  try {
    localStorage.setItem(PLAY_MODE_KEY, mode);
  } catch {
    /* ignore */
  }
  const select = $('#modeSelect');
  if (select) select.value = mode;
  document.body.dataset.playMode = mode;

  if (mode !== 'explain' && state.aside?.guide) stopAside({ resume: false });
  if (mode === 'silent' && state.aside?.active) stopAside({ resume: false });

  if (mode === 'explain') {
    // The lecture owns the transport; the book waits until you ask to read.
    if (!audio.paused) {
      audio.pause();
      setPlaying(false);
    }
    if (state.doc) openGuide();
    else closeGuide();
  } else {
    closeGuide();
  }

  if (!quiet) {
    const note =
      mode === 'explain'
        ? 'Explain mode: the teacher walks through the whole book, part by part.'
        : mode === 'silent'
          ? 'Silent mode: the text only, no audio.'
          : 'Read-along mode: the book reads and highlights as it goes.';
    toast(note, 'ok');
  }
}

function guideParts() {
  return state.guide?.parts || [];
}

function guideSay(message) {
  const list = $('#guideList');
  if (!list) return;
  list.innerHTML = '';
  const box = document.createElement('div');
  box.className = 'guide-empty';
  box.textContent = message;
  list.appendChild(box);
}

async function openGuide() {
  const panel = $('#studyGuide');
  if (!panel) return;
  panel.classList.remove('hidden');
  if (!state.doc) {
    guideSay('Open a document and the teacher will walk through the whole thing here.');
    return;
  }
  if (state.guide?.docId === state.doc.id) {
    renderGuide();
    return;
  }
  await loadGuide();
}

function closeGuide() {
  $('#studyGuide')?.classList.add('hidden');
}

async function loadGuide() {
  if (!state.doc) return;
  guideSay('Splitting the book into parts…');
  try {
    const data = await api(`/api/teacher/${state.doc.id}/outline`);
    state.guide = {
      docId: state.doc.id,
      parts: (data.parts || []).map((part) => ({
        ...part,
        status: part.cached && part.explanation ? 'ready' : 'idle',
        explanation: part.explanation || '',
        played: false,
      })),
      current: -1,
      building: false,
      stop: false,
      model: data.model,
    };
    renderGuide();
  } catch (err) {
    state.guide = null;
    guideSay(err.message);
  }
}

function renderGuide() {
  const list = $('#guideList');
  if (!list) return;
  if (!state.doc) {
    guideSay('Open a document and the teacher will walk through the whole thing here.');
    return;
  }
  const parts = guideParts();
  if (!parts.length) {
    guideSay('This document has no parts to explain yet.');
    return;
  }
  list.innerHTML = '';
  const cardTemplate = [];

  for (const part of parts) {
    const card = document.createElement('section');
    card.className = 'guide-part';
    card.dataset.part = String(part.index);

    const head = document.createElement('header');
    const titleWrap = document.createElement('div');
    titleWrap.className = 'guide-part-title';
    const num = document.createElement('span');
    num.className = 'guide-part-num';
    num.textContent = `Part ${part.index + 1}`;
    const h3 = document.createElement('h3');
    h3.textContent = part.title || 'Untitled part';
    titleWrap.append(num, h3);

    const tools = document.createElement('div');
    tools.className = 'guide-part-tools';
    const chip = document.createElement('span');
    chip.className = 'guide-chip';
    const explainBtn = document.createElement('button');
    explainBtn.className = 'ghost small';
    explainBtn.dataset.act = 'explain';
    const playBtn = document.createElement('button');
    playBtn.className = 'ghost small';
    playBtn.dataset.act = 'play';
    playBtn.textContent = 'Play';
    tools.append(chip, explainBtn, playBtn);
    head.append(titleWrap, tools);

    const answer = document.createElement('p');
    answer.className = 'guide-answer';

    const source = document.createElement('details');
    source.className = 'guide-source';
    const summary = document.createElement('summary');
    summary.textContent = 'Text in the book';
    const body = document.createElement('p');
    body.textContent = part.text;
    source.append(summary, body);

    card.append(head, answer, source);
    card.addEventListener('click', (event) => {
      const act = event.target.closest('[data-act]')?.dataset.act;
      if (act === 'explain') {
        event.stopPropagation();
        buildPart(part.index, { force: true });
        return;
      }
      if (act === 'play') {
        event.stopPropagation();
        playGuideFrom(part.index);
        return;
      }
      jumpToPart(part.index);
    });
    list.appendChild(card);
    cardTemplate.push(part.index);
  }

  updateGuideHeader();
  for (const index of cardTemplate) updateGuidePart(index);
}

function updateGuideHeader() {
  const parts = guideParts();
  const ready = parts.filter((p) => p.status === 'ready').length;
  const headline = $('#guideHeadline');
  const sub = $('#guideSub');
  if (headline) headline.textContent = state.doc?.title || 'Study guide';
  if (sub) {
    const count = parts.length === 1 ? '1 part' : `${parts.length} parts`;
    const explained = `${ready} of ${parts.length} explained`;
    const name = state.guide?.model ? state.guide.model.split('/').pop().replace(':free', '') : '';
    const who = name ? ` · teacher: ${name}` : '';
    sub.textContent = `${count} · ${explained}${who}`;
  }
  updateGuideButtons();
}

function updateGuideButtons() {
  const all = $('#btnGuideAll');
  if (all) all.textContent = state.guide?.building ? 'Stop explaining' : 'Explain all parts';
  const progress = $('#guideProgressWrap');
  if (progress) progress.classList.toggle('hidden', !state.guide?.building);
}

function updateGuideProgress(done, total) {
  const bar = $('#guideProgress');
  if (bar) bar.style.width = `${total ? Math.round((done / total) * 100) : 0}%`;
}

function updateGuidePart(index) {
  const part = guideParts()[index];
  const card = $(`.guide-part[data-part="${index}"]`);
  if (!part || !card) return;
  card.classList.toggle('current', state.guide?.current === index);
  card.classList.toggle('ready', part.status === 'ready');
  card.classList.toggle('failed', part.status === 'error');
  const chip = card.querySelector('.guide-chip');
  if (chip) chip.textContent = GUIDE_STATUS[part.status] || part.status;
  const answer = card.querySelector('.guide-answer');
  if (answer) {
    answer.textContent = part.explanation || part.error || '';
    answer.classList.toggle('hidden', !part.explanation && !part.error);
  }
  const explainBtn = card.querySelector('[data-act="explain"]');
  if (explainBtn) explainBtn.textContent = part.status === 'ready' ? 'Redo' : 'Explain';
  const playBtn = card.querySelector('[data-act="play"]');
  if (playBtn) playBtn.disabled = part.status === 'working';
}

async function buildPart(index, { force = false } = {}) {
  const guide = state.guide;
  const part = guide?.parts[index];
  if (!part) return null;
  if (part.status === 'working') return null;
  part.status = 'working';
  part.error = '';
  updateGuidePart(index);
  updateGuideHeader();
  try {
    const data = await api('/api/teacher/lecture', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ doc_id: guide.docId, part_index: index, force }),
    });
    guide.parts[index] = {
      ...part,
      ...data,
      key: data.key || part.key,
      explanation: data.text || '',
      status: 'ready',
      error: '',
    };
    if (data.model) guide.model = data.model;
    updateGuidePart(index);
    return guide.parts[index];
  } catch (err) {
    part.status = 'error';
    part.error = err.message;
    updateGuidePart(index);
    return null;
  } finally {
    updateGuideHeader();
  }
}

async function buildGuide() {
  const guide = state.guide;
  if (!guide?.parts.length) {
    if (!state.doc) return;
    await loadGuide();
  }
  const active = state.guide;
  if (!active?.parts.length) return;
  if (active.building) {
    active.stop = true;
    return;
  }
  active.building = true;
  active.stop = false;
  const total = active.parts.length;
  let done = active.parts.filter((p) => p.status === 'ready').length;
  updateGuideProgress(done, total);
  updateGuideButtons();
  for (const part of active.parts) {
    if (active.stop) break;
    if (part.status === 'ready' && part.explanation) continue;
    const result = await buildPart(part.index, { force: false });
    if (result) {
      done += 1;
      updateGuideProgress(done, total);
    } else if (!active.stop) {
      const message = part.error || 'The teacher could not explain that part.';
      toast(message, 'error');
      if (/rate-limit|every free model/i.test(message)) {
        active.stop = true;
        break;
      }
      // Free models can be slow or briefly unavailable: breathe, then continue.
      await sleep(1500);
    }
  }
  active.building = false;
  active.stop = false;
  updateGuideButtons();
  updateGuideHeader();
}

function jumpToPart(index) {
  const part = guideParts()[index];
  if (!part || !state.guide) return;
  state.guide.current = index;
  const unit = state.sentenceToUnit.get(part.sentence_start);
  if (unit !== undefined) {
    setActiveUnit(unit);
    setActiveSentence(part.sentence_start, { scroll: true });
    savePosition();
  } else {
    setActiveSentence(part.sentence_start, { scroll: true });
  }
  guideParts().forEach((_, i) => updateGuidePart(i));
}

async function playGuideFrom(index) {
  if (!state.guide?.parts.length) await loadGuide();
  const guide = state.guide;
  if (!guide?.parts.length) return;
  const safe = Math.max(0, Math.min(index, guide.parts.length - 1));

  if (state.playMode === 'silent') {
    if (!guide.parts[safe].explanation) await buildPart(safe);
    jumpToPart(safe);
    toast('Silent mode: showing the explanation without audio.', 'ok');
    return;
  }

  let part = guide.parts[safe];
  if (!part.explanation) {
    const gen = $('#generating');
    if (gen) {
      gen.hidden = false;
      $('#generatingText').textContent = `Explaining part ${safe + 1} of ${guide.parts.length}…`;
    }
    const built = await buildPart(safe);
    if (gen) gen.hidden = true;
    if (!built) return;
    part = guide.parts[safe];
  }

  jumpToPart(safe);
  const gen = $('#generating');
  if (gen) {
    gen.hidden = false;
    $('#generatingText').textContent = 'Preparing the teacher audio…';
  }
  try {
    const url = await fetchAsideAudio(state.doc.id, part.key);
    audio.pause();
    state.aside = {
      guide: true,
      partIndex: safe,
      key: part.key,
      url,
      wasPlaying: false,
      resumeAt: 0,
      resumeIndex: state.index,
      active: true,
    };
    if (asideAudio.src !== url) asideAudio.src = url;
    asideAudio.currentTime = 0;
    asideAudio.playbackRate = Number($('#rateRange').value) || 1;
    setPlaying(true);
    await asideAudio.play().catch(() => {});
  } catch (err) {
    // The lecture text is still on the card; only the voice failed.
    if (part.explanation) {
      toast(`The explanation is on screen, but its audio failed: ${err.message}`, 'error');
    } else {
      toast(err.message, 'error');
    }
  } finally {
    if (gen) gen.hidden = true;
  }
}

/* ------------------------------------------------------------------ setup */


async function loadSettings() {
  const data = await api('/api/settings');
  state.settings = data;
  state.presets = data.presets || {};
  state.activePreset = data.config?.delivery?.preset || 'teacher';
  fillSettingsForm(data.config || {});
  fillPresetSelects();
  fillPronunciationRows(data.pronunciation || {});
}

function fillPresetSelects() {
  const footer = $('#presetSelect');
  const drawer = $('#setPreset');
  for (const target of [footer, drawer]) {
    if (!target) continue;
    target.innerHTML = '';
    for (const [name, preset] of Object.entries(state.presets)) {
      const el = document.createElement('option');
      el.value = name;
      el.textContent = preset.label || name;
      target.appendChild(el);
    }
    if (state.presets[state.activePreset]) target.value = state.activePreset;
  }
}

function fillSettingsForm(cfg) {
  const vs = cfg.voice_studio || {};
  const voice = cfg.voice || {};
  const gen = cfg.generation || {};
  const deliveryCfg = cfg.delivery || {};
  const pauses = cfg.pauses || {};
  const skip = cfg.skip || {};
  const modes = cfg.modes || {};
  const llm = cfg.llm || {};
  const dev = cfg.dev || {};

  const provider = cfg.tts?.provider || 'voicestudio';
  $('#setProvider').value = provider;
  fillEngineSelect(state.status?.engines || [], vs.engine || '');
  $('#setElKey').value = cfg.elevenlabs?.api_key || '';
  $('#setElModel').value = cfg.elevenlabs?.model || 'eleven_multilingual_v2';
  syncProviderFields();

  const baseField = $('#setBaseUrl');
  baseField.value = vs.base_url || '';
  baseField.placeholder = state.status?.base_url
    ? `auto-detected: ${state.status.base_url}`
    : 'auto-detect (http://127.0.0.1:3900 by default)';
  $('#setAutoDetect').checked = vs.auto_detect !== false;
  $('#setApiKey').value = vs.api_key || '';
  $('#setLanguage').value = voice.language || 'English';
  $('#setSeed').value = gen.seed ?? '';
  $('#setSteps').value = gen.num_step ?? 16;
  $('#setGuidance').value = gen.guidance_scale ?? 2.0;

  $('#setExpress').value = deliveryCfg.expressiveness ?? 0.45;
  $('#expressLabel').textContent = Number($('#setExpress').value).toFixed(2);
  $('#setBaseSpeed').value = deliveryCfg.base_speed ?? 0.96;
  $('#baseSpeedLabel').textContent = `${Number($('#setBaseSpeed').value).toFixed(2)}×`;
  $('#setVariation').checked = deliveryCfg.variation_enabled !== false;
  $('#setEmphasis').value = deliveryCfg.emphasis_strength ?? 0.08;
  $('#setQuestion').value = deliveryCfg.question_lift ?? 0.04;

  $('#pauseComma').value = pauses.comma_ms ?? 120;
  $('#pauseSentence').value = pauses.sentence_ms ?? 320;
  $('#pauseParagraph').value = pauses.paragraph_ms ?? 700;
  $('#pauseBullet').value = pauses.bullet_ms ?? 220;
  $('#pauseHeadingBefore').value = pauses.heading_before_ms ?? 750;
  $('#pauseHeadingAfter').value = pauses.heading_after_ms ?? 550;

  $('#skipReferences').checked = skip.references !== false;
  $('#skipFootnotes').checked = skip.footnotes !== false;
  $('#skipCaptions').checked = skip.captions !== false;
  $('#skipTables').checked = skip.tables !== false;
  $('#modeStudy').checked = !!modes.study;
  $('#modeSkim').checked = !!modes.skim;
  $('#setPrefetch').value = cfg.playback?.prefetch ?? 2;

  $('#llmEnabled').checked = !!llm.enabled;
  $('#llmBase').value = llm.base_url || '';
  $('#llmModel').value = llm.model || '';
  $('#setSilent').checked = !!dev.silent_audio;

  const teacher = cfg.teacher || {};
  $('#setTeacherEnabled').checked = teacher.enabled !== false;
  $('#setTeacherKey').value = teacher.api_key || '';
  $('#setAsideSpeed').value = teacher.aside_speed ?? 0.94;
  $('#asideSpeedLabel').textContent = `${Number($('#setAsideSpeed').value).toFixed(2)}×`;
  fillTeacherModels(state.teacher?.models || []);
  if (teacher.model) $('#setTeacherModel').value = teacher.model;
  fillAsideVoices();
  if (teacher.voice_id) $('#setAsideVoice').value = teacher.voice_id;

  if (state.voiceOptions.length) {
    const cfg = state.settings?.config || {};
    const want = (cfg.tts?.provider === 'elevenlabs'
      ? cfg.elevenlabs?.voice_id
      : voice.voice_id) || 'default';
    if (state.voiceOptions.some((o) => o.value === want)) {
      $('#setVoice').value = want;
      $('#voiceSelect').value = want;
    }
  }
}

function fillEngineSelect(engines, selected) {
  const select = $('#setEngine');
  if (!select) return;
  select.innerHTML = '';
  const auto = document.createElement('option');
  auto.value = '';
  auto.textContent = "Auto — VoiceStudio's active engine";
  select.appendChild(auto);
  for (const engine of engines || []) {
    if (!engine?.id) continue;
    const el = document.createElement('option');
    el.value = engine.id;
    const bits = [engine.name || engine.id];
    if (engine.active) bits.push('active');
    if (engine.available === false) bits.push('not available');
    if (engine.device) bits.push(engine.device);
    el.textContent = bits.join(' · ');
    select.appendChild(el);
  }
  select.value = selected || '';
}

function syncProviderFields() {
  const provider = $('#setProvider')?.value || 'voicestudio';
  $('#vsFields')?.classList.toggle('hidden', provider !== 'voicestudio');
  $('#elFields')?.classList.toggle('hidden', provider !== 'elevenlabs');
  $('#modelCard')?.classList.toggle('hidden', provider !== 'voicestudio');
}

function collectSettingsPatch() {
  const seedRaw = $('#setSeed').value.trim();
  const provider = $('#setProvider').value || 'voicestudio';
  const selectedVoice = $('#setVoice').value || 'default';
  const cfg = state.settings?.config || {};
  const vsVoice = provider === 'voicestudio'
    ? selectedVoice
    : (cfg.voice?.voice_id || 'default');
  const elVoice = provider === 'elevenlabs'
    ? selectedVoice
    : (cfg.elevenlabs?.voice_id || '');
  return {
    tts: {
      provider,
    },
    elevenlabs: {
      api_key: $('#setElKey').value.trim(),
      model: $('#setElModel').value || 'eleven_multilingual_v2',
      voice_id: elVoice,
    },
    voice_studio: {
      base_url: $('#setBaseUrl').value.trim(),
      auto_detect: $('#setAutoDetect').checked,
      api_key: $('#setApiKey').value,
      engine: $('#setEngine').value || '',
    },
    voice: {
      voice_id: vsVoice,
      language: $('#setLanguage').value.trim() || 'English',
    },
    generation: {
      seed: seedRaw === '' ? null : Number(seedRaw),
      num_step: Number($('#setSteps').value) || 16,
      guidance_scale: Number($('#setGuidance').value) || 2.0,
    },
    delivery: {
      preset: $('#setPreset').value || 'teacher',
      expressiveness: Number($('#setExpress').value),
      base_speed: Number($('#setBaseSpeed').value),
      variation_enabled: $('#setVariation').checked,
      emphasis_strength: Number($('#setEmphasis').value),
      question_lift: Number($('#setQuestion').value),
    },
    pauses: {
      comma_ms: Number($('#pauseComma').value) || 0,
      sentence_ms: Number($('#pauseSentence').value) || 0,
      paragraph_ms: Number($('#pauseParagraph').value) || 0,
      bullet_ms: Number($('#pauseBullet').value) || 0,
      heading_before_ms: Number($('#pauseHeadingBefore').value) || 0,
      heading_after_ms: Number($('#pauseHeadingAfter').value) || 0,
    },
    skip: {
      references: $('#skipReferences').checked,
      footnotes: $('#skipFootnotes').checked,
      captions: $('#skipCaptions').checked,
      tables: $('#skipTables').checked,
    },
    modes: {
      study: $('#modeStudy').checked,
      skim: $('#modeSkim').checked,
    },
    playback: {
      prefetch: Number($('#setPrefetch').value) || 2,
    },
    llm: {
      enabled: $('#llmEnabled').checked,
      base_url: $('#llmBase').value.trim(),
      model: $('#llmModel').value.trim(),
    },
    teacher: {
      enabled: $('#setTeacherEnabled').checked,
      api_key: $('#setTeacherKey').value.trim(),
      model: $('#setTeacherModel').value || 'google/gemma-4-26b-a4b-it:free',
      aside_speed: Number($('#setAsideSpeed').value) || 0.94,
      voice_id: $('#setAsideVoice').value || '',
    },
    dev: {
      silent_audio: $('#setSilent').checked,
    },
  };
}

async function saveSettings() {
  const patch = collectSettingsPatch();
  const note = $('#saveState');
  note.textContent = 'Saving…';
  try {
    const data = await api('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    state.settings = { ...state.settings, config: data.config };
    note.textContent = 'Saved';
    setTimeout(() => (note.textContent = ''), 1800);
    fillAsideVoices();
    if (state.doc) await reloadPlayback();
    await refreshStatus();
    await refreshTeacher();
  } catch (err) {
    note.textContent = '';
    toast(err.message, 'error');
  }
}

async function reloadPlayback() {
  if (!state.doc) return;
  const keepSentence = activeSentenceIndex();
  try {
    const data = await api(`/api/documents/${state.doc.id}/playback?mode=${encodeURIComponent(state.mode)}`);
    applyPlayback(data.playback, { keep: false });
    if (keepSentence !== null) {
      const idx = state.sentenceToUnit.get(keepSentence);
      if (idx !== undefined) state.index = idx;
    }
    renderDocument();
    renderMeta();
    setActiveUnit(state.index);
    audioCache.clear();
    stopPlayback();
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* --------------------------------------------------------------- uploading */

async function createFromFile(file) {
  const form = new FormData();
  form.append('file', file);
  toast(`Reading ${file.name}…`);
  try {
    const data = await api('/api/documents', { method: 'POST', body: form });
    await loadLibrary();
    await openDocument(data.document.id, { autoplay: false });
    toast(`Opened ${data.document.title}`, 'ok');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function createFromText(text, title) {
  const form = new FormData();
  form.append('text', text);
  form.append('title', title || '');
  try {
    const data = await api('/api/documents', { method: 'POST', body: form });
    await loadLibrary();
    await openDocument(data.document.id, { autoplay: false });
    toast('Added your text.', 'ok');
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ------------------------------------------------------------ pronunciation */

function fillPronunciationRows(entries) {
  const list = $('#pronList');
  list.innerHTML = '';
  const addRow = (word = '', say = '') => {
    const row = document.createElement('div');
    row.className = 'pron-row';
    const a = document.createElement('input');
    a.value = word;
    a.placeholder = 'Word';
    const b = document.createElement('input');
    b.value = say;
    b.placeholder = 'Say it like…';
    const del = document.createElement('button');
    del.textContent = '×';
    del.title = 'Remove';
    del.onclick = () => row.remove();
    row.append(a, b, del);
    list.appendChild(row);
  };
  for (const [word, say] of Object.entries(entries)) addRow(word, say);
}

function collectPronunciation() {
  const entries = {};
  $$('#pronList .pron-row').forEach((row) => {
    const inputs = row.querySelectorAll('input');
    const word = inputs[0].value.trim();
    const say = inputs[1].value.trim();
    if (word && say) entries[word] = say;
  });
  return entries;
}

/* ------------------------------------------------------------------ export */

let exportPollId = null;

async function startExport() {
  if (!state.doc) {
    toast('Open a document first.');
    return;
  }
  const range = $('#exportRange').value;
  const sentences = state.doc.sentences || [];
  let from = 0;
  let to = sentences.length - 1;
  const current = activeSentenceIndex() ?? 0;
  if (range === 'section') {
    const sections = state.doc.sections || [];
    let start = 0;
    for (const section of sections) {
      if ((section.sentence_start || 0) <= current) start = section.sentence_start || 0;
    }
    from = start;
    const next = sections.find((s) => (s.sentence_start || 0) > start);
    to = next ? Math.max(from, (next.sentence_start || 1) - 1) : sentences.length - 1;
  } else if (range === 'from') {
    from = current;
  }
  const format = $('#exportFormat').value;
  $('#exportStatus').textContent = 'Starting…';
  try {
    const data = await api('/api/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ doc_id: state.doc.id, from, to, format, mode: state.mode }),
    });
    pollExport(data.job.id);
  } catch (err) {
    $('#exportStatus').textContent = err.message;
    toast(err.message, 'error');
  }
}

function pollExport(jobId) {
  if (exportPollId) clearInterval(exportPollId);
  const bar = $('#exportBar');
  const status = $('#exportStatus');
  const link = $('#exportDownload');
  link.classList.add('hidden');
  exportPollId = setInterval(async () => {
    try {
      const job = await api(`/api/export/${jobId}`);
      const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
      bar.style.width = `${pct}%`;
      status.textContent =
        job.state === 'done'
          ? `Done — ${job.total} parts. ${job.note || ''}`
          : job.state === 'error'
            ? `Failed: ${job.error}`
            : `Generating ${job.done}/${job.total}…`;
      if (job.state === 'done') {
        clearInterval(exportPollId);
        exportPollId = null;
        if (job.url) {
          link.href = job.url;
          link.classList.remove('hidden');
          link.textContent = `Download ${job.format.toUpperCase()}`;
        }
      }
      if (job.state === 'error') {
        clearInterval(exportPollId);
        exportPollId = null;
      }
    } catch (err) {
      clearInterval(exportPollId);
      exportPollId = null;
      status.textContent = err.message;
    }
  }, 1200);
}

/* ------------------------------------------------------------------- wire */

function openModal(id) {
  $(`#${id}`).classList.remove('hidden');
}
function closeModal(id) {
  $(`#${id}`).classList.add('hidden');
}

function bind() {
  $('#btnOpen').onclick = () => $('#fileInput').click();
  $('#emptyOpen').onclick = () => $('#fileInput').click();
  $('#btnLibrary').onclick = async () => {
    await loadLibrary();
    const body = $('#libraryBody');
    const data = await api('/api/documents');
    body.innerHTML = '';
    if (!data.documents.length) {
      body.innerHTML = '<p class="hint">No documents yet. Open a file or paste text.</p>';
    }
    for (const doc of data.documents) {
      const row = document.createElement('div');
      row.className = 'library-item';
      const title = document.createElement('div');
      title.className = 'title';
      title.textContent = doc.title || 'Untitled';
      const meta = document.createElement('div');
      meta.className = 'meta';
      meta.textContent = `${doc.words || 0} words · ${doc.sentences || 0} sentences`;
      const open = document.createElement('button');
      open.textContent = 'Open';
      open.onclick = () => {
        closeModal('libraryModal');
        openDocument(doc.id);
      };
      const del = document.createElement('button');
      del.textContent = 'Delete';
      del.onclick = async () => {
        if (!confirm(`Delete "${doc.title}"? The text is removed; cached audio stays.`)) return;
        await api(`/api/documents/${doc.id}`, { method: 'DELETE' });
        if (state.doc?.id === doc.id) {
          state.doc = null;
          $('#content').classList.add('hidden');
          $('#emptyState').classList.remove('hidden');
          stopPlayback();
        }
        closeModal('libraryModal');
        await loadLibrary();
      };
      row.append(title, meta, open, del);
      body.appendChild(row);
    }
    openModal('libraryModal');
  };

  $('#fileInput').onchange = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (file) await createFromFile(file);
  };

  const openPaste = () => {
    $('#pasteText').value = '';
    $('#pasteTitle').value = '';
    openModal('pasteModal');
    setTimeout(() => $('#pasteText').focus(), 50);
  };
  $('#btnPaste').onclick = openPaste;
  $('#emptyPaste').onclick = openPaste;
  $('#pasteCreate').onclick = async () => {
    const text = $('#pasteText').value.trim();
    if (!text) {
      toast('Paste some text first.');
      return;
    }
    closeModal('pasteModal');
    await createFromText(text, $('#pasteTitle').value.trim());
  };

  $$('[data-close]').forEach((el) => {
    el.onclick = () => el.closest('.modal-wrap').classList.add('hidden');
  });
  $$('.modal-wrap').forEach((wrap) => {
    wrap.addEventListener('click', (event) => {
      if (event.target === wrap) wrap.classList.add('hidden');
    });
  });

  $('#btnExplain').onclick = () => requestExplanation({ style: 'explain' });
  $('#modeSelect').onchange = (event) => setPlayMode(event.target.value);
  $('#btnGuideAll').onclick = () => buildGuide();
  $('#btnGuidePlay').onclick = () => {
    const parts = guideParts();
    const next = parts.findIndex((part) => !part.played);
    playGuideFrom(next < 0 ? 0 : next);
  };
  $('#btnGuideClose').onclick = () => setPlayMode('readalong');
  $('#btnAsideClose').onclick = () => {
    hideAside();
    stopAside({ resume: true });
  };
  $('#btnAsidePlay').onclick = async () => {
    if (!state.aside) return;
    asideAudio.currentTime = 0;
    setPlaying(true);
    await asideAudio.play().catch(() => {});
  };
  $('#btnAsideSimpler').onclick = () => requestExplanation({ style: 'simpler' });
  $('#btnAsideExample').onclick = () => requestExplanation({ style: 'example' });
  $('#btnAsideSteps').onclick = () => requestExplanation({ style: 'steps' });

  $('#btnTeacherRefresh').onclick = async () => {
    const status = await refreshTeacher(true);
    if (status?.connected) toast('Free model list refreshed.', 'ok');
  };
  $('#btnTeacherTest').onclick = async () => {
    const box = $('#teacherTestBox');
    box.classList.remove('hidden');
    box.textContent = 'Asking the teacher…';
    if (!state.doc) {
      box.textContent = 'Open a document first, then test on one of its sentences.';
      return;
    }
    try {
      const data = await api('/api/teacher/explain', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          doc_id: state.doc.id,
          sentence_index: activeSentenceIndex() ?? 0,
          style: 'explain',
        }),
      });
      box.textContent = `${data.text} — ${data.model}${data.cached ? ' (cached)' : ''}`;
    } catch (err) {
      box.textContent = err.message;
    }
  };
  $('#setAsideSpeed').oninput = () => {
    $('#asideSpeedLabel').textContent = `${Number($('#setAsideSpeed').value).toFixed(2)}×`;
  };

  $('#btnSettings').onclick = async () => {
    await loadSettings();
    await refreshStatus();
    await refreshTeacher();
    openModal('settingsModal');
  };

  $$('.drawer-tab').forEach((tab) => {
    tab.onclick = () => {
      $$('.drawer-tab').forEach((t) => t.classList.remove('active'));
      $$('.panel').forEach((p) => p.classList.remove('active'));
      tab.classList.add('active');
      $(`.panel[data-panel="${tab.dataset.panel}"]`).classList.add('active');
    };
  });

  $$('.side-tab').forEach((tab) => {
    tab.onclick = () => {
      $$('.side-tab').forEach((t) => t.classList.remove('active'));
      tab.classList.add('active');
      const contents = tab.dataset.tab === 'contents';
      $('#sideContents').classList.toggle('hidden', !contents);
      $('#sideBookmarks').classList.toggle('hidden', contents);
    };
  });

  $('#docSelect').onchange = (event) => {
    if (event.target.value) openDocument(event.target.value);
  };

  $('#settingsSave').onclick = saveSettings;
  $('#setProvider')?.addEventListener('change', syncProviderFields);
  $('#btnModelCheck').onclick = () => refreshModel(true);
  $('#btnModelRefresh').onclick = () => refreshModel(true);
  $('#btnModelPractice').onclick = togglePracticeMode;
  $('#btnReconnect').onclick = async () => {
    try {
      const status = await api('/api/reconnect', { method: 'POST' });
      renderCapabilities(status);
      fillVoices(status.voices || []);
      fillEngineSelect(status.engines || [], $('#setEngine').value);
      await refreshModel(true);
      const name = status.provider === 'elevenlabs' ? 'ElevenLabs' : 'VoiceStudio';
      if (status.connected) {
        setStatus(true, `${status.capabilities?.engine || name} · ready`);
        toast(`Connected to ${name}.`, 'ok');
      } else {
        setStatus(false, `${name} not connected`);
        toast(status.message || `${name} is not connected.`, 'error');
      }
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#btnTestVoice').onclick = async () => {
    const button = $('#btnTestVoice');
    button.disabled = true;
    button.textContent = 'Testing…';
    try {
      const patch = collectSettingsPatch();
      await api('/api/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      const res = await fetch('/api/voice/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: 'Here is the voice you selected. It should sound warm and clear.' }),
      });
      if (!res.ok) {
        let detail = res.statusText;
        try {
          detail = (await res.json()).detail || detail;
        } catch {
          /* ignore */
        }
        throw new Error(detail);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const preview = new Audio(url);
      preview.play();
      toast('Playing the test voice. On CPU the first test may take a while.', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      button.disabled = false;
      button.textContent = 'Test voice';
    }
  };

  $('#btnPlay').onclick = togglePlay;
  $('#btnPrev').onclick = () => {
    if (state.playMode === 'explain' && state.guide?.parts.length) {
      playGuideFrom(Math.max(0, Math.max(0, state.guide.current) - 1));
      return;
    }
    if (audio.currentTime > 2.5) {
      audio.currentTime = 0;
      return;
    }
    playUnit(Math.max(0, state.index - 1));
  };
  $('#btnNext').onclick = () => {
    if (state.playMode === 'explain' && state.guide?.parts.length) {
      playGuideFrom(Math.max(0, state.guide.current) + 1);
      return;
    }
    playUnit(Math.min(state.units.length - 1, state.index + 1));
  };
  $('#btnRepeatSentence').onclick = () => {
    if (state.playMode === 'explain' && state.guide?.parts.length) {
      playGuideFrom(Math.max(0, state.guide.current));
      return;
    }
    playUnit(state.index);
  };
  $('#btnRepeatSection').onclick = () => {
    if (state.playMode === 'explain' && state.guide?.parts.length) {
      playGuideFrom(Math.max(0, state.guide.current));
      return;
    }
    const current = state.units[state.index];
    if (!current) return;
    const sectionStart = current.section;
    const first = state.units.findIndex((u) => u.section === sectionStart);
    playUnit(first < 0 ? state.index : first);
  };

  $('#btnMark').onclick = async () => {
    if (!state.doc) {
      toast('Open a document first.');
      return;
    }
    const sentence = activeSentenceIndex();
    if (sentence === null) return;
    try {
      const data = await api(`/api/documents/${state.doc.id}/bookmarks`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sentence_index: sentence }),
      });
      state.doc.bookmarks = data.bookmarks;
      renderBookmarks();
      toast('Bookmarked.', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#presetSelect').onchange = async (event) => {
    const name = event.target.value;
    try {
      const data = await api(`/api/presets/${encodeURIComponent(name)}/apply`, { method: 'POST' });
      state.settings = { ...state.settings, config: data.config };
      state.activePreset = name;
      $('#setPreset').value = name;
      fillSettingsForm(data.config);
      if (state.doc) await reloadPlayback();
      toast(`Preset "${state.presets[name]?.label || name}" applied.`, 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#btnApplyPreset').onclick = async () => {
    const name = $('#setPreset').value;
    try {
      const data = await api(`/api/presets/${encodeURIComponent(name)}/apply`, { method: 'POST' });
      state.settings = { ...state.settings, config: data.config };
      state.activePreset = name;
      fillSettingsForm(data.config);
      $('#presetSelect').value = name;
      toast('Preset applied.', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#btnSavePreset').onclick = async () => {
    const name = ($('#presetName').value || '').trim() || `custom-${Date.now() % 10000}`;
    const base = state.presets[$('#setPreset').value] || {};
    const value = {
      ...base,
      label: name.replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase()),
      base_speed: Number($('#setBaseSpeed').value),
      expressiveness: Number($('#setExpress').value),
      variation_enabled: $('#setVariation').checked,
      sentence_pause_ms: Number($('#pauseSentence').value),
      paragraph_pause_ms: Number($('#pauseParagraph').value),
      heading_before_ms: Number($('#pauseHeadingBefore').value),
      heading_after_ms: Number($('#pauseHeadingAfter').value),
      bullet_pause_ms: Number($('#pauseBullet').value),
    };
    try {
      const data = await api(`/api/presets/${encodeURIComponent(name)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(value),
      });
      state.presets = data.presets;
      fillPresetSelects();
      $('#setPreset').value = data.name;
      toast('Preset saved.', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#btnDeletePreset').onclick = async () => {
    const name = $('#setPreset').value;
    if (!name) return;
    try {
      const data = await api(`/api/presets/${encodeURIComponent(name)}`, { method: 'DELETE' });
      state.presets = data.presets;
      fillPresetSelects();
      toast('Preset deleted.', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#rateRange').oninput = () => {
    const value = Number($('#rateRange').value);
    $('#rateLabel').textContent = `${value.toFixed(2)}×`;
    audio.playbackRate = value;
  };

  $('#voiceSelect').onchange = async (event) => {
    const chosen = event.target.value;
    const patch = state.status?.provider === 'elevenlabs'
      ? { elevenlabs: { voice_id: chosen } }
      : { voice: { voice_id: chosen } };
    try {
      const data = await api('/api/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (data?.config) state.settings = { ...state.settings, config: data.config };
      $('#setVoice').value = event.target.value;
      audioCache.clear();
      if (state.doc) {
        stopPlayback();
        toast('Voice changed. Playback restarts on the next press.', 'ok');
      }
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#setExpress').oninput = () => {
    $('#expressLabel').textContent = Number($('#setExpress').value).toFixed(2);
  };
  $('#setBaseSpeed').oninput = () => {
    $('#baseSpeedLabel').textContent = `${Number($('#setBaseSpeed').value).toFixed(2)}×`;
  };
  $('#modeSkim').onchange = async (event) => {
    state.mode = event.target.checked ? 'skim' : 'full';
    if (state.doc) await reloadPlayback();
  };

  $('#sleepSelect').onchange = (event) => setSleepTimer(Number(event.target.value));

  $('#btnExport').onclick = () => {
    $('#exportStatus').textContent = 'Export runs through every chunk in order. Cached chunks are instant.';
    $('#exportDownload').classList.add('hidden');
    $('#exportBar').style.width = '0%';
    openModal('exportModal');
  };
  $('#exportStart').onclick = startExport;

  $('#btnPronounce').onclick = async () => {
    const data = await api('/api/pronunciation');
    fillPronunciationRows(data.entries || {});
    openModal('pronounceModal');
  };
  $('#pronAdd').onclick = () => {
    const word = $('#pronWord').value.trim();
    const say = $('#pronSay').value.trim();
    if (!word || !say) {
      toast('Fill in both boxes.');
      return;
    }
    const row = document.createElement('div');
    row.className = 'pron-row';
    row.innerHTML = '<input /><input /><button>×</button>';
    row.querySelectorAll('input')[0].value = word;
    row.querySelectorAll('input')[1].value = say;
    row.querySelector('button').onclick = () => row.remove();
    $('#pronList').appendChild(row);
    $('#pronWord').value = '';
    $('#pronSay').value = '';
  };
  $('#pronSave').onclick = async () => {
    try {
      await api('/api/pronunciation', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entries: collectPronunciation() }),
      });
      toast('Pronunciation dictionary saved. Re-open a document to apply it.', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  $('#btnAddWord').onclick = async () => {
    const selection = window.getSelection()?.toString().trim();
    await $('#btnPronounce').onclick();
    if (selection && selection.length < 60) $('#pronWord').value = selection;
  };

  $('#btnLogs').onclick = async () => {
    try {
      const data = await api('/api/logs?lines=120');
      const box = $('#logTail');
      box.textContent = (data.lines || []).join('\n') || 'No log lines yet.';
      box.classList.toggle('hidden');
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  document.addEventListener('keydown', (event) => {
    const tag = (event.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const key = event.key.toLowerCase();
    if (key === ' ' || key === 'k') {
      event.preventDefault();
      togglePlay();
    } else if (key === 'arrowright') {
      event.preventDefault();
      if (state.playMode === 'explain' && state.guide?.parts.length) {
        playGuideFrom(Math.max(0, state.guide.current) + 1);
      } else {
        playUnit(Math.min(state.units.length - 1, state.index + 1));
      }
    } else if (key === 'arrowleft') {
      event.preventDefault();
      if (state.playMode === 'explain' && state.guide?.parts.length) {
        playGuideFrom(Math.max(0, Math.max(0, state.guide.current) - 1));
      } else {
        playUnit(Math.max(0, state.index - 1));
      }
    } else if (key === 'r') {
      if (state.playMode === 'explain' && state.guide?.parts.length) {
        playGuideFrom(Math.max(0, state.guide.current));
      } else {
        playUnit(state.index);
      }
    } else if (key === 'e') {
      requestExplanation({ style: 'explain' });
    } else if (key === 'escape') {
      if (!$('#teacherAside')?.classList.contains('hidden')) {
        hideAside();
        stopAside({ resume: true });
      } else if (state.playMode === 'explain') {
        setPlayMode('readalong');
      }
    } else if (key === 'b') {
      $('#btnMark').click();
    } else if (key === 's') {
      $('#btnSettings').click();
    }
  });

  window.addEventListener('beforeunload', () => {
    try {
      const id = state.doc?.id;
      if (!id) return;
      const sentence = activeSentenceIndex();
      if (sentence === null) return;
      navigator.sendBeacon(
        `/api/documents/${id}/position`,
        new Blob([JSON.stringify({ sentence_index: sentence })], { type: 'application/json' })
      );
    } catch {
      /* ignore */
    }
  });
}

async function boot() {
  bind();
  // The library must not wait on VoiceStudio: probing a closed app used to
  // stall this for a minute and left the select empty.
  // The engine always has a default voice, so the pickers are usable before
  // VoiceStudio answers (and while the model is still downloading).
  fillVoices([]);
  setPlayMode(storedPlayMode(), { quiet: true });
  refreshStatus();
  await loadSettings();
  await loadLibrary();
  refreshTeacher();
  setInterval(refreshStatus, 20000);
}

boot();
