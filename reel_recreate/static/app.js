'use strict';
const $ = id => document.getElementById(id);
const STEPS = {get: 'Downloading video', sound: 'Extracting audio', cuts: 'Making cuts', words: 'Reading text', measure: 'Matching text timing', effects: 'Adding effects', text: 'Adding texts', build: 'Building Premiere file'};
const RENDER_STEPS = [['uploading', 'Uploading'], ['analyzing', 'Analyzing'], ['matching', 'Matching'], ['rendering', 'Rendering'], ['done', 'Done']];
let token = document.documentElement.dataset.token;
let state = null, shown = null, timer = null, result = null, offline = false;
let queuedFiles = [], savedFiles = [], uploading = false, renderShown = null, driveShown = null, selectedTemplate = '', shotOverrides = {};

async function call(path, data, options) {
  const send = () => fetch(path, options || data ? {method: 'POST', ...(options || {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)}),
    headers: {...(options ? options.headers : {'Content-Type': 'application/json'}), 'X-Token': token}} : undefined)
    .catch(() => { throw Object.assign(new Error('Reel Recreate has stopped. Start it again.'), {offline: true}); });
  let r = await send(), body = await r.json().catch(() => ({}));
  if (body.reload) {  // The app was restarted while this page stayed open, so fetch its new token.
    const page = await fetch('/').then(p => p.text()).catch(() => '');
    token = (page.match(/data-token="([^"]+)"/) || [])[1] || token;
    r = await send();
    body = await r.json().catch(() => ({}));
  }
  if (!r.ok) throw Object.assign(new Error(body.error || 'Something went wrong. Try again.'), {detail: body.detail});
  return body;
}

function el(tag, name, text) {
  const n = document.createElement(tag);
  if (name) n.className = name;
  if (text !== undefined) n.textContent = text;
  return n;
}

function problem(message, detail, canRetry) {
  $('problem').hidden = !message;
  $('problemText').textContent = message || '';
  $('problemMore').hidden = !detail;
  $('problemDetail').textContent = detail || '';
  $('retry').hidden = !canRetry;
}

function clock(s) {
  s = Math.max(0, Math.round(s));
  return Math.floor(s / 60) + 'm ' + String(s % 60).padStart(2, '0') + 's';
}

async function refresh() {
  clearTimeout(timer);
  try {
    const next = await call('/api/state');
    if (offline) problem('');
    offline = false;
    draw(next);
  } catch (e) {
    offline = !!e.offline;
    problem(e.message);
  }
  timer = setTimeout(refresh, (state && state.job && state.job.state === 'running') || (state && state.render && state.render.state === 'running') || (state && state.drive && state.drive.state === 'running') ? 600 : 3000);
}

/* The step cards. at is the running step, or the number of steps when everything is finished. */
function steps(title, at, share, times, seconds, running) {
  const names = Object.values(STEPS), keys = Object.keys(STEPS), total = names.length;
  $('workPanel').hidden = false;
  $('workTitle').textContent = title;
  $('workCount').textContent = `${at}/${total} steps done` + (at < total ? ` · ${total - at} left` : '');
  $('workTime').textContent = seconds == null ? '' : (running ? 'Elapsed ' : 'Took ') + clock(seconds);
  $('wholeFill').style.width = (at + (share || 0)) / total * 100 + '%';
  $('stop').hidden = !running;
  if ($('stages').children.length !== total) $('stages').replaceChildren(...names.map(name => {
    const li = el('li'), bar = el('span', 'bar');
    bar.append(el('span', 'fill'));
    li.append(el('b', '', name), bar, el('span', 'state'));
    return li;
  }));
  [...$('stages').children].forEach((li, i) => {
    const done = i < at, now = i === at, time = times[keys[i]];
    const kind = done ? 'done' : now && running ? 'now' + (share ? '' : ' waiting') : '';
    if (now && running && !li.classList.contains('now')) $('stages').scrollTo({left: li.offsetLeft - $('stages').offsetLeft - 60, behavior: 'smooth'});
    if (li.className !== kind) li.className = kind;
    li.querySelector('.fill').style.width = now && share ? share * 100 + '%' : '';
    li.querySelector('.state').textContent = done ? 'Done' + (time == null ? '' : ' · ' + (time < 1 ? '<1s' : time < 60 ? Math.round(time) + 's' : clock(time)))
      : now && running ? (share ? Math.round(share * 100) + '% · ' : '') + 'Working' : now ? 'Stopped' : 'Waiting';
  });
}

