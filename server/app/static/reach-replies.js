// A reply goes on when its page goes or opens another chat (replies.py; cases: quality/CASES-1.10.0-replies.md).
// REACH-PAGE-HOOKS: ["/v1/stream`", "conv_id", "toolPermissionMode`", "alwaysAllowedTools`", "`X-Conversation-Id`"]
// This page says who it is with every request of a reply, which replies it still runs, when it leaves one and when it has read
// an answer to its end. When the server took a reply over, the page's own requests wait, a panel shows that it goes on, and the
// page is loaded anew once the answer is in the account. Loaded after reach.js: it wraps that fetch and uses window.__reachSync.
(() => {
  'use strict';
  const hex = (n) => Array.from(crypto.getRandomValues(new Uint8Array(n)), (b) => b.toString(16).padStart(2, '0')).join('');
  const PAGE = hex(16);               // made at each load and kept here only, so a duplicated tab has its own
  const sync = window.__reachSync;
  const own = Object.getOwnPropertyDescriptor(window, 'fetch');
  const base = window.fetch;
  if (!sync || !own || !own.get) return;
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const drive = new Set();            // chats whose reply this page runs
  const AWAY = 'reach.away';
  // chats whose reply this page ran and the server took over: what the page shows of them is old. Kept over a reload of the page
  // (opening another chat can load the page anew), or the answer wouldn't appear when that chat is opened again.
  const away = new Set((() => { try { const a = JSON.parse(sessionStorage.getItem(AWAY) || '[]'); return Array.isArray(a) ? a.filter((c) => typeof c === 'string') : []; } catch (e) { return []; } })());
  let state = { runs: [], ended: {} };

  // poll: the page's regular look, which the gateway doesn't count as use (an open page alone mustn't hold back an update)
  const say = (body, more, poll) => base('/reach/api/reply', { method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Reach': '1', ...(poll ? { 'X-Reach-Poll': '1' } : {}) }, body: JSON.stringify({ page: PAGE, ...body }), ...more });

  // ---------- Stop, or only another chat ----------
  // The chat page aborts a reply also when another chat is opened. Only a click on one of its Stop buttons is a Stop.
  let stopAt = 0;
  const OURS = '.reach-dlg, #reach-menu, #reach-depth, #reach-reply, #rc-bar, #rc-pop, #rc-dock, #reach-notices, #reach-notice, #reach-leak, .rc-card';
  document.addEventListener('click', (e) => {
    const b = e.target && e.target.closest && e.target.closest('button, [role="menuitem"]');
    if (b && !b.closest(OURS) && /^stop\b/i.test((b.getAttribute('aria-label') || b.title || b.innerText || '').trim())) stopAt = Date.now();
  }, true);
  const pressed = () => Date.now() - stopAt < 3000 || sync.stopped();
  function leave(chat) {
    if (!drive.delete(chat)) return;
    away.add(chat);
    say({ do: 'leave', chat, q: sync.asked(chat) }, { keepalive: true }).catch(() => {});      // if it gets lost: the next look doesn't name this chat any more
    soon();
  }
  // After a click on Stop the abort can come before the chat page's DELETE, or without one (a tool runs, so there is no stream).
  async function halted(chat) {
    if (!drive.delete(chat)) return;
    const q = sync.asked(chat);
    soon();
    for (let i = 0; i < 3 && !drive.has(chat); i++) {       // driven again: a new reply, which this Stop isn't about
      try { if ((await say({ do: 'stop', chat, q }, { keepalive: true })).ok) return; } catch (e) { /* again */ }
      await wait(2000);
    }
  }
  const followed = new WeakSet();
  function follow(chat, signal) {
    if (!signal || followed.has(signal)) return;
    followed.add(signal);
    signal.addEventListener('abort', () => (pressed() ? halted(chat) : leave(chat)), { once: true });
  }

  // ---------- the page's requests ----------
  const PLAIN = /^[A-Za-z0-9-]{8,80}$/;
  function kindOf(input, init) {
    const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, location.href);
    if (url.origin !== location.origin || !init) return null;
    const method = (init.method || (input && input.method) || 'GET').toUpperCase();
    const h = new Headers(init.headers || {});
    if (h.has('X-Reach-Page')) return null;         // seen already: the page's framework calls fetch once more
    if (method === 'POST' && /^\/(v1\/)?chat\/completions$/.test(url.pathname)) {
      const chat = h.get('X-Conversation-Id') || '';        // the chat page sets it for a reply, not for a title; a summary's has "::" in it
      return PLAIN.test(chat) ? { kind: 'model', chat, h } : null;
    }
    if (method === 'POST' && url.pathname === '/tools') return init.signal ? { kind: 'tool', chat: sync.chatOf(init.signal), h } : null;
    if (url.pathname === '/v1/stream') {
      const chat = url.searchParams.get('conv_id') || '';
      return PLAIN.test(chat) ? { kind: method === 'DELETE' ? 'stop' : 'again', chat, h, from: Number(url.searchParams.get('from')) || 0 } : null;
    }
    return null;
  }

  // The tools that this page would ask about before it runs them: the server doesn't run those.
  function asks(tools) {
    const mode = localStorage.getItem('LlamaUi.toolPermissionMode');
    if (mode === 'ask') return '*';
    if (mode === 'bypass') return '';
    let keys = [];
    try { keys = JSON.parse(localStorage.getItem('LlamaUi.alwaysAllowedTools') || '[]'); } catch (e) { /* none */ }
    const free = new Set(keys.map((k) => String(k).split(':').pop()));
    return (tools || []).map((t) => t && t.function && t.function.name).filter((n) => /^[\w.-]+$/.test(n || '') && !free.has(n)).join(',');
  }

  // A request whose reply goes on without this page: it neither succeeds nor fails, or the page would show an error and save half a reply.
  function park(chat, signal) {
    drive.delete(chat); away.add(chat); soon();
    return new Promise((_, fail) => {
      const stop = () => fail(new DOMException('The user aborted a request.', 'AbortError'));
      if (signal) { if (signal.aborted) stop(); else signal.addEventListener('abort', stop, { once: true }); }
    });
  }
  const elsewhere = (r) => r.status === 409 && r.headers.get('X-Reach-Elsewhere');

  async function model(input, init, k) {
    let b = {};
    try { b = JSON.parse(init.body); } catch (e) { /* no reply */ }
    const last = (b.messages || []).slice(-1)[0] || {}, a = asks(b.tools);
    k.h.set('X-Reach-Page', PAGE); k.h.set('X-Reach-Time', Date.now());
    if (a) k.h.set('X-Reach-Asks', a);
    drive.add(k.chat); away.delete(k.chat); follow(k.chat, init.signal); soon();
    const p = base(input, { ...init, headers: k.h });          // called at once: reach.js notes the chat that is open now
    if (last.role === 'user') { unqueue(k.chat, JSON.stringify(last.content || '')); sync.save(); }       // so that the question is in the account when this page goes
    const r = await p;
    if (elsewhere(r)) return park(k.chat, init.signal);
    if (!r.ok || r.headers.get('X-Reach-Deep-Answer') || r.headers.get('X-Reach-Deep-Written')) { drive.delete(k.chat); return r; }      // a deep search brings its answer by its own rules
    return read(r, k.chat, 0);
  }

  // The answer on its way to the page. Once it has been read to its end, the server is told, and the page saves the chat at once.
  function read(r, chat, from) {
    if (!r.ok || !r.body) return r;
    const rd = r.body.getReader(), dec = new TextDecoder();
    let n = from, tail = '';
    return new Response(new ReadableStream({
      async pull(c) {
        try {
          const { done, value } = await rd.read();
          if (done) { c.close(); if (/data: ?\[DONE\]/.test(tail)) took(chat, n); return; }
          n += value.byteLength;
          tail = (tail + dec.decode(value, { stream: true })).slice(-60);
          c.enqueue(value);
        } catch (e) { c.error(e); }
      },
      cancel(why) { return rd.cancel(why); },
    }), { status: r.status, statusText: r.statusText, headers: r.headers });
  }
  async function took(chat, n) {
    for (let i = 0; i < 3; i++) {
      try {
        const s = await (await say({ do: 'took', chat, n })).json();
        if (s.final) { drive.delete(chat); sync.saveWritten(chat); }       // once the chat page has written it down
        if (s.elsewhere) { drive.delete(chat); away.add(chat); soon(); }
        return;
      } catch (e) { await wait(1500); }
    }
  }

  // A tool call whose connection breaks while this page lives is asked for again under the same id: the server doesn't run it twice.
  async function tool(input, init, k) {
    k.h.set('X-Reach-Page', PAGE); k.h.set('X-Reach-Call', hex(12));
    const end = Date.now() + 85000;
    for (;;) {
      try {
        const r = await base(input, { ...init, headers: k.h });
        if (elsewhere(r)) return park(k.chat, init.signal);
        if (!drive.has(k.chat) || /event-stream/.test(r.headers.get('Content-Type') || '')) return r;
        return new Response(await r.arrayBuffer(), { status: r.status, statusText: r.statusText, headers: r.headers });
      } catch (e) {
        if (init.signal.aborted || (e && e.name === 'AbortError') || !drive.has(k.chat) || Date.now() > end) throw e;
        await wait(2000);
      }
    }
  }

  // The chat page resumes an answer whose connection broke. It also looks for one when a chat is opened: then there is none for it.
  async function again(input, init, k) {
    if (!drive.has(k.chat) && !away.has(k.chat)) return new Response('', { status: 404 });
    k.h.set('X-Reach-Page', PAGE);
    const r = await base(input, { ...init, headers: k.h });
    if (elsewhere(r)) return drive.has(k.chat) ? park(k.chat, init.signal) : new Response('', { status: 404 });
    if (r.status === 404 || r.status === 410) drive.delete(k.chat);
    return drive.has(k.chat) ? read(r, k.chat, k.from) : r;
  }

  // The chat page ends a reply on the server. If the server can't be reached, the reply goes on there.
  async function stop(input, init, k) {
    if (!pressed()) { leave(k.chat); return new Response('{}', { status: 200 }); }
    k.h.set('X-Reach-Page', PAGE);
    drive.delete(k.chat); soon();
    for (let i = 0; ; i++) {
      try { return await base(input, { ...init, headers: k.h, keepalive: true }); } catch (e) { if (i > 1) throw e; await wait(2000); }
    }
  }

  const DO = { model, tool, again, stop };
  const mine = (input, init) => {
    let k = null;
    try { k = kindOf(input, init); } catch (e) { console.warn('[reach replies]', e); }
    return k ? DO[k.kind](input, init, k) : base(input, init);
  };
  Object.defineProperty(window, 'fetch', { configurable: true, enumerable: true, get: () => mine, set: own.set });

  // ---------- still there, or gone ----------
  window.addEventListener('pagehide', () => {
    stay();
    for (const c of drive) away.add(c);
    try { sessionStorage.setItem(AWAY, JSON.stringify([...away].slice(-20))); } catch (e) { /* full */ }
    if (drive.size) say({ do: 'leave' }, { keepalive: true }).catch(() => {});
  });
  window.addEventListener('pageshow', (e) => { if (e.persisted) look(); });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') look(); });

  let timer = null, looking = false, late = false;       // late: an answer is in the account, and not here yet
  const here = () => state.runs.find((r) => r.chat === sync.chatId() && !r.mine);
  const soon = () => { clearTimeout(timer); timer = setTimeout(look, 600); };
  async function look() {
    clearTimeout(timer);
    if (looking) return;
    looking = true;
    const visible = document.visibilityState === 'visible';
    try {
      if (visible || drive.size || away.size) {
        const r = await say({ do: 'here', visible, chat: visible ? sync.chatId() : null, drives: [...drive] }, {}, true);
        if (r.ok) {
          state = await r.json();
          if (state.card && window.__reachLeak) window.__reachLeak(wait(4000), base);      // reach-leak.js looks for its cards only while a request runs
          await changed();
        }
      }
    } catch (e) { /* no connection: the next look */ }
    looking = false;
    clearTimeout(timer);
    timer = setTimeout(look, here() || late ? 3000 : state.runs.some((r) => r.by === 'server') ? 8000 : 18000);
  }

  const shown = new Set();            // chats whose panel was on the screen: their answer is to appear by itself
  let done = null;                    // the chat on the screen whose answer is here, but not on the page
  const old = (id) => away.has(id) || shown.has(id);
  async function changed() {
    const id = sync.chatId(), run = here(), e = state.ended[id];
    late = false;
    if (run) { shown.add(id); done = null; panel(run); if (run.by === 'server') sync.watch(); return; }
    unpanel();
    if (e && e.way === 'later') return;         // finished, but it couldn't be written into the chat yet: the server tries again
    if (!id || !old(id) || drive.has(id) || state.runs.some((r) => r.chat === id)) return;
    if (e && e.way === 'chat' && sync.lm(id) < e.lm) {
      await sync.take(id, e.lm);
      if (sync.lm(id) < e.lm) { late = true; return; }       // not yet: the page counts a reply for 10 s after its last request
    }
    if (done === id || sync.chatId() !== id) return;
    if (!e || e.way !== 'chat' && !away.has(id)) { shown.delete(id); return; }
    done = id;
    away.delete(id);        // the page now gets the account's version: after the reload this chat is no longer old
    sync.drop(id);          // loads the page again when nothing is typed and nothing else runs; otherwise a notice
  }

  // ---------- typed text outlives the page ----------
  const KEPT = 'reach.typed', QUEUED = 'reach.queued';
  const typed = () => sync.typedText();
  function stay() { try { const t = typed(); if (t) sessionStorage.setItem(KEPT, JSON.stringify({ chat: sync.chatId(), text: t })); else sessionStorage.removeItem(KEPT); } catch (e) { /* full */ } }
  function put(t) {
    const el = sync.messageBox();
    if (!el || typed()) return false;
    el.focus();
    if (el.tagName !== 'TEXTAREA') {
      const d = new DataTransfer(); d.setData('text/plain', t);
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true }));
      if (typed()) return true;
    }
    return document.execCommand('insertText', false, t);
  }
  // A message written while a reply runs waits in the page's memory only: it comes back into the box when the page went before it was sent.
  const queued = () => { try { return JSON.parse(localStorage.getItem(QUEUED) || '{}') || {}; } catch (e) { return {}; } };
  const keep = (q) => { try { localStorage.setItem(QUEUED, JSON.stringify(q)); } catch (e) { /* full */ } };
  function queue() { const t = typed(), chat = sync.chatId(); if (t && t.length < 200000 && drive.has(chat)) keep({ ...queued(), [chat]: { text: t, at: Date.now() } }); }
  function unqueue(chat, sent) {
    const q = queued(), bare = (x) => x.replace(/\\n|\s/g, '');
    if (q[chat] && bare(sent).includes(bare(JSON.stringify(q[chat].text).slice(1, -1)))) { delete q[chat]; keep(q); }
  }
  document.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && sync.messageBox() && sync.messageBox().contains(e.target)) queue(); }, true);
  document.addEventListener('click', (e) => { const b = e.target && e.target.closest && e.target.closest('form button[type="submit"]'); if (b) queue(); }, true);
  let tries = 0;
  const restore = setInterval(() => {
    if (++tries > 40) { clearInterval(restore); return; }
    if (!sync.messageBox()) return;
    clearInterval(restore);
    const chat = sync.chatId(), q = queued(), w = chat && q[chat];
    let k = null;
    try { k = JSON.parse(sessionStorage.getItem(KEPT) || 'null'); } catch (e) { /* none */ }
    if (k && k.chat === chat && put(k.text)) sessionStorage.removeItem(KEPT);
    if (w && (Date.now() - w.at > 86400000 || put(w.text))) { delete q[chat]; keep(q); }
  }, 500);

  // ---------- the panel ----------
  const css = document.createElement('style');
  css.textContent = `
  #reach-reply{position:fixed;left:50%;bottom:150px;transform:translateX(-50%);z-index:58;box-sizing:border-box;width:min(92vw,560px);padding:12px 14px;font-size:13px;line-height:1.45;
    color:#D1D1D6;background:#1C1C1E;border:1px solid #48484A;border-radius:12px;box-shadow:0 8px 28px #0009}
  body:has(#reach-depth) #reach-reply,body:has(#reach-wait) #reach-reply{bottom:auto;top:64px}
  #reach-reply b{color:#F5F5F7}
  #reach-reply .far{margin-top:6px;max-height:4.4em;overflow:hidden;white-space:pre-wrap;overflow-wrap:anywhere;color:#AEAEB2;display:flex;flex-direction:column;justify-content:flex-end}
  #reach-reply .why{margin-top:2px;font-size:12px;color:#AEAEB2}
  #reach-reply button{margin-top:8px;padding:7px 12px;font:inherit;color:#F5F5F7;background:#2C2C2E;border:1px solid #48484A;border-radius:9px;cursor:pointer}
  #reach-reply button:disabled{opacity:.5;cursor:default}
  @media (max-width:600px){#reach-reply{padding:10px 12px}#reach-reply button{width:100%;padding:10px 12px}}`;
  (document.head || document.documentElement).appendChild(css);
  const unpanel = () => { const el = document.getElementById('reach-reply'); if (el) el.remove(); };
  function panel(run) {
    let el = document.getElementById('reach-reply');
    if (!el || el.dataset.chat !== run.chat) {
      unpanel();
      el = document.createElement('div'); el.id = 'reach-reply'; el.dataset.chat = run.chat; el.setAttribute('role', 'status');
      el.innerHTML = '<b></b><div class="why"></div><div class="far"></div><button type="button">Stop and show what there is</button>';
      el.querySelector('button').onclick = () => halt(run.chat);
      document.body.appendChild(el);
    }
    const set = (q, t) => { const x = el.querySelector(q); if (x.textContent !== t) x.textContent = t; };
    set('b', run.by === 'server' ? 'This reply goes on in the background.' : 'This reply is being written in another window or on another device.');
    const doing = !run.now || run.now === 'writing' || run.now === 'between two steps' ? 'Writing.' : `Working: ${run.now}.`;
    set('.why', run.stopping ? 'Stopping.' : `${doing} It will appear here when it is finished.`);
    set('.far', run.far || '');
    el.querySelector('button').disabled = run.stopping;
  }
  async function halt(chat) {
    const b = document.querySelector('#reach-reply button');
    if (b) b.disabled = true;
    for (let i = 0; i < 3; i++) { try { if ((await say({ do: 'stop', chat, page: '' })).ok) break; } catch (e) { await wait(1500); } }
    soon();
  }
  window.addEventListener('hashchange', () => { done = null; unpanel(); soon(); });

  // ---------- for reach.js ----------
  window.__reachReplies = {
    // before something new is made in this chat: its reply "runs" without this page, or is "done" and this page shows the chat from before
    here(id) { return !id ? '' : here() ? 'runs' : done === id || old(id) && (state.ended[id] || {}).way === 'chat' ? 'done' : ''; },
    stop: halt,
    show: () => sync.reload(),          // typed text is kept (stay)
    // A question that closed its page before it was saved was written by the server, as text only and, in a new chat, without
    // what stands above it: the browser's version of both stays. True when data.messages was changed.
    merge(local, data) {
      const by = new Map(local.map((x) => [x.id, x])), all = data.messages || [];
      let changed = false;
      for (const t of all) {
        const m = by.get(t.id);
        if (m && m.role === 'user' && (m.extra || []).length && !(t.extra || []).length) { t.extra = m.extra; t.content = m.content; changed = true; }
      }
      const root = all.find((t) => t.type === 'root' && !by.has(t.id));
      const q = root && all.find((t) => t.role === 'user' && t.parent === root.id), m = q && by.get(q.id);
      if (m && (root.children || []).length === 1 && !all.some((t) => t !== q && by.has(t.id))) {
        const under = new Set([q.id]);
        for (let n = 0; n !== under.size;) { n = under.size; for (const x of local) if (under.has(x.parent)) under.add(x.id); }
        q.parent = m.parent; q.content = m.content;
        data.messages = [...local.filter((x) => !under.has(x.id)), ...all.filter((t) => t !== root)];
        changed = true;
      }
      return changed;
    },
  };
  if (document.body) soon(); else document.addEventListener('DOMContentLoaded', soon);
})();
