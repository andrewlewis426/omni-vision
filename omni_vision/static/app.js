// omni-vision live screen: impact replay, the 21 metrics, and the shot log.
'use strict';

const $ = s => document.querySelector(s);
const state = {
  metrics: [], shots: new Map(), order: [], selected: null, live: true,
  units: localStorage.getItem('ov_units') || 'imperial', status: {},
};

// ------------------------------------------------------------ units & formatting

const CONV = {
  imperial: { speed: [2.236936, 'mph'], dist: [1.093613, 'yd'], height: [3.28084, 'ft'] },
  metric:   { speed: [1, 'm/s'], dist: [1, 'm'], height: [1, 'm'] },
};
// positive = right (direction, path, face, axis, offline) per the Accessory API
const LR = new Set(['launch_direction', 'club_path', 'face_angle', 'face_to_path', 'spin_axis', 'offline', 'side_spin']);
const UD = new Set(['attack_angle']);

function fmt(key, kind, decimals, v) {
  if (v === null || v === undefined || Number.isNaN(v)) return { text: '–', unit: '', none: true };
  let unit = '', x = v;
  if (CONV[state.units][kind]) { const [f, u] = CONV[state.units][kind]; x = v * f; unit = u; }
  else if (kind === 'angle') unit = '°';
  else if (kind === 'rpm') unit = 'rpm';
  else if (kind === 'mm') unit = 'mm';
  let side = '';
  if (LR.has(key) && Math.abs(x) >= 0.05) { side = x > 0 ? ' R' : ' L'; x = Math.abs(x); }
  if (UD.has(key) && Math.abs(x) >= 0.05) { side = x > 0 ? ' up' : ' down'; x = Math.abs(x); }
  if (key === 'impact_x' && Math.abs(x) >= 0.05) { side = x > 0 ? ' toe' : ' heel'; x = Math.abs(x); }
  if (key === 'impact_y' && Math.abs(x) >= 0.05) { side = x > 0 ? ' high' : ' low'; x = Math.abs(x); }
  return { text: x.toFixed(decimals), unit: unit + side, none: false };
}
const CLUBS = { PitchingWedge: 'PW', GapWedge: 'GW', SandWedge: 'SW', LobWedge: 'LW', Driver: 'Driver', Putter: 'Putter' };
function clubLabel(s) {
  if (s.club_name) return s.club_name;
  const c = s.club || '';
  if (CLUBS[c]) return CLUBS[c];
  const m = c.match(/^(Iron|Wood|Hybrid)(\d)$/);
  return m ? `${m[2]} ${m[1]}` : (c || 'Shot');
}
const hhmm = t => t ? new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';

// ------------------------------------------------------------ metric grid

// Club metrics the impact clip can stand in for, when the Omni sent none.
const EST = { club_speed: 'est_club_speed', attack_angle: 'est_attack_angle', smash_factor: 'est_smash_factor' };
// An estimate shows only once Pureplay's result is in without club data (club
// data usually arrives with the result), or for a clip with no Pureplay shot.
function shown(s, key) {
  const v = s ? s[key] : null;
  if (v !== null && v !== undefined) return { v, est: false };
  const e = EST[key];
  if (s && e && s[e] !== null && s[e] !== undefined && (s.completed || !s.shot_id))
    return { v: s[e], est: true };
  return { v: null, est: false };
}

const GROUPS = [['Ball', false], ['Club', false], ['Flight', true], ['Impact', null]];
const HERO = new Set(['ball_speed', 'club_speed', 'carry', 'total']);

function buildGrid() {
  const root = $('#numbers');
  root.innerHTML = '';
  for (const [g, wide] of GROUPS) {
    if (wide === null) continue;   // impact location lives on the face diagram
    const box = document.createElement('div');
    box.className = 'group' + (wide ? ' wide' : '');
    box.innerHTML = `<h3>${g}</h3>` + (g === 'Club' ? '<p class="est-note hidden" id="club-note"></p>' : '')
      + '<div class="cells"></div>';
    for (const m of state.metrics.filter(m => m.group === g)) {
      const c = document.createElement('div');
      c.className = 'cell' + (HERO.has(m.key) ? ' hero' : '');
      c.id = 'm-' + m.key;
      c.innerHTML = `<div class="k">${m.label}</div><div class="v none">–</div>`;
      box.querySelector('.cells').appendChild(c);
    }
    root.appendChild(box);
  }
}

