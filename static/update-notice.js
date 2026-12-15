/* Readers open the notice themselves. Both languages share one edition. */
(function () {
  'use strict';
  const KEY = 'skytical:update-notice:read:v1';
  function unread(version, read) {
    return Boolean(version) && version !== read;
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {unread, KEY};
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
  for (const item of data.items) {
    if (!item || typeof item.title !== 'string' || typeof item.copy !== 'string') continue;
    const article = document.createElement('article'); article.className = 'update';
    if (item.highlight === true) article.classList.add('update-highlight');
    const heading = document.createElement('div'); heading.className = 'update-heading';
    if (/^\d{4}-\d{2}-\d{2}$/.test(item.date)) {
      const date = document.createElement('time'); date.className = 'update-date'; date.dateTime = item.date; date.textContent = item.date.slice(5).replace('-', '/'); heading.append(date);
    }
    const title = document.createElement('h3'); title.textContent = item.title; heading.append(title);
    const copy = document.createElement('p');
    const message = item.copy.startsWith(item.title + '，') ? item.copy.slice(item.title.length + 1) : item.copy;
    const {label, href} = item.link || {};
    const linkStart = typeof label === 'string' && label ? message.indexOf(label) : -1;
    if (linkStart >= 0 && typeof href === 'string' && /^https:\/\/[^/\s]/i.test(href)) {
      const link = document.createElement('a');
      link.href = href;
      link.textContent = label;
      copy.append(message.slice(0, linkStart), link, message.slice(linkStart + label.length));
    } else copy.textContent = message;
    article.append(heading, copy); dialog.querySelector('[data-notice-items]').append(article);
  }
  if (data.station && typeof data.station.message === 'string' && data.station.message.trim()) {
    const message = data.station.message;
    const target = dialog.querySelector('[data-station-message]');
    const parts = [];
    const tokens = [
      {at: message.indexOf('neo'), text: 'neo', kind: 'name'},
      {at: message.indexOf(data.ui.emailLabel), text: data.ui.emailLabel, kind: 'email'}
    ].filter(token => token.at >= 0).sort((a, b) => a.at - b.at);
    let position = 0;
    for (const token of tokens) {
      if (token.at < position) continue;
      parts.push(document.createTextNode(message.slice(position, token.at)));
      if (token.kind === 'name') {
        const name = document.createElement('span'); name.className = 'neo-signature';
        for (const letter of 'neo') {const glyph = document.createElement('span'); glyph.textContent = letter; name.append(glyph);}
        parts.push(name);
      } else if (/^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(data.station.email || '')) {
        const link = document.createElement('a'); link.href = 'mailto:' + data.station.email; link.textContent = token.text; parts.push(link);
      } else parts.push(document.createTextNode(token.text));
      position = token.at + token.text.length;
    }
    parts.push(document.createTextNode(message.slice(position)));
    target.replaceChildren(...parts);
    dialog.querySelector('.station-note').hidden = false;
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
