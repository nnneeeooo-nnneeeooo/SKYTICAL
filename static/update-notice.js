/* Readers open the notice themselves. Both languages share one edition. */
(function () {
  'use strict';
  const KEY = 'skytical:update-notice:read:v1';
  function unread(version, read) {
    return Boolean(version) && version !== read;
  }
  // Keep names in the copy as plain text. Aircraft names such as A320neo
  // must not acquire the editor's name styling.
  function noticeTokens(text, station = false) {
    const signoff = station && /(?:^|\n)[ \t]*neo\s*$/.exec(text);
    const last = signoff ? signoff.index + signoff[0].indexOf('neo') : -1;
    const tokens = [];
    for (const match of text.matchAll(/\b(?:SKYTICAL|neo)\b/g)) {
      const at = match.index;
      if (/[@/]/.test(text[at - 1] || '') || /^(?:@|\.[a-z])/i.test(text.slice(at + match[0].length))) continue;
      const kind = at === last ? 'signoff' : match[0] === 'neo' ? 'name' : 'brand';
      tokens.push({at, text: match[0], kind});
    }
    return tokens;
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {unread, KEY, noticeTokens};
  if (typeof document === 'undefined') return;
  const dialog = document.getElementById('site-update-notice');
  const source = document.getElementById('site-update-data');
  if (!dialog || !source || typeof dialog.showModal !== 'function') return;
  let data;
  try { data = JSON.parse(source.textContent); } catch (_) { return; }
  if (!Array.isArray(data.items) || !data.ui) return;
  let memory = null;
  let opener = null;
  let wingTimer;
  const wing = dialog.querySelector('[data-notice-wing]');
  function playWing() {
    if (!wing || window.matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.dataset.theme === '8bit') return;
    wing.classList.remove('is-playing');
    void wing.offsetWidth;
    wing.classList.add('is-playing');
    clearTimeout(wingTimer);
    wingTimer = setTimeout(() => wing.classList.remove('is-playing'), 2400);
  }
  wing?.addEventListener('click', playWing);
  wing?.addEventListener('pointerenter', event => {if (event.pointerType === 'mouse' && !wing.classList.contains('is-playing')) playWing();});
  const buttons = document.querySelectorAll('[data-notice-open]');
  function syncRead() {
    let read = memory;
    try { read = localStorage.getItem(KEY) || memory; } catch (_) {}
    for (const button of buttons) {
      const pending = unread(data.version, read);
      button.toggleAttribute('data-unread', pending);
      const suffix = document.documentElement.lang.startsWith('zh') ? '（未讀）' : ' (unread)';
      button.setAttribute('aria-label', button.title + (pending ? suffix : ''));
    }
  }
  window.addEventListener('storage', syncRead);
  window.addEventListener('pageshow', syncRead);
  syncRead();
  function openNotice(trigger) {
    if (dialog.open || document.querySelector('dialog[open]')) return;
    opener = trigger;
    try {dialog.showModal();} catch (_) {return;}
    requestAnimationFrame(playWing);
    memory = data.version;
    try {localStorage.setItem(KEY, memory);} catch (_) {}
    syncRead();
    document.dispatchEvent(new Event('notice-open'));
  }
  function appendCopy(target, text, {station = false, label, href} = {}) {
    const tokens = noticeTokens(text, station);
    const at = label && href ? text.indexOf(label) : -1;
    if (at >= 0) {
      tokens.unshift({at, text: label, kind: 'link'});
      tokens.sort((a, b) => a.at - b.at);
    }
    let pos = 0;
    for (const token of tokens) {
      if (token.at < pos) continue;
      target.append(text.slice(pos, token.at));
      const node = document.createElement(token.kind === 'link' ? 'a' : 'span');
      if (token.kind === 'link') {
        node.href = href;
        node.textContent = token.text;
      } else if (token.kind === 'name') {
        node.className = 'neo-signature';
        for (const letter of token.text) {
          const glyph = document.createElement('span');
          glyph.textContent = letter;
          node.append(glyph);
        }
      } else {
        node.className = token.kind === 'brand' ? 'station-brand' : 'station-signoff';
        node.textContent = token.text;
      }
      target.append(node);
      pos = token.at + token.text.length;
    }
    target.append(text.slice(pos));
  }
  for (const item of data.items) {
    if (!item || typeof item.title !== 'string' || typeof item.copy !== 'string') continue;
    const article = document.createElement('article'); article.className = 'update';
    if (item.highlight === true) article.classList.add('update-highlight');
    const heading = document.createElement('div'); heading.className = 'update-heading';
    if (/^\d{4}-\d{2}-\d{2}$/.test(item.date)) {
      const date = document.createElement('time'); date.className = 'update-date'; date.dateTime = item.date; date.textContent = item.date.slice(5).replace('-', '/'); heading.append(date);
    }
    const title = document.createElement('h3'); appendCopy(title, item.title); heading.append(title);
    const copy = document.createElement('p');
    const message = item.copy.startsWith(item.title + '，') ? item.copy.slice(item.title.length + 1) : item.copy;
    const {label, href} = item.link || {};
    const valid = typeof label === 'string' && typeof href === 'string' && /^https:\/\/[^/\s]/i.test(href);
    appendCopy(copy, message, valid ? {label, href} : {});
    article.append(heading, copy); dialog.querySelector('[data-notice-items]').append(article);
  }
  if (data.station && typeof data.station.message === 'string' && data.station.message.trim()) {
    const message = data.station.message;
    const target = dialog.querySelector('[data-station-message]');
    const email = data.station.email;
    const href = /^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(email || '') ? 'mailto:' + email : '';
    appendCopy(target, message, {station: true, label: data.ui.emailLabel, href});
    const note = dialog.querySelector('.station-note');
    // Discourage casual saving only. Public assets and screen pixels remain accessible.
    if (location.protocol === 'file:') {
      note.querySelectorAll('.station-portrait, .station-signoff').forEach(el => el.remove());
    }
    for (const type of ['contextmenu', 'dragstart']) {
      note.addEventListener(type, event => {
        if (event.target.closest('.station-photo-window, .station-signoff')) event.preventDefault();
      });
    }
    dialog.addEventListener('keydown', event => {
      if (dialog.open && (event.ctrlKey || event.metaKey) && !event.altKey &&
          event.key.toLowerCase() === 's' && note.querySelector('.station-portrait, .station-signoff')) {
        event.preventDefault();
      }
    });
    note.hidden = false;
  }
  if (!dialog.querySelector('.update') && dialog.querySelector('.station-note').hidden) return;
  document.querySelectorAll('[data-notice-open]').forEach(button => {
    button.hidden = false;
    button.addEventListener('click', event => {
      if (!event.isTrusted) return;
      const menu = button.closest('details');
      if (menu) menu.open = false;
      openNotice(menu ? menu.querySelector('summary') : button);
    });
  });
  let backdropPointer = null;
  let dismissOnClick = false;
  function outside(event) {
    const rect = dialog.getBoundingClientRect();
    return event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom);
  }
  dialog.addEventListener('pointerdown', event => {
    dismissOnClick = false;
    backdropPointer = event.isPrimary && event.button === 0 && outside(event) ? event.pointerId : null;
  });
  dialog.addEventListener('pointerup', event => {
    dismissOnClick = backdropPointer === event.pointerId && outside(event);
    backdropPointer = null;
  });
  // Keep the modal present through the synthesized touch click, avoiding click-through.
  dialog.addEventListener('click', event => {
    if (dismissOnClick && outside(event) && dialog.open) {
      event.preventDefault();
      dialog.close();
    }
    dismissOnClick = false;
  });
  dialog.addEventListener('pointercancel', () => {backdropPointer = null; dismissOnClick = false;});
  dialog.querySelectorAll('[data-notice-close]').forEach(button => button.addEventListener('click', () => dialog.close()));
  dialog.addEventListener('close', () => {
    document.dispatchEvent(new Event('notice-close'));
    clearTimeout(wingTimer);
    wing?.classList.remove('is-playing');
    if (opener instanceof HTMLElement && opener !== document.body && opener.isConnected) opener.focus({preventScroll: true});
    else document.querySelector('.brand-link')?.focus({preventScroll: true});
  });
}());
