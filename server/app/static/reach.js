// Reach page add-on: account menu, chats saved to your account, blue model name.
// REACH-PAGE-HOOKS: ["Dexie", "LlamaUi", "LlamaUi.userOverrides", "Hello there", "/chat/", "chat/completions", "cm-content", "truncate", "font-medium", "currNode", "reasoningContent", "toolCalls", "/tools", "(`sandbox`,`allow-scripts`)", "`default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; worker-src blob:`", "e.BROWSER=`browser`", "BROWSER_RUN_JAVASCRIPT=`run_javascript`", "BROWSER_SEARCH_CHATS=`search_chats`", "}.disabledToolKeys`", "e?.disabledTools??"]
// (The gateway checks the chat page for each of these at start and every 6 hours; a missing one shows a banner.)
(() => {
  'use strict';
  const MODEL_NAMES = ['reach-research-code'];   // the model id the server uses; shown as MODEL_SHOWN
  const MODEL_SHOWN = 'Reach Research/Code';
  const HDR = { 'X-Reach': '1', 'Content-Type': 'application/json' };
  const CONFIG_KEYS = { config: 'LlamaUi.config', overrides: 'LlamaUi.userOverrides' };
  let user = null, db = null, state = null, busy = false, lastActivePush = 0, epoch = null, stopped = false;
  const tab = Math.random().toString(36).slice(2) + Date.now().toString(36);

  const api = async (path, opts = {}) => {
    const as = user ? { 'X-Reach-User': encodeURIComponent(user) } : {};      // this page's account: refused when someone else has signed in since
    const r = await fetch('/reach/api/' + path, { credentials: 'same-origin', ...opts, headers: { ...HDR, ...as, ...(opts.headers || {}) } })
      .catch((e) => { throw Object.assign(new Error('Reach can’t be reached (' + e.message + ')'), { away: true }); });
    if (r.status === 401) { location.href = '/reach/login'; throw new Error('signed out'); }
    if (r.status === 409) return { conflict: true, ...(await r.json()) };
    if (r.status === 304) return { unchanged: true };          // asked with the tag of what this page has
    if (!r.ok) throw new Error(path + ' ' + r.status);
    const out = await r.json(), tag = r.headers.get('ETag');
    if (tag && out && typeof out === 'object' && !Array.isArray(out)) Object.defineProperty(out, 'etag', { value: tag });
    return out;
  };
  const chatId = () => { const m = (location.pathname + location.hash).match(/\/chat\/([^/?#]+)/); return m ? decodeURIComponent(m[1]) : null; };

  // A reply goes on when the user opens another chat, so its calls carry the id of the chat it was started in, not of
  // the one on screen. All requests of one reply share one abort signal, which is how they are told apart.
  const runs = new WeakMap();        // signal -> chat id
  const signalOf = (input, init) => (init && init.signal) || (input instanceof Request ? input.signal : null);
  const chatOf = (signal) => {
    const known = signal && runs.get(signal);
    if (known) return known;
    const id = chatId();
    if (signal && id) runs.set(signal, id);
    return id;
  };
  // Is a reply being written in this chat? It is while one of its requests runs (to the model, to a tool of the server or of
  // the Reach App) and for 10 seconds after the last one, because the next step may follow. Every tab notes its own chats, for
  // the other tabs: until when, renewed every 30 seconds. 150 seconds, because a hidden tab gets its timers only once a minute.
  const REPLY = 'reach.replying.', REPLY_MS = 150000;
  const replies = new Map();         // chat -> { open: requests running now, timer }
  const noteReply = (chat, ms) => { try { localStorage.setItem(REPLY + chat + '.' + tab, String(Date.now() + ms)); } catch (e) { /* storage full: this tab still knows */ } };
  function replyStep(chat) {         // returns what to call when the request has ended
    const id = chat || 'new', r = replies.get(id) || { open: 0, timer: 0 };
    replies.set(id, r); r.open++; clearTimeout(r.timer); noteReply(id, REPLY_MS);
    window.__reachReplying = replies.size;          // reach-code.js tells the app, which doesn't update itself meanwhile
    let over = false;
    return () => {
      if (over) return;
      over = true;
      if (--r.open > 0) return;
      noteReply(id, 10000);
      r.timer = setTimeout(() => { replies.delete(id); localStorage.removeItem(REPLY + id + '.' + tab); window.__reachReplying = replies.size; }, 10000);
    };
  }
  setInterval(() => { for (const [id, r] of replies) if (r.open > 0) noteReply(id, REPLY_MS); }, 30000);
  window.addEventListener('pagehide', () => { for (const id of replies.keys()) localStorage.removeItem(REPLY + id + '.' + tab); });   // a reply ends with its page
  window.addEventListener('pageshow', () => { for (const [id, r] of replies) if (r.open > 0) noteReply(id, REPLY_MS); });
  // in this chat (every chat without an id), in this tab or another one
  function replying(id) {
    if (id ? replies.has(id) : replies.size) return true;
    let yes = false;
    for (const k of Object.keys(localStorage)) {
      if (!k.startsWith(REPLY)) continue;
      const left = Number(localStorage.getItem(k)) - Date.now();
      if (!(left > 0 && left <= REPLY_MS + 5000)) localStorage.removeItem(k);      // its tab crashed
      else if (!id || k.startsWith(REPLY + id + '.')) yes = true;
    }
    return yes;
  }
  // The Reach App's tools are called over one connection for all chats, without the reply's signal. So the calls each
  // reply asks for are noted here, and a call is matched to its chat by name and arguments. A note ends with its reply:
  // when the user stops it, or when the chat sends its next request.
  const asked = [];                  // { chat, signal, name, args }, oldest first
  const working = new Map();         // chat -> how many of its calls are running now
  const dropNotes = (is) => { for (let i = asked.length - 1; i >= 0; i--) if (is(asked[i], i)) asked.splice(i, 1); };
  const sameArgs = (a) => { try { return JSON.stringify(JSON.parse(a || '{}')); } catch (e) { return a || ''; } };
  async function noteCalls(response, chat, signal) {
    const tools = {};
    let unused = false;              // the page runs no calls of an answer that was cut off or ended with an error
    const rd = response.body.getReader(), dec = new TextDecoder();
    let rest = '';
    for (;;) {
      const { done, value } = await rd.read();
      const lines = (rest + (value ? dec.decode(value, { stream: true }) : '')).split('\n');
      rest = done ? '' : lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        if (/"error"|"finish_reason":\s*"length"/.test(line)) {
          try { const c = JSON.parse(line.slice(5)); if (c.error || c.choices[0].finish_reason === 'length') unused = true; } catch (e) { /* not a whole chunk */ }
        }
        if (!line.includes('"tool_calls"')) continue;
        try {
          const c = JSON.parse(line.slice(5)).choices[0];
          for (const t of ((c.delta && c.delta.tool_calls) || [])) {
            const o = tools[t.index || 0] = tools[t.index || 0] || { chat, signal, name: '', args: '' };
            if (t.function) { o.name += t.function.name || ''; o.args += t.function.arguments || ''; }
          }
          if (c.finish_reason) break;
        } catch (e) { /* not a chunk with a call */ }
      }
      if (done) break;
    }
    if (unused || (signal && signal.aborted)) return;
    for (const o of Object.values(tools)) asked.push({ ...o, args: sameArgs(o.args) });
    while (asked.length > 200) asked.shift();
  }
  // The calls of one reply run one after the other, in the order it asked for them. So a chat whose call is running isn't
  // making another one, a chat's first open note is the likeliest, and the notes before a call that runs were never made.
  // Two chats can wait for the user's OK to the same call: the one just clicked in, on screen, is the one that goes on.
  let clicked = { chat: null, at: 0 };
  document.addEventListener('click', () => { clicked = { chat: chatId(), at: Date.now() }; }, true);
  function takeNote(name, args, chat) {
    dropNotes((a) => a.signal && a.signal.aborted);
    const fits = (a) => a.name === name && a.args === args && (!chat || a.chat === chat);
    const free = (a) => chat || !working.get(a.chat), first = (a) => asked.find((b) => b.chat === a.chat) === a;
    const here = (a) => a.chat === clicked.chat && Date.now() - clicked.at < 1500;
    const note = asked.find((a) => fits(a) && free(a) && here(a)) || asked.find((a) => fits(a) && free(a) && first(a)) || asked.find((a) => fits(a) && free(a)) || asked.find(fits);
    if (!note) return null;
    const at = asked.indexOf(note);
    dropNotes((a, i) => a.chat === note.chat && i <= at);
    return note.chat;
  }
  async function labelled(init, send) {
    let m;
    try { m = JSON.parse(init.body); } catch (e) { return send(init); }
    if (!m || m.method !== 'tools/call' || !m.params) return send(init);
    const args = sameArgs(JSON.stringify(m.params.arguments));
    let chat = null;
    for (let n = 0; n < 20 && !chat; n++) {   // the note is made from a copy of the answer, which can end a moment later
      await new Promise((r) => setTimeout(r, 25));
      chat = takeNote(m.params.name, args);
    }
    chat = chat || chatId();
    if (chat) m.params._meta = { ...(m.params._meta || {}), 'reach/chat': chat };
    working.set(chat, (working.get(chat) || 0) + 1);
    const over = replyStep(chat);
    try { return await send({ ...init, body: JSON.stringify(m) }); }
    finally { over(); working.set(chat, working.get(chat) - 1); if (!working.get(chat)) working.delete(chat); }
  }

  async function ended(r) { const rd = r.body.getReader(); while (!(await rd.read()).done) { /* only its end counts */ } }

  // ---------- a deep search outlives this page (quality/CASES-1.9.0-deep.md) ----------
  // Its question is saved once before its first web call, and its calls carry the question's id. A call that the depth API
  // knows as this question's deep search doesn't break with the network: the page asks the server until the run has ended.
  // If the server wrote the answer into the chat meanwhile, the waiting reply is dropped. Any other call fails as before.
  const WEB_TOOLS = /^(web_search|web_quick_research|web_detailed_research|web_generate_report|archive_search|archive_fulltext|archive_item|reddit_search|reddit_thread|sources_search|sources_captures|page_fetch|pdf_read|image_view|browser_browser_navigate|browser_browser_reverse_image_search)$/;
  const deepChats = new Set();      // chats with a deep search at work (sync/manifest, the depth API): a new message there would end it
  const questions = new Map();      // chat -> id of the question its last model request asked, when that is sure
  const savedFor = new Map();       // chat -> the question whose forced save was made: once per question
  let unloading = false;            // a reload or a closing tab aborts requests too: that is no Stop
  window.addEventListener('beforeunload', () => { unloading = true; setTimeout(() => { unloading = false; }, 3000); });
  window.addEventListener('pagehide', () => { unloading = true; });
  window.addEventListener('pageshow', () => { unloading = false; });
  // Opening another chat aborts the running reply as well: only a click on the chat page's Stop stops a deep search.
  let stopClicked = 0;
  document.addEventListener('click', (e) => {
    const b = e.target && e.target.closest && e.target.closest('button');
    if (b && b.closest('form') && /^stop$/i.test((b.getAttribute('aria-label') || b.innerText || '').trim())) stopClicked = Date.now();
  }, true);
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const depthUrl = (chat, more) => '/reach/api/depth?chat=' + encodeURIComponent(chat) + (more || '');
  const depthPost = (chat, body) => origFetch(depthUrl(chat), { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-Reach': '1' }, body: JSON.stringify(body) });
  // the chat's message box: a code editor (CodeMirror) in llama.cpp b13171, a textarea in older builds; its text without the placeholder
  const messageBox = () => document.querySelector('.cm-content, textarea');
  function typedText() {
    const b = messageBox();
    if (!b) return '';
    if (b instanceof HTMLTextAreaElement) return b.value.trim();
    return [...b.querySelectorAll('.cm-line')].map((l) => [...l.childNodes].filter((n) => !(n.classList && n.classList.contains('cm-placeholder'))).map((n) => n.textContent).join('')).join('\n').trim();
  }
  // a file added to the message not yet sent (b13171: [data-attachment] in the form of the message box; looked at in the real page)
  function hasAttachment() { const b = messageBox(), f = b && b.closest('form'); return !!(f && f.querySelector('[data-attachment]')); }
  // all words of a, in their order, in b: b may have more (marks after links, the sources' list), never fewer
  const words = (x) => String(x || '').replace(/\]\([^)\s]*\)/g, ' ').replace(/(?:·\s*)?\(?(?:not opened|unchecked address)\)?/g, ' ').split(/\s+/).map((w) => w.replace(/[^\p{L}\p{N}]+/gu, '').toLowerCase()).filter(Boolean);
  function within(a, b) {
    const want = words(a);
    let i = 0;
    for (const w of words(b)) if (i < want.length && (w === want[i] || i === want.length - 1 && w.startsWith(want[i]))) i++;      // the last word may have been cut off
    return want.length > 0 && i === want.length;
  }
  // the id of the user message that this model request asks: only when its text is that of the request's last user message
  // (the chat page may send before it has moved to the new message)
  async function questionOf(chat, body) {
    try {
      if (!db || !chat) return null;
      const c = await T('conversations').get(chat);
      const byId = new Map((await msgsOf(chat)).map((m) => [m.id, m]));
      let q = null;
      for (let m = byId.get(c && c.currNode); m && !q; m = byId.get(m.parent)) if (m.role === 'user') q = m;
      const text = (x) => (typeof x === 'string' ? x : Array.isArray(x) ? x.map((p) => (p && p.text) || '').join(' ') : '').replace(/\s+/g, ' ').trim();
      const users = (JSON.parse(body).messages || []).filter((m) => m.role === 'user'), last = users[users.length - 1];
      return q && last && text(q.content) && text(last.content).includes(text(q.content)) ? q.id : null;
    } catch (e) { return null; }
  }
  async function stopDeep(chat) {
    if (unloading || Date.now() - stopClicked > 1500) return;       // not the Stop button: another chat was opened, or the page goes
    deepChats.delete(chat);
    // any answer ends it ("ok": false is no deep search there, e.g. a quick one); only the network is tried again
    for (let i = 0; i < 3; i++) { try { await depthPost(chat, { stop: true, why: 'chat' }); return; } catch (e) { /* the network: try again */ } await wait(2000); }
  }
  // The answer is in the chat already: this page's waiting reply goes, and the page shows the account's version. By itself only
  // when nothing would be lost: no typed text, no other reply, no attachment, no question card. True: the page loads anew.
  function dropReply(chat, said) {
    deepChats.delete(chat);
    try { sessionStorage.setItem('reach.dropped', JSON.stringify([...new Set([...JSON.parse(sessionStorage.getItem('reach.dropped') || '[]'), chat])].slice(-20))); } catch (e) { /* the copy check then decides */ }
    const others = [...replies.keys()].some((k) => k !== chat);
    const held = document.querySelector('#reach-leak .card, #reach-leak button, .rc-card:not(.info), #reach-depth[data-kind="ask"]');
    if (!typedText() && !others && !held && !hasAttachment() && !unloading) { sessionStorage.setItem('reach.reopen', chat); stopped = true; location.reload(); return true; }
    notice(said || 'A deep search finished while this page was away. Its answer is in your account; refresh to see it.');
    return false;
  }
  const replyGone = (chat) => { if (dropReply(chat)) return new Promise(() => {}); throw new DOMException('The answer is in the chat already.', 'AbortError'); };
  async function depthNow(chat) {
    const r = await origFetch(depthUrl(chat, '&asking=1'), { credentials: 'same-origin' });
    if (!r.ok) throw new Error('depth ' + r.status);
    return r.json();
  }
  // After the call broke: only a call that the depth API names as this question's deep search waits for its end. Right after
  // the network broke the server often can't be asked either: then the page asks again, as long as it takes when this chat
  // was known to have a search at work, else for up to 30 minutes (see below). The first answer decides.
  async function resumeDeep(chat, q, signal, err) {
    if (!q) throw err;
    // without the network it waits as long as a deep search can run (30 minutes): the page may not know yet that the call
    // began one (its first progress check comes up to a second later), and giving up would leave a "Failed to fetch"
    // step in the chat, beside the answer that Reach writes there
    const had = deepChats.has(chat), until = Date.now() + 30 * 60000;
    let s = null;
    for (;;) {
      if (signal && signal.aborted) throw new DOMException('The user aborted a request.', 'AbortError');
      try { s = await depthNow(chat); break; } catch (e) { if (!had && Date.now() > until) throw err; }
      await wait(3000);
    }
    if (!s.run && had) return replyGone(chat);      // Reach restarted: it writes what the search had into the chat
    if (!s.run || s.question !== q) throw err;
    const run = s.run;
    deepChats.add(chat);
    for (;;) {
      if (signal && signal.aborted) throw new DOMException('The user aborted a request.', 'AbortError');
      if (s) {
        // written into the chat; or Reach restarted, and writes what it had into the chat; or a new question took its place
        if (!s.run || s.run !== run || s.delivered === 'chat') return replyGone(chat);
        if (s.ended) {
          try {
            const r = await origFetch(depthUrl(chat, '&result=1'), { credentials: 'same-origin' });
            if (r.ok) { const x = await r.json(); if (x.delivered === 'chat') return replyGone(chat); if (x.result != null) return JSON.stringify({ plain_text_response: x.result }); }
          } catch (e) { /* again */ }
        }
      }
      await wait(3000);
      try { s = await depthNow(chat); } catch (e) { s = null; }       // no network, or not ok (401, 502): ask again
    }
  }
  function lasting(p, chat, q, signal) {
    const out = (text) => new Response(text, { status: 200, headers: { 'Content-Type': 'application/json; charset=utf-8' } });
    return p.then((r) => {
      if (!r.ok || !r.body) return r;
      const rd = r.body.getReader();
      return new Response(new ReadableStream({ async start(c) {
        const parts = [];
        try { for (;;) { const { done, value } = await rd.read(); if (done) break; parts.push(value); } } catch (e) {
          if (signal && signal.aborted) { c.error(e); return; }
          try { c.enqueue(new TextEncoder().encode(await resumeDeep(chat, q, signal, e))); c.close(); } catch (e2) { c.error(e2); }
          return;
        }
        for (const x of parts) c.enqueue(x);
        c.close();
      } }), { status: r.status, statusText: r.statusText, headers: r.headers });
    }, async (e) => { if (signal && signal.aborted) throw e; return out(await resumeDeep(chat, q, signal, e)); });
  }

  // Every tool call carries its chat's id, so each chat uses its own notebook.
  // The chat page's framework assigns its own window.fetch after this script runs. So the wrapper stays on
  // top: whatever is assigned later becomes the inner fetch that the wrapper calls.
  const firstMessage = (body) => { try { return JSON.parse(body).messages.filter((m) => m.role === 'user').length === 1; } catch (e) { return false; } };
  const origFetch = window.fetch.bind(window);
  let innerFetch = origFetch, inInner = false;
  const reachFetch = (input, init) => {
    let isModel = false, isMemTool = false, isTool = false, chat = null, webTool = false, toolChat = null, toolQ = null, before = null;
    try {
      // the page uses relative addresses such as ./v1/chat/completions: compare plain paths
      const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : (input && input.url) || '';
      const url = new URL(raw, location.href).pathname;
      const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      if (method === 'POST' && /(^|\/)tools(\?|$)/.test(url)) {
        const b = init && init.body;
        isTool = true;
        isMemTool = typeof b === 'string' && b.includes('"memory_');
      }
      const signal = signalOf(input, init);
      if (isTool && asked.length && init && typeof init.body === 'string') {
        // a call to the server's own tools: its note, and those of the calls before it that were never made, are done
        try { const b = JSON.parse(init.body); takeNote(b.tool, sameArgs(JSON.stringify(b.params)), chatOf(signal)); } catch (e) { /* no note */ }
      }
      if (method === 'POST' && /(^|\/)tools(\?|$)/.test(url) && chatOf(signal)) {
        const headers = new Headers((init && init.headers) || (input && input.headers) || {});
        if (!headers.has('X-Conversation-Id')) {
          headers.set('X-Conversation-Id', chatOf(signal));
          init = { ...(init || {}), headers };
        }
        try { webTool = WEB_TOOLS.test(JSON.parse(init.body).tool); } catch (e) { /* not one */ }
        if (webTool) {
          const c0 = toolChat = chatOf(signal);
          toolQ = questions.get(c0) || null;
          if (toolQ) { const h = new Headers(init.headers); h.set('X-Reach-Question', toolQ); init = { ...init, headers: h }; }
          // Stop on a web call: the server stops this chat's deep search, if there is one. Not only when this page already knows
          // of it: a Stop that comes before its first progress check (up to a second) must stop it too (seen in the real page).
          if (signal) signal.addEventListener('abort', () => stopDeep(c0), { once: true });
        }
      }
      isModel = method === 'POST' && /^\/?(v1\/)?(chat\/completions|completions?)(\?|$)/.test(url);
      chat = isModel ? chatOf(signal) : null;
      if (chat) {
        dropNotes((a) => a.chat === chat);   // what this chat's last reply didn't run, it won't run any more
        // the gateway adds this chat's project and the account's memory to the instructions
        const headers = new Headers((init && init.headers) || (input && input.headers) || {});
        if (!headers.has('X-Conversation-Id')) headers.set('X-Conversation-Id', chat);
        // what was chosen for a new chat belongs to the first message of one, not to whichever chat writes next
        const pending = sessionStorage.getItem('reach.pendingProject'), imported = sessionStorage.getItem('reach.pendingImport');
        const first = (pending || imported) && firstMessage(init && init.body);
        if (pending && first) { headers.set('X-Reach-Project', pending); sessionStorage.removeItem('reach.pendingProject'); setTimeout(showProject, 1500); }
        // a notebook file dropped into this new chat before its first message: the gateway imports it now
        if (imported && first) { headers.set('X-Reach-Import', '1'); sessionStorage.removeItem('reach.pendingImport'); }
        const c1 = chat, b1 = init && init.body;
        before = questionOf(c1, b1).then((q) => {
          if (q) questions.set(c1, q); else questions.delete(c1);
          // the question is saved once, alongside its first model request: long before a web call can begin a deep search, so
          // that it is in the account if the page goes. Not before the web call: a save that lands just before it begins makes
          // the chat page (b13171) close that call about 0.2 s later (seen in the real page, three times out of three).
          const key = q || '?' + c1;
          if (savedFor.get(c1) !== key) { savedFor.set(c1, key); setTimeout(() => inTurn(push, true).catch(() => {}), 0); }
          const h = new Headers(headers);
          if (q) h.set('X-Reach-Question', q);
          return { ...init, headers: h };
        });
        // which of an add-on's tools are always sent, and what brings the others: the gateway picks them
        const offers = (window.__REACH_CODE || {}).addons;
        if (offers && offers.length) headers.set('X-Reach-Addons', JSON.stringify(offers).replace(/[^\x20-\x7e]/g, ''));
        // other Reach add-ons add their own headers to model requests here
        for (const h of (window.__reachModelHooks || [])) { try { h(headers, chat); } catch (e) { console.warn('[reach]', e); } }
        init = { ...(init || {}), headers };
      }
    } catch (e) { console.warn('[reach]', e); }
    let p;
    if (inInner) return origFetch(input, init);   // the inner fetch called back into this one: go straight out
    const inner = (i) => { inInner = true; try { return innerFetch(input, i); } finally { inInner = false; } };
    const RC = window.__REACH_CODE;
    if (RC && init && typeof init.body === 'string' && init.body.includes('"tools/call"') && String(input && (input.href || input.url) || input) === 'http://127.0.0.1:' + RC.port + '/mcp') return labelled(init, inner);
    const sig = signalOf(input, init);
    p = before ? before.then((i) => inner(i)) : inner(init);
    if (webTool && toolChat) p = lasting(p, toolChat, toolQ, sig);
    if (isModel && chat) p.then((r) => {      // the answer of a deep search: once it is read to its end, the page says so and saves it
      if (!r || !r.headers) return;
      if (r.headers.get('X-Reach-Deep-Written')) { dropReply(chat); return; }      // written into the chat already
      const run = r.headers.get('X-Reach-Deep-Answer');
      if (!run || !r.body) return;
      ended(r.clone()).then(async () => {
        if (sig && sig.aborted) return;
        deepChats.delete(chat);
        for (let i = 0; i < 3; i++) {
          try {
            const x = await depthPost(chat, { took: run });
            if (x.ok) { if ((await x.json()).delivered === 'chat') { dropReply(chat); return; } break; }
          } catch (e) { /* again */ }
          await wait(1500);
        }
        saveWritten(chat);          // the page saves the answer to the account itself
      }, () => {});
    }, () => {});
    if (RC && chat) p.then((r) => { if (r.ok && r.body) return noteCalls(r.clone(), chat, signalOf(input, init)); }).catch(() => {});
    // p is there when the answer begins; this, when it has ended
    const whole = isTool || isModel ? p.then((r) => (r.body ? ended(r.clone()) : null)).catch(() => {}) : null;
    // a reply's calls can be stopped; the chat page's own look at the server when it opens can't, and is no reply
    if (whole && (isModel || signalOf(input, init))) whole.then(replyStep(chat || chatOf(signalOf(input, init))));
    if (isTool || isModel) {
      if (window.__reachLeak) window.__reachLeak(whole, origFetch);     // reach-leak.js: the question before private text goes out. A deep search begins its answer at once and asks much later
      depthCalls++; watchDepth();
      p.then(() => {}, () => {}).then(() => { depthCalls--; });
    }
    if (isModel) {
      modelCalls++; watchWaiting();
      const check = () => { if (window.__reachCheckMemory) window.__reachCheckMemory(); };
      p.then(() => {}, () => {}).then(() => { modelCalls--; setTimeout(check, 1500); });
      whole.then(() => setTimeout(check, 1200));      // the gateway looks an answer over when it has ended
    }
    if (isMemTool) p.then(() => {}, () => {}).then(() => setTimeout(() => { if (window.__reachCheckMemory) window.__reachCheckMemory(); }, 800));
    return p;
  };
  try {
    Object.defineProperty(window, 'fetch', { configurable: true, enumerable: true,
      get: () => reachFetch,
      set: (f) => { if (typeof f === 'function' && f !== reachFetch) innerFetch = f; } });
  } catch (e) { window.fetch = reachFetch; }

  // ---------- quick or deep: the buttons when a question first needs the web, then what the search is doing ----------
  let depthCalls = 0, depthTimer = null, depthIdle = 0;
  function watchDepth() { depthIdle = 0; if (!depthTimer) depthTimer = setTimeout(checkDepth, 400); }
  async function checkDepth() {
    const chat = chatId();
    let s = {};
    try {
      const r = chat ? await origFetch('/reach/api/depth?chat=' + encodeURIComponent(chat), { credentials: 'same-origin' }) : null;
      s = r && r.ok ? await r.json() : {};
      if (r && r.ok && !(s.work && s.work.running)) deepChats.delete(chat);
    } catch (e) {}
    depthIdle = depthCalls > 0 || s.busy ? 0 : depthIdle + 1;
    const on = depthIdle < 5;       // between two steps there is a short moment without a request
    showDepth(on && chat === chatId() ? s : {}, chat);
    depthTimer = on ? setTimeout(checkDepth, s.ask || s.depth ? 700 : 1200) : null;
  }
  function showDepth(s, chat) {
    let el = document.getElementById('reach-depth');
    const kind = s.ask ? 'ask' : s.depth ? 'show' : '';
    if (!kind) { if (el) el.remove(); return; }
    if (!el || el.dataset.kind !== kind || el.dataset.chat !== chat) {
      if (el) el.remove();
      el = document.createElement('div'); el.id = 'reach-depth'; el.dataset.kind = kind; el.dataset.chat = chat; el.setAttribute('role', 'status');
      if (kind === 'ask') {
        el.innerHTML = `<div>This needs a web search. How far should it go?</div>
          <div class="row"><button data-d="quick"><b>Quick</b><small>a few sources, a minute or two</small></button>
          <button data-d="deep"${s.deep_minutes ? ' title="It goes on when you close the page: the answer then appears in this chat."' : ''}><b>Deep</b><small>${s.deep_minutes ? `a plan, many sources, every claim checked: up to ${s.deep_minutes} minutes` : 'many sources, several minutes'}</small></button></div>
          <label><input type="checkbox"> Always do this (change it on the Account page)</label>`;
        el.querySelectorAll('button').forEach((b) => { b.onclick = async () => {
          el.querySelectorAll('button').forEach((x) => { x.disabled = true; });
          try {
            await origFetch('/reach/api/depth?chat=' + encodeURIComponent(chat), { method: 'POST', credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json', 'X-Reach': '1' }, body: JSON.stringify({ depth: b.dataset.d, remember: el.querySelector('input').checked }) });
            el.remove();
          } catch (e) { el.querySelectorAll('button').forEach((x) => { x.disabled = false; }); }
        }; });
      } else el.innerHTML = '<ol class="plan" hidden></ol><div class="now"></div><div class="why"></div>';
      document.body.appendChild(el);
    }
    if (kind !== 'show') return;
    const m = Math.floor(s.seconds / 60), time = m ? `${m} min ${s.seconds % 60} s` : `${s.seconds} s`;
    const quick = s.depth === 'quick', n = (x, one) => `${x} ${one}${x === 1 ? '' : one === 'search' ? 'es' : 's'}`;
    el.querySelector('div.now').textContent = `${quick ? 'Quick' : 'Deep'} search: ${s.now || 'reading what it found'}`;
    if (s.work) { showPlan(el, s.work, chat); el.querySelector('.why').textContent = `${n(s.searches, 'search')}, ${n(s.pages, 'page')}, ${time} of at most ${s.work.minutes} min. ${n(s.work.passed, 'claim')} confirmed, ${s.work.dropped} dropped. ${s.work.running ? 'You can close this page: the answer will appear in this chat.' : ''}`;
      if (s.work.running) deepChats.add(chat); else deepChats.delete(chat);
      return; }
    el.querySelector('.why').textContent = quick
      ? `${s.searches} of at most ${s.max_searches} searches, ${s.pages} of ${s.max_pages} pages, ${time}`
      : `${n(s.searches, 'search')}, ${n(s.pages, 'page')}, ${time}. Deep search checks many free public sources, and each one asks automated tools to go slowly. This can take several minutes; Reach is working, not stuck.`;
  }

  function showPlan(el, work, chat) {
    const list = el.querySelector('.plan'), now = JSON.stringify(work.steps);
    if (el.dataset.plan !== now) {
      el.dataset.plan = now; list.hidden = false; list.textContent = '';
      for (const s of work.steps) {
        const li = document.createElement('li'); li.className = s.state; li.textContent = s.text;
        if (s.state === 'done') li.setAttribute('aria-label', s.text + ' (done)');
        if (s.state === 'now') li.setAttribute('aria-current', 'step');
        list.appendChild(li);
      }
      const at = list.querySelector('.now'); if (at) list.scrollTop = at.offsetTop - list.offsetTop - 20;
    }
    let stop = el.querySelector('button.stop');
    if (!stop) {
      stop = document.createElement('button'); stop.className = 'stop'; stop.textContent = 'Stop and show what was found';
      stop.onclick = async () => {
        stop.disabled = true;
        try {
          await origFetch('/reach/api/depth?chat=' + encodeURIComponent(chat), { method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-Reach': '1' }, body: JSON.stringify({ stop: true }) });
        } catch (e) { stop.disabled = false; }
      };
      el.appendChild(stop);
    }
    stop.hidden = !work.running;
  }

  // ---------- the credit Poly Haven asks for, under every answer that used its assets ----------
  const creditSeen = new WeakMap();     // message -> the length of its text when it was last looked at
  setInterval(() => {
    document.querySelectorAll('.chat-message').forEach((m) => {
      const long = m.textContent.length;
      if (creditSeen.get(m) === long) return;
      creditSeen.set(m, long);
      if (m.querySelector('.reach-credit, .markdown-system-content, .chat-message-user') || !/\bassets_(search|files)\b|polyhaven\.(com|org)/.test(m.textContent)) return;
      const c = document.createElement('div'); c.className = 'reach-credit';
      c.innerHTML = '<a href="https://polyhaven.com" target="_blank" rel="noopener noreferrer">Powered by Poly Haven</a>';
      m.appendChild(c);
    });
  }, 2000);

  // ---------- "waiting for the model" (it answers one request at a time) ----------
  let modelCalls = 0, waitTimer = null, waiting = false;
  function watchWaiting() {
    if (!waitTimer) waitTimer = setTimeout(checkWaiting, 1200);
  }
  async function checkWaiting() {
    waitTimer = null;
    try {
      const r = await origFetch('/reach/api/busy?client=chat', { credentials: 'same-origin' });
      const b = r.ok ? await r.json() : {};
      waiting = !!b.waiting;
      showWaiting(waiting ? b : null);
    } catch (e) { waiting = false; showWaiting(null); }
    if (modelCalls > 0 || waiting) waitTimer = setTimeout(checkWaiting, 2500); else showWaiting(null);
  }
  function showWaiting(b) {
    let el = document.getElementById('reach-wait');
    if (!b) { if (el) el.remove(); return; }
    if (!el) { el = document.createElement('div'); el.id = 'reach-wait'; el.setAttribute('role', 'status'); document.body.appendChild(el); }
    const who = String(b.using || 'another request').replace(/[<>&"]/g, '');
    const more = b.ahead > 1 ? ` (${b.ahead} requests ahead)` : '';
    el.innerHTML = `<span class="dot"></span>Waiting for the model: <b>${who}</b> ${b.reply_chat ? 'still goes on and ' : ''}is using it${more}. Your message starts as soon as it finishes.` +
      (b.deep_chat ? ' <button class="reach-deep-stop">Stop that search and show what it found</button>' : '') +
      (b.reply_chat ? ' <button class="reach-deep-stop">Stop that reply and keep what there is</button>' : '');
    const ds = el.querySelector('.reach-deep-stop');
    if (ds) ds.onclick = () => { ds.disabled = true; if (b.reply_chat) { window.__reachReplies.stop(b.reply_chat); return; } depthPost(b.deep_chat, { stop: true, why: 'user' }).catch(() => { ds.disabled = false; }); };
  }
  const stateKey = () => 'reach.sync.' + user;
  const saveState = () => localStorage.setItem(stateKey(), JSON.stringify(state));
  const hash = (s) => { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return s.length + ':' + h; };

  // ---------- menu ----------
  function menu() {
    if (document.getElementById('reach-menu')) return;
    const box = document.createElement('div');
    box.id = 'reach-menu';
    box.innerHTML = `<button id="reach-menu-btn" title="Reach menu">${user ? user.replace(/[<>&"]/g, '') : 'Reach'} ▾</button>
      <div id="reach-menu-list" hidden>
        <a href="#" id="reach-proj-link">Project: none</a>
        <a id="reach-nb-link" target="_blank">This chat's notebook</a>
        <a href="#" id="reach-export-link">Save this chat as Word or PDF</a>
        <a href="/reach/projects" target="_blank">Projects</a>
        <a href="/reach/pages" target="_blank">Live pages</a>
        <a href="/reach/notebooks" target="_blank">All notebooks</a>
        <a href="/reach/jobs" target="_blank">Research jobs</a>
        <a href="/reach/schedules" target="_blank">Scheduled tasks</a>
        <a href="/reach/account" target="_blank">Account</a>
        <a href="#" id="reach-wrong">Something went wrong</a>
        <a href="#" id="reach-signout">Sign out</a>
        <div id="reach-sync-status"></div>
      </div>`;
    document.body.appendChild(box);
    const list = box.querySelector('#reach-menu-list');
    box.querySelector('#reach-menu-btn').onclick = () => {
      const id = chatId();
      const nb = box.querySelector('#reach-nb-link');
      if (id) { nb.href = '/reach/notebook/' + encodeURIComponent(id); nb.style.display = ''; } else nb.style.display = 'none';
      list.hidden = !list.hidden;
      box.querySelector('#reach-export-link').style.display = id && window.__reachExport ? '' : 'none';
      if (!list.hidden) showProject();
    };
    box.querySelector('#reach-proj-link').onclick = (e) => { e.preventDefault(); list.hidden = true; pickProject(); };
    box.querySelector('#reach-export-link').onclick = (e) => { e.preventDefault(); list.hidden = true; window.__reachExport(); };   // reach-export.js
    document.addEventListener('click', (e) => { if (!box.contains(e.target)) list.hidden = true; });
    box.querySelector('#reach-wrong').onclick = (e) => { e.preventDefault(); list.hidden = true; reportProblem(); };
    box.querySelector('#reach-signout').onclick = async (e) => { e.preventDefault(); await signOut(); };
  }
  const reportProblem = () => { if (window.__reachReport) window.__reachReport(() => inTurn(push, true)); };      // with the chat's newest messages
  window.__reachReportProblem = reportProblem;      // the Reach App's panel has the button too
  const status = (t) => { const s = document.getElementById('reach-sync-status'); if (s) s.textContent = t; };

  const onlyDeep = () => replies.size > 0 && [...replies.keys()].every((c) => deepChats.has(c));
  const mayReload = () => !replying() || onlyDeep() || confirm('A reply is still being written. It goes on while the page loads again; a step that needs the Reach App or your OK ends it. Go on?');

  function notice(text) {
    if (document.getElementById('reach-notice')) return;
    const n = document.createElement('div');
    n.id = 'reach-notice';
    n.innerHTML = `${text} <button>Refresh</button>`;
    n.querySelector('button').onclick = () => { if (mayReload()) location.reload(); };
    document.body.appendChild(n);
  }

  // Saving has failed three times in a row: that must be seen, not only a line in the closed menu.
  let failed = 0;
  function saving(error) {
    failed = error ? failed + 1 : 0;
    const old = document.getElementById('reach-unsaved');
    if (failed < 3) { if (old && !failed) old.remove(); return; }
    const n = old || document.createElement('div');
    n.id = 'reach-unsaved'; n.setAttribute('role', 'alert');
    n.textContent = 'Your chats aren’t being saved to your account: ' + error;
    if (!old && document.body) document.body.appendChild(n);
  }

  // ---------- managed settings (set by Reach updates; nothing on this device can override them) ----------
  const MANAGED = window.REACH_MANAGED || {};
  // Reach App 2 (the app window) adds its own tool server for this PC. That entry belongs to this device only: it is
  // never saved to the account, it is put back after the account's settings are loaded, and a browser without the
  // app drops any copy left behind.
  const RC_ID = 'reach-code-pc';
  const appServers = (c) => {
    let list = [];
    try { list = JSON.parse(c.mcpServers || '[]'); } catch (e) {}
    if (!Array.isArray(list)) list = [];
    list = list.filter((s) => s && s.id !== RC_ID);
    const RC = window.__REACH_CODE;
    return { list, RC: RC && RC.origin === location.origin ? RC : null };
  };
  const stripApp = (c) => { if (c.mcpServers === undefined) return c; c.mcpServers = JSON.stringify(appServers(c).list); return c; };
  const addApp = (c) => {
    const { list, RC } = appServers(c);
    if (RC) list.push({ id: RC_ID, name: RC_ID, displayName: 'Reach App (this PC)', url: 'http://127.0.0.1:' + RC.port + '/mcp',
                        enabled: true, useProxy: false, headers: JSON.stringify({ 'X-Reach-Code-Secret': RC.secret }) });   // the page reads headers as JSON text
    if (RC || c.mcpServers !== undefined) c.mcpServers = JSON.stringify(list);
    return c;
  };
  const withManaged = (text) => {
    try { const c = keepDevice(addApp(JSON.parse(text || '{}'))); for (const k in MANAGED) c[k] = MANAGED[k]; return JSON.stringify(c); } catch (e) { return text; }
  };
  const withoutManaged = (text) => {
    try { const c = dropDevice(stripApp(JSON.parse(text || '{}'))); for (const k in MANAGED) delete c[k]; return JSON.stringify(c); } catch (e) { return text; }
  };
  // Settings of this device, not of the account: never saved to the account and never taken from it. The chat page turns
  // "Send on Enter" off on its own when it is first opened as narrow as a phone; synced, that switched it off on the PC too.
  // A microphone's choices belong to the device it is plugged into.
  const DEVICE_KEYS = ['sendOnEnter', 'voiceMicrophone', 'voiceAutoGain', 'voiceBoost', 'voiceEchoCancellation', 'voiceNoiseSuppression'];
  const localConfig = () => { try { const c = JSON.parse(localStorage.getItem('LlamaUi.config') || '{}'); return c && typeof c === 'object' ? c : {}; } catch (e) { return {}; } };
  const keepDevice = (c) => { const here = localConfig(); for (const k of DEVICE_KEYS) { if (k in here) c[k] = here[k]; else delete c[k]; } return c; };
  const dropDevice = (c) => { for (const k of DEVICE_KEYS) delete c[k]; return c; };
  const overridesOut = (text) => { try { const a = JSON.parse(text); return Array.isArray(a) ? JSON.stringify(a.filter((k) => !DEVICE_KEYS.includes(k))) : text; } catch (e) { return text; } };
  const overridesIn = (a) => {      // the account's list, with this device's own entries for its own settings
    let here = [];
    try { here = JSON.parse(localStorage.getItem(CONFIG_KEYS.overrides) || '[]'); } catch (e) {}
    return [...a.filter((k) => !DEVICE_KEYS.includes(k)), ...(Array.isArray(here) ? here.filter((k) => DEVICE_KEYS.includes(k)) : [])];
  };
  // Once per browser: a value that came from another device before this fix is let go, so the page's own default for
  // this device applies again (before the page reads its settings: this script runs first)
  if (!localStorage.getItem('reach.deviceKeys')) {
    try { const raw = localStorage.getItem('LlamaUi.config'); if (raw) localStorage.setItem('LlamaUi.config', JSON.stringify(dropDevice(localConfig()))); } catch (e) {}
    try { localStorage.setItem('reach.deviceKeys', '1'); } catch (e) {}
  }
  // outside the app, a left-over entry (a browser profile copied from the app) is removed at once
  if (!window.__REACH_CODE) {
    try {
      const raw = localStorage.getItem('LlamaUi.config');
      if (raw && raw.indexOf(RC_ID) >= 0) localStorage.setItem('LlamaUi.config', JSON.stringify(stripApp(JSON.parse(raw))));
    } catch (e) {}
  }
  function lockSettings() {
    for (const key of Object.keys(MANAGED)) {
      const el = document.getElementById(key);
      if (!el || el.dataset.reachLocked) continue;
      el.dataset.reachLocked = '1';
      el.classList.add('reach-managed');
      if ('readOnly' in el && el.tagName !== 'BUTTON') el.readOnly = true;
      if (el.tagName === 'BUTTON' || el.tagName === 'INPUT') el.disabled = true;
      el.addEventListener('keydown', (e) => { if (e.key !== 'Tab') e.preventDefault(); }, true);
      el.addEventListener('click', (e) => { if (el.tagName === 'BUTTON') { e.preventDefault(); e.stopPropagation(); } }, true);
      const note = document.createElement('span');
      note.className = 'reach-managed-note';
      note.textContent = 'Set by Reach updates';
      el.insertAdjacentElement('afterend', note);
    }
  }

  // ---------- branding: blue model name, wordmark on the empty chat, tab title ----------
  function paintModel() {
    for (const el of document.querySelectorAll('span.truncate, span.font-medium')) {
      const txt = el.textContent.trim();
      if (el.children.length !== 0 || !MODEL_NAMES.includes(txt)) continue;
      const shown = MODEL_SHOWN;
      if (el.dataset.reachModel === shown) continue;
      // shown through CSS so the page's own text node is never replaced (it may still update it)
      el.style.setProperty('--reach-model-size', getComputedStyle(el).fontSize);
      el.dataset.reachModel = shown;
      el.title = shown;
      el.classList.add('reach-model-name');
    }
    for (const h of document.querySelectorAll('h1, h2')) {
      if (h.textContent.trim() === 'Hello there' && !h.classList.contains('reach-hero-text')) {
        h.classList.add('reach-hero-text');
        if (!document.getElementById('reach-hero')) {
          const hero = document.createElement('div');
          hero.id = 'reach-hero'; hero.setAttribute('role', 'img'); hero.setAttribute('aria-label', 'Reach');
          h.insertAdjacentElement('beforebegin', hero);
        }
      }
    }
    if (document.title.includes('Llama Chat')) document.title = document.title.replace('Llama Chat', MODEL_SHOWN);
    lockSettings();
  }

  // ---------- database ----------
  async function openDb() {
    for (let i = 0; i < 200; i++) {
      const Dexie = globalThis[Symbol.for('Dexie')];
      if (Dexie) {
        const names = await Dexie.getDatabaseNames();
        if (names.includes('LlamaUi')) { const d = new Dexie('LlamaUi'); await d.open(); return d; }
      }
      await new Promise((r) => setTimeout(r, 100));
    }
    throw new Error('chat database not found');
  }
  const T = (n) => db.table(n);

  // What this device last had in common with the account, per chat: lm (the account's version), base (the chat itself)
  // and full (its messages). Reading messages is slow, so full is compared only for chats opened on this page.
  const opened = new Set();
  const baseSig = (c) => String(c.lastModified || 0) + '|' + (c.name || '') + '|' + (c.currNode || '');
  const fullSig = (msgs) => {
    let len = 0; for (const m of msgs) len += (m.content || '').length + (m.reasoningContent || '').length + (m.toolCalls ? JSON.stringify(m.toolCalls).length : 0);
    return msgs.length + '|' + len;
  };
  const msgsOf = (id) => T('messages').where('convId').equals(id).toArray();
  const inStep = (lm, c, msgs) => ({ lm, base: baseSig(c), full: fullSig(msgs) });
  // Another tab signed out, or someone signed in again: this tab's picture of the chats is old and must not be used.
  const EPOCH = 'reach.sync.epoch';
  const live = () => !!epoch && localStorage.getItem('reach.user') === user && localStorage.getItem(EPOCH) === epoch;
  // All tabs of a browser share the chats and the saved state, so one tab syncs at a time. The lease runs out by itself when
  // its tab is closed or crashes. (navigator.locks needs https, which a home server doesn't have.)
  const LEASE = 'reach.sync.lease', LEASE_MS = 30000;
  const leaseOf = () => { try { return JSON.parse(localStorage.getItem(LEASE) || 'null') || {}; } catch (e) { return {}; } };
  const mine = () => { const l = leaseOf(); return l.tab === tab && l.until > Date.now(); };
  const extend = () => { if (!mine()) throw new Error('another tab took over'); localStorage.setItem(LEASE, JSON.stringify({ tab, until: Date.now() + LEASE_MS })); };
  // A short wait that a hidden tab gets too: browsers stretch its timers up to a minute, but not messages.
  const moment = (ms) => new Promise((done) => {
    const end = Date.now() + ms, c = new MessageChannel();
    c.port1.onmessage = () => { if (Date.now() < end) c.port2.postMessage(0); else { c.port1.close(); done(); } };
    if (document.visibilityState === 'hidden') c.port2.postMessage(0); else { c.port1.close(); setTimeout(done, ms); }
  });
  async function lease() {
    const l = leaseOf();
    if (l.tab && l.tab !== tab && l.until > Date.now() && l.until < Date.now() + 2 * LEASE_MS) return false;
    // a short claim first: should the wait take longer after all, the other tabs don't have to wait for it
    localStorage.setItem(LEASE, JSON.stringify({ tab, until: Date.now() + 1500 }));
    await moment(60);   // two tabs at the same moment: the last one to write has it
    if (!mine()) return false;
    extend();
    return true;
  }
  const release = () => { if (leaseOf().tab === tab) localStorage.removeItem(LEASE); };
  // A page that goes away ends its lease, and starts nothing after that ("hidden" comes after "pagehide" and would save once more).
  let leaving = false;
  window.addEventListener('pagehide', () => { leaving = true; release(); });
  window.addEventListener('pageshow', () => { leaving = false; });
  const savedState = (of = user) => {
    let st = null;
    try { st = JSON.parse(localStorage.getItem('reach.sync.' + of) || 'null'); } catch (e) {}
    st = { convs: {}, revs: {}, hashes: {}, ...(st || {}) };
    // a state saved by an earlier version has no message marks: compare with the account once more
    for (const k of Object.values(st.convs)) if (k.base === undefined) { k.base = k.sigBase; k.full = (k.sig || '').startsWith(k.sigBase + '|') ? k.sig.slice(k.sigBase.length + 1) : ''; }
    return st;
  };
  const newId = () => {
    const b = crypto.getRandomValues(new Uint8Array(16)); b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
    const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
    return [h.slice(0, 8), h.slice(8, 12), h.slice(12, 16), h.slice(16, 20), h.slice(20)].join('-');
  };

  // Puts the account's version of a chat on this device. Messages that only this device has are kept as a second chat.
  async function adopt(id, lm, ahead) {
    const k = state.convs[id];
    if (k && (k.sent || []).includes(lm)) {   // this device's own save, whose answer got lost: send only what is new since
      k.lm = lm; k.base = ''; delete k.sent; saveState();
      return false;
    }
    if (replying(id)) return false;           // the page writes the answer under the message ids it knows
    extend();
    const data = ahead ? await ahead : await api('sync/conv?id=' + encodeURIComponent(id));
    if (data && data.reachFailed) throw data.reachFailed;
    if (!data || !data.conversation) return false;
    const theirs = new Map((data.messages || []).map((m) => [m.id, m]));
    const part = (a, b) => String(b || '').startsWith(String(a || ''));
    let late = false, files = false;
    await db.transaction('rw', T('conversations'), T('messages'), async () => {
      if ((late = replying(id))) return;      // a reply began while the account's version was on its way
      const local = await T('conversations').get(id), mine = local ? await msgsOf(id) : [];
      const known = state.convs[id];
      const dirty = !known || known.base !== baseSig(local || {}) || known.full !== fullSig(mine);
      files = dirty && !!window.__reachReplies && window.__reachReplies.merge(mine, data);
      if (files) { theirs.clear(); for (const m of data.messages) theirs.set(m.id, m); }
      let dropped = [];
      try { dropped = JSON.parse(sessionStorage.getItem('reach.dropped') || '[]'); } catch (e) { /* none */ }
      // what the chat page left of a reply that a deep search's written answer replaced: a tool step, an empty half reply
      const mineById = new Map(mine.map((m) => [m.id, m]));
      const askOf = (m, by) => { for (let x = m; x; x = by.get(x.parent)) if (x.role === 'user') return x.id; return null; };
      // a reply this device has only in part, while the account has it whole below the same question (Reach wrote it there)
      const half = (m) => {
        const q = m.role === 'assistant' && String(m.content || '').trim() && askOf(m, mineById);
        return !!q && [...theirs.values()].some((t) => t.role === 'assistant' && askOf(t, theirs) === q && within(m.content, t.content));
      };
      // a failed step of this device (a tool error, an empty reply) below a question that the account has answered while
      // this device hadn't: the chat page's trace of a call that broke, e.g. with the network gone
      const answered = (m) => { const q = askOf(m, mineById); return !!q && [...theirs.values()].some((t) => t.role === 'assistant' && !mineById.has(t.id) && String(t.content || '').trim() && askOf(t, theirs) === q); };
      const failed = (m) => m.role === 'tool' && /^error\b/i.test(String(m.content || '').trim()) || m.role === 'assistant' && !String(m.content || '').trim();
      // the server finished the reply this message belongs to: an answer stands right below the same question that this device doesn't have
      const finished = (m) => { const q = askOf(m, mineById); return !!q && [...theirs.values()].some((t) => t.role === 'assistant' && t.parent === q && !mineById.has(t.id)); };
      // only thinking, or nothing yet, of a reply whose answer the account has
      const begun = (m) => m.role === 'assistant' && !String(m.content || '').trim() && !(m.toolCalls || '').length && (finished(m) || !!String((theirs.get(m.id) || {}).content || '').trim());
      const leftover = (m) => begun(m) || !theirs.has(m.id) && ((dropped.includes(id) || finished(m)) && (m.role === 'tool' || m.role === 'assistant' && !String(m.content || '').trim()) || failed(m) && answered(m)) || half(m);
      const extra = dirty && mine.some((m) => { const t = theirs.get(m.id); return !leftover(m) && (!t || !part(m.content, t.content) || !part(m.reasoningContent, t.reasoningContent)); });
      if (dropped.includes(id)) sessionStorage.setItem('reach.dropped', JSON.stringify(dropped.filter((x) => x !== id)));
      if (extra) {
        const ids = new Map(mine.map((m) => [m.id, newId()])), cid = newId(), to = (x) => (x == null ? x : ids.get(x) || null);
        await T('conversations').put({ ...local, id: cid, name: (local.name || 'Chat') + ' (from this device)', currNode: to(local.currNode), lastModified: Date.now() });
        await T('messages').bulkPut(mine.map((m) => ({ ...m, id: ids.get(m.id), convId: cid, parent: to(m.parent), children: (m.children || []).map(to).filter(Boolean) })));
      }
      await T('messages').where('convId').equals(id).delete();
      await T('conversations').put(data.conversation);
      if (theirs.size) await T('messages').bulkPut(data.messages);
    });
    if (late) return false;
    state.convs[id] = inStep(Math.max(lm || 0, data.stamp || 0), data.conversation, data.messages || []);
    if (files) state.convs[id].full = '';      // the account gets what was merged with the next save
    return true;
  }

  // ---------- a deleted chat's notebook ----------
  // The page deletes a chat itself. Here its delete in this tab is noticed, so the question comes where the user clicked:
  // not for a chat another device or another tab deleted, nor for what Reach clears itself.
  const GONE = () => 'reach.gone.' + user;
  const goneHere = () => { try { return JSON.parse(localStorage.getItem(GONE()) || '[]'); } catch (e) { return []; } };
  const setGone = (ids) => { if (ids.length) localStorage.setItem(GONE(), JSON.stringify(ids.slice(-5000))); else localStorage.removeItem(GONE()); };
  function deletedHere(id) { if (user) setGone([...goneHere().filter((x) => x !== id), id]); }      // so that an empty list of chats isn't taken for a lost one
  const ours = new Set();          // chats this script takes away (deleted on another device)
  let gone = new Set(), askTimer = 0, asking = false;
  const idbDelete = IDBObjectStore.prototype.delete;
  IDBObjectStore.prototype.delete = function (key) {
    try {
      if (this.name === 'conversations' && typeof key === 'string' && !ours.has(key)) { deletedHere(key); gone.add(key); clearTimeout(askTimer); askTimer = setTimeout(askNotebooks, 600); }
    } catch (e) { /* the delete itself goes on */ }
    return idbDelete.apply(this, arguments);
  };
  async function askNotebooks() {
    if (asking || !gone.size) return;
    asking = true;
    const all = [...gone], ids = [];
    gone = new Set();
    try {
      for (const id of all) if (!(await T('conversations').get(id))) ids.push(id);
      const has = ids.length ? (await api('notebooks/of', { method: 'POST', body: JSON.stringify({ ids }) })).ids : [];
      if (has.length && await wantsNotebooksGone(has.length)) {
        const r = await api('notebooks/delete', { method: 'POST', body: JSON.stringify({ ids: has }) });
        const k = r.kept.length;
        fileNote(k ? `${k === 1 ? 'A notebook' : k + ' notebooks'} could not be deleted and ${k === 1 ? 'is' : 'are'} still on the Notebooks page.`
          : has.length === 1 ? 'The notebook was deleted.' : `${has.length} notebooks were deleted.`);
      }
    } catch (e) { console.warn('[reach] notebooks of deleted chats:', e); }   // kept
    asking = false;
    askNotebooks();
  }
  // Resolves to true only for a real click (or key press) on "Delete notebook"; everything else keeps it.
  function wantsNotebooksGone(n) {
    return new Promise((done) => {
      const one = n === 1, d = document.createElement('div');
      d.id = 'reach-nbdel-dlg'; d.className = 'reach-dlg';
      d.innerHTML = `<div class="box" role="alertdialog" aria-modal="true" aria-labelledby="reach-nbdel-t"><h3 id="reach-nbdel-t">${one ? 'Delete this chat’s notebook too?' : `Delete the notebooks of these ${n} chats too?`}</h3>
        <p>${one ? 'It holds what you wrote in the chat, its findings and its files.' : 'They hold what you wrote in the chats, their findings and their files.'} Deleting ${one ? 'it' : 'them'} can’t be undone in Reach. Older nightly backups still hold ${one ? 'it' : 'them'} until they expire.</p>
        <p>${one ? 'A kept notebook stays' : 'Kept notebooks stay'} on the Notebooks page.</p>
        <div class="row"><span></span><button class="del">Delete notebook${one ? '' : 's'}</button><button class="ok keep">Keep notebook${one ? '' : 's'}</button></div></div>`;
      const end = (v) => { document.removeEventListener('keydown', onKey, true); d.remove(); done(v); };
      const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); end(false); } };
      document.addEventListener('keydown', onKey, true);
      d.addEventListener('click', (e) => { if (e.target === d) end(false); });
      d.querySelector('.keep').onclick = () => end(false);
      d.querySelector('.del').onclick = (e) => end(e.isTrusted === true);
      document.body.appendChild(d);
      d.querySelector('.keep').focus();
    });
  }

  async function wipeLocal() {
    await db.transaction('rw', T('conversations'), T('messages'), T('groups'), async () => {
      await T('conversations').clear(); await T('messages').clear(); await T('groups').clear();
    });
  }

  // ---------- pull: account -> this device ----------
  // The tag of the list of chats this page last went through to the end with nothing left over: the same list again is
  // not sent (the gateway answers 304), and nothing on this device is read for it. The list of chats with a deep search
  // at work is in the tagged list too, so after a 304 this page's deepChats is still right.
  let manTag = null;
  async function pull(initial) {
    const man = await api('sync/manifest', manTag && !initial ? { headers: { 'If-None-Match': manTag } } : {});
    if (man.unchanged) { if (deepChats.has(chatId())) watchDepth(); return; }      // the open chat may be another one now
    manTag = null;
    let changed = false, left = false;
    deepChats.clear();
    for (const c of man.deep || []) deepChats.add(c);
    if (deepChats.has(chatId())) watchDepth();
    const here = new Set(await T('conversations').toCollection().primaryKeys());     // one read, not one per deleted chat
    for (const id of man.deleted) {
      if (here.has(id)) await db.transaction('rw', T('conversations'), T('messages'), async () => {
        const local = await T('conversations').get(id), k = state.convs[id];
        // something here was never saved, or is being written: the chat stays, and push saves it again
        if (!local || replying(id) || !k || k.base !== baseSig(local) || k.full !== fullSig(await msgsOf(id))) return;
        ours.add(id);
        await T('messages').where('convId').equals(id).delete(); await T('conversations').delete(id);
        changed = true;
      });
      ours.delete(id);
      delete state.convs[id];
    }
    // The chats to fetch are asked for up to 4 at a time (a browser has at most 6 requests open to one address: 2 stay free for
    // a reply being written and the page's own requests). They are put on this device one after the other, as before; a
    // fetch made ahead is only a look, adopt() decides as it always did.
    const todo = [], ahead = new Map(), at = new Map();
    for (const [id, lm] of Object.entries(man.convs)) {
      const known = state.convs[id];
      if (!known || known.lm < lm) { at.set(id, todo.length); todo.push(id); }
    }
    let next = 0;
    const fetchAhead = (upto) => {
      for (; next < todo.length && next < upto; next++) {
        const id = todo[next];
        ahead.set(id, api('sync/conv?id=' + encodeURIComponent(id)).catch((e) => ({ reachFailed: e })));
      }
    };
    for (const [id, lm] of Object.entries(man.convs)) {
      const known = state.convs[id];
      // known but gone from this device: it was deleted here, and push tells the account (start() forgets `known` after a sign-in)
      if (known && (known.lm >= lm || !(await T('conversations').get(id)))) { ahead.delete(id); continue; }
      fetchAhead(at.get(id) + 4);
      const pre = ahead.get(id);
      ahead.delete(id);
      if (!(await adopt(id, lm, pre))) { const k = state.convs[id]; if (!k || k.lm < lm) left = true; continue; }     // left: a reply is being written in it
      saveState();
      changed = true;
    }
    for (const kind of ['groups', 'config', 'overrides']) {
      const rev = (man.revs || {})[kind] || 0;
      if (!rev || (state.revs[kind] || 0) >= rev) continue;
      const blob = await api('sync/blob/' + kind);
      if (blob.data != null) {
        if (kind === 'groups') {
          await db.transaction('rw', T('groups'), async () => { await T('groups').clear(); if (blob.data.length) await T('groups').bulkPut(blob.data); });
          state.hashes.groups = hash(JSON.stringify(blob.data));
        } else if (kind === 'config') {
          localStorage.setItem(CONFIG_KEYS[kind], withManaged(blob.data));
          state.hashes[kind] = hash(withoutManaged(blob.data));
        } else {
          let ov = blob.data;
          try { const a = JSON.parse(ov); if (Array.isArray(a)) ov = JSON.stringify(overridesIn(a.filter((k) => !(k in MANAGED)))); } catch (e) { /* keep */ }
          localStorage.setItem(CONFIG_KEYS[kind], ov);
          state.hashes[kind] = hash(overridesOut(ov));
        }
        changed = true;
      }
      state.revs[kind] = rev;
    }
    saveState();
    if (!left) manTag = man.etag || null;
    if (changed) {
      if (initial && !replying() && !sessionStorage.getItem('reach.reloaded')) { sessionStorage.setItem('reach.reloaded', '1'); stopped = true; location.reload(); return; }   // the new page goes on; this one must not start a save
      notice(initial ? 'Your chats were loaded from your account.' : 'Chats were updated on another device.');
    }
  }

  // ---------- push: this device -> account ----------
  const clash = new Set();         // chats changed on another device too, while a reply is being written here: they wait for its end
  // Returns true when everything on this device is in the account (false: a chat changed on both sides and needs another pass).
  async function push(force) {
    // one chat that can't be saved doesn't hold up the others; the first error is thrown at the end
    let error = null, away = 0;
    const attempt = async (save) => {
      try { await save(); } catch (e) {
        if (e.message === 'signed out' || e.message === 'another tab took over' || (e.away && ++away > 1)) throw e;
        error = error || e; all = false;
      }
    };
    const active = chatId();
    if (active) opened.add(active);
    let all = true;
    const convs = await T('conversations').toArray();
    const ids = new Set(convs.map((c) => c.id));
    for (const c of convs) await attempt(async () => {
      const isActive = c.id === active;
      const known = state.convs[c.id];
      let messages = null;
      if (known && known.base === baseSig(c)) {
        if (!force && !opened.has(c.id)) return;
        messages = await msgsOf(c.id);
        if (known.full === fullSig(messages)) return;
      }
      if (clash.has(c.id)) { if (replying(c.id)) { all = false; return; } clash.delete(c.id); }
      if (isActive && !force && known && Date.now() - lastActivePush < 15000) { all = false; return; }
      messages = messages || await msgsOf(c.id);
      const base = (known && known.lm) || 0;
      const stamp = Math.max(c.lastModified || 0, base + 1) + Math.floor(Math.random() * 1000) / 1024;      // no other save has the same one
      extend();
      // noted before it is sent: when the answer gets lost, the account's new version is known to be this one
      state.convs[c.id] = { ...(known || { lm: 0, base: '', full: '' }), sent: [...((known && known.sent) || []), stamp].slice(-20) };
      saveState();
      const r = await api('sync/conv', { method: 'PUT', body: JSON.stringify({ conversation: c, messages, stamp, base }) });
      if (r.conflict) {
        const other = savedState().convs[c.id];
        if (other && other.lm >= r.lm) state.convs[c.id] = other;   // another tab of this browser saved it: nothing to fetch
        else if (replying(c.id) && !state.convs[c.id].sent.includes(r.lm)) clash.add(c.id);
        else if (await adopt(c.id, r.lm)) notice('A chat was changed on another device too. If both had new messages, yours are in a second chat.');
        all = false;
      } else state.convs[c.id] = inStep(stamp, c, messages);
      if (isActive) lastActivePush = Date.now();
      saveState();
    });
    for (const id of Object.keys(state.convs)) await attempt(async () => {
      if (ids.has(id) || await T('conversations').get(id)) return;
      if (!live()) throw new Error('signed out');
      extend();
      const k = state.convs[id];
      const r = await api('sync/conv?id=' + encodeURIComponent(id) + '&base=' + (k.lm || 0) + '&sent=' + (k.sent || []).join(','), { method: 'DELETE' });
      if (r.conflict) notice('A chat you deleted has newer messages from another device, so it was kept.');      // the next pull brings it back
      delete state.convs[id]; saveState();
      setGone(goneHere().filter((x) => x !== id));
    });
    await attempt(async () => {
      const groups = await T('groups').toArray();
      const gh = hash(JSON.stringify(groups));
      if (gh !== state.hashes.groups) {
        const r = await api('sync/blob/groups', { method: 'PUT', body: JSON.stringify({ data: groups }) });
        state.hashes.groups = gh; state.revs.groups = r.rev; saveState();
      }
    });
    for (const kind of ['config', 'overrides']) await attempt(async () => {
      let v = localStorage.getItem(CONFIG_KEYS[kind]);
      if (v == null) return;
      v = kind === 'config' ? withoutManaged(v) : overridesOut(v);
      const h = hash(v);
      if (h !== state.hashes[kind]) {
        const r = await api('sync/blob/' + kind, { method: 'PUT', body: JSON.stringify({ data: v }) });
        state.hashes[kind] = h; state.revs[kind] = r.rev; saveState();
      }
    });
    if (error) throw error;
    status('Saved to your account ' + new Date().toLocaleTimeString());
    return all;
  }

  async function guarded(fn, ...a) {
    if (busy || stopped || leaving) return false;
    if (!live()) { stopped = true; notice('You signed out or in again in another tab.'); return false; }
    busy = true;
    try { if (!(await lease())) return false; state = savedState(); await fn(...a); if (fn === push) saving(null); return true; }
    catch (e) { if (e.message !== 'signed out' && e.message !== 'another tab took over') { console.warn('[reach sync]', e); status('Sync problem: ' + e.message); if (fn === push) saving(e.message); } return true; }
    finally { release(); busy = false; }
  }
  // the same, but waits for its turn
  async function inTurn(fn, ...a) {
    for (let i = 0; i < 40 && !stopped; i++) { if (await guarded(fn, ...a)) return; await new Promise((r) => setTimeout(r, 250)); }
  }

  // A reply this page read to its end goes to the account from here. The chat page writes the finished reply into its own
  // store only after the stream has ended, so the save waits until the chat's newest message is an answer whose text is the
  // same on two looks 0.3 s apart; and it saves at 3 s and at 10 s at the latest (a save that sees no change sends nothing).
  // Used by deep answers (here) and by replies (reach-replies.js).
  function saveWritten(chat) {
    const save = () => inTurn(push, true).catch(() => {});
    let over = false, seen = null;
    setTimeout(save, 3000);
    setTimeout(() => { over = true; save(); }, 10000);
    (async () => {
      while (!over) {
        await wait(300);
        try {
          const c = await T('conversations').get(chat), m = c && c.currNode && await T('messages').get(c.currNode);
          const text = m && m.role === 'assistant' && !(m.toolCalls || '').length ? String(m.content || '').trim() : '';
          if (text && text === seen) { over = true; save(); return; }
          seen = text || null;
        } catch (e) { /* the store isn't open: the timed saves still come */ }
      }
    })();
  }

  // for reach-replies.js
  window.__reachSync = {
    saveWritten: (chat) => saveWritten(chat),
    chatId, chatOf, typedText, messageBox, watch: () => watchDepth(),
    save: () => inTurn(push, true),
    take: (id, lm) => inTurn(async () => { if (await adopt(id, lm)) saveState(); }),
    lm: (id) => (state && state.convs[id] && state.convs[id].lm) || 0,
    asked: (id) => questions.get(id) || null,
    stopped: () => Date.now() - stopClicked < 1500,
    drop: (id) => dropReply(id, 'A reply was finished while you were away. Refresh to see it here.'),
    reload: () => { stopped = true; location.reload(); },
  };

  async function signOut() {
    if (stopped && live()) return;   // already signing out
    if (replying() && !onlyDeep() && !confirm('A reply is still being written. Sign out anyway? It goes on, and its answer will be in your account; a step that needs the Reach App or your OK ends it.')) return;
    if (db && live()) {
      stopped = true;
      for (let i = 0; busy && i < 300; i++) await new Promise((r) => setTimeout(r, 100));
      try {
        if (busy) throw new Error('the last save is still running');
        let turn = false;
        for (let i = 0; !turn && i < 140; i++) { turn = await lease(); if (!turn) await new Promise((r) => setTimeout(r, 250)); }
        if (!turn) throw new Error('another tab is still saving');
        state = savedState();
        let saved = false;
        for (let i = 0; i < 4 && !saved; i++) saved = await push(true);
        if (!saved) throw new Error('a chat is still changing');
        localStorage.removeItem(EPOCH);   // other tabs stop before the chats go
        await wipeLocal();
      } catch (e) {
        console.warn('[reach]', e);
        if (!localStorage.getItem(EPOCH)) localStorage.setItem(EPOCH, epoch);
        release();
        stopped = false;
        if (e.message !== 'signed out') alert('Your chats could not be saved to your account, so you are still signed in. Try again in a moment.\n\n' + e.message);
        return;
      }
      localStorage.removeItem(stateKey());
      setGone([]);
      release();
      for (const k of Object.values(CONFIG_KEYS)) localStorage.removeItem(k);
      localStorage.removeItem('reach.user');
      sessionStorage.removeItem('reach.reloaded');
    }
    // without the chat database nothing is wiped, and reach.user stays so that another account can't take these chats over
    location.href = '/reach/logout';
  }

  // Another account signs in, and this browser still holds chats of the previous one that were never saved. They are neither
  // wiped nor sent: only that account can save them. True when the user chose to delete them here.
  async function unsavedChats() {
    let n = 0;
    for (const c of await T('conversations').toArray()) {
      const k = state.convs[c.id];
      if (!k || k.base !== baseSig(c) || k.full !== fullSig(await msgsOf(c.id))) n++;
    }
    return n;
  }
  function askPrevious(prev, n) {
    return new Promise((done) => {
      const d = document.createElement('div');
      d.id = 'reach-previous'; d.className = 'reach-dlg';
      d.innerHTML = `<div class="box" role="alertdialog" aria-modal="true" aria-labelledby="reach-previous-t"><h3 id="reach-previous-t">This browser still has ${n === 1 ? 'a chat' : n + ' chats'} of ${esc(prev)} that ${n === 1 ? 'wasn’t' : 'weren’t'} saved</h3>
        <p>${n === 1 ? 'It can' : 'They can'} only be saved to the account ${esc(prev)}. Until then ${esc(user)} can’t use the chat page in this browser.</p>
        <div class="row"><button class="del">Delete ${n === 1 ? 'it' : 'them'} from this browser</button><span></span><button class="ok">Sign in as ${esc(prev)} to save ${n === 1 ? 'it' : 'them'}</button></div></div>`;
      document.documentElement.appendChild(d);      // beside the page, which can't be used meanwhile
      if (document.body) document.body.inert = true;
      d.querySelector('.ok').onclick = () => { location.href = '/reach/logout'; };
      const del = d.querySelector('.del');
      del.onclick = (e) => {
        if (!e.isTrusted) return;
        if (!del.dataset.sure) { del.dataset.sure = '1'; del.textContent = `Click again to delete ${n === 1 ? 'it' : 'them'} for good`; return; }
        if (document.body) document.body.inert = false;
        d.remove(); done();
      };
      d.querySelector('.ok').focus();
    });
  }

  async function start() {
    const me = await api('me');
    user = me.user;
    if (document.body) menu(); else document.addEventListener('DOMContentLoaded', menu);
    let painting = null;                // at most four times a second, however fast an answer comes in
    paintModel();
    new MutationObserver(() => { painting = painting || setTimeout(() => { painting = null; paintModel(); }, 250); }).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    // "Sign out" on the account pages comes by here, so that what isn't saved yet is saved first
    const leave = new URLSearchParams(location.search).has('reach-signout');
    if (leave) history.replaceState(history.state, '', location.pathname + location.hash);
    try { db = await openDb(); } catch (e) { if (!leave) throw e; location.href = '/reach/logout'; return; }
    const prev = localStorage.getItem('reach.user');
    const other = !!prev && prev !== user;
    state = savedState(other ? prev : user);
    if (other) {
      // another account used this browser: its chats are in that account, not here
      const n = await unsavedChats();
      if (n) await askPrevious(prev, n);
      localStorage.removeItem(EPOCH);      // its tabs stop before the chats go
      await wipeLocal();
      localStorage.removeItem('reach.sync.' + prev);
      localStorage.removeItem('reach.gone.' + prev);
      for (const k of Object.values(CONFIG_KEYS)) localStorage.removeItem(k);
      state = { convs: {}, revs: {}, hashes: {} };
    }
    epoch = localStorage.getItem(EPOCH);
    const onPurpose = new Set(goneHere());      // all chats deleted just before the page was closed: that isn't a loss
    const lost = Object.keys(state.convs).some((id) => !onPurpose.has(id)) && !(await T('conversations').count());
    if (prev !== user || lost) setGone([]);
    if (prev !== user || lost) state = { convs: {}, revs: {}, hashes: {} };   // signed in afresh, or the browser lost its chats: what was known before says nothing about deleted chats
    if (prev !== user || lost || !epoch) { epoch = newId(); localStorage.setItem(EPOCH, epoch); }
    // first sign-in on this browser keeps its existing chats and saves them to the account
    localStorage.setItem('reach.user', user);
    saveState();
    if (leave) { await signOut(); if (stopped) return; }      // it goes on here only when the chats couldn't be saved
    await inTurn(pull, true);
    const reopen = sessionStorage.getItem('reach.reopen');
    if (reopen) { sessionStorage.removeItem('reach.reopen'); if (!chatId()) location.hash = '#/chat/' + encodeURIComponent(reopen); }
    if (other && !stopped) {        // the page still lists the previous account's chats
      if (!replying()) { stopped = true; location.reload(); return; }
      notice('Another account was used in this browser before.');
    }
    await inTurn(push, false);
    // one after the other: with a timer each, one of them kept finding the other at work and was skipped
    let pulled = Date.now();
    setInterval(async () => {
      await guarded(push, false);
      if (Date.now() - pulled > 19000 && await guarded(pull, false)) pulled = Date.now();
    }, 5000);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') guarded(push, true); else guarded(pull, false); });
  }

  // ---------- projects ----------
  const esc = (s) => String(s == null ? '' : s).replace(/[<>&"]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' })[c]);
  async function showProject() {
    const a = document.getElementById('reach-proj-link');
    if (!a) return;
    try {
      const pending = sessionStorage.getItem('reach.pendingProject');
      const r = await api('projects' + (chatId() ? '?chat=' + encodeURIComponent(chatId()) : ''));
      const cur = pending && !chatId() ? r.projects.find((p) => p.id === pending) : r.current;
      a.textContent = 'Project: ' + (cur ? cur.name : 'none') + (pending && !chatId() ? ' (for the new chat)' : '');
    } catch (e) { a.textContent = 'Project: ?'; }
  }
  async function pickProject() {
    const r = await api('projects' + (chatId() ? '?chat=' + encodeURIComponent(chatId()) : ''));
    const old = document.getElementById('reach-proj-dlg'); if (old) old.remove();
    const d = document.createElement('div');
    d.id = 'reach-proj-dlg';
    const cur = chatId() ? (r.current && r.current.id) : sessionStorage.getItem('reach.pendingProject');
    d.innerHTML = `<div class="box"><h3>${chatId() ? 'Project for this chat' : 'Project for the new chat'}</h3>
      <p>A project's instructions and knowledge files are used in every chat in it.</p>
      <label><input type="radio" name="p" value="" ${!cur ? 'checked' : ''}> No project</label>
      ${r.projects.map((p) => `<label><input type="radio" name="p" value="${esc(p.id)}" ${cur === p.id ? 'checked' : ''}> ${esc(p.name)}</label>`).join('')}
      <div class="row"><a href="/reach/projects" target="_blank">Manage projects…</a><span></span>
      <button class="cancel">Cancel</button><button class="ok">Save</button></div></div>`;
    document.body.appendChild(d);
    d.querySelector('.cancel').onclick = () => d.remove();
    d.onclick = (e) => { if (e.target === d) d.remove(); };
    d.querySelector('.ok').onclick = async () => {
      const v = (d.querySelector('input[name=p]:checked') || {}).value || '';
      if (chatId()) await api('projects/assign', { method: 'POST', body: JSON.stringify({ chat: chatId(), project: v }) });
      else if (v) sessionStorage.setItem('reach.pendingProject', v); else sessionStorage.removeItem('reach.pendingProject');
      d.remove();
      fileNote(v ? 'Project set. Its instructions and files apply from the next message.' : 'This chat is no longer in a project.');
    };
  }

  // ---------- live pages: a card with a working preview in the answer, and a side panel ----------
  const PAGE_RE = /^\/reach\/pages\/([a-z0-9]{6,24})$/;
  function pageIdOf(a) {
    try { const u = new URL(a.getAttribute('href') || '', location.href); return u.origin === location.origin && (u.pathname.match(PAGE_RE) || [])[1]; } catch (e) { return null; }
  }
  function paintPages() {
    for (const a of document.querySelectorAll('a[href*="/reach/pages/"]:not([data-reach-page]):not([data-reach-skip])')) {
      const id = pageIdOf(a);
      if (!id || a.closest('#reach-panel, #reach-menu, .reach-page-preview')) { a.dataset.reachSkip = '1'; continue; }
      a.dataset.reachPage = id;
      a.classList.add('reach-page-card');
      a.removeAttribute('target');
      const prev = document.createElement('span');
      prev.className = 'reach-page-preview';
      prev.innerHTML = `<iframe loading="lazy" title="Live page preview" src="/reach/pages/${id}?embed=1&bar=0"></iframe>
        <span class="reach-page-actions"><button data-act="panel">Open beside the chat</button><a data-reach-skip="1" href="/reach/pages/${id}" target="_blank">Open in a new tab</a></span>`;
      prev.querySelector('[data-act=panel]').onclick = (e) => { e.preventDefault(); openPanel(id); };
      a.insertAdjacentElement('afterend', prev);
    }
  }
  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[data-reach-page]');
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault(); e.stopPropagation();
    openPanel(a.dataset.reachPage);
  }, true);
  function openPanel(id) {
    let p = document.getElementById('reach-panel');
    if (!p) {
      p = document.createElement('div');
      p.id = 'reach-panel';
      p.innerHTML = `<div class="bar"><span class="t">Live page</span><a class="nt" target="_blank" title="Open in a new tab">↗</a><button class="x" title="Close">×</button></div><iframe title="Live page"></iframe>`;
      p.querySelector('.x').onclick = () => { p.remove(); document.documentElement.classList.remove('reach-panel-open'); };
      document.body.appendChild(p);
    }
    p.querySelector('.nt').href = '/reach/pages/' + id;
    p.querySelector('iframe').src = '/reach/pages/' + id + '?embed=1';
    document.documentElement.classList.add('reach-panel-open');
    api('pages/' + id).then((m) => { p.querySelector('.t').textContent = m.title; }).catch(() => {});
  }
  // ---------- sources: links written as [1](url) become small numbered markers showing the site ----------
  const CITE_RE = /^\s*\[?\s*(\d{1,3})\s*\]?\s*$/;
  function paintCites() {
    for (const a of document.querySelectorAll('a[href^="http"]:not([data-reach-cite])')) {
      a.dataset.reachCite = '0';
      const m = (a.textContent || '').match(CITE_RE);
      if (!m || a.children.length || a.closest('#reach-panel, #reach-menu, nav, .reach-page-preview')) continue;
      let host = '';
      try { host = new URL(a.href).hostname.replace(/^www\./, ''); } catch (e) { continue; }
      a.dataset.reachCite = '1';
      a.classList.add('reach-cite');
      a.textContent = m[1];
      a.title = host + '\n' + a.href;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    }
  }

  // ---------- a new message, Regenerate, Edit or Continue in a chat whose deep search runs ----------
  // They would end it: the user chooses first, before anything is made. The typed text stays in the box.
  function deepHere() { const id = chatId(); return !!id && deepChats.has(id); }
  function askFirst(e) {
    const R = window.__reachReplies, reply = !deepHere() && R ? R.here(chatId()) : '';      // reach-replies.js: "runs" (without this page), "done" (and not shown yet)
    if (!deepHere() && !reply) return;
    e.preventDefault(); e.stopImmediatePropagation();
    if (reply === 'done') { R.show(); return; }
    if (document.getElementById('reach-deep-ask')) return;
    const chat = chatId(), d = document.createElement('div');
    d.id = 'reach-deep-ask'; d.className = 'reach-dlg';
    d.innerHTML = `<div class="box" role="alertdialog" aria-modal="true" aria-labelledby="reach-deep-ask-t"><h3 id="reach-deep-ask-t">${reply ? 'A reply is still being written' : 'A deep search is still running'} in this chat</h3>
      <p>Something new here would end it. Wait for its answer, or stop it now and get what ${reply ? 'there is' : 'it has confirmed'} so far. What you typed stays in the box.</p>
      <div class="row"><button class="stop">${reply ? 'Stop and show what there is' : 'Stop and show what was found'}</button><span></span><button class="ok">Wait</button></div></div>`;
    const end = () => { document.removeEventListener('keydown', onKey, true); d.remove(); };
    const onKey = (k) => { if (k.key === 'Escape') { k.preventDefault(); k.stopPropagation(); end(); } };
    document.addEventListener('keydown', onKey, true);
    d.querySelector('.ok').onclick = end;
    d.querySelector('.stop').onclick = async () => { if (reply) { R.stop(chat); end(); return; } deepChats.delete(chat); await depthPost(chat, { stop: true, why: 'user' }).catch(() => {}); end(); };
    document.body.appendChild(d);
    d.querySelector('.ok').focus();
  }
  // The chat page (llama.cpp b13171, looked at in the real page): Send is the submit button of the form that holds the message
  // box (Stop takes its place while a reply runs); Edit and Regenerate are buttons by each message with these labels. A
  // Continue button didn't show; it is caught by its label if a build has one.
  const CHANGES = /^(regenerate|edit|continue)$/i;
  document.addEventListener('keydown', (e) => {
    const t = e.target;
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && t && t.closest && t.closest('form') && t.closest('.cm-content, textarea')) askFirst(e);
  }, true);
  document.addEventListener('click', (e) => {
    const b = e.target && e.target.closest && e.target.closest('button');
    if (!b) return;
    const what = (b.getAttribute('aria-label') || b.innerText || '').trim(), form = b.closest('form');
    const send = b.type === 'submit' && form && form.querySelector('.cm-content, textarea') && /^send$/i.test(what);
    if (send || !form && CHANGES.test(what)) askFirst(e);
  }, true);
  window.addEventListener('hashchange', () => { if (deepHere()) watchDepth(); });

  // ---------- notices (a scheduled task finished, ...) ----------
  async function checkNotices() {
    let r;
    try { r = await api('notices'); } catch (e) { return; }
    let box = document.getElementById('reach-notices');
    for (const n of (r && r.notices) || []) {
      if (box && box.querySelector(`[data-id="${n.id}"]`)) continue;
      if (!box) { box = document.createElement('div'); box.id = 'reach-notices'; document.body.appendChild(box); }
      const el = document.createElement('div');
      el.className = 'reach-notice';
      el.dataset.id = n.id;
      el.innerHTML = `<span class="t"></span>${n.link ? '<a class="go">Open</a>' : ''}<button class="x" title="Dismiss">×</button>`;
      el.querySelector('.t').textContent = '⏰ ' + n.text;
      const RC = window.__REACH_CODE;
      if (RC && RC.origin === location.origin && !sessionStorage.getItem('reach.told.' + n.id)) {
        sessionStorage.setItem('reach.told.' + n.id, '1');
        fetch('http://127.0.0.1:' + RC.port + '/rc/notify', { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json', 'X-Reach-Code-Secret': RC.secret }, body: JSON.stringify({ text: n.text }) }).catch(() => {});
      }
      const seen = () => { el.remove(); api('notices', { method: 'POST', body: JSON.stringify({ id: n.id }) }).catch(() => {}); };
      el.querySelector('.x').onclick = seen;
      const go = el.querySelector('.go');
      if (go) {
        go.href = n.link;
        go.onclick = async (ev) => {
          ev.preventDefault();
          if (!mayReload()) return;       // the notice stays
          seen();
          // fetch the new chat into this browser first, so the page can open it after the reload
          await inTurn(pull, false);
          location.hash = n.link.replace(/^\/#/, '#');
          location.reload();
        };
      }
      box.appendChild(el);
    }
  }
  setTimeout(checkNotices, 4000);
  setInterval(checkNotices, 60000);

  // ---------- memories waiting for the user's OK (saved after web content) ----------
  async function checkMemory() {
    let r;
    try { r = await api('memory/pending'); } catch (e) { return; }
    let box = document.getElementById('reach-notices');
    for (const w of (r && r.pending) || []) {
      const key = 'mem-' + w.id + '-' + w.text.length;
      if (box && box.querySelector(`[data-id="${key}"]`)) continue;
      if (!box) { box = document.createElement('div'); box.id = 'reach-notices'; document.body.appendChild(box); }
      const el = document.createElement('div');
      el.className = 'reach-notice reach-mem';
      el.dataset.id = key;
      el.innerHTML = '<span class="t"></span><button class="keep">Keep</button><button class="drop">Discard</button>';
      el.querySelector('.t').textContent = (w.kind === 'change' ? 'Reach wants to change a memory to: ' : 'Reach wants to remember: ') + '“' + w.text + '”';
      const answer = (keep) => {
        el.remove();
        api('memory/resolve', { method: 'POST', body: JSON.stringify({ id: w.id, keep }) }).catch(() => {});
      };
      el.querySelector('.keep').onclick = () => answer(true);
      el.querySelector('.drop').onclick = () => answer(false);
      box.appendChild(el);
    }
  }
  const marksSeen = () => { try { return JSON.parse(localStorage.getItem('reach.marksSeen')) || []; } catch (e) { return []; } };
  window.__reachCheckMemory = async function () {
    checkMemory();
    // marks the gateway put on this chat's answers; shown once each, the answer itself is unchanged
    const id = chatId();
    if (!id) return;
    let r;
    try { r = await api('marks?chat=' + encodeURIComponent(id)); } catch (e) { return; }
    let box = document.getElementById('reach-notices');
    for (const m of (r && r.marks) || []) {
      const key = 'mark-' + id + '-' + m.at + '-' + m.kind;
      if (marksSeen().includes(key) || (box && box.querySelector(`[data-id="${key}"]`))) continue;
      if (!box) { box = document.createElement('div'); box.id = 'reach-notices'; document.body.appendChild(box); }
      const el = document.createElement('div');
      el.className = 'reach-notice reach-mark';
      el.dataset.id = key;
      el.innerHTML = '<span class="t"></span><button class="drop">OK</button>';
      el.querySelector('.t').textContent = '⚠ Reach check: ' + m.text;
      el.querySelector('.drop').onclick = () => { localStorage.setItem('reach.marksSeen', JSON.stringify([...marksSeen(), key].slice(-50))); el.remove(); };
      box.appendChild(el);
    }
  };
  setTimeout(checkMemory, 5000);
  setInterval(checkMemory, 60000);

  new MutationObserver((recs) => {
    // ignore changes made by the previews themselves
    if (recs.every((r) => r.target.closest && r.target.closest('.reach-page-preview, #reach-panel'))) return;
    clearTimeout(paintPages._t); paintPages._t = setTimeout(() => { paintPages(); paintCites(); }, 300);
  }).observe(document.documentElement, { childList: true, subtree: true });

  // ---------- attached Word / Excel / PowerPoint files ----------
  // The chat page can't read Office files. They are caught before the page sees them, converted to Markdown by
  // the gateway (which also keeps the original for code_run), and handed back to the page as .md files.
  const OFFICE = /\.(docx|docm|xlsx|xlsm|pptx|pptm|doc|xls|ppt)$/i;
  const NOTEBOOK = /\.reachnb$/i;
  const hasOffice = (files) => !!files && [...files].some((f) => OFFICE.test(f.name || '') || NOTEBOOK.test(f.name || ''));
  let replaying = false;

  function fileNote(text, isError) {
    let n = document.getElementById('reach-filenote');
    if (!n) { n = document.createElement('div'); n.id = 'reach-filenote'; document.body.appendChild(n); }
    n.textContent = text;
    n.className = isError ? 'error' : '';
    clearTimeout(n._t);
    n._t = setTimeout(() => n.remove(), isError ? 9000 : 2500);
  }

  // put text in the chat's message box the way typing would
  function setMessage(text) {
    // the message box is a code editor (CodeMirror, .cm-content) in llama.cpp b13171; a textarea in older builds
    const ta = document.querySelector('.cm-content, textarea');
    if (!ta || !text) return;
    if (ta instanceof HTMLTextAreaElement) {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(ta, text);
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      ta.focus();
      return;
    }
    ta.focus();
    document.execCommand('selectAll');
    document.execCommand('insertText', false, text);
  }

  // A notebook file (.reachnb) becomes this chat's own notebook. It is not attached as a file.
  async function importNotebook(f) {
    fileNote(`Importing the notebook ${f.name}…`);
    try {
      const r = await origFetch('/reach/api/notebook/import?chat=' + encodeURIComponent(chatId() || ''),
        { method: 'POST', credentials: 'same-origin', headers: { 'X-Reach': '1', 'Content-Type': 'application/octet-stream' }, body: f });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { fileNote(`${f.name}: ${j.error || 'could not be imported (' + r.status + ')'}`, true); return; }
      if (j.pending) sessionStorage.setItem('reach.pendingImport', '1');
      setMessage(j.start || `I imported the notebook "${j.name}" into this chat. Read it with notebook_read and continue the work from where it left off.`);
      fileNote(j.pending ? `Notebook "${j.name}" will belong to this chat once you send the message.` : `Notebook "${j.name}" imported into this chat.`);
    } catch (e) { fileNote(`${f.name} could not be imported: ${e.message}`, true); }
  }

  async function convertFiles(files) {
    const out = new DataTransfer();
    for (const f of files) {
      if (NOTEBOOK.test(f.name || '')) { await importNotebook(f); continue; }
      if (!OFFICE.test(f.name || '')) { out.items.add(f); continue; }
      fileNote(`Reading ${f.name}…`);
      try {
        const r = await origFetch('/reach/api/convert?name=' + encodeURIComponent(f.name) + '&chat=' + encodeURIComponent(chatId() || ''),
          { method: 'POST', credentials: 'same-origin', headers: { 'X-Reach': '1', 'Content-Type': 'application/octet-stream' }, body: f });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) { fileNote(`${f.name}: ${j.error || 'could not be read (' + r.status + ')'}`, true); continue; }
        out.items.add(new File([j.markdown], j.name + '.md', { type: 'text/markdown', lastModified: Date.now() }));
        fileNote(`${f.name} attached as text.`);
      } catch (e) { fileNote(`${f.name} could not be read: ${e.message}`, true); }
    }
    return out;
  }

  function replay(fn) { replaying = true; try { fn(); } finally { replaying = false; } }

  // file picker
  const onPick = async (e) => {
    const input = e.target;
    if (replaying || !(input instanceof HTMLInputElement) || input.type !== 'file' || !hasOffice(input.files)) return;
    e.stopImmediatePropagation();
    if (e.type !== 'change') return;            // 'input' is replayed together with 'change' below
    const dt = await convertFiles([...input.files]);
    if (!dt.files.length) { input.value = ''; return; }
    input.files = dt.files;
    replay(() => { input.dispatchEvent(new Event('input', { bubbles: true })); input.dispatchEvent(new Event('change', { bubbles: true })); });
  };
  window.addEventListener('input', onPick, true);
  window.addEventListener('change', onPick, true);

  // drag and drop
  window.addEventListener('drop', async (e) => {
    if (replaying || !e.dataTransfer || !hasOffice(e.dataTransfer.files)) return;
    e.preventDefault(); e.stopImmediatePropagation();
    const target = e.target, x = e.clientX, y = e.clientY;
    const dt = await convertFiles([...e.dataTransfer.files]);
    if (!dt.files.length) return;
    replay(() => target.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, composed: true, dataTransfer: dt, clientX: x, clientY: y })));
  }, true);

  // paste (a copied file)
  window.addEventListener('paste', async (e) => {
    if (replaying || !e.clipboardData || !hasOffice(e.clipboardData.files)) return;
    e.preventDefault(); e.stopImmediatePropagation();
    const target = e.target;
    const dt = await convertFiles([...e.clipboardData.files]);
    if (!dt.files.length) return;
    replay(() => target.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, composed: true, clipboardData: dt })));
  }, true);

  // ---------- the chat page's run_javascript and search_chats are switched off in Reach ----------
  // The gateway's head script puts both keys in LlamaUi.disabledToolKeys before the page starts. Saved chats keep their
  // own copy of that list, which the page uses instead, so each saved chat is updated too; and a page migration could
  // turn a tool back on, so the state is checked again after the page has started (see checkSelfTest).
  const PAGE_OFF = Array.isArray(window.REACH_PAGE_OFF) ? window.REACH_PAGE_OFF : ['browser:run_javascript', 'browser:search_chats'];
  const readList = (k) => { try { const v = JSON.parse(localStorage.getItem(k) || '[]'); return Array.isArray(v) ? v : []; } catch (e) { return []; } };
  function pageOffOk() {
    const d = readList('LlamaUi.disabledToolKeys'), a = readList('LlamaUi.alwaysAllowedTools');
    return PAGE_OFF.every((k) => d.includes(k)) && !PAGE_OFF.some((k) => a.includes(k));
  }
  function pageOffSettings() {
    localStorage.setItem('LlamaUi.disabledToolKeys', JSON.stringify([...new Set([...readList('LlamaUi.disabledToolKeys'), ...PAGE_OFF])]));
    localStorage.setItem('LlamaUi.alwaysAllowedTools', JSON.stringify(readList('LlamaUi.alwaysAllowedTools').filter((k) => !PAGE_OFF.includes(k))));
  }
  async function pageOffChats() {          // returns how many saved chats were changed
    if (indexedDB.databases && !(await indexedDB.databases()).some((d) => d.name === 'LlamaUi')) return 0;
    const idb = await new Promise((res, rej) => { const q = indexedDB.open('LlamaUi'); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
    try {
      if (!idb.objectStoreNames.contains('conversations')) return 0;
      return await new Promise((res, rej) => {
        let n = 0;
        const tx = idb.transaction('conversations', 'readwrite');
        const cur = tx.objectStore('conversations').openCursor();
        cur.onsuccess = () => {
          const c = cur.result;
          if (!c) return;
          const v = c.value;
          if (Array.isArray(v.disabledTools) && PAGE_OFF.some((k) => !v.disabledTools.includes(k))) {
            v.disabledTools = [...new Set([...v.disabledTools, ...PAGE_OFF])];
            c.update(v); n++;
          }
          c.continue();
        };
        tx.oncomplete = () => res(n); tx.onerror = () => rej(tx.error);
      });
    } finally { idb.close(); }
  }
  // The page reads these lists when it starts, so after a change it is reloaded once (at most once a minute).
  function reloadOnce() {
    const last = Number(sessionStorage.getItem('reach.pageoff.reload') || 0);
    if (Date.now() - last < 60000) return false;
    sessionStorage.setItem('reach.pageoff.reload', String(Date.now()));
    location.reload();
    return true;
  }
  const pageOffStart = pageOffChats().then((n) => { if (n) { console.info('[reach] switched off 2 page tools in', n, 'saved chats'); reloadOnce(); } })
    .catch((e) => console.warn('[reach] page tools', e));

  // ---------- page self-test: the gateway checks the chat page for the hooks listed at the top ----------
  function selfTestBanner(text) {
    let b = document.getElementById('reach-selftest');
    if (!b) { b = document.createElement('div'); b.id = 'reach-selftest'; b.setAttribute('role', 'alert'); document.body.appendChild(b); }
    b.textContent = b.textContent ? b.textContent + ' ' + text : text;
  }
  async function checkSelfTest() {
    await pageOffStart;
    if (!pageOffOk() || (await pageOffChats().catch(() => 1))) {   // something turned them back on after the page started
      pageOffSettings();
      await pageOffChats().catch(() => 0);
      if (reloadOnce()) return;
      if (!pageOffOk()) selfTestBanner("Reach couldn't switch off the chat page's run_javascript and search_chats tools in this browser. Reload the page; if this message stays, tell the admin.");
    }
    let r;
    try { r = await api('selftest'); } catch (e) { return; }
    if (!r || r.ok !== false) return;
    selfTestBanner('The chat page changed; Reach add-ons may not work. Missing: ' + (r.missing || []).join(', '));
  }
  setTimeout(checkSelfTest, 3000);

  start().catch((e) => console.warn('[reach]', e));
})();