function draw(next) {
  state = {...state, ...next};
  const s = state.settings, now = s.providers[s.provider], job = state.job;
  $('aiButton').classList.toggle('ready', s.ready);
  $('aiName').textContent = s.ready ? now.label + ' · ' + now.model : 'Add API key';
  const running = job && job.state === 'running';
  $('startPanel').hidden = !!running;
  if (job && (running || shown !== job.id)) {
    const at = Object.keys(STEPS).indexOf(job.stage);
    if (running && at < 0) return location.reload();  // This page is older than the app.
    if (running) {
      problem('');
      $('result').hidden = true;
      steps(job.stopping ? 'Stopping after this step…' : STEPS[job.stage] + '…', at, job.share, job.steps, Date.now() / 1000 - job.started, true);
    } else {
      shown = job.id;
      if (job.state === 'done') open(job.result);
      else steps(job.state === 'failed' ? 'Could not finish' : 'Stopped', at, 0, job.steps, null, false);
      if (job.state === 'failed') problem(job.error, job.detail, true);
    }
  }
  const names = JSON.stringify(state.history);
  if (templates.history !== names) {
    templates.history = names;
    templates();
    syncTemplateSelect();
  }
  drawRender(state.render);
  drawDrive(state.drive);
}

/* A short message at the bottom of the screen. */
function say(text, bad) {
  clearTimeout(say.timer);
  $('toast').textContent = text;
  $('toast').className = bad ? 'bad' : '';
  $('toast').hidden = !text;
  say.timer = setTimeout(() => { $('toast').hidden = true; }, bad ? 12000 : 6000);
}

/* The four editor logos. Premiere Pro and CapCut are connected. */
function apps(name) {
  const routes = {premiere: ['/api/premiere', 'Opening in Premiere Pro…'], capcut: ['/api/capcut', 'Sending to CapCut…']};
  return [['premiere', 'Premiere Pro'], ['aftereffects', 'After Effects'], ['resolve', 'DaVinci Resolve'], ['capcut', 'CapCut']].map(([id, title]) => {
    const button = el('button'), logo = el('img');
    button.type = 'button';
    button.title = title;
    button.setAttribute('aria-label', 'Open in ' + title);
    logo.src = 'apps/' + id + '.png';
    logo.alt = '';
    button.append(logo);
    button.onclick = !routes[id] ? () => say(title + ' is coming soon.') : async () => {
      const [endpoint, status] = routes[id];
      button.disabled = true;
      say(status);
      try {
        say((await call(endpoint, {name})).message);
      } catch (e) {
        say(e.message, true);
      }
      button.disabled = false;
    };
    return button;
  });
}

function preview(name, title) {
  $('previewName').textContent = title;
  $('previewVideo').src = '/video/' + encodeURIComponent(name);
  $('preview').showModal();
  $('previewVideo').play().catch(() => {});
}

