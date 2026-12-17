// Game dropdown for the curation GUIs (served by tools/curation/curate_games.py).
// Usage: <script src="/curate_games.js" data-into="#someHeaderElement"></script>
// The server restarts on the chosen game (same port); this waits for it to
// answer with the new game, then reloads the page.
(function () {
  const me = document.currentScript;
  const sel = document.createElement('select');
  sel.title = 'Game being curated (switching restarts this tool on the same port)';
  sel.style.maxWidth = '260px';
  const note = document.createElement('span');
  note.style.cssText = 'font-size:11px;margin-left:6px;color:var(--dim,#8a8aa0)';

  function place() {
    const into = document.querySelector(me.dataset.into || 'header');
    if (!into) return;
    const wrap = document.createElement('span');
    wrap.style.cssText = 'display:inline-flex;align-items:center;gap:4px';
    wrap.append(sel, note);
    if (me.dataset.position === 'end') into.append(wrap); else into.prepend(wrap);
  }

  async function games() {
    const r = await fetch('/api/games', { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  function fill(info) {
    sel.replaceChildren();
    for (const g of info.games) {
      const o = document.createElement('option');
      o.value = g.id;
      o.textContent = g.id + (g.why_not ? ' (n/a)' : '');  // short id; full title on hover
      o.title = g.why_not ? g.title + ' — ' + g.why_not : g.title;
      o.disabled = !!g.why_not && g.id !== info.current;
      o.selected = g.id === info.current;
      sel.append(o);
    }
    sel.dataset.current = info.current;
    const cur = info.games.find(g => g.id === info.current);
    sel.title = (cur ? cur.title + ' — ' : '') + 'switching restarts this tool on the same port';
    if (info.error) { note.textContent = '⚠ ' + info.error; note.style.color = 'var(--bad,#ff7a7a)'; }
  }

  async function waitFor(game, ms) {
    const t0 = Date.now();
    await new Promise(r => setTimeout(r, 700));
    while (Date.now() - t0 < ms) {
      try {
        const info = await games();
        if (info.current === game || info.error) return info;
      } catch (e) { /* restarting */ }
      const s = Math.round((Date.now() - t0) / 1000);
      note.textContent = `loading ${game}… ${s}s`;
      await new Promise(r => setTimeout(r, 1000));
    }
    return null;
  }

  sel.addEventListener('change', async () => {
    const game = sel.value, prev = sel.dataset.current;
    if (game === prev) return;
    // Unsaved edits: ask the page's own leave-guards (its beforeunload
    // handlers) BEFORE the server switches; afterwards a Save would land in
    // the other game's files.
    const probe = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(probe);
    if (probe.defaultPrevented &&
        !confirm(`Unsaved changes here will be lost when switching to ${game}. Continue?`)) {
      sel.value = prev;
      return;
    }
    sel.disabled = true;
    note.style.color = 'var(--warn,#ffcc66)';
    note.textContent = `switching to ${game}…`;
    try {
      const r = await fetch('/api/switch-game', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ game }) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
    } catch (e) {
      sel.disabled = false; sel.value = prev;
      note.style.color = 'var(--bad,#ff7a7a)';
      note.textContent = 'switch failed: ' + e.message;
      return;
    }
    const info = await waitFor(game, 10 * 60 * 1000);
    if (info) {
      // Already confirmed above: keep the page's guards from asking again.
      window.addEventListener('beforeunload', e => e.stopImmediatePropagation(), { capture: true });
      window.onbeforeunload = null;
      location.reload();
      return;
    }
    sel.disabled = false;
    note.style.color = 'var(--bad,#ff7a7a)';
    note.textContent = `${game} did not come up; see the terminal`;
  });

  place();
  games().then(fill).catch(() => { note.textContent = 'game list unavailable'; });
})();
