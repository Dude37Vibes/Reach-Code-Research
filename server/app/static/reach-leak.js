// Leak protection: the card that asks before a tool sends private text out (leakguard.py decides when).
// reach.js calls window.__reachLeak for every request to the model or a tool; while one runs, this asks the gateway
// whether a call waits for the user. Everything from a call is put on the card as plain text, never as HTML.
(function () {
  'use strict';
  const PATH = '/reach/api/leak';
  let get = window.fetch.bind(window), calls = 0, idle = 0, timer = null;
  const cards = new Map();           // id of the waiting call -> its card

  const css = document.createElement('style');
  css.textContent = `
  #reach-leak{position:fixed;left:50%;top:60px;transform:translateX(-50%);z-index:70;box-sizing:border-box;width:min(94vw,640px);max-height:calc(100vh - 90px);overflow:auto;
    display:flex;flex-direction:column;gap:10px}
  #reach-leak .card{padding:14px 16px;font-size:13px;line-height:1.45;color:#D1D1D6;background:#1C1C1E;border:1px solid #FF9F0A;border-radius:12px;box-shadow:0 8px 28px #000A}
  #reach-leak b{color:#F5F5F7}
  #reach-leak .head{font-size:14px;font-weight:600;color:#F5F5F7;margin-bottom:6px}
  #reach-leak .name{margin-top:8px;color:#AEAEB2}
  #reach-leak pre{margin:4px 0;max-height:180px;overflow:auto;background:#0C0C0E;border-radius:8px;padding:8px 10px;font:12px/1.45 ui-monospace,Consolas,monospace;
    white-space:pre-wrap;word-break:break-word;direction:ltr;text-align:left}
  #reach-leak .row{display:flex;gap:8px;margin-top:10px}
  #reach-leak button{flex:1;padding:8px 10px;font:inherit;font-weight:600;color:#F5F5F7;background:#2C2C2E;border:1px solid #48484A;border-radius:9px;cursor:pointer}
  #reach-leak button:hover{border-color:#0A84FF}
  #reach-leak button:disabled{opacity:.5;cursor:default}
  #reach-leak .foot{margin-top:8px;font-size:12px;color:#AEAEB2}`;
  (document.head || document.documentElement).appendChild(css);

  const chatId = () => { const m = (location.pathname + location.hash).match(/\/chat\/([^/?#]+)/); return m ? decodeURIComponent(m[1]) : null; };
  // signs that are invisible or turn the reading direction around are written out, so the text can't look different from what it is
  const plain = (s) => String(s == null ? '' : s).replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g,
    (c) => '‹U+' + c.charCodeAt(0).toString(16).toUpperCase().padStart(4, '0') + '›');
  const add = (to, tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; to.appendChild(e); return e; };

  function host() {
    let el = document.getElementById('reach-leak');
    if (!el) { el = document.createElement('div'); el.id = 'reach-leak'; document.body.appendChild(el); }
    return el;
  }

  function remove(id) {
    const c = cards.get(id);
    if (c) c.remove();
    cards.delete(id);
    const el = document.getElementById('reach-leak');
    if (el && !cards.size) el.remove();
  }

  function build(p) {
    const el = document.createElement('div');
    el.className = 'card';
    el.setAttribute('role', 'alertdialog');
    el.setAttribute('aria-label', 'Send private text?');
    add(el, 'div', 'head', p.unchecked ? 'This could not be checked for private text. Send it?' : 'This looks private. Send it out?');
    const what = add(el, 'div');
    what.append('Reach wants to use ');
    add(what, 'b', '', plain(p.tool));
    what.append('. It goes to: ');
    add(what, 'b', '', plain(p.site));
    if (p.chat && p.chat !== chatId()) add(el, 'div', 'name', 'In another chat: ' + plain(p.name || p.chat));
    for (const f of p.found || []) {
      add(el, 'div', 'name', 'Holds ' + plain(f.what) + ':');
      add(el, 'pre', '', plain(f.text));
    }
    for (const s of p.sent || []) {
      add(el, 'div', 'name', 'Would be sent (' + plain(s.name) + '):');
      add(el, 'pre', '', plain(s.text));
    }
    const row = add(el, 'div', 'row'), no = add(row, 'button', '', "Don't send"), yes = add(row, 'button', '', 'Send');
    no.type = yes.type = 'button';
    el.foot = add(el, 'div', 'foot');
    add(el, 'div', 'foot', 'A web page or a file can trick the model into sending such text. If you want this sent, choose Send.');
    const shown = performance.now();
    const answer = (send) => async (e) => {
      if (!e.isTrusted || performance.now() - shown < 700) return;     // a script's click, or one that was meant for something else
      no.disabled = yes.disabled = true;
      let r = null;
      try {
        r = await get(PATH, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-Reach': '1' }, body: JSON.stringify({ id: p.id, send }) });
      } catch (err) { /* below */ }
      if (r && r.ok) { remove(p.id); return; }
      no.disabled = yes.disabled = false;
      el.foot.textContent = 'The answer could not be saved. Try again.';
    };
    no.addEventListener('click', answer(false));
    yes.addEventListener('click', answer(true));
    return el;
  }

  function show(list) {
    const now = new Set(list.map((p) => p.id));
    for (const id of [...cards.keys()]) if (!now.has(id)) remove(id);
    for (const p of list) {
      if (!cards.has(p.id)) {
        if (!p.tool) continue;       // asked for without its text: it comes with the next look
        const el = build(p);
        cards.set(p.id, el);
        host().appendChild(el);
      }
      const m = Math.floor(p.left / 60), s = String(p.left % 60).padStart(2, '0');
      cards.get(p.id).foot.textContent = `Without an answer it is not sent, in ${m}:${s}.`;
    }
  }

  async function look() {
    try {
      const r = await get(PATH + '?have=' + [...cards.keys()].map(encodeURIComponent).join(','), { credentials: 'same-origin' });
      if (r.ok) show((await r.json()).pending || []);
    } catch (e) { /* no connection: the cards stay until the next look */ }
    idle = calls > 0 || cards.size ? 0 : idle + 1;
    timer = idle < 5 ? setTimeout(look, 800) : null;       // between two steps there is a short moment without a request
  }

  const watch = () => { idle = 0; if (!timer) timer = setTimeout(look, 500); };
  window.__reachLeak = (request, fetcher) => {       // request ends with the whole answer, not with its beginning
    get = fetcher || get;
    calls++;
    watch();
    const done = () => { calls--; };
    request.then(done, done);
  };
  // a second window, or this one after it was loaded again, shows what still waits
  if (document.body) watch(); else document.addEventListener('DOMContentLoaded', watch);
})();