/* Everything made here, then the user's own collections. */
async function templates() {
  if (!templates.mine) templates.mine = await call('/api/library').catch(() => []);
  const reels = {name: 'Templates history', templates: state.history.map(h => ({...h, formats: [{id: h.name, label: h.wide ? 'Horizontal' : 'Vertical', aspect: h.wide ? '16:9' : '9:16', preview: true}]}))};
  const groups = [reels, ...templates.mine].filter(g => g.templates.length);
  const shut = [...$('templates').children].filter(d => !d.open).map(d => d.dataset.name), first = !$('templates').children.length;
  $('templates').hidden = !groups.length;
  $('templates').replaceChildren(...groups.map((g, i) => {
    const box = el('details'), head = el('summary', '', g.name);
    box.dataset.name = g.name;
    box.open = first ? i === 0 : !shut.includes(g.name);
    head.append(el('span', '', g.templates.length + (g.templates.length === 1 ? ' template' : ' templates')));
    box.append(head, ...g.templates.map(t => {
      const row = el('article', 'template'), cover = el('img'), text = el('div');
      cover.src = '/cover/' + encodeURIComponent(t.formats[0].id) + '?v=2';
      cover.alt = '';
      cover.loading = 'lazy';
      text.append(el('h3', '', t.name), el('p', '', [t.seconds && +t.seconds.toFixed(1) + 's', t.clips > 1 && t.clips + ' clips'].filter(Boolean).join(' · ')));
      row.append(cover, text, ...t.formats.map(f => {
        const line = el('div', 'format'), label = el('span', '', f.label), watch = el('button', '', 'Preview'), folder = el('button', '', 'Open folder'), logos = el('div', 'apps');
        watch.type = folder.type = 'button';
        watch.disabled = !f.preview;
        watch.onclick = () => preview(f.id, t.name + (t.formats.length > 1 ? ' · ' + f.label : ''));
        folder.onclick = () => act('/api/open', {name: f.id});
        label.append(el('small', '', f.aspect));
        logos.append(...apps(f.id));
        line.append(label, watch, folder, logos);
        return line;
      }));
      return row;
    }));
    return box;
  }));
}

