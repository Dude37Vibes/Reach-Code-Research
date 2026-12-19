// "What can Reach do?" On the help page (/reach/help): the search box, the examples, and inside the Reach App what the
// app has. On the chat page: the entry in the Reach menu, a quiet link on the empty chat, and an example that waits to go
// into a new chat's message box. An example is only put into the box, never sent.
(() => {
  'use strict';
  const KEY = 'reach.help.ask', KEEP_MS = 120000;     // this tab only (sessionStorage), and only for two minutes
  const RC = window.__REACH_CODE && location.origin === window.__REACH_CODE.origin ? window.__REACH_CODE : null;
  const LABEL = 'What can Reach do?';

  // In the Reach App a link to a new tab opens the outside browser, so there the help opens in the app's own window.
  function openHelp(e) {
    if (!RC) return;                                   // a browser: a new tab, like the menu's other entries
    e.preventDefault();
    if (window.__reachReplying && !confirm('A reply is still being written in this window. Open the help anyway?')) return;
    location.href = '/reach/help';
  }

  // ---------------------------------------------------------------- the help page
  if (location.pathname === '/reach/help') {
    const root = document.getElementById('reach-help');
    if (!root) return;
    const q = document.getElementById('hp-q'), none = document.getElementById('hp-none');
    const filter = () => {
      const words = q.value.toLowerCase().split(/\s+/).filter(Boolean);
      let any = false;
      for (const s of root.querySelectorAll('.hp-group')) {
        let n = 0;
        for (const f of s.querySelectorAll('.hp-f')) {
          const show = words.every((w) => (f.dataset.s || '').includes(w));
          f.hidden = !show;
          if (show) n++;
        }
        s.hidden = !n;
        any = any || n > 0;
      }
      none.hidden = any;
    };
    if (q) {
      q.hidden = false;
      q.addEventListener('input', filter);
      q.addEventListener('keydown', (e) => { if (e.key === 'Escape') { q.value = ''; filter(); } });
      if (q.value) filter();                           // the browser kept the words when going back to this page
    }
    root.addEventListener('click', (e) => {
      const b = e.target.closest('button.hp-try');
      if (!b) return;
      try {
        sessionStorage.setItem(KEY, JSON.stringify({ text: b.dataset.ask || '', at: Date.now() }));
      } catch (err) {
        none.textContent = 'This browser keeps nothing for the next page, so the example can’t be carried over. Copy it instead.';
        none.hidden = false;
        return;
      }
      location.href = '/#/';                           // a new chat
    });
    // Inside the Reach App: the app is there, and the app says which add-ons it has.
    const mark = (key, status, word) => {
      for (const li of root.querySelectorAll('.hp-need')) {
        if (li.dataset.need !== key) continue;
        li.className = 'hp-need s-' + status;
        li.querySelector('.hp-st').textContent = word;
      }
    };
    if (RC) {
      mark('app', 'ok', 'ready');
      fetch('http://127.0.0.1:' + RC.port + '/rc/addons', {
        method: 'POST', cache: 'no-store', body: '{}',
        headers: { 'Content-Type': 'application/json', 'X-Reach-Code-Secret': RC.secret },
      }).then((r) => r.json()).then((j) => {
        for (const a of (j && j.addons) || []) {
          if (a.installed && a.active) mark('addon:' + a.id, 'ok', 'ready');
          else mark('addon:' + a.id, 'no', a.installed ? 'quit the Reach App and open it again' : 'not installed');
        }
      }).catch(() => { /* an older app: the marks stay "needed" */ });
    }
    return;
  }

  // ---------------------------------------------------------------- the chat page
  const chatId = () => /\/chat\/[^/?#]+/.test(location.pathname + location.hash);
  const css = document.createElement('style');
  css.textContent = '#reach-help-hint{margin:14px 0 0;text-align:center;font-size:13px}' +
    '#reach-help-hint a{color:inherit;opacity:.55;text-decoration:none}#reach-help-hint a:hover{opacity:1;text-decoration:underline}';
  (document.head || document.documentElement).appendChild(css);

  function helpLink(text) {
    const a = document.createElement('a');
    a.href = '/reach/help'; a.target = '_blank'; a.textContent = text;
    a.addEventListener('click', openHelp);
    return a;
  }
  function addMenuEntry() {
    const list = document.getElementById('reach-menu-list');
    if (!list || document.getElementById('reach-help-link')) return;
    const a = helpLink(LABEL);
    a.id = 'reach-help-link';
    a.addEventListener('click', () => { list.hidden = true; });
    list.insertBefore(a, list.querySelector('a[href="/reach/account"]') || null);
  }
  // under the wordmark of the empty chat (reach.js marks its heading); it goes when the chat has messages
  function addHint() {
    const h = document.querySelector('.reach-hero-text'), old = document.getElementById('reach-help-hint');
    if (!h || !h.parentElement) { if (old) old.remove(); return; }
    if (old && h.parentElement.contains(old)) return;
    if (old) old.remove();
    const p = document.createElement('p');
    p.id = 'reach-help-hint';
    p.appendChild(helpLink(LABEL));
    h.parentElement.appendChild(p);
  }

  // the box a new message is written in: the lowest one on the page (as in reach-code.js)
  const mainBox = () => [...document.querySelectorAll('.cm-content, textarea')]
    .filter((x) => !x.closest('#rc-bar, #rc-dock, #rc-pop, #rc-info') && x.getClientRects().length)
    .sort((a, z) => z.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom)[0];
  function boxText(box) {
    if (box instanceof HTMLTextAreaElement) return box.value;
    const lines = [...box.querySelectorAll('.cm-line')];
    const text = (el) => [...el.childNodes].filter((n) => !(n.nodeType === 1 && n.classList.contains('cm-placeholder'))).map((n) => n.textContent).join('');
    return lines.length ? lines.map(text).join('\n') : text(box);
  }
  // put text in the box the way typing would (as reach.js does); what the user has typed already stays, above it
  function put(box, ask) {
    const cur = boxText(box);
    if (cur.includes(ask.trim())) return;              // there already: the page was loaded again
    const all = cur.trim() ? cur.replace(/\s+$/, '') + '\n\n' + ask : ask;
    box.focus();
    if (box instanceof HTMLTextAreaElement) {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(box, all);
      box.dispatchEvent(new Event('input', { bubbles: true }));
      return;
    }
    document.execCommand('selectAll');
    document.execCommand('insertText', false, all);
  }
  // An example from the help page. It waits until the message has been sent (the address then names the chat) or two
  // minutes have passed, because reach.js may load the page once more right after the start. Once it has been in the box,
  // a box without it (cleared, changed, or another chat opened) means the user is done with it: it isn't put in again.
  function takeExample() {
    let p = null;
    try { p = JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch (e) { p = null; }
    if (!p) return;
    const drop = () => { try { sessionStorage.removeItem(KEY); } catch (e) { /* nothing to drop */ } };
    if (typeof p.text !== 'string' || !p.text.trim() || !(Date.now() - p.at < KEEP_MS && Date.now() >= p.at - 5000) || chatId()) { drop(); return; }
    let tries = 0, seen = false, watch = null, t = 0;
    const end = () => { clearInterval(t); if (watch) watch.disconnect(); removeEventListener('pagehide', look); drop(); };
    // at once when the box changes: reach.js loads the page again as soon as the box is empty, before a timer would come
    function look() {
      const box = mainBox();
      if (box && boxText(box).includes(p.text.trim())) seen = true;
      else if (seen) { end(); scrub(); addEventListener('pagehide', scrub); }      // also what the page writes when it goes (beforeunload)
    }
    // the chat page (SvelteKit) keeps the box's state of each page in this tab and puts it back when that page is loaded again
    function scrub() {
      try {
        const k = 'sveltekit:snapshot', s = JSON.parse(sessionStorage.getItem(k) || 'null'), w = JSON.stringify(p.text.trim()).slice(1, -1);
        if (!s || typeof s !== 'object') return;
        const old = Object.keys(s).filter((i) => JSON.stringify(s[i]).includes(w));
        old.forEach((i) => delete s[i]);
        if (old.length) sessionStorage.setItem(k, JSON.stringify(s));
      } catch (e) { /* nothing kept to take it out of */ }
    }
    t = setInterval(() => {
      if (chatId() || Date.now() - p.at > KEEP_MS) { end(); return; }
      const box = mainBox();
      if (tries < 0) { look(); return; }               // put in already: waiting for the send, or for the user to take it out
      if (box) {
        put(box, p.text); tries = -1;
        watch = new MutationObserver(look);
        watch.observe(box.closest('form') || document.body, { childList: true, characterData: true, subtree: true });
        addEventListener('pagehide', look);
        look();                                         // seen at once: the user may take it out before the next change
      } else if (++tries > 80) end();                  // no box in 20 seconds
    }, 250);
  }

  const tick = () => { addMenuEntry(); addHint(); };
  setInterval(tick, 1000);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { tick(); takeExample(); });
  else { tick(); takeExample(); }
})();
