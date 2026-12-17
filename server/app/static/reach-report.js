// "Something went wrong": the window that makes a problem report. The gateway collects and cleans the files (report.py), this
// shows them, and what is ticked is saved on this device as one .zip. Nothing is sent to anyone.
// Loaded by the chat page, and by /reach/report for when the chat page doesn't load.
(function () {
  'use strict';
  // the last 50 errors of this page: they are kept in memory only, until a report asks for them
  const errors = window.__reachErrors = window.__reachErrors || [];
  const keep = (text, place) => { errors.push({ time: new Date().toISOString(), text: String(text).slice(0, 1500), place: String(place || location.pathname).slice(0, 300) }); if (errors.length > 50) errors.shift(); };
  const say = (x) => (x && x.stack ? x.stack : typeof x === 'object' && x ? (x.message || String(x)) : String(x));
  window.addEventListener('error', (e) => { if (e.message) keep(say(e.error || e.message), (e.filename || '') + ':' + (e.lineno || 0)); });
  window.addEventListener('unhandledrejection', (e) => keep(say(e.reason), 'a promise'));
  for (const kind of ['error', 'warn']) {
    const was = console[kind].bind(console);
    console[kind] = (...a) => { try { keep(a.map(say).join(' '), 'console.' + kind); } catch (e) { /* the message still goes out */ } was(...a); };
  }

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const kb = (t) => { const n = new Blob([t]).size; return n < 1024 ? n + ' bytes' : (n < 1048576 ? Math.round(n / 1024) + ' KB' : (n / 1048576).toFixed(1) + ' MB'); };
  const post = (part, body) => fetch('/reach/api/report' + part, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-Reach': '1' }, body: JSON.stringify(body) });
  const chatId = () => { const m = (location.pathname + location.hash).match(/\/chat\/([^/?#]+)/); return m ? decodeURIComponent(m[1]) : null; };

  // the Reach App's part: its log, the last map compile and this PC
  async function fromApp() {
    const RC = window.__REACH_CODE;
    if (!RC || RC.origin !== location.origin) return null;
    try {
      const r = await fetch('http://127.0.0.1:' + RC.port + '/rc/report', { method: 'POST', cache: 'no-store', body: '{}', headers: { 'Content-Type': 'application/json', 'X-Reach-Code-Secret': RC.secret } });
      return r.ok ? await r.json() : { version: RC.version };
    } catch (e) { return { version: RC.version }; }
  }

  // before: saves the chat on screen to the account first, so that the report has its newest messages (reach.js)
  window.__reachReport = function (before) {
    if (document.getElementById('reach-report-dlg')) return;
    const chat = chatId(), d = document.createElement('div'), from = document.activeElement;
    d.id = 'reach-report-dlg'; d.className = 'reach-dlg';
    const end = () => { document.removeEventListener('keydown', onKey, true); d.remove(); if (from && from.focus) from.focus(); };
    const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); end(); } };
    document.addEventListener('keydown', onKey, true);
    const first = (text) => {
      d.innerHTML = `<div class="box" role="dialog" aria-modal="true" aria-labelledby="reach-report-t"><h3 id="reach-report-t">Something went wrong</h3>
        <p>This makes a file that helps to find the fault. You save it on this device. <b>Reach sends it nowhere.</b></p>
        <label class="reach-report-what">What happened? (optional)<textarea rows="4"></textarea></label>
        ${chat ? '<label><input type="checkbox" checked> Include this chat</label>' : ''}
        <p class="reach-report-err" role="alert"></p>
        <div class="row"><button class="no">Cancel</button><span></span><button class="ok">Next: look at the files</button></div></div>`;
      const what = d.querySelector('textarea'), go = d.querySelector('.ok');
      what.value = text || '';
      d.querySelector('.no').onclick = end;
      go.onclick = async () => {
        go.disabled = true; go.textContent = 'Collecting…';
        const tick = d.querySelector('input[type=checkbox]'), withChat = !!tick && tick.checked;
        try {
          if (withChat && before) await Promise.race([before(), new Promise((r) => setTimeout(r, 5000))]).catch(() => {});
          const r = await post('', { what: what.value, chat: withChat ? chat : null, errors, app: await fromApp() });
          const j = await r.json();
          if (!r.ok) throw new Error(j.error || 'error ' + r.status);
          second(j.files, what.value, withChat && !j.chat);
        } catch (e) {
          go.disabled = false; go.textContent = 'Next: look at the files';
          d.querySelector('.reach-report-err').textContent = 'The files couldn’t be collected: ' + (e.message || e) + ' On the PC with Reach Server, the Start menu has “Save a problem report”, which works without this page.';
        }
      };
      what.focus();
    };
    const second = (files, text, noChat) => {
      d.innerHTML = `<div class="box reach-report-files" role="dialog" aria-modal="true" aria-labelledby="reach-report-t"><h3 id="reach-report-t">What goes into the file</h3>
        <p>Names, keys and addresses at home were replaced by a program. Look at a file by clicking its name, and untick what you want to leave out.</p>
        ${noChat ? '<p>This chat isn’t in your account yet, so it can’t be included.</p>' : ''}
        <div>${files.map((f, i) => `<div class="reach-report-row"><input type="checkbox" checked data-i="${i}" aria-label="Include ${esc(f.name)}"><button data-look="${i}" aria-expanded="false">${esc(f.name)}</button><small>${esc(f.about)}, ${kb(f.text)}</small></div><pre hidden></pre>`).join('')}</div>
        <p class="reach-report-err" role="alert"></p>
        <div class="row"><button class="no">Back</button><span></span><button class="ok">Save the file</button></div></div>`;
      d.querySelectorAll('[data-look]').forEach((b) => {
        b.onclick = () => { const p = b.parentElement.nextElementSibling; if (!p.textContent) p.textContent = files[b.dataset.look].text; p.hidden = !p.hidden; b.setAttribute('aria-expanded', String(!p.hidden)); };
      });
      d.querySelector('.no').onclick = () => first(text);
      const save = d.querySelector('.ok');
      save.onclick = async () => {
        const keepThese = [...d.querySelectorAll('input[data-i]')].filter((x) => x.checked).map((x) => ({ name: files[x.dataset.i].name, text: files[x.dataset.i].text }));
        save.disabled = true;
        try {
          const r = await post('/save', { files: keepThese });
          if (!r.ok) throw new Error('error ' + r.status);
          const name = ((r.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/) || [])[1] || 'reach-report.zip';
          const a = document.createElement('a'), url = URL.createObjectURL(await r.blob());
          a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000);
          d.querySelector('.box').innerHTML = `<h3>The file is saved</h3><p>${esc(name)} is with your downloads on this device. Reach has sent it nowhere: pass it on yourself if you want help.</p><div class="row"><span></span><button class="ok">Close</button></div>`;
          d.querySelector('.ok').onclick = end; d.querySelector('.ok').focus();
        } catch (e) { save.disabled = false; d.querySelector('.reach-report-err').textContent = 'The file couldn’t be saved: ' + (e.message || e); }
      };
      save.focus();
    };
    first('');
    document.body.appendChild(d);
    d.querySelector('textarea').focus();
  };
})();