function showNumbers(s, flash) {
  let anyEst = false;
  for (const m of state.metrics) {
    const el = document.getElementById('m-' + m.key);
    if (!el) continue;
    const x = shown(s, m.key);
    anyEst = anyEst || x.est;
    const f = fmt(m.key, m.kind, m.decimals, x.v);
    const v = el.querySelector('.v');
    const html = f.none ? '–' : `${x.est ? '≈' : ''}${f.text}<small>${f.unit}</small>`;
    el.classList.toggle('est', x.est);
    el.title = x.est ? `Estimate (confidence ${Math.round((s.est_confidence || 0) * 100)}%). `
                       + (s.est_note || '') : '';
    if (v.innerHTML !== html) {
      v.innerHTML = html;
      v.classList.toggle('none', f.none);
      if (flash && !f.none) { el.classList.remove('fresh'); void el.offsetWidth; el.classList.add('fresh'); }
    }
  }
  const note = document.getElementById('club-note');
  if (note) {
    note.classList.toggle('hidden', !anyEst);
    note.textContent = anyEst ? '≈ marks estimates. Attack angle uses a historical or typical value for this club. '
      + 'Path, face, loft and impact need the club stickers.' : '';
  }
  // face diagram: +x toe, +y high. Scaled to roughly +-45 mm by +-25 mm.
  const dot = $('#dot');
  const x = s?.impact_x, y = s?.impact_y;
  if (x === null || x === undefined || y === null || y === undefined) {
    dot.classList.add('hidden'); $('#face-read').textContent = '–';
  } else {
    dot.classList.remove('hidden');
    dot.setAttribute('cx', Math.max(-48, Math.min(48, x * 1.05)));
    dot.setAttribute('cy', Math.max(-27, Math.min(27, -y * 1.1)));
    const fx = fmt('impact_x', 'mm', 1, x), fy = fmt('impact_y', 'mm', 1, y);
    $('#face-read').textContent = (x === 0 && y === 0) ? '0, 0 (may be "not measured")'
      : `${fx.text} mm${fx.unit.replace('mm', '')} · ${fy.text} mm${fy.unit.replace('mm', '')}`;
  }
}

function showHeader(s) {
  if (!s) return;
  $('#h-club').textContent = clubLabel(s);
  const bits = [];
  if (s.player) bits.push(s.player);
  if (s.hole) bits.push(`Hole ${s.hole}`);
  if (s.stroke) bits.push(`Shot ${s.stroke}`);
  if (s.outcome) bits.push(s.outcome + (s.lie && s.lie !== s.outcome ? ` · ${s.lie}` : ''));
  if (s.cancelled) bits.push(`(${s.cancelled})`);
  bits.push(hhmm(s.launched_at || s.clip_at));
  $('#h-ctx').textContent = bits.join(' · ');
  const meta = [];
  const add = (k, v) => v !== null && v !== undefined && v !== '' && meta.push(`<span>${k}</span><b>${v}</b>`);
  add('Joined by', s.match_method === 'shot_id' ? 'Pureplay shot id' : s.match_method === 'time'
      ? `time (clip ${s.match_lag_s?.toFixed(1)} s after launch)` : s.shot_id ? 'no clip yet' : 'no Pureplay shot');
  add('Omni log', (s.sqocam_info || '').replace(/^sqocam: /, ''));
  if (s.flown_ball_speed && s.ball_speed && Math.abs(s.flown_ball_speed - s.ball_speed) > 0.05)
    add('Flown ball speed', fmt('ball_speed', 'speed', 1, s.flown_ball_speed).text + ' ' + CONV[state.units].speed[1] + ' (after lie)');
  if (s.est_club_speed !== null && s.est_club_speed !== undefined) {
    const u = CONV[state.units].speed;
    add('Club estimate', `club ${(s.est_club_speed * u[0]).toFixed(1)} ${u[1]}`
        + (s.est_attack_angle != null ? `, attack ${s.est_attack_angle.toFixed(1)}°` : '')
        + (s.est_smash_factor != null ? `, smash ${s.est_smash_factor.toFixed(2)}` : '')
        + ` · ${Math.round((s.est_confidence || 0) * 100)}% confidence`
        + (s.club_speed !== null && s.club_speed !== undefined ? ' (Omni numbers shown)' : ''));
  } else if (s.est_note) add('Club estimate', s.est_note);
  add('Spin loft', s.spin_loft !== null && s.spin_loft !== undefined ? s.spin_loft.toFixed(1) + '°' : null);
  add('Mode', s.mode);
  $('#meta').innerHTML = meta.join('');
}

