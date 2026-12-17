/* "Placeholders" tab of the curation GUI — every place the outline pirate
   sprite can reach the screen because nothing else was configured.  Server
   side: /api/placeholders -> tools/curation/placeholder_audit.py (the rules, and what
   it does not model, are in that module's docstring).  The tab writes nothing
   itself: "hide here" is the Animations tab's existing actor_obj_map row
   (/api/actor_hidden), "curate" jumps to the costume's sprite row there. */
const PH = (() => {
  const css = `
  #phView { padding:10px 16px; overflow:auto; height:calc(100vh - 60px); box-sizing:border-box; }
  #phView .phbar { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:8px; }
  #phView .chip { font-size:11px; padding:1px 7px; border-radius:10px; border:1px solid var(--line);
                  cursor:pointer; user-select:none; }
  #phView .chip.on { background:#25384a; border-color:var(--accent); }
  #phView .chip b { margin-left:4px; }
  #phView .verdict { font-size:13px; margin:2px 0 10px; }
  #phView .verdict.ok { color:var(--ok); }
  #phView .verdict.bad { color:var(--bad); }
  #phView table { border-collapse:collapse; width:100%; font-size:12px; }
  #phView th { text-align:left; color:var(--dim); font-weight:normal; position:sticky; top:0;
               background:var(--bg); border-bottom:1px solid var(--line); padding:3px 8px; }
  #phView td { border-bottom:1px solid #24243080; padding:3px 8px; vertical-align:top; }
  #phView tr.room td { background:var(--panel); color:var(--accent); padding-top:6px; }
  #phView td.th { width:40px; }
  #phView td.th img { image-rendering:pixelated; max-height:48px; display:block; }
  #phView .st { font-size:10px; padding:0 5px; border-radius:3px; border:1px solid var(--line);
                margin-right:3px; white-space:nowrap; }
  #phView .st.risk { color:var(--bad); border-color:var(--bad); }
  #phView .st.computed, #phView .st.inferred, #phView .st.undressed { color:var(--warn); border-color:var(--warn); }
  #phView .st.ego { color:#c4a0ff; border-color:#c4a0ff; }
  #phView .st.transient { color:var(--dim); }
  #phView .st.ok { color:var(--ok); border-color:#6ee7a055; }
  #phView .src { color:var(--dim); font-size:11px; }
  #phView .src i { font-style:normal; color:var(--fg); }
  #phView .acts button { font-size:11px; padding:1px 6px; margin:0 3px 3px 0; }
  #phView details { margin-top:14px; color:var(--dim); font-size:12px; }
  #phView .legend { font-size:11px; color:var(--dim); max-width:1100px; line-height:1.5; }
  #phView .legend b { color:var(--fg); font-weight:normal; }
  `;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);

  const ICON = {risk: 'will show if the actor gets a sprite slot',
                ego: "the ego is dressed in it, but it is not in ego.pool_costumes: the ego's primary figure shows instead (no placeholder)",
                computed: 'costume from a variable that also takes a computed value',
                inferred: "the placement's scripts never dress it; carried over from another script",
                undressed: 'put in the room, dressed nowhere there, no AC row: wears what it last wore',
                transient: 'overwritten (or moved out) before a frame can draw it',
                hidden: 'actor_obj_map hidden / presence row', planted: 'planted figure',
                compositor: 'limb compositor', bitmap: 'bitmap role', pooled: 'in the cart pool',
                excluded: "the recipe's pool_exclude: unreachable on this cart",
                none: 'setCostume(0): draws nothing'};
  let DATA = null, loaded = false, busy = false;
  const UI = {show: new Set(['risk', 'ego', 'computed', 'inferred', 'undressed']), cart: '', q: ''};
  try {
    const s = JSON.parse(localStorage.getItem('phUI') || '{}');
    if (s.show) UI.show = new Set(s.show);
    if (s.show && !s.v) UI.show.add('ego');       // saved before the ego status existed
    if (s.cart != null) UI.cart = s.cart;
  } catch (e) {}
  const keep = () => { try { localStorage.setItem('phUI', JSON.stringify({show: [...UI.show], cart: UI.cart, v: 2})); } catch (e) {} };
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const host = () => document.querySelector('#phView');

  async function api(u, opts) {
    const r = await fetch(u, opts);
    const body = await r.text();
    let d = null; try { d = JSON.parse(body); } catch (e) {}
    if (!r.ok) throw new Error((d && d.error) || `HTTP ${r.status}: ${body.slice(0, 200)}`);
    return d;
  }

  async function load(refresh) {
    if (busy) return;
    busy = true;
    const h = host();
    if (!DATA) h.innerHTML = '<p class="hint">auditing…</p>';
    try {
      DATA = await api('/api/placeholders' + (refresh ? '?refresh=1' : ''));
      if (UI.cart && !DATA.carts.includes(UI.cart)) UI.cart = '';
    } catch (e) {
      h.innerHTML = `<p style="color:var(--bad)">${esc(e.message)}</p>`;
      busy = false; return;
    }
    busy = false;
    draw();
  }

  // a row's status on the selected cart (or its worst, over all carts)
  const statusOf = r => UI.cart ? (r.carts[UI.cart] || null) : r.status;
  const isProblem = s => DATA.problems.includes(s);

  function draw() {
    const h = host(), D = DATA;
    const rows = D.rows.filter(r => statusOf(r) != null);
    const counts = {};
    rows.forEach(r => { const s = statusOf(r); counts[s] = (counts[s] || 0) + 1; });
    const hard = (counts.risk || 0) + (counts.computed || 0);
    const soft = (counts.inferred || 0) + (counts.undressed || 0);
    const ego = counts.ego || 0;
    const order = D.problems.concat(D.covered);
    const q = UI.q.trim().toLowerCase();
    const shown = rows.filter(r => UI.show.has(statusOf(r))).filter(r => !q ||
      [r.room, r.room_name, r.actor, r.name, r.costume, ...(r.sources || []).map(s => s.script)]
        .some(v => String(v ?? '').toLowerCase().includes(q)));

    let verdict;
    const egoNote = ego ? ` ${ego} ego costume${ego > 1 ? 's' : ''} fall${ego > 1 ? '' : 's'} back to the primary figure.` : '';
    if (!hard && !soft)
      verdict = `<div class="verdict ${ego ? '' : 'ok'}">No placeholder can show${UI.cart ? ' on ' + esc(UI.cart) : ''}: every scripted (room, actor, costume) is covered.${egoNote}</div>`;
    else
      verdict = `<div class="verdict ${hard ? 'bad' : ''}">${hard} certain, ${soft} to review` +
        `${UI.cart ? ' on ' + esc(UI.cart) : ''}.${egoNote}</div>`;

    let html = `<div class="phbar">
      <select id="phCart" title="evaluate against one cart's pool and room list">
        <option value="">all carts (worst)</option>
        ${D.carts.map(c => `<option ${c === UI.cart ? 'selected' : ''}>${esc(c)}</option>`).join('')}
      </select>
      ${order.filter(s => counts[s]).map(s =>
        `<span class="chip ${UI.show.has(s) ? 'on' : ''}" data-s="${s}" title="${esc(ICON[s] || '')}">${s}<b>${counts[s]}</b></span>`).join('')}
      <input type="search" id="phQ" placeholder="room / actor / costume / script…" value="${esc(UI.q)}">
      <span class="grow"></span>
      <button id="phRe" title="re-mine the scripts' placements (after enabling a costume)">re-run</button>
    </div>${verdict}`;

    if (!shown.length) {
      html += '<p class="hint">Nothing in the selected statuses.</p>';
    } else {
      html += `<table><tr><th></th><th>actor</th><th>costume</th><th>status</th><th>evidence</th><th></th></tr>`;
      let lastRoom = null;
      shown.sort((a, b) => a.room - b.room || a.actor - b.actor || (a.costume ?? -1) - (b.costume ?? -1));
      for (const r of shown) {
        if (r.room !== lastRoom) {
          lastRoom = r.room;
          html += `<tr class="room"><td colspan="6">room ${r.room}${r.room_name ? ' — ' + esc(r.room_name) : ''}</td></tr>`;
        }
        const pills = Object.entries(r.carts).filter(([c]) => !UI.cart || c === UI.cart).map(([c, s]) =>
          `<span class="st ${isProblem(s) ? s : 'ok'}" title="${esc(ICON[s] || '')}">${D.carts.length > 1 && !UI.cart ? esc(c) + ': ' : ''}${s}</span>`).join('') ||
          '<span class="st transient">not on any cart</span>';
        const src = (r.sources || []).map(s => `<i>${esc(s.script)}</i> ${esc(s.kind)}`).join(' · ');
        // stand (chore 3) then walk (chore 2), facing S/W/E/N: anim = chore*4 + dir
        const thumb = r.costume ? `<img loading="lazy" data-co="${r.costume}" data-try="12,13,15,10,8,9,11" src="/api/frame.png?costume=${r.costume}&anim=14&step=0&mode=ega&scale=1">` : '';
        const isEgo = r.role === 'ego';
        const acts = isProblem(statusOf(r)) ? [
          r.sprite_row ? `<button data-a="curate" data-row="${r.sprite_row}" title="${isEgo
              ? "open the costume's sprite row in the Animations tab: pick frames, then Enable — it adds the costume to ego.pool_costumes"
              : "open the costume's sprite row in the Animations tab: pick frames, then Enable"}">curate sprite</button>`
            : (r.costume ? `<span class="src" title="the animation catalog has no sprite row for this costume; add one with '+ new candidate' in the Animations tab">no sprite row</span> ` : ''),
          isEgo ? '' :
          `<button data-a="hide" data-room="${r.room}" data-actor="${r.actor}" title="recipe actor_obj_map row: this actor draws no sprite in this room">hide here</button>`,
        ].join('') : '';
        html += `<tr><td class="th">${thumb}</td>
          <td>${r.actor}${r.name ? ' <span class="src">' + esc(r.name.replace(/"/g, '')) + '</span>' : ''}${r.role ? ' <span class="src">(' + esc(r.role) + ')</span>' : ''}</td>
          <td>${r.costume == null ? '<span class="src">—</span>' : 'CO_' + String(r.costume).padStart(3, '0')}</td>
          <td>${pills}</td><td class="src">${src}</td><td class="acts">${acts}</td></tr>`;
      }
      html += '</table>';
    }
    if (D.unresolved.length)
      html += `<details><summary>${D.unresolved.length} script(s) dress a computed actor or costume — not audited</summary>
        ${D.unresolved.map(u => `${esc(u.script)} (${u.ops})`).join(', ')}</details>`;
    html += `<details><summary>what the statuses mean</summary><div class="legend">
      The engine draws the outline sprite only for an NPC in a sprite slot whose costume misses the cart's pool
      (or, never dressed, has no AC row). Each row is a (room, actor, costume) the scripts produce, judged per cart.
      The ego never shows the outline: a costume of its own that is not pooled shows its primary figure instead
      (<b>ego</b>).<br>
      ${order.map(s => `<b>${s}</b>: ${esc(ICON[s] || '')}`).join('<br>')}<br>
      Not modelled: the two-slot competition and dead script paths (both over-report), and the gap between two
      planted chores, where a planted actor's sprite can still show.</div></details>`;
    h.innerHTML = html;

    h.querySelectorAll('img[data-try]').forEach(im => im.onerror = () => {
      const rest = im.dataset.try ? im.dataset.try.split(',') : [];
      if (!rest.length) { im.remove(); return; }
      im.dataset.try = rest.slice(1).join(',');
      im.src = `/api/frame.png?costume=${im.dataset.co}&anim=${rest[0]}&step=0&mode=ega&scale=1`;
    });
    h.querySelector('#phCart').onchange = e => { UI.cart = e.target.value; keep(); draw(); };
    h.querySelectorAll('.chip').forEach(c => c.onclick = () => {
      const s = c.dataset.s; UI.show.has(s) ? UI.show.delete(s) : UI.show.add(s); keep(); draw();
    });
    const qi = h.querySelector('#phQ');
    qi.oninput = () => { UI.q = qi.value; const pos = qi.selectionStart; draw();
      const n = host().querySelector('#phQ'); n.focus(); n.setSelectionRange(pos, pos); };
    h.querySelector('#phRe').onclick = () => load(true);
    h.querySelectorAll('button[data-a=hide]').forEach(b => b.onclick = async () => {
      const room = +b.dataset.room, actor = +b.dataset.actor;
      if (!confirm(`Hide actor ${actor} in room ${room}? It will draw no sprite there at all ` +
                   `(recipe actor_obj_map.json; takes effect at the next build).`)) return;
      try { await api('/api/actor_hidden', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                            body: JSON.stringify({room, actor, hidden: true})}); }
      catch (e) { alert(e.message); return; }
      load(false);
    });
    h.querySelectorAll('button[data-a=curate]').forEach(b => b.onclick = () => {
      window.setTab('anim');
      if (typeof select === 'function') select(b.dataset.row);
    });
  }

  function open() {
    if (!loaded) { loaded = true; load(false); }
  }
  return {open, reload: () => load(true)};
})();
