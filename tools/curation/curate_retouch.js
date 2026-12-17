/* Pixel retouch editor for converted sprite frames (docs/sprite_retouch.md).

   Edits the 12x42 cell of 2-bit codes the cart stores for one frame:
   0 transparent, 1 mc0, 2 the sprite's own ink (upper/lower half may differ),
   3 mc1.  Codes are colour ROLES, so an edit stays valid when you change the
   sprite's ink.  Saved per costume into the top recipe's sprite_retouch.json,
   keyed by the frame's hash as converted (curate.py /api/retouch).

   RT.open({costume, anim, step, fid, q, steps, onSaved})
     q      extra frame.png query (layers / facing / inks being tried)
     steps  the anim's drawable steps, for prev/next navigation
*/
const RT = (() => {
  const Z = 12;                       // screen px per cell row; a cell px is 2Z wide
  const CODES = [0, 1, 2, 3];
  const NAMES = {0: 'transparent', 1: 'mc0 (shared)', 2: 'sprite ink', 3: 'mc1 (shared)'};
  let S = null;                       // the open frame's state
  let modal = null;

  const css = `
  #rtModal { position:fixed; inset:0; background:#000000b8; z-index:50;
             display:flex; align-items:center; justify-content:center; }
  #rtModal .rtp { background:var(--panel); border:1px solid var(--line); border-radius:6px;
             padding:12px 14px; display:flex; gap:16px; max-height:96vh; overflow:auto; }
  #rtModal canvas { image-rendering:pixelated; display:block; }
  #rtCanvas { cursor:crosshair; border:1px solid var(--line); }
  #rtModal .side { width:300px; display:flex; flex-direction:column; gap:10px; }
  #rtModal h3 { margin:0 0 2px; font-size:13px; }
  #rtModal .pal { display:flex; gap:6px; }
  #rtModal .pc { width:58px; border:2px solid var(--line); border-radius:4px; padding:3px;
             cursor:pointer; text-align:center; font-size:10px; color:var(--dim); }
  #rtModal .pc .chip { height:24px; border-radius:2px; margin-bottom:2px; display:flex; }
  #rtModal .pc .chip i { flex:1; }
  #rtModal .pc.pri { border-color:var(--accent); }
  #rtModal .pc.sec { box-shadow:inset 0 0 0 2px var(--warn); }
  #rtModal .tools button.on { border-color:var(--accent); background:#25506b; }
  #rtModal .row2 { display:flex; gap:6px; flex-wrap:wrap; align-items:center; }
  #rtModal .prevs { display:flex; gap:10px; align-items:flex-end; }
  #rtModal .prevs div { font-size:10px; color:var(--dim); text-align:center; }
  #rtModal .prevs img { image-rendering:pixelated; max-height:126px; background:#0e0e14; }
  #rtModal .stat { font-size:11px; color:var(--dim); min-height:2.6em; }
  #rtModal kbd { border:1px solid var(--line); border-radius:3px; padding:0 3px; font-size:10px; }
  .fr .edbtn { position:absolute; top:1px; right:1px; font-size:10px; line-height:1;
               padding:1px 3px; display:none; z-index:2; }
  .fr:hover .edbtn { display:block; }
  .fr .rttag { position:absolute; top:1px; right:2px; font-size:9px; line-height:1;
               color:#000; background:var(--accent); border-radius:2px; padding:0 2px; }
  .fr:hover .rttag { display:none; }
  `;

  // The grid's ✎ / px styles are needed before the editor ever opens.
  const st = document.createElement('style'); st.textContent = css;
  document.head.appendChild(st);

  function ensureDom(){
    if (modal) return;
    modal = document.createElement('div');
    modal.id = 'rtModal'; modal.style.display = 'none';
    modal.innerHTML = `<div class="rtp">
      <div><canvas id="rtCanvas"></canvas></div>
      <div class="side">
        <div><h3 id="rtTitle"></h3><div class="hint" id="rtSub"></div></div>
        <div>
          <div class="pal" id="rtPal"></div>
          <div class="hint" style="margin-top:3px">left click = <b>primary</b> (blue),
            right click = <b>secondary</b> (orange) · keys <kbd>1</kbd>-<kbd>4</kbd>
            (<kbd>shift</kbd> = secondary)</div>
        </div>
        <div class="row2 tools">
          <button data-t="pen" title="pencil (B)">✎ pen</button>
          <button data-t="fill" title="flood fill, 4-connected (F)">▧ fill</button>
          <button data-t="pick" title="pick a colour (I)">⌖ pick</button>
          <button data-t="restore" title="paint the converted pixel back (R)">↺ restore</button>
        </div>
        <div class="row2">
          <label><input type="checkbox" id="rtGrid" checked> grid</label>
          <label><input type="checkbox" id="rtMarks" checked> mark edits</label>
          <label title="the previous step, faint, under the cell"><input type="checkbox" id="rtOnion"> onion</label>
          <button id="rtCmp" title="hold to see the conversion without your edits (Space)">hold: original</button>
        </div>
        <div class="prevs">
          <div><img id="rtEga"><br>EGA source</div>
          <div><canvas id="rtConv"></canvas>converted</div>
          <div><canvas id="rtNow"></canvas>retouched</div>
        </div>
        <div class="row2">
          <button id="rtUndo" title="Ctrl+Z">undo</button>
          <button id="rtRedo" title="Ctrl+Shift+Z / Ctrl+Y">redo</button>
          <button id="rtClear" title="drop every edit of this frame">restore all</button>
          <button id="rtMirror" title="replace this frame's edits with the opposite facing's, mirrored (undoable, not saved until you save)"></button>
        </div>
        <div class="row2">
          <button id="rtPrev" title="previous step ([)">◀ step</button>
          <button id="rtNext" title="next step (])">step ▶</button>
          <button class="primary" id="rtSave" title="Ctrl+S">save</button>
          <button id="rtClose" title="Esc">close</button>
        </div>
        <div class="stat" id="rtStat"></div>
      </div></div>`;
    document.body.appendChild(modal);
    modal.addEventListener('contextmenu', ev => ev.preventDefault());
    modal.querySelectorAll('.tools button').forEach(b => b.onclick = () => setTool(b.dataset.t));
    ['rtGrid', 'rtMarks', 'rtOnion'].forEach(id => modal.querySelector('#'+id).onchange = draw);
    const cmp = modal.querySelector('#rtCmp');
    cmp.onpointerdown = () => { S.compare = true; draw(); };
    cmp.onpointerup = cmp.onpointerleave = () => { if (S) { S.compare = false; draw(); } };
    modal.querySelector('#rtUndo').onclick = undo;
    modal.querySelector('#rtRedo').onclick = redo;
    modal.querySelector('#rtClear').onclick = () => { if (S.px.size){ snap(); S.px.clear(); changed(); } };
    modal.querySelector('#rtMirror').onclick = mirrorFrame;
    modal.querySelector('#rtPrev').onclick = () => go(-1);
    modal.querySelector('#rtNext').onclick = () => go(+1);
    modal.querySelector('#rtSave').onclick = save;
    modal.querySelector('#rtClose').onclick = close;
    const cv = modal.querySelector('#rtCanvas');
    cv.addEventListener('pointerdown', down);
    cv.addEventListener('pointermove', move);
    window.addEventListener('pointerup', () => { if (S) S.drag = null; });
    document.addEventListener('keydown', key, true);
  }

  /* ---- state ---- */
  const k = (x, y) => y * 12 + x;
  function code(x, y, withEdits = true){
    const kk = k(x, y);
    return (withEdits && S.px.has(kk)) ? S.px.get(kk) : S.base[y][x];
  }
  function colour(c, y){
    if (c === 0) return null;
    if (c === 1) return S.colors.mc0;
    if (c === 3) return S.colors.mc1;
    return y < S.split ? S.colors.spr_up : S.colors.spr_lo;
  }
  function snap(){ S.undo.push(new Map(S.px)); S.redo = []; if (S.undo.length > 200) S.undo.shift(); }
  function undo(){ if (!S.undo.length) return; S.redo.push(new Map(S.px)); S.px = S.undo.pop(); changed(); }
  function redo(){ if (!S.redo.length) return; S.undo.push(new Map(S.px)); S.px = S.redo.pop(); changed(); }
  function set(x, y, c){
    if (x < 0 || y < 0 || x >= S.w || y >= S.h) return;
    if (c === 'restore' || S.base[y][x] === c) S.px.delete(k(x, y));   // no-op edits are no edits
    else S.px.set(k(x, y), c);
  }
  const dirty = () => {
    if (S.px.size !== S.saved.size) return true;
    for (const [kk, v] of S.px) if (S.saved.get(kk) !== v) return true;
    return false;
  };
  function changed(){ draw(); status(); }

  /* ---- drawing ---- */
  function paintCell(ctx, codes, w, h, sx, sy, alpha = 1){
    ctx.globalAlpha = alpha;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++){
      const c = colour(codes(x, y), y);
      if (!c) continue;
      ctx.fillStyle = c; ctx.fillRect(x * sx, y * sy, sx, sy);
    }
    ctx.globalAlpha = 1;
  }
  function draw(){
    const cv = modal.querySelector('#rtCanvas'), ctx = cv.getContext('2d');
    const W = S.w * 2 * Z, H = S.h * Z;
    cv.width = W; cv.height = H;
    for (let y = 0; y < S.h; y++) for (let x = 0; x < S.w * 2; x++){   // checkerboard = transparent
      ctx.fillStyle = (x + y) & 1 ? '#202029' : '#2a2a35';
      ctx.fillRect(x * Z, y * Z, Z, Z);
    }
    if (modal.querySelector('#rtOnion').checked && S.onion)
      paintCell(ctx, (x, y) => S.onion[y][x], S.w, S.h, 2 * Z, Z, 0.28);
    paintCell(ctx, (x, y) => code(x, y, !S.compare), S.w, S.h, 2 * Z, Z,
              modal.querySelector('#rtOnion').checked && S.onion ? 0.85 : 1);
    if (modal.querySelector('#rtGrid').checked){
      ctx.strokeStyle = '#ffffff18'; ctx.lineWidth = 1; ctx.beginPath();
      for (let x = 0; x <= S.w; x++){ ctx.moveTo(x * 2 * Z + .5, 0); ctx.lineTo(x * 2 * Z + .5, H); }
      for (let y = 0; y <= S.h; y++){ ctx.moveTo(0, y * Z + .5); ctx.lineTo(W, y * Z + .5); }
      ctx.stroke();
    }
    // the two hardware sprites: the ink of code 2 may differ above/below
    ctx.strokeStyle = '#ffcc66aa'; ctx.beginPath();
    ctx.moveTo(0, S.split * Z + .5); ctx.lineTo(W, S.split * Z + .5); ctx.stroke();
    if (modal.querySelector('#rtMarks').checked && !S.compare){
      ctx.fillStyle = '#7fd4ff';
      for (const kk of S.px.keys()){
        const x = kk % 12, y = Math.floor(kk / 12);
        ctx.fillRect(x * 2 * Z + 2, y * Z + 2, 3, 3);
      }
    }
    if (S.hover){
      ctx.strokeStyle = '#ffffffcc';
      ctx.strokeRect(S.hover.x * 2 * Z + .5, S.hover.y * Z + .5, 2 * Z - 1, Z - 1);
    }
    for (const [id, edits] of [['#rtConv', false], ['#rtNow', true]]){
      const p = modal.querySelector(id), pc = p.getContext('2d');
      p.width = S.w * 2 * 3; p.height = S.h * 3;
      pc.fillStyle = '#0e0e14'; pc.fillRect(0, 0, p.width, p.height);
      paintCell(pc, (x, y) => code(x, y, edits), S.w, S.h, 6, 3);
    }
  }
  function palette(){
    modal.querySelector('#rtPal').innerHTML = CODES.map((c, i) => {
      const chip = c === 0
        ? `<i style="background:repeating-conic-gradient(#2a2a35 0 25%,#202029 0 50%) 0 0/8px 8px"></i>`
        : c === 2 && S.colors.spr_up !== S.colors.spr_lo
          ? `<i style="background:${S.colors.spr_up}" title="upper sprite"></i><i style="background:${S.colors.spr_lo}" title="lower sprite"></i>`
          : `<i style="background:${colour(c, 0)}"></i>`;
      return `<div class="pc${S.pri === c ? ' pri' : ''}${S.sec === c ? ' sec' : ''}" data-c="${c}"
                   title="${NAMES[c]} — key ${i + 1}"><div class="chip">${chip}</div>${i + 1} ${NAMES[c].split(' ')[0]}</div>`;
    }).join('');
    modal.querySelectorAll('.pc').forEach(el => {
      el.onclick = () => { S.pri = +el.dataset.c; palette(); };
      el.oncontextmenu = ev => { ev.preventDefault(); S.sec = +el.dataset.c; palette(); };
    });
  }
  function setTool(t){
    S.tool = t;
    modal.querySelectorAll('.tools button').forEach(b => b.classList.toggle('on', b.dataset.t === t));
  }
  function status(msg){
    const n = S.px.size;
    modal.querySelector('#rtStat').innerHTML = (msg ? msg + '<br>' : '')
      + `${n} pixel${n === 1 ? '' : 's'} edited${dirty() ? ' · <b style="color:var(--warn)">unsaved</b>' : ''}`
      + (S.hover ? ` · x ${S.hover.x} y ${S.hover.y} (${S.hover.y < S.split ? 'upper' : 'lower'} sprite)` : '');
  }

  /* ---- input ---- */
  function cellAt(ev){
    const r = ev.target.getBoundingClientRect();
    return {x: Math.floor((ev.clientX - r.left) / (2 * Z)), y: Math.floor((ev.clientY - r.top) / Z)};
  }
  function line(a, b, fn){                       // Bresenham, so a fast drag leaves no gaps
    let {x: x0, y: y0} = a; const {x: x1, y: y1} = b;
    const dx = Math.abs(x1 - x0), dy = -Math.abs(y1 - y0), sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1;
    let err = dx + dy;
    for (;;){ fn(x0, y0); if (x0 === x1 && y0 === y1) break;
              const e2 = 2 * err; if (e2 >= dy){ err += dy; x0 += sx; } if (e2 <= dx){ err += dx; y0 += sy; } }
  }
  function fill(x, y, c){
    const from = code(x, y);
    if (from === c) return;
    const seen = new Set(), st = [[x, y]];
    while (st.length){
      const [px, py] = st.pop();
      if (px < 0 || py < 0 || px >= S.w || py >= S.h || seen.has(k(px, py)) || code(px, py) !== from) continue;
      seen.add(k(px, py));
      st.push([px + 1, py], [px - 1, py], [px, py + 1], [px, py - 1]);
    }
    for (const kk of seen) set(kk % 12, Math.floor(kk / 12), c);
  }
  function down(ev){
    ev.preventDefault();
    const p = cellAt(ev), c = ev.button === 2 ? S.sec : S.pri;
    if (S.tool === 'pick'){
      const v = code(p.x, p.y);
      if (ev.button === 2) S.sec = v; else S.pri = v;
      palette(); return;
    }
    snap();
    if (S.tool === 'fill'){ fill(p.x, p.y, c); changed(); return; }
    const v = S.tool === 'restore' || ev.altKey ? 'restore' : c;
    S.drag = {last: p, v};
    set(p.x, p.y, v); changed();
  }
  function move(ev){
    const p = cellAt(ev);
    S.hover = (p.x >= 0 && p.y >= 0 && p.x < S.w && p.y < S.h) ? p : null;
    if (S.drag){ line(S.drag.last, p, (x, y) => set(x, y, S.drag.v)); S.drag.last = p; }
    changed();
  }
  function key(ev){
    if (!S || modal.style.display === 'none') return;
    const mod = ev.ctrlKey || ev.metaKey;
    let hit = true;
    if (mod && ev.key.toLowerCase() === 'z') ev.shiftKey ? redo() : undo();
    else if (mod && ev.key.toLowerCase() === 'y') redo();
    else if (mod && ev.key.toLowerCase() === 's') save();
    else if (mod) hit = false;
    else if (ev.code >= 'Digit1' && ev.code <= 'Digit4'){
      const c = CODES[+ev.code.slice(5) - 1];
      if (ev.shiftKey) S.sec = c; else S.pri = c; palette();
    }
    else if (ev.key === 'b' || ev.key === 'B') setTool('pen');
    else if (ev.key === 'f' || ev.key === 'F') setTool('fill');
    else if (ev.key === 'i' || ev.key === 'I') setTool('pick');
    else if (ev.key === 'r' || ev.key === 'R') setTool('restore');
    else if (ev.key === '[') go(-1);
    else if (ev.key === ']') go(+1);
    else if (ev.key === 'Escape') close();
    else if (ev.code === 'Space'){ if (!ev.repeat){ S.compare = true; draw(); } }
    else hit = false;
    if (hit){ ev.preventDefault(); ev.stopPropagation(); }
  }
  document.addEventListener('keyup', ev => {
    if (S && ev.code === 'Space' && S.compare){ S.compare = false; draw(); }
  }, true);

  /* ---- server ---- */
  const frameQ = (o, step) => `costume=${o.costume}&anim=${o.anim}&step=${step}${o.q || ''}`;
  const argsOf = (o, step) => {
    const a = Object.fromEntries(new URLSearchParams(frameQ(o, step)));
    delete a.costume; return a;
  };
  async function load(o){
    const d = await get('/api/retouch?' + frameQ(o, o.step));
    const px = new Map(d.px.map(([x, y, c]) => [k(x, y), c]));
    const keepTool = S ? {tool: S.tool, pri: S.pri, sec: S.sec} : {tool: 'pen', pri: 2, sec: 0};
    S = Object.assign({o, d, base: d.base, w: d.w, h: d.h, split: d.split, colors: d.colors,
                       px, saved: new Map(px), undo: [], redo: [], onion: null}, keepTool);
    const i = (o.steps || []).indexOf(o.step);
    const prev = i > 0 ? o.steps[i - 1] : (o.steps && o.steps.length > 1 ? o.steps[o.steps.length - 1] : null);
    if (prev !== null && prev !== o.step){
      try {
        const pd = await get('/api/retouch?' + frameQ(o, prev));
        const pm = new Map(pd.px.map(([x, y, c]) => [k(x, y), c]));
        S.onion = pd.base.map((row, y) => row.map((c, x) => pm.has(k(x, y)) ? pm.get(k(x, y)) : c));
      } catch (e) { S.onion = null; }
    }
    const id = String(o.costume).padStart(3, '0');
    modal.querySelector('#rtTitle').textContent = `retouch CO_${id} · ${o.fid || o.anim + ':' + o.step}`;
    modal.querySelector('#rtSub').innerHTML =
      `frame ${d.hash} · inks mc0 ${d.inks.mc0} / sprite ${d.inks.spr_up}${d.inks.spr_lo !== d.inks.spr_up ? '+' + d.inks.spr_lo : ''} / mc1 ${d.inks.mc1}`
      + `<br>saves to <code>${d.file}</code>; every place this exact frame ships gets the edit`
      + (d.shares.filter(f => f !== o.fid).length
         ? `<br><span style="color:var(--warn)">same cell as ${d.shares.filter(f => f !== o.fid).join(', ')}: they change too</span>` : '');
    modal.querySelector('#rtEga').src = `/api/frame.png?mode=ega&scale=3&${frameQ(o, o.step)}`;
    const mb = modal.querySelector('#rtMirror'), part = o.anim % 4 < 2;
    mb.style.display = part ? '' : 'none';
    if (part) mb.textContent = `⇋ from ${['W', 'E'][(o.anim ^ 1) % 4]}`;
    const n = (o.steps || []).length;
    modal.querySelector('#rtPrev').disabled = modal.querySelector('#rtNext').disabled = n < 2;
    palette(); setTool(S.tool); changed();
  }
  async function save(){
    if (!S) return true;
    try {
      const px = [...S.px].map(([kk, c]) => [kk % 12, Math.floor(kk / 12), c]);
      const r = await post('/api/retouch', {costume: S.o.costume, hash: S.d.hash, fid: S.o.fid,
                                            args: argsOf(S.o, S.o.step), px});
      S.saved = new Map(S.px);
      status(r.pixels ? `saved ${r.pixels} px → ${r.file}` : 'no edits left: entry removed');
      if (S.o.onSaved) S.o.onSaved(r);
      return true;
    } catch (err) {
      status(`<span style="color:var(--bad)">${err.message}</span>`);
      return false;
    }
  }
  // W <-> E (anim ^ 1): load the partner step's edits, mirrored about the
  // costume origin (server _mirror_px), as an undoable edit of this frame.
  async function mirrorFrame(){
    const src = S.o.anim ^ 1;
    try {
      const q = (S.o.q || '').replace(/&layers=[^&]*/, '');
      const d = await get(`/api/retouch?costume=${S.o.costume}&anim=${src}&step=${S.o.step}${q}`);
      const ax = S.d.mirror_axis;
      let dropped = 0;
      snap();
      S.px = new Map();
      for (const [x, y, c] of d.px){
        const mx = ax - x;
        if (mx < 0 || mx >= S.w){ dropped++; continue; }
        if (S.base[y][mx] !== c) S.px.set(k(mx, y), c);
      }
      changed();
      status(`mirrored ${d.px.length - dropped} px from anim ${src}:${S.o.step}`
             + (dropped ? ` · <span style="color:var(--warn)">${dropped} dropped</span>` : '')
             + ' — not saved yet');
    } catch (err) { status(`<span style="color:var(--bad)">${err.message}</span>`); }
  }
  const leaveOk = () => !dirty() || confirm('This frame has unsaved pixel edits. Discard them?');
  async function go(dir){
    const steps = S.o.steps || [];
    if (steps.length < 2 || !leaveOk()) return;
    const i = steps.indexOf(S.o.step);
    const step = steps[(i + dir + steps.length) % steps.length];
    const fid = S.o.fid ? S.o.fid.replace(/:\d+$/, ':' + step) : undefined;
    try { await load(Object.assign({}, S.o, {step, fid})); }
    catch (err) { status(`<span style="color:var(--bad)">${err.message}</span>`); }
  }
  function close(){
    if (!leaveOk()) return;
    modal.style.display = 'none'; S = null;
  }
  async function open(o){
    ensureDom();
    if (S && modal.style.display !== 'none' && !leaveOk()) return;
    modal.style.display = 'flex';
    S = null;
    try { await load(o); }
    catch (err) {
      modal.style.display = 'none';
      alert('retouch: ' + err.message);
    }
  }
  return {open, ensureDom};
})();