// ------------------------------------------------------------ clip player

const cv = $('#cv'), ctx = cv.getContext('2d');
const player = { clipId: null, buf: null, frames: [], i: 0, playing: true, timer: null, hold: 0 };

function lut() {
  const g = +$('#gain').value, t = new Uint32Array(256);
  for (let i = 0; i < 256; i++) { const v = Math.min(255, Math.round(i * g)); t[i] = 0xff000000 | (v << 16) | (v << 8) | v; }
  return t;
}
let LUT = lut();

// The Omni's cameras read only every few sensor rows, so each pixel is that many
// times taller than it is wide: a resting ball on the launch camera (r1) measures
// about 95 x 25 px. Stretch rows back out so the picture has true proportions.
// r1 is measured; r2 (spin camera, 1280x384) is a guess from the same sensor height.
const ROW_SCALE = { r1: 4, r2: 2 };
const SCREEN_MAX_VH = 62;   // keep a tall picture on screen with the numbers beside it
function fitScreen(w, h, board) {
  const ratio = w / (h * (ROW_SCALE[board] || 1));
  const el = cv.parentElement;
  el.style.aspectRatio = `${ratio}`;
  el.style.width = `min(100%, ${(SCREEN_MAX_VH * ratio).toFixed(1)}vh)`;
}

async function loadClip(clipId) {
  if (player.clipId === clipId) return;
  player.clipId = clipId;
  stop();
  if (!clipId) { noClip('No impact clip for this shot'); return; }
  $('#noclip').classList.add('hidden');
  $('#noclip').classList.remove('corner');
  try {
    const [meta, bin] = await Promise.all([
      fetch(`/clips/${clipId}/clip.json`).then(r => r.json()),
      fetch(`/clips/${clipId}/clip.bin`).then(r => r.ok ? r.arrayBuffer() : null),
    ]);
    if (player.clipId !== clipId) return;
    if (!bin) { prunedClip(clipId); return; }
    if (player.clipId !== clipId) return;
    player.buf = new Uint8Array(bin);
    player.frames = [];
    let off = 0;
    for (const g of meta.header.segments) {
      for (let f = 0; f < g.n; f++) {
        player.frames.push({ g, o: off + f * g.w * g.h, impact: f === g.impact, f });
      }
      off += g.n * g.w * g.h;
    }
    $('#scrub').max = player.frames.length - 1;
    player.i = 0; player.playing = true;
    draw(); play();
  } catch (e) {
    if (player.clipId === clipId) noClip('No impact clip for this shot');
  }
}

function noClip(text) {
  player.frames = [];
  ctx.clearRect(0, 0, cv.width, cv.height);
  $('#frame-tag').textContent = '';
  $('#noclip').textContent = text;
  $('#noclip').classList.remove('hidden');
}

// The replay was removed to stay under the storage cap: show the still impact image if kept.
function prunedClip(clipId) {
  noClip('Replay removed to save space (the shot\'s numbers are kept)');
  const im = new Image();
  im.onload = () => {
    if (player.clipId !== clipId) return;
    cv.width = im.naturalWidth; cv.height = im.naturalHeight; img = null;
    fitScreen(im.naturalWidth, im.naturalHeight, 'r1');   // impact.png is the launch camera's frame
    ctx.drawImage(im, 0, 0);
    $('#noclip').textContent = 'Replay removed to save space · impact frame';
    $('#noclip').classList.add('corner');
  };
  im.src = `/clips/${clipId}/impact.png`;
}

