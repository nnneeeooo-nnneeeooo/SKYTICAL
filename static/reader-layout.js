/* Fit the portrait within the original note footprint. */
(() => {
  const root = document.documentElement;
  const dialog = document.querySelector('#site-update-notice');
  if (!dialog) return;
  const note = dialog.querySelector('.station-note');
  if (!note) return;
  const photoWindow = note.querySelector('.station-photo-window');
  if (!photoWindow) return;
  const multiple = photoWindow.hasAttribute('data-stack');
  if (multiple) {
    const cards = photoWindow.querySelector('.station-cards');
    const photos = Array.from(cards.children);
    let index = 0;
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    let drag = null;
    let suppressClick = false;

    function turn(step) {
      const total = photos.length;
      for (const offset of [-1, 0, 1]) {
        const photo = photos[(index + offset + total) % total];
        photo.removeAttribute('data-side');
        photo.setAttribute('aria-hidden', 'true');
      }
      index = (index + step + total) % total;
      photos[(index + total - 1) % total].dataset.side = 'left';
      photos[(index + 1) % total].dataset.side = 'right';
      photos[index].dataset.side = 'front';
      photos[index].removeAttribute('aria-hidden');
    }
    turn(0);

    photoWindow.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      turn(event.key === 'ArrowRight' ? 1 : -1);
    });
    photoWindow.addEventListener('click', event => {
      if (event.detail && suppressClick) return;
      const button = event.target.closest('[data-step]');
      if (button) turn(Number(button.dataset.step));
      else if (event.target.closest('img')) turn(event.target.dataset.side === 'left' ? -1 : 1);
    });

    // A trackpad gesture produces a stream of wheel events, including momentum.
    let wheelDistance = 0;
    let lastWheel = -Infinity;
    photoWindow.addEventListener('wheel', event => {
      if (event.ctrlKey || Math.abs(event.deltaX) <= Math.abs(event.deltaY)) return;
      event.preventDefault();
      if (event.timeStamp - lastWheel > 180) wheelDistance = 0;
      lastWheel = event.timeStamp;
      if (wheelDistance === null) return;
      wheelDistance += event.deltaX * (event.deltaMode === 0 ? 1 : 16);
      if (Math.abs(wheelDistance) >= 24) {
        turn(Math.sign(wheelDistance));
        wheelDistance = null;
      }
    }, {passive: false});

    photoWindow.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0 || drag) return;
      suppressClick = false;
      drag = {id: event.pointerId, x: event.clientX, y: event.clientY};
      // Capture on the hit element so taps still select that particular card.
      event.target.setPointerCapture(event.pointerId);
    });
    photoWindow.addEventListener('pointermove', event => {
      if (event.pointerId !== drag?.id) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!suppressClick && Math.max(Math.abs(dx), Math.abs(dy)) < 6) return;
      suppressClick = true;
      if (Math.abs(dx) <= Math.abs(dy) || reduced.matches) return;
      cards.classList.add('dragging');
      cards.style.setProperty('--drag', Math.max(-32, Math.min(32, dx * .55)) + 'px');
    });
    function release(event) {
      if (event.pointerId !== drag?.id) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      drag = null;
      cards.classList.remove('dragging');
      cards.style.removeProperty('--drag');
      if (event.type !== 'pointerup' || Math.max(Math.abs(dx), Math.abs(dy)) < 6) return;
      suppressClick = true;
      if (Math.abs(dx) > Math.max(16, Math.abs(dy) * 1.2)) turn(dx < 0 ? 1 : -1);
    }
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      photoWindow.addEventListener(type, release);
    }
  }
  let lastFit = '';
  function fitPortrait() {
    if (!dialog.open || note.hidden) return;
    const fitKey = [note.clientWidth, root.dataset.theme, document.fonts.status].join(':');
    if (lastFit === fitKey) return;
    note.classList.remove('station-photo-fit');
    const rect = note.getBoundingClientRect();
    const figure = note.querySelector('.station-portrait');
    const text = note.querySelector('[data-station-message]');
    const heading = note.querySelector('h3');
    const oldWidth = figure.getBoundingClientRect().width;
    const oldHeight = photoWindow.getBoundingClientRect().height;
    const limit = rect.bottom - parseFloat(getComputedStyle(note).paddingBottom);
    note.style.setProperty('--note-height', rect.height + 'px');
    note.dataset.originalHeight = String(rect.height);
    note.classList.add('station-photo-fit');
    let best = {width:oldWidth,height:oldHeight,area:0};
    const maxWidth = Math.min(rect.width*.42, oldWidth*1.8);
    const maxHeight = Math.min(rect.height-50, oldHeight*1.8);
    for (let width=Math.floor(maxWidth); width>=oldWidth; width-=2) {
      for (let height=Math.floor(Math.min(maxHeight,width*(multiple ? 1 : 1.3))); height>=Math.max(oldHeight,width*.87); height-=3) {
        if (width*height<=best.area) continue;
        note.style.setProperty('--photo-width',width+'px');
        note.style.setProperty('--photo-height',height+'px');
        note.style.setProperty('--photo-lift',-(heading.getBoundingClientRect().height+parseFloat(getComputedStyle(heading).marginBottom))+'px');
        if (Math.max(text.getBoundingClientRect().bottom,figure.getBoundingClientRect().bottom)<=limit+.5) best={width,height,area:width*height};
      }
    }
    note.style.setProperty('--photo-width',best.width+'px');
    note.style.setProperty('--photo-height',best.height+'px');
    note.style.setProperty('--photo-lift',-(heading.getBoundingClientRect().height+parseFloat(getComputedStyle(heading).marginBottom))+'px');
    lastFit = fitKey;
  }
  let frame;
  function queueFit(){cancelAnimationFrame(frame);frame=requestAnimationFrame(fitPortrait);}
  new MutationObserver(queueFit).observe(dialog,{attributes:true,attributeFilter:['open']});
  new MutationObserver(queueFit).observe(root,{attributes:true,attributeFilter:['data-theme']});
  window.addEventListener('resize',queueFit);
  document.fonts.ready.then(queueFit);
  document.fonts.addEventListener('loadingdone',()=>{lastFit='';queueFit();});
})();
