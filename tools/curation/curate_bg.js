/* "Backgrounds" tab of the curation GUI — how each room's art becomes a C64
   multicolour bitmap.  Server side: tools/curation/curate_bg.py; the knobs and what
   they mean: tools/graphics/bg_curation.py.  Everything here is saved to
   data/<game>/bg_curation.json, and Save also regenerates the room's
   view.png / room.json and re-bakes its images, so a cart rebuild is all
   that is left. */
const BG = (() => {
  const css = `
  #bgView .left { border-right:1px solid var(--line); overflow:auto; }
  #bgView .right { overflow:auto; padding:14px 18px; }
  .bgrow { padding:5px 10px; border-bottom:1px solid #24243050; cursor:pointer;
           display:grid; grid-template-columns:34px 1fr auto; gap:6px; align-items:center; }
  .bgrow:hover { background:var(--panel2); }
  .bgrow.sel { background:#25384a; }
  .bgrow .n { color:var(--dim); }
  .bgrow .tags { font-size:10px; color:var(--dim); text-align:right; }
  .bgrow.cur .lbl::after { content:" ●"; color:var(--accent); }
  .bgctl { display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:4px 18px; }
  .bgctl .field label { min-width:120px; }
  .bgctl input[type=range] { width:130px; }
  .bgctl .val { min-width:36px; display:inline-block; text-align:right; }
  .bgctl .dirty label { color:var(--warn); }
  .pal16 { display:flex; gap:2px; }
  .pal16 i { width:14px; height:14px; display:inline-block; border-radius:2px; border:1px solid #0006; }
  .bgsw { width:18px; height:18px; border-radius:3px; border:2px solid transparent; cursor:pointer;
          display:inline-block; vertical-align:middle; }
  .bgsw.on { border-color:var(--accent); box-shadow:0 0 0 1px var(--accent); }
  .bgsw.off { opacity:.3; cursor:not-allowed; }
  .bgimgs { display:flex; flex-direction:column; gap:10px; }
  .bgimg { overflow-x:auto; }
  .bgimg .cap { color:var(--dim); font-size:11px; margin-bottom:2px; display:flex; gap:10px; }
  .bgimg .stack { position:relative; display:inline-block; line-height:0; }
  .bgimg img, .bgimg canvas { image-rendering:pixelated; display:block; }
  .bgimg canvas { position:absolute; left:0; top:0; pointer-events:none; }
  table.bgmap { border-collapse:collapse; font-size:12px; }
  table.bgmap td, table.bgmap th { padding:3px 8px; border-bottom:1px solid var(--line); text-align:left; }
  .bar { display:flex; width:200px; height:14px; border:1px solid var(--line); border-radius:2px; overflow:hidden; }
  .bar i { display:block; height:100%; }
  .bglog { white-space:pre-wrap; font-size:11px; max-height:260px; overflow:auto;
           background:#0e0e14; border:1px solid var(--line); border-radius:4px; padding:6px; }
  .pill { font-size:10px; padding:0 5px; border-radius:3px; border:1px solid var(--line); color:var(--dim); }
  .pill.w { color:var(--warn); border-color:var(--warn); }
  .pill.a { color:var(--accent); border-color:var(--accent); }
  `;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);

  let META = null, ROOMS = [], SEL = null, DRAFT = null, NOTE = '', PV = null, pvSeq = 0, pvTimer = null;
  const UI = {zoom: 2, disp: 'colodore', show: {ega: true, current: true, proposed: true, raw: false},
              overlay: true, filter: '', only: ''};
  try { Object.assign(UI, JSON.parse(localStorage.getItem('bgUI') || '{}')); } catch (e) {}
  const keepUI = () => { try { localStorage.setItem('bgUI', JSON.stringify(UI)); } catch (e) {} };
  const $v = s => document.querySelector('#bgView ' + s);
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

  async function api(u, opts) {
    const r = await fetch(u, opts);
    const body = await r.text();
    let d = null; try { d = JSON.parse(body); } catch (e) {}
    if (!r.ok) throw new Error((d && d.error) || `HTTP ${r.status}: ${body.slice(0, 200)}`);
    if (d === null) throw new Error('server returned non-JSON');
    return d;
  }
  const post = (u, b) => api(u, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                 body: JSON.stringify(b)});
  const rgb = c => `rgb(${c[0]},${c[1]},${c[2]})`;
  const c64 = i => rgb(META.c64_palettes[UI.disp][i]);
  const room = () => ROOMS.find(r => r.room === SEL);
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const clone = o => JSON.parse(JSON.stringify(o));

  function normPins(p) {
    const o = {}; Object.keys(p || {}).sort((a, b) => a - b).forEach(k => o[k] = +p[k]); return o;
  }
  function saved() { const s = clone(room().settings); s.pins = normPins(s.pins); return s; }
  const dirty = () => SEL !== null && DRAFT && (!same(DRAFT, saved()) || NOTE !== (room().entry._why || ''));

  async function open() {
    if (META) return;
    document.getElementById('bgView').innerHTML =
      `<div class="left"><div class="filters">
         <input type="search" id="bgF" placeholder="filter room…" value="${esc(UI.filter)}">
         <select id="bgOnly"><option value="">all rooms</option><option value="cur">curated</option>
           <option value="wide">wide</option><option value="single">single-screen</option></select>
       </div><div id="bgRows"><p class="hint" style="padding:10px">loading…</p></div></div>
       <div class="right" id="bgDetail"><p class="hint">Pick a room.</p></div>`;
    $v('#bgOnly').value = UI.only;
    $v('#bgF').oninput = e => { UI.filter = e.target.value; keepUI(); rows(); };
    $v('#bgOnly').onchange = e => { UI.only = e.target.value; keepUI(); rows(); };
    try {
      META = await api('/api/bg/meta');
      await reload();
      document.getElementById('bgHead').textContent =
        `${META.game} · writes ${META.file} + the room's view.png / room.json / sidecars`;
    } catch (e) {
      $v('#bgRows').innerHTML = `<pre class="err">${esc(e.message)}</pre>`;
    }
    window.addEventListener('beforeunload', ev => { if (dirty()) { ev.preventDefault(); ev.returnValue = ''; } });
    document.addEventListener('keydown', ev => {
      if (!document.body.classList.contains('tab-bg') || ev.target.matches('input,textarea,select')) return;
      if (ev.key === 'x' && PV) { flip(); ev.preventDefault(); }
    });
  }

  async function reload() {
    ROOMS = (await api('/api/bg/rooms')).rooms;
    rows();
    if (SEL !== null) select(SEL, true);
  }

  function rows() {
    const f = UI.filter.toLowerCase();
    const list = ROOMS.filter(r =>
      (!f || String(r.room).includes(f) || r.label.includes(f) || r.dir.includes(f)) &&
      (UI.only !== 'cur' || Object.keys(r.entry).some(k => k[0] !== '_')) &&
      (UI.only !== 'wide' || r.wide) && (UI.only !== 'single' || !r.wide));
    $v('#bgRows').innerHTML = list.map(r => {
      const s = r.settings, t = [];
      if (s.palette !== META.neutral.palette) t.push(s.palette);
      if (s.colorspace !== META.neutral.colorspace) t.push(s.colorspace);
      if (s.bgcolor !== null) t.push('bg ' + s.bgcolor);
      if (s.dither_mode !== META.neutral.dither_mode || s.dither_radius !== META.neutral.dither_radius) t.push('dither');
      if (['brightness', 'contrast', 'saturation'].some(k => s[k] !== 1)) t.push('adj');
      if (Object.keys(s.pins || {}).length) t.push('pins');
      const cur = Object.keys(r.entry).some(k => k[0] !== '_');
      return `<div class="bgrow ${r.room === SEL ? 'sel' : ''} ${cur ? 'cur' : ''}" data-r="${r.room}">
        <span class="n">${String(r.room).padStart(3, '0')}</span>
        <span class="lbl">${esc(r.label)}${r.has_source ? '' : ' <span class="pill w">no source</span>'}</span>
        <span class="tags">${r.wide ? 'wide ' : ''}${esc(t.join(' · '))}</span></div>`;
    }).join('') || '<p class="hint" style="padding:10px">no rooms match</p>';
    document.querySelectorAll('#bgRows .bgrow').forEach(el =>
      el.onclick = () => select(+el.dataset.r));
  }

  function select(r, keepDraft) {
    if (!keepDraft && SEL !== null && r !== SEL && dirty() &&
        !confirm('Discard the unsaved changes to room ' + SEL + '?')) return;
    SEL = r;
    if (!keepDraft || !DRAFT) { DRAFT = saved(); NOTE = room().entry._why || ''; }
    PV = null;
    rows();
    detail();
    preview();
  }

  /* ---------------------------------------------------------------- detail */
  function detail() {
    const r = room(), s = DRAFT, sv = saved();
    const legacy = Object.keys(r.legacy).length
      ? `<div class="hint">regenerate_rooms.sh still sets ${esc(JSON.stringify(r.legacy))} (a JSON entry overrides it)</div>` : '';
    const bake = r.room_color_bake
      ? `<span class="pill a" title="game.json room_color_bake: applied to the art BEFORE every knob here">RoomColor bake: remap ${esc(JSON.stringify(r.room_color_bake.remap))}${r.room_color_bake.draw.length ? ', draws ' + r.room_color_bake.draw.join(',') : ''}</span>` : '';
    const ctl = META.dimensions.filter(d => d.kind !== 'pins').map(d => control(d, s, sv, r)).join('');
    $v('#bgDetail').innerHTML = `
      <h2>Room ${r.room} — ${esc(r.label)}</h2>
      <div class="meta">${esc(r.dir)} · source ${r.src_w || '?'} px wide ${r.wide ? '<span class="pill w">wide: $D021 pinned to black</span>' : ''}
        ${r.fullscreen ? '<span class="pill w">fullscreen: stores black</span>' : ''} ${bake}
        · ${r.sidecars.length} sidecar file(s)</div>
      ${r.has_source ? '' : '<div class="missing">No BM.ppm for this room under data/&lt;game&gt;/unpacked — nothing to convert.</div>'}
      <div class="card"><h3>Conversion</h3>
        <div class="bgctl">${ctl}</div>
        <div class="field" style="margin-top:6px"><label>why (note)</label>
          <input class="grow" id="bgNote" placeholder="saved as _why in bg_curation.json" value="${esc(NOTE)}"></div>
        ${legacy}
        <div class="field" style="margin-top:8px">
          <button id="bgRevert" title="back to what is saved">revert</button>
          <button id="bgNeutral" title="the settings an uncurated room gets">uncurated</button>
          <span class="grow"></span>
          <label class="hint"><input type="checkbox" id="bgRebake" checked> re-bake object images</label>
          <label class="hint" title="rebake even if the room's sidecars have uncommitted changes (they are backed up first)"><input type="checkbox" id="bgForce"> force</label>
          <button class="primary" id="bgSave">save + regenerate</button>
        </div>
        <div id="bgSaveOut"></div>
      </div>
      <div class="card"><h3>Preview <span id="bgStat" class="hint" style="text-transform:none;letter-spacing:0"></span></h3>
        <div class="field">
          ${['ega', 'current', 'proposed', 'raw'].map(k => `<label class="hint"><input type="checkbox" data-show="${k}" ${UI.show[k] ? 'checked' : ''}> ${
            {ega: 'EGA source', current: 'as built', proposed: 'proposed', raw: 'retropixels raw'}[k]}</label>`).join(' ')}
          <label class="hint"><input type="checkbox" id="bgOv" ${UI.overlay ? 'checked' : ''}> mark changed cells</label>
          <span class="grow"></span>
          <label class="hint">display palette <select id="bgDisp">${Object.keys(META.c64_palettes).map(p =>
            `<option ${p === UI.disp ? 'selected' : ''}>${p}</option>`).join('')}</select></label>
          <label class="hint">zoom <select id="bgZoom">${[1, 2, 3, 4].map(z =>
            `<option ${z === UI.zoom ? 'selected' : ''}>${z}</option>`).join('')}</select></label>
          <button id="bgFlip" title="swap 'as built' and 'proposed' in place (key: x)">flip A/B</button>
        </div>
        <div class="bgimgs" id="bgImgs"><p class="hint">…</p></div>
      </div>
      <div class="card"><h3>EGA colours → C64 (pins)</h3>
        <div class="hint" style="margin-bottom:6px">How each source colour lands on the C64, by pixel share.
          A pin swaps that EGA colour for the exact C64 colour before matching
          ${META.ega_source ? '' : '(<b>EGA-sourced games only — this game is not</b>)'}; dither can still nudge it unless the radius is 0.</div>
        <div id="bgMap"><p class="hint">…</p></div>
      </div>`;
    wire();
  }

  function control(d, s, sv, r) {
    const dirtyK = !same(s[d.key], sv[d.key]) ? 'dirty' : '';
    const t = `title="${esc(d.help)}"`;
    if (d.kind === 'choice') {
      const extra = d.key === 'palette' ? `<span class="pal16">${META.c64_palettes[s.palette].map(c =>
        `<i style="background:${rgb(c)}"></i>`).join('')}</span>` : '';
      return `<div class="field ${dirtyK}" ${t}><label>${d.label}</label>
        <select data-k="${d.key}">${d.choices.map(c => `<option ${c === s[d.key] ? 'selected' : ''}>${c}</option>`).join('')}</select>${extra}</div>`;
    }
    if (d.kind === 'int' || d.kind === 'float') {
      return `<div class="field ${dirtyK}" ${t}><label>${d.label}</label>
        <input type="range" data-k="${d.key}" data-kind="${d.kind}" min="${d.min}" max="${d.max}" step="${d.step || 1}" value="${s[d.key]}">
        <span class="val">${s[d.key]}</span>
        <button data-reset="${d.key}" title="back to ${META.neutral[d.key]}">↺</button></div>`;
    }
    if (d.kind === 'bgcolor') {
      const v = s.bgcolor, off = r.wide;
      return `<div class="field ${dirtyK}" ${t} style="grid-column:1/-1"><label>${d.label}</label>
        <select data-k="bgcolor" ${off ? 'disabled' : ''}>
          <option value="" ${v === null ? 'selected' : ''}>legacy (store black)</option>
          <option value="auto" ${v === 'auto' ? 'selected' : ''}>auto (png2prg's pick)</option>
          ${META.c64_names.map((n, i) => `<option value="${i}" ${v === i ? 'selected' : ''}>${i} ${n}</option>`).join('')}
        </select>
        <span>${META.c64_names.map((n, i) => `<span class="bgsw ${v === i ? 'on' : ''} ${off ? 'off' : ''}" data-bg="${i}"
           title="encode against ${i} ${n}" style="background:${c64(i)}"></span>`).join('')}</span>
        ${off ? '<span class="hint">wide rooms: the loader pins $D021 to black</span>' : ''}</div>`;
    }
    return '';
  }

  function changed() {
    detailKeepScroll();
    schedulePreview();
  }
  function detailKeepScroll() {
    const el = $v('#bgDetail'), y = el.scrollTop;
    const imgs = PV; detail(); el.scrollTop = y; if (imgs) paint();
  }

  function wire() {
    document.querySelectorAll('#bgDetail [data-k]').forEach(el => {
      const k = el.dataset.k;
      el.oninput = el.onchange = ev => {
        let v = el.value;
        if (el.dataset.kind === 'int') v = parseInt(v, 10);
        else if (el.dataset.kind === 'float') v = parseFloat(v);
        else if (k === 'bgcolor') v = v === '' ? null : (v === 'auto' ? 'auto' : parseInt(v, 10));
        if (el.type === 'range' && ev.type === 'input') {   // live label, preview on release
          el.nextElementSibling.textContent = v; DRAFT[k] = v; schedulePreview(); return;
        }
        DRAFT[k] = v; changed();
      };
    });
    document.querySelectorAll('#bgDetail [data-reset]').forEach(b => b.onclick = () => {
      DRAFT[b.dataset.reset] = META.neutral[b.dataset.reset]; changed(); });
    document.querySelectorAll('#bgDetail [data-bg]').forEach(b => b.onclick = () => {
      if (room().wide) return;
      const i = +b.dataset.bg; DRAFT.bgcolor = DRAFT.bgcolor === i ? null : i; changed(); });
    document.querySelectorAll('#bgDetail [data-show]').forEach(c => c.onchange = () => {
      UI.show[c.dataset.show] = c.checked; keepUI(); paint(); });
    $v('#bgOv').onchange = e => { UI.overlay = e.target.checked; keepUI(); paint(); };
    $v('#bgZoom').onchange = e => { UI.zoom = +e.target.value; keepUI(); paint(); };
    $v('#bgDisp').onchange = e => { UI.disp = e.target.value; keepUI(); detailKeepScroll(); preview(); };
    $v('#bgFlip').onclick = flip;
    $v('#bgNote').oninput = e => { NOTE = e.target.value; };
    $v('#bgRevert').onclick = () => { DRAFT = saved(); NOTE = room().entry._why || ''; changed(); };
    $v('#bgNeutral').onclick = () => { const n = clone(META.neutral); Object.assign(n, META.defaults || {});
      n.pins = normPins(n.pins); DRAFT = n; changed(); };
    $v('#bgSave').onclick = save;
  }

  /* --------------------------------------------------------------- preview */
  function schedulePreview() { clearTimeout(pvTimer); pvTimer = setTimeout(preview, 250); }

  async function preview() {
    if (SEL === null || !room().has_source) return;
    const seq = ++pvSeq;
    const stat = $v('#bgStat'); if (stat) stat.innerHTML = '<span class="spin">converting…</span>';
    try {
      const res = await post('/api/bg/preview', {room: SEL, settings: DRAFT, display_palette: UI.disp});
      if (seq !== pvSeq) return;
      PV = res; PV.flipped = false; paint();
    } catch (e) {
      if (seq !== pvSeq) return;
      if (stat) stat.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`;
    }
  }

  function flip() { if (!PV) return; PV.flipped = !PV.flipped; paint(); }

  function paint() {
    if (!PV || !$v('#bgImgs')) return;
    const p = PV, z = UI.zoom;
    const nch = p.changed_cells ? p.changed_cells.length : null;
    $v('#bgStat').innerHTML = [
      p.error ? `<span style="color:var(--bad)">${esc(p.error)}</span>` : '',
      nch === null ? 'no as-built view to compare' :
        `${nch} of ${p.cells_total} cells differ from as built`,
      p.repaired ? `${p.repaired} cell(s) repaired for the background` : '',
      p.proposed_bg !== undefined && p.proposed_bg !== null ? `stores $D021 = ${p.proposed_bg} ${META.c64_names[p.proposed_bg]}` : '',
      `${p.ms} ms`, p.flipped ? '<b style="color:var(--warn)">FLIPPED</b>' : ''].filter(Boolean).join(' · ');
    const imgs = [
      ['ega', 'EGA source (after RoomColor bake)', p.ega],
      ['current', 'as built — the committed view.png, encoded', p.flipped ? p.proposed : p.current],
      ['proposed', 'proposed — what the cart will show', p.flipped ? p.current : p.proposed],
      ['raw', 'retropixels output, before png2prg', p.raw]];
    $v('#bgImgs').innerHTML = imgs.filter(([k, , u]) => UI.show[k] && u).map(([k, cap, u]) =>
      `<div class="bgimg"><div class="cap">${cap}</div><div class="stack">
         <img data-k="${k}" src="${u}"><canvas data-k="${k}"></canvas></div></div>`).join('')
      || '<p class="hint">nothing to show</p>';
    document.querySelectorAll('#bgImgs img').forEach(img => {
      const go = () => {
        const w = img.naturalWidth * z, h = Math.round(img.naturalHeight * z * 1.2);
        img.style.width = w + 'px'; img.style.height = h + 'px';
        const cv = img.nextElementSibling; cv.width = w; cv.height = h;
        if (UI.overlay && p.changed_cells && img.dataset.k === (p.flipped ? 'current' : 'proposed')) {
          const g = cv.getContext('2d'), cw = 8 * z, ch = 8 * z * 1.2;
          g.strokeStyle = 'rgba(255,204,102,.9)'; g.lineWidth = 1;
          p.changed_cells.forEach(([cx, cy]) => g.strokeRect(cx * cw + .5, cy * ch + .5, cw - 1, ch - 1));
        }
      };
      img.complete ? go() : img.onload = go;
    });
    mapping();
  }

  function bar(to) {
    return `<span class="bar">${(to || []).map(([c, f]) =>
      `<i style="background:${c64(c)};width:${(f * 100).toFixed(1)}%" title="${c} ${META.c64_names[c]} ${(f * 100).toFixed(1)}%"></i>`).join('')}</span>`;
  }
  function topName(to) { return to && to.length ? `${to[0][0]} ${META.c64_names[to[0][0]]} ${(to[0][1] * 100).toFixed(0)}%` : ''; }

  function mapping() {
    const p = PV, cur = {};
    (p.current_mapping || []).forEach(m => cur[m.ega] = m);
    const total = (p.mapping || []).reduce((a, m) => a + m.n, 0) || 1;
    if (!p.mapping || !p.mapping.length) { $v('#bgMap').innerHTML = '<p class="hint">no EGA source to map</p>'; return; }
    $v('#bgMap').innerHTML = `<table class="bgmap"><tr><th>EGA</th><th>share</th><th>as built</th><th></th>
        <th>proposed</th><th></th><th>pin</th></tr>${p.mapping.map(m => {
        const pin = DRAFT.pins[m.ega];
        return `<tr><td><span class="bgsw" style="background:${rgb(META.ega_palette[m.ega])};cursor:default"></span> ${m.ega}</td>
          <td>${(m.n / total * 100).toFixed(1)}%</td>
          <td>${bar(cur[m.ega] && cur[m.ega].to)}</td><td class="hint">${topName(cur[m.ega] && cur[m.ega].to)}</td>
          <td>${bar(m.to)}</td><td class="hint">${topName(m.to)}</td>
          <td><select data-pin="${m.ega}" ${META.ega_source ? '' : 'disabled'}
               style="${pin !== undefined ? 'border-color:var(--accent)' : ''}">
            <option value="">auto</option>${META.c64_names.map((n, i) =>
              `<option value="${i}" ${pin === i ? 'selected' : ''}>${i} ${n}</option>`).join('')}</select>
            ${pin !== undefined ? `<span class="bgsw" style="background:${c64(pin)};cursor:default"></span>` : ''}</td></tr>`;
      }).join('')}</table>`;
    document.querySelectorAll('#bgMap [data-pin]').forEach(sel => sel.onchange = () => {
      const k = sel.dataset.pin;
      const p2 = Object.assign({}, DRAFT.pins);
      if (sel.value === '') delete p2[k]; else p2[k] = +sel.value;
      DRAFT.pins = normPins(p2); changed();
    });
  }

  /* ------------------------------------------------------------------ save */
  async function save() {
    const out = $v('#bgSaveOut'), r = room();
    const rebake = $v('#bgRebake').checked, force = $v('#bgForce').checked;
    out.innerHTML = '<p class="spin">saving…</p>';
    try {
      if (rebake && r.sidecars.length && !force) {
        const plan = await api('/api/bg/rebake_plan?room=' + SEL);
        if (plan.uncommitted) {
          out.innerHTML = `<div class="empty">This room's sidecar has uncommitted changes, so the re-bake
            would refuse. Commit them, or tick <b>force</b> (they are backed up first).<div class="bglog">${esc(plan.text)}</div></div>`;
          return;
        }
      }
      let res = await post('/api/bg/save', {room: SEL, settings: DRAFT, note: NOTE, rebake, force});
      const show = () => { out.innerHTML = `<div class="bglog">${esc(res.log.join('\n'))}</div>`;
                           const l = out.querySelector('.bglog'); l.scrollTop = l.scrollHeight; };
      show();
      while (res.state === 'running') {
        await new Promise(k => setTimeout(k, 700));
        res = Object.assign(res, await api('/api/bg/job/' + res.job));
        show();
      }
      if (res.state === 'failed') out.insertAdjacentHTML('afterbegin', '<p style="color:var(--bad)">re-bake failed — see the log</p>');
      const keepLog = out.innerHTML;
      await reload();                       // refreshes saved settings + the as-built view
      $v('#bgSaveOut').innerHTML = keepLog;
    } catch (e) {
      out.innerHTML = `<pre class="err">${esc(e.message)}</pre>`;
    }
  }

  return {open};
})();