let img = null, px = null;
function draw() {
  const e = player.frames[player.i];
  if (!e) return;
  if (cv.width !== e.g.w || cv.height !== e.g.h || !img) {
    cv.width = e.g.w; cv.height = e.g.h;
    fitScreen(e.g.w, e.g.h, e.g.board);
    img = ctx.createImageData(e.g.w, e.g.h); px = new Uint32Array(img.data.buffer);
  }
  const n = e.g.w * e.g.h, b = player.buf;
  for (let i = 0; i < n; i++) px[i] = LUT[b[e.o + i]];
  ctx.putImageData(img, 0, 0);
  $('#scrub').value = player.i;
  const ms = ((e.f - e.g.impact) * 1000 / (e.g.board === 'r2' ? 250 : 500)).toFixed(0);
  const tag = $('#frame-tag');
  tag.textContent = e.impact ? 'IMPACT' : `${ms > 0 ? '+' : ''}${ms} ms`;
  tag.classList.toggle('impact', e.impact);
}
function tick() {
  if (!player.frames.length) return;
  const e = player.frames[player.i];
  let wait = 1000 / +$('#fps').value;
  if (e.impact) wait += 700;                         // hold on the moment of contact
  if (player.i === player.frames.length - 1) wait += 600;
  player.timer = setTimeout(() => {
    player.i = (player.i + 1) % player.frames.length;
    draw(); if (player.playing) tick();
  }, wait);
}
function play() { clearTimeout(player.timer); player.playing = true; $('#b-play').textContent = '❚❚'; tick(); }
function stop() { clearTimeout(player.timer); player.playing = false; $('#b-play').textContent = '▶'; }
function step(d) { stop(); if (!player.frames.length) return; player.i = (player.i + d + player.frames.length) % player.frames.length; draw(); }
function toImpact() { stop(); const k = player.frames.findIndex(e => e.impact); if (k >= 0) { player.i = k; draw(); } }

$('#b-play').onclick = () => player.playing ? stop() : play();
$('#b-prev').onclick = () => step(-1);
$('#b-next').onclick = () => step(1);
$('#b-impact').onclick = toImpact;
$('#scrub').oninput = e => { stop(); player.i = +e.target.value; draw(); };
$('#gain').oninput = () => { LUT = lut(); localStorage.setItem('ov_gain', $('#gain').value); draw(); };
if (localStorage.getItem('ov_gain')) { $('#gain').value = localStorage.getItem('ov_gain'); LUT = lut(); }
document.addEventListener('keydown', e => {
  if (e.target.tagName === 'SELECT' || e.target.tagName === 'INPUT') return;
  if (e.key === ' ') { e.preventDefault(); player.playing ? stop() : play(); }
  else if (e.key === 'ArrowLeft') step(-1);
  else if (e.key === 'ArrowRight') step(1);
  else if (e.key === 'i' || e.key === 'I') toImpact();
  else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
    e.preventDefault();
    const k = state.order.indexOf(state.selected) + (e.key === 'ArrowUp' ? -1 : 1);
    if (k >= 0 && k < state.order.length) select(state.order[k], false);
  }
});

// ------------------------------------------------------------ shot log

function sortOrder() {
  state.order = [...state.shots.values()]
    .sort((a, b) => ((b.launched_at || b.clip_at || b.created_at) - (a.launched_at || a.clip_at || a.created_at)) || b.id - a.id)
    .map(s => s.id);
}

function renderLog() {
  const tb = $('#log tbody');
  const u = CONV[state.units];
  const row = s => {
    const n = (k, kind, d) => {
      const x = shown(s, k), f = fmt(k, kind, d, x.v);
      if (f.none) return '–';
      const t = f.text + (f.unit.match(/ [LR]$/) ? f.unit.slice(-2) : '');
      return x.est ? `<span class="est" title="estimated club value">≈${t}</span>` : t;
    };
    return `<tr data-id="${s.id}" class="${s.id === state.selected ? 'sel' : ''}">
      <td>${hhmm(s.launched_at || s.clip_at)}</td><td>${clubLabel(s)}</td>
      <td class="n">${n('ball_speed', 'speed', 1)}</td><td class="n">${n('club_speed', 'speed', 1)}</td>
      <td class="n">${n('smash_factor', 'ratio', 2)}</td><td class="n">${n('launch_angle', 'angle', 1)}</td>
      <td class="n">${n('total_spin', 'rpm', 0)}</td><td class="n">${n('carry', 'dist', 1)}</td>
      <td class="n">${n('total', 'dist', 1)}</td><td class="n">${n('offline', 'dist', 1)}</td>
      <td>${s.clip_id ? `<span class="tag ${s.shot_id ? 'ok' : ''}">${s.shot_id ? 'clip' : 'clip only'}</span>`
                      : '<span class="tag">none</span>'}</td>
      <td><button class="del" title="Delete this row" data-del="${s.id}">✕</button></td></tr>`;
  };
  tb.innerHTML = state.order.map(id => row(state.shots.get(id))).join('');
  const th = document.querySelectorAll('#log thead th');
  th[2].textContent = `Ball ${u.speed[1]}`; th[3].textContent = `Club ${u.speed[1]}`;
  th[7].textContent = `Carry ${u.dist[1]}`; th[8].textContent = `Total ${u.dist[1]}`; th[9].textContent = `Offline ${u.dist[1]}`;
  $('#count').textContent = `${state.order.length} shots · saved to shots.csv and omni_vision.db`;
}

