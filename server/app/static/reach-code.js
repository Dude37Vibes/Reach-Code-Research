// Reach App controls, shown only inside the Reach App window (window.__REACH_CODE is set there by the app,
// only for this site's own address). In a normal browser this file does nothing.
// The app runs a tool service on this PC (files, search, PowerShell); the page's own chat loop calls it like any other
// tool server. This bar adds what a coding session needs around that: the chat's project folder, the mode
// (Ask / Accept edits / Plan), approval cards with the exact command or a diff, the changes made with Undo and Rewind,
// the task list, and a Stop that also ends commands running on this PC.
(function () {
  'use strict';
  const RC = window.__REACH_CODE;
  if (!RC || location.origin !== RC.origin) return;
  const BASE = 'http://127.0.0.1:' + RC.port;
  const chatId = () => { const m = (location.pathname + location.hash).match(/\/chat\/([^/?#]+)/); return m ? decodeURIComponent(m[1]) : 'new'; };
  const call = async (path, body) => {
    const r = await fetch(BASE + path, {
      method: body ? 'POST' : 'GET', headers: { 'Content-Type': 'application/json', 'X-Reach-Code-Secret': RC.secret },
      body: body ? JSON.stringify(body) : undefined, cache: 'no-store',
    });
    return r.json();
  };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const MODE_NAMES = { ask: 'Ask', acceptEdits: 'Accept edits', plan: 'Plan' };
  const MODE_HELP = {
    ask: 'Asks before every change and every command that isn’t read-only.',
    acceptEdits: 'Edits inside the project folder go ahead; commands still ask.',
    plan: 'Reads and plans only: no changes, only read-only commands.',
  };

  const css = document.createElement('style');
  css.textContent = `
  #rc-bar{position:fixed;z-index:60;top:8px;right:140px;box-sizing:border-box;display:flex;gap:2px;align-items:center;font-size:13px;line-height:1.3;font-family:inherit;white-space:nowrap;
    background:var(--background,#18181b);border:1px solid var(--border,#2e2e35);border-radius:999px;padding:0 3px;box-shadow:0 4px 18px #0006}
  #rc-bar .ic{margin-right:4px}
  #rc-bar .ic.c{display:none}
  #rc-bar.compact .ic.c{display:inline}
  #rc-bar .rc-more{display:none}
  #rc-bar.compact .rc-tag,#rc-bar.compact .lbl{display:none}
  #rc-bar.compact .ic{margin-right:0}
  #rc-bar.mini>:not(.rc-more){display:none}
  #rc-bar.mini .rc-more{display:inline-block}
  #rc-bar.mini.open{flex-direction:column;align-items:stretch;border-radius:12px;padding:6px;height:auto!important}
  #rc-bar.mini.open>*{display:block}
  #rc-bar [hidden]{display:none!important}

  #rc-bar button,#rc-bar select{font:inherit;color:inherit;background:transparent;border:1px solid transparent;border-radius:999px;padding:2px 9px;cursor:pointer;line-height:1.3}
  #rc-bar button:hover,#rc-bar select:hover{border-color:var(--border,#3a3a44)}
  #rc-bar .rc-tag{font-weight:600;padding:0 6px;opacity:.85}
  #rc-bar .rc-folder{max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  #rc-bar .rc-folder.none{color:#ffb74d}
  #rc-bar select{field-sizing:content}
  #rc-bar select option{background:#1b1b1f}
  #rc-bar .rc-count{display:inline-block;min-width:16px;padding:0 4px;border-radius:8px;background:#ffffff1f;margin-left:4px}
  #rc-bar .rc-stop{color:#ff8a80}
  #rc-pop{position:fixed;z-index:61;top:48px;right:16px;width:min(560px,90vw);max-height:70vh;overflow:auto;background:var(--background,#18181b);
    border:1px solid var(--border,#2e2e35);border-radius:12px;padding:12px;box-shadow:0 8px 28px #0008;font-size:13px}
  #rc-pop h4{margin:0 0 8px;font-size:13px;opacity:.8}
  #rc-pop .rc-turn{margin:10px 0 4px;display:flex;justify-content:space-between;align-items:center;opacity:.85}
  #rc-pop .rc-ch{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:4px 0;border-top:1px solid #ffffff12}
  #rc-pop .rc-ch .p{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-family:ui-monospace,Consolas,monospace;font-size:12px}
  #rc-pop .rc-said{position:sticky;bottom:0;margin:8px 0 0;padding:6px 0;background:var(--background,#18181b);overflow-wrap:anywhere}
  #rc-pop .rc-ch.undone .p{text-decoration:line-through;opacity:.5}
  #rc-pop button{font:inherit;color:inherit;background:#ffffff14;border:0;border-radius:7px;padding:3px 9px;cursor:pointer}
  #rc-pop .rc-todo{padding:3px 0}
  #rc-dock{position:fixed;z-index:62;left:50%;transform:translateX(-50%);bottom:120px;width:min(760px,92vw);display:flex;flex-direction:column;gap:10px}
  .rc-card{background:var(--background,#18181b);border:1px solid #ffb74d88;border-radius:12px;padding:12px 14px;box-shadow:0 8px 28px #0009;font-size:13px}
  .rc-card:not(.info){animation:rc-fade .2s ease-out}
  @keyframes rc-fade{from{opacity:0}}
  .rc-card .t{font-weight:600;margin-bottom:6px}
  .rc-card .why{opacity:.75;margin:0 0 6px}
  .rc-card pre{margin:6px 0;max-height:300px;overflow:auto;background:#0c0c0e;border-radius:8px;padding:8px 10px;font:12px/1.45 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
  .rc-card .del{background:#ff52521f;color:#ff9b9b;display:block}
  .rc-card .add{background:#4caf501f;color:#a5e3a8;display:block}
  .rc-card .ctx{opacity:.55;display:block}
  .rc-card .btns{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
  .rc-card button{font:inherit;border:0;border-radius:8px;padding:6px 14px;cursor:pointer;background:#ffffff1a;color:inherit}
  .rc-card button.yes{background:#e8e8ea;color:#111;font-weight:600}
  .rc-card button.no{color:#ff8a80}
  #rc-info{position:fixed;z-index:61;display:flex;flex-direction:column;gap:10px;overflow:auto}
  #rc-info[hidden]{display:none}
  .rc-card.info{border-color:#7aa2ff88}
  .rc-card.info h4{margin:0 0 6px;font-size:13px}
  .rc-card.info table{border-collapse:collapse;width:100%}
  .rc-card.info td{padding:2px 8px 2px 0;vertical-align:top}
  .rc-card.info td:first-child{white-space:nowrap;font-family:ui-monospace,Consolas,monospace}
  .rc-card.info .x{float:right;background:none;padding:0 4px}
  .rc-agent{background:var(--background,#18181b);border:1px solid #7aa2ff66;border-radius:12px;padding:6px 12px;font-size:13px;box-shadow:0 6px 20px #0007}
  .rc-agent summary{cursor:pointer;list-style:none}
  .rc-agent summary::-webkit-details-marker{display:none}
  #rc-thorough,#rc-reachpicks{display:flex;justify-content:space-between;align-items:center;gap:10px;background:var(--background,#18181b);border:1px solid #7aa2ff66;border-radius:12px;padding:6px 12px;font-size:13px;box-shadow:0 6px 20px #0007}
  #rc-thorough button,#rc-reachpicks button{font:inherit;border:0;border-radius:8px;padding:3px 10px;cursor:pointer;background:#ffffff1a;color:#ff8a80}
  .rc-card details{margin:4px 0}
  .rc-card summary{cursor:pointer;font-family:ui-monospace,Consolas,monospace;font-size:12px;word-break:break-all}
  .rc-choice{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin:8px 0}
  .rc-choice>div{display:flex;flex-direction:column;gap:3px;font-size:12px;overflow-wrap:anywhere}
  .rc-choice button{position:relative;padding:0;overflow:hidden;width:100%;aspect-ratio:1;border:2px solid transparent}
  .rc-choice button:hover,.rc-choice button:focus-visible{border-color:#7aa2ff}
  .rc-choice img{width:100%;height:100%;object-fit:cover;display:block}
  .rc-choice .n{position:absolute;left:0;top:0;background:#000c;color:#fff;font-weight:700;font-size:15px;padding:2px 9px;border-radius:0 0 8px 0}
  .rc-choice a{color:#7aa2ff}
  .rc-card.whole{max-height:70vh;overflow:auto}
  .rc-agent pre{margin:6px 0 2px;max-height:220px;overflow:auto;background:#0c0c0e;border-radius:8px;padding:6px 9px;font:12px/1.45 ui-monospace,Consolas,monospace;white-space:pre-wrap}
  `;
  (document.head || document.documentElement).appendChild(css);

  let state = null, open = null, busyCalls = 0;

  // ---------- a small line diff (longest common subsequence; big files fall back to old/new blocks)
  function diffLines(a, b) {
    const A = String(a || '').replace(/\r\n/g, '\n').split('\n'), B = String(b || '').replace(/\r\n/g, '\n').split('\n');
    if (A.length * B.length > 2500000) return A.map((l) => ['-', l]).concat(B.map((l) => ['+', l]));
    const n = A.length, m = B.length, L = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    const out = []; let i = 0, j = 0;
    while (i < n && j < m) { if (A[i] === B[j]) { out.push([' ', A[i]]); i++; j++; } else if (L[i + 1][j] >= L[i][j + 1]) out.push(['-', A[i++]]); else out.push(['+', B[j++]]); }
    while (i < n) out.push(['-', A[i++]]); while (j < m) out.push(['+', B[j++]]);
    // keep 3 lines of context around changes
    const keep = out.map(() => false);
    out.forEach((x, k) => { if (x[0] !== ' ') for (let d = -3; d <= 3; d++) if (out[k + d]) keep[k + d] = true; });
    const shown = []; let gap = false;
    out.forEach((x, k) => { if (keep[k]) { shown.push(x); gap = false; } else if (!gap) { shown.push(['~', '…']); gap = true; } });
    return shown;
  }
  const diffHtml = (a, b) => '<pre>' + diffLines(a, b).map(([k, l]) => `<span class="${k === '-' ? 'del' : k === '+' ? 'add' : 'ctx'}">${esc(k === '~' ? l : k + ' ' + l)}</span>`).join('') + '</pre>';

  // ---------- the bar
  const bar = document.createElement('div');
  bar.id = 'rc-bar';
  bar.innerHTML = `<button class="rc-tag" data-a="app" title="Reach App ${esc(RC.version)}: tools on this PC. Click for its updates.">Reach App</button>
    <button class="rc-folder" data-a="folder" title="The project folder for this chat"></button>
    <select data-a="mode" title=""></select>
    <select data-a="effort" hidden title="Thorough: for the next message only. Reach makes several separate attempts in copies of the project, checks and compares them, and shows you one change. This can take long."><option value="normal">Normal</option><option value="thorough">Thorough</option></select>
    <button data-a="changes" title="Files changed in this chat"><span class="ic c">✎</span><span class="lbl">Changes</span><span class="rc-count">0</span></button>
    <button data-a="tasks" title="The task list"><span class="ic c">☑</span><span class="lbl">Tasks</span><span class="rc-count">0</span></button>
    <button class="rc-more" data-a="more" title="Reach App: project folder, mode, changes, tasks">Code ▾</button>
    <button class="rc-stop" data-a="stop" title="Stop the reply and any command running on this PC">Stop</button>`;
  const sel = bar.querySelector('select');
  for (const k of Object.keys(MODE_NAMES)) { const o = document.createElement('option'); o.value = k; o.textContent = MODE_NAMES[k]; o.title = MODE_HELP[k]; sel.appendChild(o); }
  const effort = bar.querySelector('[data-a=effort]');
  const dock = document.createElement('div'); dock.id = 'rc-dock';
  const pop = document.createElement('div'); pop.id = 'rc-pop'; pop.hidden = true;
  // info cards (/help and messages) sit in the conversation area just above the message box, like a reply; the dock
  // keeps approval cards and helper rows only
  const infoHost = document.createElement('div'); infoHost.id = 'rc-info'; infoHost.hidden = true;
  // this file runs from the page's head, before there is a body
  const attach = () => { for (const el of [bar, dock, pop, infoHost]) if (!el.isConnected) document.body.appendChild(el); };
  if (document.body) attach(); else document.addEventListener('DOMContentLoaded', attach);

  bar.addEventListener('click', async (e) => {
    const a = e.target.closest('[data-a]'); if (!a) return;
    const what = a.dataset.a;
    if (what === 'folder') { state = await call('/rc/pickFolder', { chat: chatId() }); render(); }
    else if (what === 'stop') stopAll();
    else if (what === 'app') appUpdates();
    else if (what === 'more') { miniOpen = !miniOpen; place(); }
    else if (what === 'changes' || what === 'tasks') { open = open === what ? null : what; said = null; renderPop(); }
  });
  sel.addEventListener('change', async () => { state = await call('/rc/mode', { chat: chatId(), mode: sel.value }); render(); });
  effort.addEventListener('change', () => { thoroughFor = effort.value === 'thorough' ? chatId() : null; });

  // the Reach App's own updates (it checks this project's GitHub releases; the server's updates are on the account page)
  // optional add-ons of this version: offered once in a card; a "no" lasts until the next version; later from the Reach App button
  async function addons(body) {
    const r = await call('/rc/addons', body || {}).catch(() => null);   // an app from before add-ons answers with an error
    return (r && r.addons) || [];
  }
  const kb = (n) => (n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB');
  // the programs an installed add-on needs; Reach looks for them, the user installs them
  const needs = (a) => (!(a.requires || []).length ? '' : `<p>${a.requires.every((r) => r.found) ? 'Everything it needs is on this PC:' : 'Before it works, install what isn’t found yet. Reach doesn’t install these for you:'}</p>`
    + a.requires.map((r) => `<p>${r.found ? '✓' : '✗'} <b>${esc(r.name)}</b>: ${r.found ? 'found' : 'not found'}${r.note ? ` (${esc(r.note)})` : ''}<br>${esc(r.why)}${r.found && !r.note ? '' : ' ' + esc(r.get)}</p>`).join('')
    + '<p><button data-x="look">Check again</button></p>');
  async function offerAddons() {
    const a = (await addons()).find((x) => x.offer);
    if (!a || document.querySelector('#rc-info .rc-card.info')) return;
    if (document.getElementById('reach-depth')) { setTimeout(offerAddons, 30000); return; }   // not during a web search
    info('Optional add-on: ' + a.name, `<p>${esc(a.description)}</p><p class="why">Needs: ${esc(a.needs)}</p>
      <div class="btns"><button class="yes" data-o="install">Install (${kb(a.size)})</button><button class="no" data-o="no">No thanks</button></div>
      <p class="why">You can install it later with the Reach App button at the top of the chat.</p>`);
    const card = infoHost.querySelector('.rc-card.info');
    const answer = async (what) => { card.remove(); placeInfo(); await addons({ id: a.id, do: what }); if (what === 'install') appUpdates(); };
    card.querySelectorAll('[data-o]').forEach((b) => { b.onclick = () => answer(b.dataset.o); });
    card.querySelector('.x').onclick = () => answer('no');
  }
  setTimeout(offerAddons, 20000);   // after the app's first look at the latest release
  setInterval(offerAddons, 600000);
  async function appUpdates(body) {
    const u = await call('/rc/update', body || {});
    const extra = await addons();
    const said = { '': 'up to date', available: `version ${u.offered} is available ` + (u.mode === 'off' ? '(choose “yes” or “ask me first” to install it)' : "(this copy isn't installed, so update it by hand)"),
      downloading: `downloading version ${u.offered}`, ready: `version ${u.offered} is ready` + (u.mode === 'ask' ? '' : ' and installs when nothing is running'),
      installing: `installing version ${u.offered}`, failed: 'the last check failed: ' + (u.error || '') }[u.state || ''] || u.state;
    pop.hidden = false; open = 'app';
    pop.innerHTML = `<h4>Reach App ${esc(u.version)}</h4><p>Updates: ${esc(said)}</p>
      <label>Update automatically <select data-u="mode"><option value="auto">yes</option><option value="ask">ask me first</option><option value="off">off</option></select></label>
      <p><button data-u="check">Check now</button> ${u.state === 'ready' && u.mode === 'ask' ? '<button data-u="install">Install now</button>' : ''} <button data-u="close">Close</button></p><p><button data-u="wrong">Something went wrong</button></p>` + (!state || !state.thorough ? '' : `<h4>Thorough</h4><p><label><input type="checkbox" data-t="on"${state.thorough.on ? ' checked' : ''}> Offer Thorough for coding</label>
      <label>Time limit <select data-t="minutes">${[...new Set([15, 30, 45, 60, 90, 120, state.thorough.minutes])].sort((a, z) => a - z).map((m) => `<option value="${m}"${m === state.thorough.minutes ? ' selected' : ''}>${m} minutes</option>`).join('')}</select></label></p>`) + (extra.length ? '<h4>Add-ons</h4>' : '') + extra.map((a) => `<div class="rc-addon"><b>${esc(a.name)}</b>: ${
        a.working ? 'installing…' : a.installed ? (a.active ? 'installed' : 'installed; quit Reach App (right-click its icon by the clock) and open it again to use it') : 'not installed'}
      ${a.description ? `<p>${esc(a.description)}</p><p>Needs: ${esc(a.needs)}</p>` : ''}${a.error ? `<p>Failed: ${esc(a.error)}</p>` : ''}${needs(a)}
      ${a.working ? '' : (!a.installed || a.update ? `<button data-x="install" data-id="${esc(a.id)}">${a.installed ? 'Update' : 'Install'} (${kb(a.size)})</button> ` : '') + (a.installed ? `<button data-x="remove" data-id="${esc(a.id)}">Remove</button>` : '')}</div>`).join('');
    pop.querySelectorAll('button[data-x]').forEach((b) => b.onclick = async () => { if (b.dataset.x !== 'look') await addons({ id: b.dataset.id, do: b.dataset.x }); appUpdates(); });
    if (extra.some((a) => a.working)) setTimeout(() => { if (open === 'app') appUpdates(); }, 2000);
    pop.querySelectorAll('[data-t]').forEach((x) => { x.onchange = async () => { state = await call('/rc/thorough', { chat: chatId(), [x.dataset.t]: x.dataset.t === 'on' ? x.checked : +x.value }); render(); }; });
    pop.querySelector('select').value = u.mode;
    pop.querySelector('select').onchange = (e) => appUpdates({ mode: e.target.value });
    pop.querySelectorAll('button[data-u]').forEach((b) => b.onclick = () => {
      if (b.dataset.u === 'close' || b.dataset.u === 'wrong') { pop.hidden = true; open = null; if (b.dataset.u === 'wrong' && window.__reachReportProblem) window.__reachReportProblem(); } else appUpdates({ [b.dataset.u]: true });
    });
  }

  function stopAll() {
    call('/rc/stop', { chat: chatId() }).catch(() => {});
    // the page's own stop button ends the reply
    const b = [...document.querySelectorAll('button')].filter((x) => !x.closest('#rc-bar')).find((x) => /^(stop|stop generating)$/i.test((x.getAttribute('aria-label') || x.title || x.textContent || '').trim()));
    if (b) b.click();
  }
  // the page's own Stop also stops commands on this PC
  document.addEventListener('click', (e) => {
    const b = e.target.closest && e.target.closest('button');
    // beside the message box it has only its text for a name
    if (b && !b.closest('#rc-bar') && /^(stop|stop generating)$/i.test((b.getAttribute('aria-label') || b.title || (b.closest('form') ? b.textContent : '') || '').trim())) call('/rc/stop', { chat: chatId() }).catch(() => {});
  }, true);

  // ---------- a new message from the user starts a new step (Rewind goes back to before a message)
  const inBox = (t) => t && t.closest && (t.closest('.cm-content') || t instanceof HTMLTextAreaElement);
  // typed: what the user wrote, without what is added to it (files, the Thorough line): only their own words can pick something
  let typed = '';
  const newTurn = () => { const extra = asked || {}, said = typed; asked = null; typed = ''; call('/rc/context', { chat: chatId(), newTurn: true, said, ...extra }).then((s) => { state = s; render(); }).catch(() => {}); };
  window.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing || !inBox(e.target)) return;
    const el = e.target.closest('.cm-content') || e.target, text = getText(el).trim();
    if (!passing) typed = text;
    if (passing || !v21()) { newTurn(); return; }
    const cmd = slashCommand(text), mentions = cmd ? [] : mentionNames(text);
    const deep = el === mainBox() && (!cmd || !!cmd.custom) && wantsThorough(text);
    if (!cmd && !mentions.length && !deep) { newTurn(); return; }
    e.preventDefault(); e.stopImmediatePropagation();
    thoroughNow = deep;
    (cmd ? runCommand(cmd, el) : sendWithMentions(el, text)).catch((err) => info('Reach App', '<p>' + esc(err.message || err) + '</p>'));
  }, true);

  // ---------- Thorough: chosen in the bar for one message, or by the word in a coding request. The app gets the message itself with
  // the new turn, and starts with the model's first tool call in that turn; the added line asks the model to make one at once.
  // depth.py knows the line by its first and last words and leaves it out of the question.
  let thoroughFor = null, thoroughNow = false, asked = null;
  const THOROUGH_LINE = '\n\n[Thorough is on for this message. Before anything else, call the tool task once, with the description "Thorough" and, as its prompt, ' +
    'everything from this chat that matters for the request and isn’t in it. Reach then makes and checks several attempts itself and returns a report: follow what the report says.]';
  const WORK = /\b(fix|add|implement|change|write|create|build|refactor|rename|remove|rewrite|make|update|improve|port|convert|debug|repair|solve|optimi[sz]e|clean|replace|support|finish)\b/i;
  const NOT_WORK = /\b(research|search the web|look up|explain|describe|summari[sz]e|review)\b|\b(not|no need|don.?t|without|less)\b[^.\n]{0,20}\bthorough/i;
  const canThorough = () => !!(state && state.thorough && state.thorough.on && state.project);
  function wantsThorough(text) {
    if (!canThorough() || !text) return false;
    return thoroughFor === chatId() || (state.mode !== 'plan' && /\bthorough(ly)?\b/i.test(text) && WORK.test(text) && !NOT_WORK.test(text));
  }
  // the box a new message is written in: the lowest one on the page
  const mainBox = () => [...document.querySelectorAll('.cm-content, textarea')].filter((x) => !x.closest('#rc-bar, #rc-dock, #rc-pop, #rc-info') && x.getClientRects().length)
    .sort((a, z) => z.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom)[0];
  function renderThorough() {
    effort.hidden = !canThorough();
    if (document.activeElement !== effort) effort.value = thoroughFor === chatId() ? 'thorough' : 'normal';
    const t = state.thorough || {};
    let el = document.getElementById('rc-thorough');
    if (!t.running) { if (el) el.remove(); return; }
    if (!el) {
      el = document.createElement('div'); el.id = 'rc-thorough'; el.setAttribute('role', 'status');
      el.innerHTML = '<span></span><button title="Stop the attempts. Your project stays as it is.">Stop</button>';
      el.querySelector('button').onclick = stopAll;
      dock.prepend(el);
    }
    el.querySelector('span').textContent = `Thorough: ${t.stage}, ${Math.floor(t.seconds / 60)} min (limit ${Math.round(t.limit / 60)} min)`;
  }

  // the user let Reach choose textures and models itself: always visible, and taken back with one click
  function renderReachPicks() {
    let el = document.getElementById('rc-reachpicks');
    if (!state.reachChooses) { if (el) el.remove(); return; }
    if (el) return;
    el = document.createElement('div'); el.id = 'rc-reachpicks'; el.setAttribute('role', 'status');
    el.innerHTML = '<span>Reach chooses textures, models and props itself in this chat</span><button title="From now on you pick each one yourself">Let me pick</button>';
    el.querySelector('button').onclick = async () => { state = await call('/rc/userpicks', { chat: chatId() }); render(); };
    dock.prepend(el);
  }

  // ---------- slash commands (/help, /clear, /init, /review, the user's own) and @file mentions
  // The page has its own commands too (/compact, /model, /system-message): those go to the page untouched.
  const v21 = () => !!(state && state.agents);                      // the app is 2.1 or later
  let passing = false, custom = [], customAt = 0;
  const BUILTIN = {
    help: 'List the commands',
    clear: 'Start a new chat (this one stays in the chat list)',
    init: 'Write a REACH.md for this project: what it is, how to build and test it, its layout and conventions',
    review: 'Review the changes made in this chat (or the uncommitted changes in a git project)',
  };
  const PAGE_CMDS = { compact: 'Summarize the chat so far to free up room (the page’s own)', model: 'Choose the model (the page’s own)', 'system-message': 'Edit the system message (the page’s own)' };
  function slashCommand(text) {
    const m = text.match(/^\/([a-z0-9_-]+)(?:\s+([\s\S]*))?$/i);
    if (!m) return null;
    const name = m[1].toLowerCase(), args = (m[2] || '').trim();
    if (BUILTIN[name]) return { name, args };
    const c = custom.find((x) => x.name === name);
    return c ? { name, args, custom: c } : null;
  }
  const MENTION = /(^|\s)@((?:[A-Za-z]:)?[\w.\-\\/]*[\w\-\\/])(?=$|[\s,;:!?)])/g;
  function mentionNames(text) {
    const out = [];
    for (const m of text.matchAll(MENTION)) if (/[./\\]/.test(m[2]) && !/^\d+(\.\d+)*$/.test(m[2])) out.push(m[2]);
    return [...new Set(out)].slice(0, 10);
  }
  const getText = (el) => el instanceof HTMLTextAreaElement ? el.value : (el.innerText || '').replace(/\n$/, '');
  function setText(el, text) {
    el.focus();
    if (el instanceof HTMLTextAreaElement) {
      el.select();
      if (!document.execCommand('insertText', false, text)) {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, text);
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
    } else { document.execCommand('selectAll'); if (text) document.execCommand('insertText', false, text); else document.execCommand('delete'); }
  }
  const sendButton = () => [...document.querySelectorAll('button[type=submit], button[aria-label*="Send" i]')].find((b) => !b.closest('#rc-bar, #rc-dock, #rc-pop') && !b.disabled);
  async function send(el, text) {
    if (thoroughNow) { asked = { thorough: true, text }; text += THOROUGH_LINE; thoroughNow = false; thoroughFor = null; }
    setText(el, text);
    await new Promise((r) => setTimeout(r, 80));
    passing = true;
    try {
      const b = sendButton();
      if (b) b.click();                                              // the click listener below counts the new message
      else { el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true, cancelable: true })); }
    } finally { setTimeout(() => { passing = false; }, 300); }
  }
  async function withMentions(text) {
    const names = mentionNames(text);
    if (!names.length) return text;
    const r = await call('/rc/mention', { chat: chatId(), names });
    if (!r.files || !r.files.length) return text;
    return text + '\n\n' + r.files.map((f) => `--- ${f.dir ? 'folder' : 'file'} @${f.name} (${f.path}) ---\n${f.text}`).join('\n\n');
  }
  async function sendWithMentions(el, text) { await send(el, await withMentions(text)); }
  function info(title, html) {
    const card = document.createElement('div');
    card.className = 'rc-card info';
    card.innerHTML = `<button class="x" title="Close">✕</button><h4>${esc(title)}</h4>${html}`;
    card.querySelector('.x').onclick = () => { card.remove(); placeInfo(); };
    infoHost.querySelectorAll('.rc-card.info').forEach((x) => x.remove());
    infoHost.appendChild(card);
    placeInfo();
  }
  // above the message box: its left edge and width, ending 10 px above it; it scrolls if there isn't room
  function placeInfo() {
    infoHost.hidden = !infoHost.children.length;
    if (infoHost.hidden) return;
    const boxes = [...document.querySelectorAll('.cm-content, textarea')].filter((x) => !x.closest('#rc-bar, #rc-dock, #rc-pop, #rc-info') && x.getClientRects().length);
    const box = boxes.sort((a, z) => z.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom)[0];
    const host = box && (box.closest('form') || box.parentElement);
    const r = host ? host.getBoundingClientRect() : { left: (innerWidth - Math.min(760, innerWidth * 0.92)) / 2, width: Math.min(760, innerWidth * 0.92), top: innerHeight - 140 };
    Object.assign(infoHost.style, { left: Math.round(r.left) + 'px', width: Math.round(r.width) + 'px',
      bottom: Math.round(innerHeight - r.top + 10) + 'px', maxHeight: Math.max(120, Math.round(r.top - 70)) + 'px' });
  }
  addEventListener('resize', placeInfo);
  setInterval(placeInfo, 500);
  const row = (n, d) => `<tr><td>/${esc(n)}</td><td>${esc(d)}</td></tr>`;
  async function runCommand(cmd, el) {
    if (cmd.name === 'help') {
      setText(el, '');
      info('Commands', '<table>' + Object.entries(BUILTIN).map(([n, d]) => row(n, d)).join('') + Object.entries(PAGE_CMDS).map(([n, d]) => row(n, d)).join('') +
        custom.map((c) => row(c.name, (c.description || '') + ' (' + (c.from === 'project' ? 'this project' : 'yours') + ')')).join('') + '</table>' +
        '<p class="why">Your own commands: a .md file in this project’s .reach\\commands folder or in your .reach\\commands folder; the file name is the command, $ARGUMENTS is replaced by what you type after it. ' +
        '@file in a message adds that file from the project folder. A line @file in REACH.md brings in that file too. Helper agents: the model can hand a read-only search to a helper with its own context; it shows as a row above the chat. Hooks: commands listed under "hooks" in .reach\\settings.json run before or after tool calls, once you allow each one.</p>');
      return;
    }
    if (cmd.name === 'clear') {
      setText(el, '');
      const n = [...document.querySelectorAll('a, button')].find((x) => !x.closest('#rc-bar, #rc-dock, #rc-pop') &&
        (/^(#\/|\/|\/#\/)$/.test(x.getAttribute('href') || '') || /new chat/i.test(x.getAttribute('aria-label') || x.title || x.textContent || '')));
      if (n) n.click(); else location.hash = '#/';
      return;
    }
    if (cmd.name === 'init') {
      await send(el, 'Look through this project and write a REACH.md at the top of the project folder for whoever works on it next (you included). ' +
        'List the folders, read the README, build and test files and the main source files first. Cover, in under 80 lines: what the project is; how to build, test and run it (exact commands); ' +
        'the layout of the main folders and files; the conventions you see in the code. If a REACH.md is already there, improve it rather than starting again.' +
        (cmd.args ? '\n\nAlso: ' + cmd.args : ''));
      return;
    }
    if (cmd.name === 'review') {
      const r = await call('/rc/changes?chat=' + encodeURIComponent(chatId()));
      const head = 'Review the changes below for bugs, missed cases, and anything that doesn’t do what was asked. Read the surrounding code where you need to. ' +
        'List each problem with its file and line, most serious first, and say plainly if you find none. Don’t change any files.' + (cmd.args ? '\n\nFocus: ' + cmd.args : '');
      if (r.changes && r.changes.length) {
        let body = '', total = 0;
        for (const c of r.changes) {
          const d = diffLines(c.old || '', c.new || '').map(([k, l]) => (k === '~' ? '…' : k + ' ' + l)).join('\n');
          const part = `\n\n--- ${c.path}${c.created ? ' (new file)' : c.deleted ? ' (deleted)' : ''} ---\n${d}`;
          if (total + part.length > 60000) { body += `\n\n(${r.changes.length} files changed; the rest didn’t fit: read them with read_file.)`; break; }
          body += part; total += part.length;
        }
        await send(el, head + body);
      } else if (r.git) {
        await send(el, head.replace('the changes below', 'the uncommitted changes in this git project (run git status and git diff to see them)'));
      } else { setText(el, ''); info('/review', '<p>No files have been changed in this chat, and this project folder isn’t a git project, so there is nothing to review.</p>'); }
      return;
    }
    if (cmd.custom) {
      const body = cmd.custom.body || '';
      const text = body.includes('$ARGUMENTS') ? body.split('$ARGUMENTS').join(cmd.args) : body + (cmd.args ? '\n\n' + cmd.args : '');
      await send(el, await withMentions(text));
    }
  }
  async function loadCommands() {
    if (!v21() || Date.now() - customAt < 10000) return;
    customAt = Date.now();
    try { custom = (await call('/rc/commands?chat=' + encodeURIComponent(chatId()))).commands || []; } catch (e) { custom = []; }
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest && e.target.closest('button[type=submit], button[aria-label*="Send" i]');
    if (!b || b.closest('#rc-bar, #rc-dock, #rc-pop')) return;
    if (!passing) { const box = mainBox(); typed = box ? getText(box).trim() : ''; }
    const el = passing || !canThorough() ? null : mainBox(), text = el ? getText(el).trim() : '';
    if (text && text[0] !== '/' && b === sendButton() && !/stop/i.test(b.getAttribute('aria-label') || b.title || '') && wantsThorough(text)) {
      e.preventDefault(); e.stopImmediatePropagation();
      thoroughNow = true;
      sendWithMentions(el, text).catch((err) => info('Reach App', '<p>' + esc(err.message || err) + '</p>'));
      return;
    }
    newTurn();
  }, true);

  function render() {
    const show = !!state;
    bar.hidden = !show; dock.hidden = !show;
    if (!show) { pop.hidden = true; return; }
    const f = bar.querySelector('.rc-folder');
    f.innerHTML = '<span class="ic">📁</span><span class="lbl">' + esc(state.project ? state.project.split(/[\\/]/).filter(Boolean).slice(-2).join('\\') : 'Choose project folder') + '</span>';
    f.title = state.project ? state.project + (state.projectChosen ? '' : ' (last used: click to choose for this chat)') : 'Choose the folder Reach App works in for this chat';
    f.classList.toggle('none', !state.project);
    sel.value = state.mode; sel.title = MODE_HELP[state.mode] || '';
    bar.querySelector('[data-a=changes] .rc-count').textContent = state.changes.filter((c) => !c.undone).length;
    bar.querySelector('[data-a=tasks] .rc-count').textContent = state.todos.filter((t) => t && t.status !== 'completed').length;
    renderCards();
    if (v21()) { renderAgents(); loadCommands(); }
    renderThorough();
    renderReachPicks();
    if (!pop.hidden || open) renderPop();
    place();
  }

  // ---------- the bar lives in the top strip, between the tabs and the account menu, so it never covers the chat:
  // full when there is room, icons and counts when there is less, one "Code" button on a narrow window
  let miniOpen = false;
  function place() {
    if (bar.hidden || !bar.isConnected) return;
    const menu = document.getElementById('reach-menu');
    const mr = menu && menu.offsetWidth ? menu.getBoundingClientRect() : null;
    bar.style.top = '8px';
    bar.style.height = '34px';
    const end = mr ? mr.left - 8 : innerWidth - 16;
    // left of the account menu
    bar.style.right = innerWidth - end + 'px';
    for (const cls of ['', 'compact', 'mini']) {
      bar.classList.remove('compact', 'mini', 'open');
      if (cls) bar.classList.add(cls);
      if (bar.offsetWidth <= end - 64) {
        if (cls === 'mini') bar.classList.toggle('open', miniOpen); else miniOpen = false;
        return;
      }
    }
    bar.classList.remove('compact'); bar.classList.add('mini'); bar.classList.toggle('open', miniOpen);
  }
  addEventListener('resize', place);
  setInterval(place, 1000);

  // ---------- helper agents of this message, one collapsible row each (open to see each step)
  const agentOpen = new Set();
  function renderAgents() {
    const list = (state.agents || []).filter((a) => a.turn === state.turn || a.status === 'running');
    const ids = new Set(list.map((a) => 'ag-' + a.id));
    for (const el of [...dock.querySelectorAll('.rc-agent')]) if (!ids.has(el.id)) el.remove();
    for (const a of list) {
      let el = document.getElementById('ag-' + a.id);
      if (!el) {
        el = document.createElement('details'); el.className = 'rc-agent'; el.id = 'ag-' + a.id;
        el.addEventListener('toggle', () => { if (el.open) agentOpen.add(a.id); else agentOpen.delete(a.id); });
        dock.prepend(el);
      }
      const st = a.status === 'running' ? 'working' : a.status === 'done' ? 'done' : a.status;
      const html = `<summary>${a.status === 'running' ? '⏳' : a.status === 'done' ? '✓' : '⚠'} Helper agent: ${esc(a.description)} — ${esc(st)}, ${a.steps} step${a.steps === 1 ? '' : 's'}, ${a.seconds} s</summary>` +
        `<pre>${esc((a.log || []).join('\n') || 'starting…')}</pre>`;
      if (el.dataset.h !== html) { el.innerHTML = html; el.dataset.h = html; el.open = agentOpen.has(a.id); }
    }
  }

  // ---------- approval cards
  const shown = new Set();
  let moved = 0;        // when a card went away, and the one above it took its place
  function renderCards() {
    // a reply in another chat goes on by itself and may need an answer there
    const others = (state.waitingElsewhere || []).filter((id) => id !== 'new');
    let note = document.getElementById('rc-elsewhere');
    if (!others.length) { if (note) note.remove(); }
    else if (!note || note.dataset.id !== others[0]) {
      if (note) note.remove();
      note = document.createElement('div');
      note.id = 'rc-elsewhere'; note.className = 'rc-card info'; note.dataset.id = others[0];
      note.innerHTML = `<div class="t">Another chat is waiting for your answer</div><div class="btns"><a href="#/chat/${encodeURIComponent(others[0])}">Open that chat</a></div>`;
      dock.prepend(note);
    }
    const ids = new Set(state.pending.map((p) => p.id));
    for (const el of [...dock.querySelectorAll(':scope > .rc-card:not(.info)')]) if (!ids.has(el.dataset.id)) { el.remove(); shown.delete(el.dataset.id); moved = Date.now(); }   // approval cards only: info cards and helper rows stay
    for (const p of state.pending) {
      if (shown.has(p.id)) continue;
      shown.add(p.id);
      const s = p.show || {}, card = document.createElement('div');
      card.className = 'rc-card'; card.dataset.id = p.id;
      let body = '', buttons = '';
      if (s.kind === 'command') body = `<div class="t">Run this command on this PC?</div>${s.description ? `<p class="why">${esc(s.description)}</p>` : ''}<pre>${esc(s.command)}</pre><p class="why">in ${esc(s.cwd)}</p>`;
      else if (s.kind === 'diff') body = `<div class="t">${s.created ? 'Create' : 'Change'} ${esc(s.path)}?</div>${diffHtml(s.old, s.new)}`;
      else if (s.kind === 'edits') body = `<div class="t">Make ${(s.edits || []).length} change(s) in ${esc(s.path)}?</div>` + (s.edits || []).map((x) => diffHtml(x.old_text, x.new_text)).join('');
      else if (s.kind === 'hook') body = `<div class="t">Allow this hook to run?</div><p class="why">${s.event === 'PreToolUse' ? 'Before' : 'After'} each ${esc(s.matcher === '*' ? 'tool' : s.matcher)} call, from ${esc(s.source)}:</p><pre>${esc(s.command)}</pre><p class="why">It runs in ${esc(s.cwd || 'the project folder')} as PowerShell, from now on. You’re asked once for each new or changed hook; to stop it, take it out of the settings file.</p>`;
      else if (s.kind === 'thorough') {
        body = `<div class="t">Start Thorough?</div><p class="why">Reach makes up to 4 separate attempts in temporary copies of your project (${s.files} files, ${s.mb} MB), compares them and shows you one change at the end. Until you say yes to that, your project stays as it is. At most ${s.minutes} minutes. Other chats answer more slowly while this runs, because the model does one thing at a time.</p>` +
          (s.command ? `<p class="why">To check them, this command runs up to ${s.times} times in the copies, and once in your project after you take the change:</p><pre>${esc(s.command)}${s.means ? '\n\n' + esc(s.means) : ''}</pre><p class="why">The copies protect your project’s files, not this PC: a test script can reach anything you can.</p>`
            : `<p class="why">Nothing will be run${s.blocked ? ' (' + esc(s.blocked) + ')' : ', because no test or build command was found in the project'}. The attempts are compared by reading only.</p>`) +
          (s.links ? `<p class="why">${s.links} link(s) in the project are not followed, so they are missing in the copies.</p>` : '');
        buttons = `<button class="yes" data-d="allow">Start</button>${s.command ? '<button data-d="deny">Start, but run no commands</button>' : ''}<button class="no" data-d="normal">Work normally</button>`;
      } else if (s.kind === 'changes') {
        card.classList.add('whole');
        const line = (l) => `<span class="${l[0] === '-' ? 'del' : l[0] === '+' ? 'add' : 'ctx'}">${esc(l)}</span>`;
        body = `<div class="t">Put this change into your project?</div><p class="why">${esc(s.cwd)}</p><pre>${esc(s.facts)}</pre>` +
          (s.files || []).map((f) => `<details${s.files.length <= 5 ? ' open' : ''}><summary>${esc(f.what)}: ${esc(f.path)}</summary><pre>${f.diff.split('\n').map(line).join('')}</pre></details>`).join('') +
          `<p class="why">The full files are in ${esc(s.folder)}. Undo and Rewind work afterwards.</p>`;
        buttons = '<button class="yes" data-d="allow">Use this change</button><button class="no" data-d="deny">Don’t use it</button>';
      } else if (s.kind === 'choice') {      // numbered pictures to pick from, or one to say yes to
        card.classList.add('whole');
        const pic = (x) => `${x.picture && /^data:image\/jpeg;base64,[A-Za-z0-9+/=]+$/.test(x.picture) ? `<img src="${x.picture}" alt="${esc(x.name)}">` : 'No picture: see its page'}${s.single ? '' : `<span class="n">${esc(x.n)}</span>`}`;
        body = `<div class="t">${esc(s.title)}</div><div class="rc-choice">` + (s.items || []).map((x) =>
          `<div><button data-d="${s.single ? 'allow' : 'pick:' + esc(x.n)}" title="${s.single ? 'Download' : 'Take'} ${esc(x.name)}">${pic(x)}</button><b>${s.single ? '' : esc(x.n) + '. '}${esc(x.name)}</b><span>${esc(x.library)}: ${esc(x.about)}</span>` +
          `${/^https:\/\//.test(x.link || '') ? `<a href="${esc(x.link)}" target="_blank" rel="noopener noreferrer">Its page</a>` : ''}</div>`).join('') + '</div>';
        buttons = s.single ? '<button class="yes" data-d="allow">Download</button><button class="no" data-d="deny">Don’t download</button>'
          : `${s.more ? '<button data-d="more">Show me others</button>' : ''}<button class="no" data-d="deny">None of these</button><button data-d="reach" title="For this whole chat. You can take it back at any time.">Let Reach choose</button>`;
      } else body = `<div class="t">Use ${esc(s.tool)}?</div><pre>${esc(JSON.stringify(s.args, null, 2))}</pre>`;
      if (s.reason) body += `<p class="why">${esc(s.reason)}</p>`;
      body += buttons ? `<div class="btns">${buttons}</div>` : `<div class="btns"><button class="yes" data-d="allow">Allow</button>${p.canAlways ? '<button data-d="always" title="Only offered for commands that read and change nothing">Always allow this command in this chat</button>' : ''}<button class="no" data-d="deny">Don’t allow</button></div>`;
      card.innerHTML = body;
      card.addEventListener('click', async (e) => {
        const b = e.target.closest('[data-d]'); if (!b || Date.now() - moved < 400) return;   // the second half of a double click on the card that was here
        card.querySelectorAll('button').forEach((x) => { x.disabled = true; });
        await call('/rc/decide', { id: p.id, answer: b.dataset.d }).catch(() => {});
        card.remove(); shown.delete(p.id); moved = Date.now();
      });
      dock.insertBefore(card, dock.querySelector(':scope > .rc-card:not(.info)'));
    }
  }

  // ---------- changes (Undo, Rewind) and tasks
  // drawn again only when something in it changed: a click on a button that is replaced meanwhile would be lost
  let drawn = null;
  function draw(html) {
    if (drawn && drawn.html === html && drawn.first === pop.firstChild && drawn.first) return;
    pop.innerHTML = html;
    drawn = { html, first: pop.firstChild };
  }
  function renderPop() {
    if (open === 'app') return;   // the updates panel draws itself
    if (!open || !state) { pop.hidden = true; return; }
    pop.hidden = false;
    if (open === 'tasks') {
      const t = state.todos || [];
      draw('<h4>Task list</h4>' + (t.length ? t.map((x) => `<div class="rc-todo">${x.status === 'completed' ? '✅' : x.status === 'in_progress' ? '▶️' : '⬜'} ${esc(x.content || x.text || x)}</div>`).join('') : '<p>No task list in this chat yet.</p>'));
      return;
    }
    const byTurn = {};
    for (const c of state.changes) (byTurn[c.turn] = byTurn[c.turn] || []).push(c);
    const turns = Object.keys(byTurn).map(Number).sort((a, b) => b - a);
    const told = said && said.chat === chatId() ? `<p class="rc-said">${esc(said.text).replace(/\n/g, '<br>')}</p>` : '';
    draw('<h4>Files changed in this chat</h4>' + (turns.length ? turns.map((t) =>
      `<div class="rc-turn"><span>After message ${t}</span><button data-rw="${t}" title="Put back every file changed from this message on">Rewind to before message ${t}</button></div>` +
      byTurn[t].map((c) => `<div class="rc-ch ${c.undone ? 'undone' : ''}"><span class="p" title="${esc(c.path)}">${c.created ? '+ ' : ''}${esc(c.path)} <small>${esc(c.time)}</small></span>${c.undone ? '<small>undone</small>' : `<button data-undo="${esc(c.id)}">Undo</button>`}</div>`).join('')
    ).join('') : '<p>No files changed yet.</p>') + told);
  }
  let said = null;      // the answer to the last Undo or Rewind, with where the user's own version of a file is kept
  async function putBack(path, body) {
    const chat = chatId();
    try { const x = await call(path, { chat, ...body }); said = { chat, text: x.message || x.error || '' }; if (x.state && chat === chatId()) state = x.state; }
    catch (e) { said = { chat, text: 'That did not work: ' + e.message }; }
    render();
  }
  pop.addEventListener('click', async (e) => {
    const u = e.target.closest('[data-undo]'), r = e.target.closest('[data-rw]');
    if (u) await putBack('/rc/undo', { id: u.dataset.undo });
    if (r && confirm('Put every file changed from message ' + r.dataset.rw + ' on back as it was before?')) await putBack('/rc/rewind', { turn: +r.dataset.rw });
  });

  // ---------- keep in step with the app
  let lastChat = null;
  async function tick() {
    try {
      if (busyCalls === 0) {
        busyCalls++;
        const id = chatId();
        const replying = window.__reachReplying > 0;   // the app doesn't update itself while a reply is going on, in any chat
        state = id !== lastChat ? await call('/rc/context', { chat: id, replying }) : await call('/rc/state?chat=' + encodeURIComponent(id) + (replying ? '&replying=1' : ''));
        lastChat = id;
        render();
      }
    } catch (e) { bar.hidden = true; } finally { busyCalls = 0; }
  }
  setInterval(tick, 700);
  tick();
})();