async function open(name) {
  try {
    result = await call('/api/result/' + encodeURIComponent(name));
  } catch (e) {
    return problem(e.message);
  }
  problem('');
  steps('Completed', Object.keys(STEPS).length, 0, result.steps, result.seconds, false);
  $('result').hidden = false;
  $('video').src = '/video/' + encodeURIComponent(name);
  $('resultApps').replaceChildren(...apps(name));
  $('fontBox').hidden = !result.fonts.length;
  $('fontText').textContent = 'Install for an exact match: ' + result.fonts.join(', ') + '. A similar font is used until then.';
  selectedTemplate = name;
  syncTemplateSelect();
  loadSavedMaterial(name);
  $('workPanel').scrollIntoView({block: 'start', behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth'});
}

async function act(path, data) {
  problem('');
  try {
    draw(await call(path, data));
    refresh();
    return true;
  } catch (e) {
    problem(e.message, e.detail);
  }
}

function needAI() {
  if (state && state.settings.ready) return false;
  openSettings('Add your API key first. It stays on this computer.');
  return true;
}

$('linkForm').onsubmit = async e => {
  e.preventDefault();
  if (!$('link').value.trim()) return problem('Paste a reel link first, or choose a video.');
  if (needAI()) return;
  if (await act('/api/start', {link: $('link').value})) $('link').value = '';
};

async function send(file) {
  if (!file || needAI()) return;
  problem('');
  const label = $('drop').querySelector('span'), before = label.innerHTML;
  label.textContent = 'Adding ' + file.name + '…';
  try {
    draw(await call('/api/upload', null, {headers: {'X-Name': encodeURIComponent(file.name)}, body: file}));
    refresh();
  } catch (e) {
    problem(e.message, e.detail);
  }
  label.innerHTML = before;
}
$('file').onchange = e => { send(e.target.files[0]); e.target.value = ''; };
for (const kind of ['dragover', 'drop', 'dragleave']) $('drop').addEventListener(kind, e => {
  e.preventDefault();
  $('drop').classList.toggle('over', kind === 'dragover');
  if (kind === 'drop') send(e.dataTransfer.files[0]);
});
for (const kind of ['dragover', 'drop']) window.addEventListener(kind, e => e.preventDefault());

$('previewClose').onclick = () => $('preview').close();
$('preview').onclose = () => $('previewVideo').removeAttribute('src') || $('previewVideo').load();
$('stop').onclick = () => act('/api/stop', {});
$('retry').onclick = () => needAI() || act('/api/retry', {});
$('openFolder').onclick = () => act('/api/open', {name: result.name});
$('checkFont').onclick = async () => {
  if (await act('/api/rebuild', {name: result.name})) open(result.name);
};
$('problemSettings').onclick = () => openSettings();
$('aiButton').onclick = () => openSettings();

function note(text, kind) {
  $('settingsNote').textContent = text || '';
  $('settingsNote').className = kind || 'muted';
}

function fillSettings() {
  const p = state.settings.providers[$('provider').value];
  $('urlRow').hidden = !p.can_change_url;
  $('url').value = p.can_change_url ? p.url : '';
  $('key').value = '';
  $('key').placeholder = p.has_key ? 'Saved. Type to replace it' : p.needs_key ? 'Paste your key' : 'Only if your service needs one';
  $('keyHelp').hidden = !p.help;
  if (p.help) $('keyHelp').href = p.help;
  $('model').value = p.model;
  $('modelList').replaceChildren(...p.models.map(m => Object.assign(el('option'), {value: m})));
  $('forget').hidden = !p.has_key;
}

function openSettings(message) {
  if (!state) return;
  const s = state.settings;
  $('provider').replaceChildren(...Object.entries(s.providers).map(([k, p]) => Object.assign(el('option', '', p.label), {value: k})));
  $('provider').value = s.provider;
  fillSettings();
  note(message || 'Use a model that can read pictures. Stronger models read text better.');
  if (!$('settings').open) $('settings').showModal();
}
$('provider').onchange = () => { fillSettings(); note(''); };
$('closeSettings').onclick = () => $('settings').close();
const typed = () => ({provider: $('provider').value, model: $('model').value, key: $('key').value || null, url: $('url').value || null});

$('loadModels').onclick = async () => {
  $('loadModels').disabled = true;
  note('Loading…');
  try {
    const {models} = await call('/api/models', typed());
    $('modelList').replaceChildren(...models.map(m => Object.assign(el('option'), {value: m})));
    note(models.length ? 'Connected. ' + models.length + (models.length === 1 ? ' model' : ' models') + ' found. Choose one in the Model box.' : 'Connected, but no models were found.', 'ok');
    if (models.length && !models.includes($('model').value)) { $('model').value = ''; $('model').focus(); }
  } catch (e) {
    note(e.message, 'bad');
  }
  $('loadModels').disabled = false;
};

$('settingsForm').onsubmit = async e => {
  e.preventDefault();
  if (!$('model').value.trim()) return note('Choose a model. Load list shows what your key can use.', 'bad');
  try {
    draw(await call('/api/settings', typed()));
    if (!state.settings.ready) return note('Paste your API key to finish.', 'bad');
    $('key').value = '';
    $('settings').close();
  } catch (err) {
    note(err.message, 'bad');
  }
};
$('forget').onclick = async () => {
  try {
    draw(await call('/api/forget', {provider: $('provider').value}));
    fillSettings();
    note('Key removed.');
  } catch (e) {
    note(e.message, 'bad');
  }
};

/* --- Auto-Edit / Render Reel: unlimited queued user media + batched AI matching + fast FFmpeg render --- */
function syncTemplateSelect() {
  const select = $('renderTemplate');
  const history = (state && state.history) || [];
  if (!history.length) {
    select.replaceChildren();
    selectedTemplate = '';
    $('materialToolbar').hidden = !queuedFiles.length && !savedFiles.length;
    return;
  }
  const prev = selectedTemplate || select.value;
  const keep = history.some(h => h.name === prev) ? prev : history[0].name;
  select.replaceChildren(...history.map(h => Object.assign(el('option', '', h.name), {value: h.name})));
  select.value = keep;
  if (selectedTemplate !== keep) {
    selectedTemplate = keep;
    loadSavedMaterial(keep);
  }
  $('materialToolbar').hidden = false;
}

async function loadSavedMaterial(name) {
  if (!name) { savedFiles = []; $('shotReviewBox').hidden = true; return drawMaterialGrid(); }
  try {
    const info = await call('/api/material/list/' + encodeURIComponent(name));
    savedFiles = info.files || [];
    if (info.has_final && (!state || !state.render || state.render.state !== 'running')) showFinal(name);
  } catch {
    savedFiles = [];
  }
  drawMaterialGrid();
  loadShots(name);
}

async function loadShots(name) {
  if (!name) { $('shotReviewBox').hidden = true; return; }
  try {
    const res = await call('/api/render/shots/' + encodeURIComponent(name));
    const shots = res.shots || [];
    shotOverrides = {};
    shots.forEach(s => { if (s.override && s.override !== 'AUTO') shotOverrides[String(s.scene)] = s.override; });
    $('shotReviewBox').hidden = !shots.length;
    $('shotCount').textContent = `(${shots.length} clean shots)`;
    const modeLabel = {KEEP_ORIGINAL: 'Keep Original', SLOT_REPLACE: 'Slot Replace', BG_REPLACE: 'Replace BG'};
    $('shotGrid').replaceChildren(...shots.map(s => {
      const card = el('div', 'shot-card');
      const img = Object.assign(el('img'), {src: s.thumb, alt: `Shot ${s.scene}`, loading: 'lazy'});
      const info = el('div', 'shot-info');
      const badge = s.slots > 0 ? ` · ${s.slots} slot${s.slots > 1 ? 's' : ''}` : '';
      info.append(el('b', '', `#${s.scene} · ${s.start_s}s–${s.end_s}s`), el('small', '', (modeLabel[s.auto_mode] || s.auto_mode) + badge));
      const sel = el('select');
      sel.setAttribute('aria-label', `Mode for shot ${s.scene}`);
      [['AUTO', 'Auto'], ['KEEP_ORIGINAL', 'Keep Original'], ['SLOT_REPLACE', 'Slot Replace'], ['BG_REPLACE', 'Replace BG']].forEach(([val, lbl]) => {
        sel.append(Object.assign(el('option', '', lbl), {value: val}));
      });
      sel.value = s.override || 'AUTO';
      sel.onchange = async () => {
        if (sel.value === 'AUTO') delete shotOverrides[String(s.scene)];
        else shotOverrides[String(s.scene)] = sel.value;
        try {
          await call('/api/render/overrides', {template: name, overrides: shotOverrides});
          say(`Shot #${s.scene} set to ${sel.options[sel.selectedIndex].text}.`);
        } catch (e) {
          say(e.message, true);
        }
      };
      card.append(img, info, sel);
      return card;
    }));
  } catch {
    $('shotReviewBox').hidden = true;
  }
}

function addMaterialFiles(fileList) {
  const allowed = /\.(jpe?g|png|webp|bmp|mp4|mov|m4v|webm|mkv|avi)$/i;
  let added = 0;
  for (const file of fileList || []) {
    if (!allowed.test(file.name) && !/^image\/|^video\//.test(file.type || '')) continue;
    const dup = queuedFiles.some(item => item.file.name === file.name && item.file.size === file.size && item.file.lastModified === file.lastModified);
    if (dup) continue;
    const isPhoto = (file.type || '').startsWith('image/') || /\.(jpe?g|png|webp|bmp)$/i.test(file.name);
    queuedFiles.push({id: crypto.randomUUID ? crypto.randomUUID() : String(Date.now() + Math.random()), file, isPhoto, url: URL.createObjectURL(file)});
    added++;
  }
  if (added) $('materialToolbar').hidden = false;
  drawMaterialGrid();
  if (added) say(`Added ${added} ${added === 1 ? 'file' : 'files'} (${queuedFiles.length + savedFiles.length} total).`);
}

function removeQueued(id) {
  const idx = queuedFiles.findIndex(item => item.id === id);
  if (idx >= 0) {
    URL.revokeObjectURL(queuedFiles[idx].url);
    queuedFiles.splice(idx, 1);
    drawMaterialGrid();
  }
}

async function removeSaved(fileName) {
  if (!selectedTemplate) return;
  try {
    const r = await call('/api/material/delete', {template: selectedTemplate, file: fileName});
    savedFiles = r.files || [];
    drawMaterialGrid();
  } catch (e) {
    renderError(e.message, e.detail);
  }
}

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  if (bytes >= 1024) return Math.round(bytes / 1024) + ' KB';
  return bytes + ' B';
}

function drawMaterialGrid() {
  const total = queuedFiles.length + savedFiles.length;
  $('materialCount').textContent = `${total} ${total === 1 ? 'file' : 'files'}`;
  $('clearMaterial').hidden = !queuedFiles.length;
  $('materialGrid').hidden = !total;
  const nodes = [];

  for (const item of queuedFiles) {
    const card = el('div', 'mat-card');
    const thumb = item.isPhoto ? Object.assign(el('img'), {src: item.url, alt: ''}) : Object.assign(el('video'), {src: item.url, muted: true, preload: 'metadata'});
    const meta = el('div', 'mat-meta');
    meta.append(el('span', 'mat-name', item.file.name), el('small', '', (item.isPhoto ? 'Photo' : 'Video') + ' · ' + formatSize(item.file.size) + ' · New'));
    const del = el('button', 'mat-del', '×');
    del.type = 'button';
    del.title = 'Remove ' + item.file.name;
    del.setAttribute('aria-label', 'Remove ' + item.file.name);
    del.onclick = () => removeQueued(item.id);
    card.append(thumb, meta, del);
    nodes.push(card);
  }

  for (const f of savedFiles) {
    const card = el('div', 'mat-card saved');
    const badge = el('div', 'mat-badge', f.kind === 'photo' ? 'IMG' : 'VID');
    const meta = el('div', 'mat-meta');
    meta.append(el('span', 'mat-name', f.name), el('small', '', (f.kind === 'photo' ? 'Photo' : 'Video') + ' · ' + formatSize(f.size) + ' · Saved'));
    const del = el('button', 'mat-del', '×');
    del.type = 'button';
    del.title = 'Delete ' + f.name;
    del.setAttribute('aria-label', 'Delete ' + f.name);
    del.onclick = () => removeSaved(f.name);
    card.append(badge, meta, del);
    nodes.push(card);
  }

  $('materialGrid').replaceChildren(...nodes);
}

function renderError(message, detail) {
  $('renderProblem').hidden = !message;
  $('renderProblemText').textContent = message || '';
  $('renderProblemMore').hidden = !detail;
  $('renderProblemDetail').textContent = detail || '';
}

function setRenderProgress(stage, share, message, logs, running) {
  $('renderStatus').hidden = false;
  const idx = RENDER_STEPS.findIndex(([k]) => k === stage);
  const label = (RENDER_STEPS[idx] || ['', stage])[1];
  $('renderStageLabel').textContent = label + (running ? '…' : '');
  $('renderMsg').textContent = message || '';
  const total = RENDER_STEPS.length - 1;
  const pct = stage === 'done' ? 100 : Math.max(0, Math.min(100, ((Math.max(0, idx) + (share || 0)) / total) * 100));
  $('renderFill').style.width = pct + '%';
  $('renderSteps').replaceChildren(...RENDER_STEPS.map(([k, title], i) => {
    const cls = stage === 'done' || i < idx ? 'done' : i === idx && running ? 'now' : '';
    return el('li', cls, title);
  }));
  const hasLogs = logs && logs.length > 0;
  $('renderLogBox').hidden = !hasLogs;
  if (hasLogs) $('renderLog').textContent = logs.join('\n');
  $('autoGenerate').disabled = !!running || uploading;
  $('renderStop').hidden = !running;
}

function showFinal(templateName) {
  const safe = encodeURIComponent(templateName);
  $('finalPanel').hidden = false;
  const src = '/final/' + safe + '?t=' + Date.now();
  if (!$('finalVideo').src || !$('finalVideo').src.includes('/final/' + safe)) {
    $('finalVideo').src = src;
  }
  $('downloadFinal').href = '/final/' + safe + '?download=1';
  $('openFinalFolder').onclick = () => act('/api/open', {name: templateName});
}

function drawRender(r) {
  if (!r || uploading) return;
  const running = r.state === 'running';
  if (running) {
    renderError('');
    setRenderProgress(r.stage, r.share, r.message, r.logs, true);
    renderShown = null;
  } else if (renderShown !== (r.state + ':' + (r.started || ''))) {
    renderShown = r.state + ':' + (r.started || '');
    if (r.state === 'done') {
      renderError('');
      setRenderProgress('done', 1, r.seconds != null ? `Ready in ${clock(r.seconds)}` : 'Final reel ready!', r.logs, false);
      if (r.result) {
        selectedTemplate = r.result;
        showFinal(r.result);
        $('finalVideo').src = '/final/' + encodeURIComponent(r.result) + '?t=' + Date.now();
        $('finalPanel').scrollIntoView({block: 'nearest', behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth'});
      }
    } else if (r.state === 'failed') {
      setRenderProgress(r.stage, r.share, 'Failed', r.logs, false);
      renderError(r.error, r.detail);
    } else if (r.state === 'stopped') {
      setRenderProgress(r.stage, r.share, 'Stopped', r.logs, false);
    }
  }
}

$('materialInput').onchange = e => { addMaterialFiles(e.target.files); e.target.value = ''; };
for (const kind of ['dragover', 'drop', 'dragleave']) $('materialDrop').addEventListener(kind, e => {
  e.preventDefault();
  $('materialDrop').classList.toggle('over', kind === 'dragover');
  if (kind === 'drop') addMaterialFiles(e.dataTransfer.files);
});
$('clearMaterial').onclick = () => {
  for (const item of queuedFiles) URL.revokeObjectURL(item.url);
  queuedFiles = [];
  drawMaterialGrid();
};
$('renderTemplate').onchange = e => {
  selectedTemplate = e.target.value;
  loadSavedMaterial(selectedTemplate);
};
$('renderStop').onclick = async () => {
  try { await call('/api/render/stop', {}); } catch {}
};

/* --- Multiple Google Drive folder/file inputs + live %, elapsed, approx ETA --- */
function addDriveRow(value) {
  const row = el('div', 'drive-row');
  const input = Object.assign(el('input'), {type: 'text', autocomplete: 'off', value: value || '', placeholder: 'Paste Drive folder or file link'});
  input.setAttribute('aria-label', 'Google Drive folder or file link');
  input.addEventListener('paste', e => {
    const text = (e.clipboardData || window.clipboardData).getData('text') || '';
    const parts = text.split(/[\s,]+/).filter(Boolean);
    if (parts.length > 1) {
      e.preventDefault();
      input.value = parts[0];
      parts.slice(1).forEach(p => addDriveRow(p));
    }
  });
  const del = el('button', 'drive-del', '×');
  del.type = 'button';
  del.title = 'Remove link';
  del.setAttribute('aria-label', 'Remove Drive link');
  del.onclick = () => {
    if ($('driveList').children.length > 1) row.remove();
    else input.value = '';
  };
  row.append(input, del);
  $('driveList').append(row);
}
addDriveRow('');
$('addDriveRow').onclick = () => addDriveRow('');

function drawDrive(d) {
  if (!d) return;
  const running = d.state === 'running';
  $('driveStatus').hidden = false;
  $('driveImport').disabled = running;
  $('driveStop').hidden = !running;
  const pct = d.percent != null ? d.percent : Math.round((d.share || 0) * 100);
  $('driveFill').style.width = Math.max(0, Math.min(100, pct)) + '%';
  const countTxt = d.total_items ? ` · ${d.done_items || 0}/${d.total_items} files` : '';
  $('drivePct').textContent = `${pct}%${countTxt}`;
  const elapsed = d.elapsed != null ? 'Elapsed ' + clock(d.elapsed) : '';
  const eta = running ? (d.eta != null ? ' · ETA ~' + clock(d.eta) : ' · Calculating ETA…') : '';
  $('driveTime').textContent = elapsed + eta;
  $('driveMsg').textContent = d.message || '';
  const hasLogs = d.logs && d.logs.length > 0;
  $('driveLogBox').hidden = !hasLogs;
  if (hasLogs) $('driveLog').textContent = d.logs.join('\n');

  const key = `${d.state}:${d.started}:${d.done_items}:${d.saved ? d.saved.length : 0}`;
  if (driveShown !== key) {
    driveShown = key;
    if (d.files && d.files.length && d.template === selectedTemplate) {
      savedFiles = d.files;
      $('materialToolbar').hidden = false;
      drawMaterialGrid();
    }
    const noteEl = $('driveNote');
    if (d.state === 'done') {
      noteEl.hidden = false;
      const parts = [`Imported ${d.saved.length} file(s)`];
      if (d.skipped && d.skipped.length) parts.push(`skipped ${d.skipped.length} non-media`);
      if (d.errors && d.errors.length) parts.push(`${d.errors.length} failed`);
      noteEl.className = 'drive-note ' + (d.errors && d.errors.length ? '' : 'ok');
      noteEl.textContent = parts.join(' · ') + '.';
    } else if (d.state === 'failed') {
      noteEl.hidden = false;
      noteEl.className = 'drive-note bad';
      noteEl.textContent = d.error || 'Drive import failed.';
    } else if (d.state === 'stopped') {
      noteEl.hidden = false;
      noteEl.className = 'drive-note';
      noteEl.textContent = `Stopped (${d.saved ? d.saved.length : 0} file(s) saved).`;
    } else {
      noteEl.hidden = true;
    }
  }
}

$('driveStop').onclick = async () => {
  try { await call('/api/material/drive/stop', {}); } catch {}
};

$('driveImport').onclick = async () => {
  renderError('');
  const noteEl = $('driveNote');
  const links = [...$('driveList').querySelectorAll('input')].map(i => i.value.trim()).filter(Boolean);
  const templateName = selectedTemplate || $('renderTemplate').value;
  if (!templateName) {
    return renderError('First recreate a Sample Reel so there is a template folder to import Drive files into.');
  }
  if (!links.length) {
    return renderError('Paste at least one public Google Drive folder or file link first.');
  }
  noteEl.hidden = true;
  try {
    const r = await call('/api/material/drive/start', {template: templateName, links});
    driveShown = null;
    drawDrive(r.drive);
    refresh();
  } catch (e) {
    noteEl.hidden = false;
    noteEl.className = 'drive-note bad';
    noteEl.textContent = e.message;
  }
};

$('autoGenerate').onclick = async () => {
  renderError('');
  const templateName = selectedTemplate || $('renderTemplate').value;
  if (!templateName) {
    return renderError('First recreate a Sample Reel (paste a link or pick a video on the left) so there is a template to edit onto.');
  }
  if (!queuedFiles.length && !savedFiles.length) {
    return renderError('Add at least one photo or video to Your Material first.');
  }
  if (uploading) return;
  uploading = true;
  $('autoGenerate').disabled = true;
  try {
    if (queuedFiles.length) {
      const total = queuedFiles.length;
      const toUpload = [...queuedFiles];
      for (let i = 0; i < toUpload.length; i++) {
        const item = toUpload[i];
        setRenderProgress('uploading', i / total, `Uploading ${i + 1}/${total}: ${item.file.name}`, [], true);
        const r = await call('/api/material/upload', null, {
          headers: {'X-Template': encodeURIComponent(templateName), 'X-Name': encodeURIComponent(item.file.name)},
          body: item.file,
        });
        savedFiles = r.files || savedFiles;
        URL.revokeObjectURL(item.url);
        queuedFiles = queuedFiles.filter(q => q.id !== item.id);
        drawMaterialGrid();
      }
      setRenderProgress('uploading', 1, `Uploaded ${total} ${total === 1 ? 'file' : 'files'}.`, [], true);
    }
    const res = await call('/api/render/start', {name: templateName});
    uploading = false;
    drawRender(res.render);
    refresh();
  } catch (e) {
    uploading = false;
    $('autoGenerate').disabled = false;
    $('renderStop').hidden = true;
    renderError(e.message, e.detail);
  }
};

refresh();