$('#log tbody').addEventListener('click', async e => {
  const del = e.target.closest('[data-del]');
  if (del) {
    e.stopPropagation();
    if (confirm('Delete this shot from the log? The clip files stay on disk.'))
      await fetch(`/api/shots/${del.dataset.del}`, { method: 'DELETE' });
    return;
  }
  const tr = e.target.closest('tr');
  if (tr) select(+tr.dataset.id, false);
});

function select(id, live) {
  const s = state.shots.get(id);
  if (!s) return;
  const changed = state.selected !== id;
  state.selected = id;
  state.live = live || id === state.order[0];
  $('#to-live').classList.toggle('hidden', state.live);
  showHeader(s); showNumbers(s, live && changed);
  loadClip(s.clip_id || null);
  document.querySelectorAll('#log tbody tr').forEach(tr => tr.classList.toggle('sel', +tr.dataset.id === id));
}
$('#to-live').onclick = () => state.order.length && select(state.order[0], true);

function upsert(s) {
  const prev = state.shots.get(s.id);
  state.shots.set(s.id, s);
  sortOrder(); renderLog();
  if (state.live && state.order[0] === s.id) {
    if (state.selected === s.id) { showHeader(s); showNumbers(s, true); loadClip(s.clip_id || null); }
    else select(s.id, true);
  } else if (state.selected === s.id) { showHeader(s); showNumbers(s, !prev); loadClip(s.clip_id || null); }
  else if (!state.live) $('#to-live').classList.remove('hidden');
}

// ------------------------------------------------------------ status pills

function pill(id, cls, title) { const el = $(id); el.className = 'pill ' + cls; el.title = title; }
function showStatus(st) {
  state.status = st || {};
  for (const link of ['pureplay', 'square_impact']) {
    const s = state.status[link];
    pill('#pill-' + link, !s ? '' : s.connected ? 'ok' : ['pairing', 'connecting', 'waiting', 'starting'].includes(s.state) ? 'wait' : 'bad',
         s ? s.text : 'not configured');
  }
  const lm = state.status.pureplay?.launch_monitor;
  if (!lm || !state.status.pureplay?.connected) pill('#pill-lm', '', 'Omni state comes from Pureplay');
  else pill('#pill-lm', lm.armed ? 'ok' : lm.connected ? 'wait' : 'bad',
            `${lm.name || 'launch monitor'}: ${lm.connection || ''} ${lm.readyState || ''}${lm.armed ? ' · armed' : ''}`);
  $('#pill-lm').lastChild.textContent = lm?.armed ? 'Omni armed' : 'Omni';
}

// ------------------------------------------------------------ units

function setUnits(u) {
  state.units = u; localStorage.setItem('ov_units', u);
  $('#export').href = '/export.csv?units=' + u;
  document.querySelectorAll('#units button').forEach(b => b.classList.toggle('on', b.dataset.u === u));
  renderLog();
  const s = state.shots.get(state.selected);
  if (s) { showNumbers(s, false); showHeader(s); } else showNumbers(null, false);
}
document.querySelectorAll('#units button').forEach(b => b.onclick = () => setUnits(b.dataset.u));

// ------------------------------------------------------------ live link

let firstHello = true;
function connect() {
  const ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === 'hello') {
      state.metrics = m.metrics;
      if (firstHello && !localStorage.getItem('ov_units')) state.units = m.units;
      buildGrid();
      state.shots = new Map(m.shots.map(s => [s.id, s]));
      sortOrder(); setUnits(state.units); showStatus(m.status);
      if (firstHello && state.order.length) select(state.order[0], true);
      firstHello = false;
    } else if (m.type === 'shot') upsert(m.shot);
    else if (m.type === 'removed') {
      state.shots.delete(m.id); sortOrder(); renderLog();
      if (state.selected === m.id && state.order.length) select(state.order[0], true);
    } else if (m.type === 'status') showStatus(m.status);
    else if (m.type === 'clip' && state.live) {
      // play the clip the moment it lands, even before it is joined to its shot
      loadClip(m.clip.clip_id);
    }
  };
  ws.onclose = () => { pill('#pill-pureplay', 'bad', 'omni-vision server is not running'); setTimeout(connect, 2000); };
}
connect();
