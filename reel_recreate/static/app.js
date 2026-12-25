'use strict';
const $ = id => document.getElementById(id);
const STEPS = {get: 'Downloading video', sound: 'Extracting audio', cuts: 'Making cuts', words: 'Reading text', measure: 'Matching text timing', effects: 'Adding effects', text: 'Adding texts', build: 'Building Premiere file'};
let token = document.documentElement.dataset.token;
let state = null, shown = null, timer = null, result = null, offline = false;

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
  timer = setTimeout(refresh, state && state.job && state.job.state === 'running' ? 600 : 3000);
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
  }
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
refresh();
