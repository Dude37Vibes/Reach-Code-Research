// Save as Word or PDF: a small row under each finished answer, and the whole chat from the Reach menu (reach.js calls
// window.__reachExport). The text comes from the page's own chat database, as the page shows it; the gateway makes the file
// (export.py). Thinking, tool calls and what tools returned are never sent.
(function () {
  'use strict';
  const css = document.createElement('style');
  css.textContent = `
  .reach-export{display:flex;flex-wrap:wrap;align-items:center;gap:2px 4px;margin:6px 0 2px;font-size:12px;line-height:1.4;color:#98989D;opacity:.6;transition:opacity .15s}
  .reach-export:hover,.reach-export:focus-within{opacity:1}
  .reach-export button{font:inherit;color:inherit;background:transparent;border:1px solid transparent;border-radius:999px;padding:1px 8px;cursor:pointer}
  .reach-export button:hover,.reach-export button:focus-visible{color:#F5F5F7;border-color:rgba(255,255,255,.16)}
  .reach-export button:disabled{opacity:.5;cursor:default}
  #reach-export-note{position:fixed;left:50%;bottom:88px;transform:translateX(-50%);z-index:10001;box-sizing:border-box;width:max-content;max-width:min(92vw,520px);
    padding:10px 14px;font-size:13px;line-height:1.45;color:#F5F5F7;background:#1C1C1E;border:1px solid rgba(255,255,255,.12);border-radius:12px;box-shadow:0 8px 28px #000A;
    display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  #reach-export-note button{font:inherit;padding:4px 12px;border-radius:999px;border:1px solid rgba(255,255,255,.12);background:#2C2C2E;color:#F5F5F7;cursor:pointer}
  #reach-export-note button.ok{background:#0A84FF;border-color:#0A84FF;color:#fff}`;
  (document.head || document.documentElement).appendChild(css);

  const chatId = () => { const m = (location.pathname + location.hash).match(/\/chat\/([^/?#]+)/); return m ? decodeURIComponent(m[1]) : null; };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---------- the page's own chat database (read only)
  let dbWait = null;
  function chatDb() {
    if (!dbWait) {
      dbWait = (async () => {
        for (let i = 0; i < 100; i++) {
          const Dexie = globalThis[Symbol.for('Dexie')];
          if (Dexie && (await Dexie.getDatabaseNames()).includes('LlamaUi')) { const d = new Dexie('LlamaUi'); await d.open(); return d; }
          await sleep(100);
        }
        throw new Error('no chat database');
      })();
      dbWait.catch(() => { dbWait = null; });
    }
    return dbWait;
  }
  // the messages on screen: from the shown message back to the first, oldest first
  async function shown(id) {
    const d = await chatDb();
    const conv = await d.table('conversations').get(id);
    if (!conv) return null;
    const all = await d.table('messages').where('convId').equals(id).toArray();
    const by = new Map(all.map((m) => [m.id, m]));
    const out = [], seen = new Set();
    for (let n = conv.currNode; n && by.has(n) && !seen.has(n); n = by.get(n).parent) { seen.add(n); out.push(by.get(n)); }
    out.reverse();
    return { conv, msgs: out.length ? out : all.sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0)) };
  }
  const asksTools = (m) => {
    let c = m.toolCalls;
    if (typeof c === 'string') { try { c = c ? JSON.parse(c) : []; } catch (e) { c = []; } }
    return Array.isArray(c) && c.length > 0;
  };
  // a turn: the user's message and the answers to it (with the steps that called tools)
  function turns(msgs) {
    const out = [];
    let cur = null;
    for (const m of msgs) {
      if (m.role === 'user') { cur = { user: m, answers: [] }; out.push(cur); }
      else if (m.role === 'assistant') { if (!cur) { cur = { user: null, answers: [] }; out.push(cur); } cur.answers.push(m); }
    }
    return out;
  }
  // what the model wrote for the user: the steps that asked for no tool; else the last text there is
  function answerOf(turn) {
    const said = (m) => typeof m.content === 'string' && m.content.trim();
    let use = turn.answers.filter((m) => !asksTools(m) && said(m));
    if (!use.length) use = turn.answers.filter(said).slice(-1);
    return { role: 'assistant', text: use.map((m) => m.content).join('\n\n'), time: Math.max(0, ...use.map((m) => m.timestamp || 0)) };
  }
  function question(m) {
    const extra = Array.isArray(m.extra) ? m.extra : [];
    const pictures = extra.filter((e) => e && e.type === 'imageFile' && /^data:image\/(png|jpe?g|gif);base64,/i.test(e.base64Url || ''))
      .map((e) => ({ name: String(e.name || ''), data: e.base64Url }));
    const files = extra.filter((e) => e && e.name && e.type !== 'imageFile').map((e) => String(e.name));
    return { role: 'user', text: typeof m.content === 'string' ? m.content : '', time: m.timestamp || 0, pictures, files };
  }
  const titleOf = (conv, msgs) => {
    const t = (conv.name || '').trim();
    if (t) return t;
    const first = msgs.find((m) => m.role === 'user');
    return first && typeof first.content === 'string' ? first.content.trim().split('\n')[0].slice(0, 80) : 'Reach chat';
  };

  // ---------- which answer was clicked: the one whose words the element shows, its place in the list breaks a tie
  const words = (t) => new Set((String(t || '').toLowerCase().replace(/\]\([^)]*\)/g, ']').replace(/https?:\/\/\S+/g, ' ')
    .match(/[\p{L}\p{N}]{3,}/gu)) || []);
  function match(el, list) {
    const els = answerEls(), k = els.indexOf(el);
    const seen = words(el.textContent);
    let best = null, top = 0;
    list.forEach((t, i) => {
      const said = words(answerOf(t).text);
      let both = 0;
      for (const w of said) if (seen.has(w)) both++;
      const score = (said.size ? both / said.size + 0.3 * both / Math.max(1, seen.size) : 0) + (i === k && els.length === list.length ? 0.2 : 0);
      if (score > top) { top = score; best = t; }
    });
    return top >= 0.5 ? best : null;
  }

  // ---------- the request and the file
  let note = null;
  function say(text, buttons) {
    if (!note) { note = document.createElement('div'); note.id = 'reach-export-note'; note.setAttribute('role', 'status'); document.body.appendChild(note); }
    note.textContent = '';
    const t = document.createElement('span'); t.textContent = text; note.appendChild(t);
    for (const [label, fn, ok] of buttons || []) {
      const b = document.createElement('button'); b.textContent = label; if (ok) b.className = 'ok';
      b.onclick = () => { done(); fn(); }; note.appendChild(b);
    }
    clearTimeout(say.t);
    if (!buttons) say.t = setTimeout(done, text.endsWith('…') ? 120000 : 6000);
    else { const x = document.createElement('button'); x.textContent = 'Close'; x.onclick = done; note.appendChild(x); }
  }
  function done() { if (note) { note.remove(); note = null; } }
  function nameFrom(r, fallback) {
    const cd = r.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
    try { return m ? decodeURIComponent(m[1]) : fallback; } catch (e) { return fallback; }
  }
  function download(blob, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name; a.rel = 'noopener'; a.style.display = 'none';
    document.body.appendChild(a); a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 60000);
  }
  let busy = false;
  async function send(body) {
    if (busy) return say('A file is being made. Wait a moment.');
    busy = true;
    const kind = body.format === 'pdf' ? 'PDF' : 'Word document';
    say('Making the ' + kind + '…');
    try {
      const who = localStorage.getItem('reach.user');
      let r;
      try {
        r = await fetch('/reach/api/export', { method: 'POST', credentials: 'same-origin', body: JSON.stringify(body),
          headers: { 'Content-Type': 'application/json', 'X-Reach': '1', ...(who ? { 'X-Reach-User': encodeURIComponent(who) } : {}) } });
      } catch (e) { return say('Reach can’t be reached. Check the connection, then try again.'); }
      if (r.status === 401) return say('You are signed out. Sign in again, then try again.');
      if (!r.ok) {
        let why = '';
        try { why = (await r.json()).error; } catch (e) { /* not JSON */ }
        return say(why || 'The file could not be made (error ' + r.status + '). Try again; if it stays, tell the admin.');
      }
      if ((r.headers.get('Content-Type') || '').startsWith('application/json')) {
        const j = await r.json();
        if (!j.print) return say('The file could not be made. Try again.');
        return say(j.message, [['Open print page', () => {
          const url = URL.createObjectURL(new Blob([j.print], { type: 'text/html' }));
          window.open(url, '_blank', 'noopener');
          setTimeout(() => URL.revokeObjectURL(url), 120000);
        }, true]]);
      }
      const name = nameFrom(r, 'Reach.' + (body.format === 'pdf' ? 'pdf' : 'docx'));
      download(await r.blob(), name);
      say('Saved as ' + name + ' in your downloads.');
    } finally { busy = false; }
  }

  async function saveAnswer(el, format) {
    const id = chatId();
    let b = null;
    try { b = id && await shown(id); } catch (e) { /* below */ }
    if (!b) return say('This chat isn’t saved on this device yet. Wait a moment, then try again.');
    const list = turns(b.msgs).filter((t) => t.answers.length);
    const t = match(el, list);
    if (!t) return say('This answer couldn’t be found in the saved chat. Reload the page, then try again.');
    const a = answerOf(t);
    if (!a.text.trim()) return say('This answer has no text to save.');
    send({ format, scope: 'answer', chat: id, title: titleOf(b.conv, b.msgs), messages: [a] });
  }

  async function saveChat(format) {
    const id = chatId();
    let b = null;
    try { b = id && await shown(id); } catch (e) { /* below */ }
    if (!b) return say('Open a chat first, then save it.');
    const messages = [];
    for (const t of turns(b.msgs)) {
      if (t.user) messages.push(question(t.user));
      if (t.answers.length) { const a = answerOf(t); if (a.text.trim()) messages.push(a); }
    }
    if (!messages.length) return say('This chat has nothing to save yet.');
    send({ format, scope: 'chat', chat: id, title: titleOf(b.conv, b.msgs), messages });
  }

  // the whole chat, from the Reach menu
  window.__reachExport = function () {
    if (document.getElementById('reach-export-dlg')) return;
    if (!chatId()) return say('Open a chat first, then save it.');
    const d = document.createElement('div'), from = document.activeElement;
    d.id = 'reach-export-dlg'; d.className = 'reach-dlg';
    d.innerHTML = `<div class="box" role="dialog" aria-modal="true" aria-labelledby="reach-export-h"><h3 id="reach-export-h">Save this chat</h3>
      <p>Questions and answers with their sources, as on screen. Thinking and tool steps are left out.</p>
      <p class="busy" hidden>A reply is still being written: the file holds what is there now.</p>
      <div class="row"><span></span><button data-f="docx" class="ok">Word</button><button data-f="pdf" class="ok">PDF</button><button data-x>Cancel</button></div></div>`;
    if (replying(chatId())) d.querySelector('.busy').hidden = false;
    const end = () => { document.removeEventListener('keydown', key, true); d.remove(); if (from && from.focus) from.focus(); };
    const key = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); end(); } };
    document.addEventListener('keydown', key, true);
    d.onclick = (e) => { if (e.target === d) end(); };
    d.querySelector('[data-x]').onclick = end;
    d.querySelectorAll('[data-f]').forEach((b) => { b.onclick = () => { end(); saveChat(b.dataset.f); }; });
    document.body.appendChild(d);
    d.querySelector('[data-f]').focus();
  };

  // ---------- the row under each finished answer
  // reach.js notes in localStorage until when a reply runs in a chat, per tab (reach.replying.<chat>.<tab>)
  function replying(id) {
    for (const k of Object.keys(localStorage)) {
      if ((k.startsWith('reach.replying.' + id + '.') || k.startsWith('reach.replying.new.')) && Number(localStorage.getItem(k)) > Date.now()) return true;
    }
    return false;
  }
  const answerEls = () => [...document.querySelectorAll('.chat-message')]
    .filter((m) => !m.matches('.chat-message-user') && !m.querySelector('.chat-message-user, .markdown-system-content') && !m.closest('#reach-panel, #reach-menu') && !m.parentElement.closest('.chat-message'));
  function paint() {
    const id = chatId();
    if (!id) return;
    const els = answerEls(), busyHere = replying(id);
    els.forEach((m, i) => {
      let row = m.querySelector(':scope > .reach-export');
      const show = !(busyHere && i === els.length - 1) && (!!row || m.textContent.trim().length > 0);    // the text is read only once
      if (!row && show) {
        row = document.createElement('div');
        row.className = 'reach-export';
        row.innerHTML = '<span>Save as</span><button type="button" data-f="docx" title="Save this answer as a Word document">Word</button>'
          + '<button type="button" data-f="pdf" title="Save this answer as a PDF">PDF</button>';
        row.querySelectorAll('button').forEach((b) => { b.onclick = (e) => { e.preventDefault(); e.stopPropagation(); saveAnswer(m, b.dataset.f); }; });
        m.appendChild(row);
      }
      if (row) row.hidden = !show;
    });
  }
  setInterval(paint, 1500);
})();
