/* Fit the portrait within the original note footprint. */
(() => {
  const root = document.documentElement;
  const dialog = document.querySelector('#site-update-notice');
  if (!dialog) return;
  const note = dialog.querySelector('.station-note');
  if (!note) return;
  const photoWindow = note.querySelector('.station-photo-window');
  if (!photoWindow) return;
  const counter = note.querySelector('figcaption span');
  if (counter) {
    let index = 0;
    const total = photoWindow.childElementCount;
    function describe() {
      photoWindow.setAttribute('aria-description', photoWindow.firstElementChild.alt);
      counter.textContent = (index + 1) + ' / ' + total;
    }
    describe();
    photoWindow.addEventListener('click', () => {
      photoWindow.firstElementChild.setAttribute('aria-hidden', 'true');
      photoWindow.append(photoWindow.firstElementChild);
      photoWindow.firstElementChild.removeAttribute('aria-hidden');
      index = (index + 1) % total;
      describe();
    });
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
      for (let height=Math.floor(Math.min(maxHeight,width*(counter ? 1 : 1.3))); height>=Math.max(oldHeight,width*.87); height-=3) {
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
  window.addEventListener('resize',queueFit);
  document.fonts.ready.then(queueFit);
  document.fonts.addEventListener('loadingdone',()=>{lastFit='';queueFit();});
})();
