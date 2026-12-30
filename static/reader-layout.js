/* Fit the portrait within the original note footprint. */
(() => {
  const root = document.documentElement;
  const dialog = document.querySelector('#site-update-notice');
  if (!dialog) return;
  const note = dialog.querySelector('.station-note');
  if (!note) return;
  const originalPhoto = note.querySelector('.station-portrait img');
  const photoWindow = document.createElement('span');
  photoWindow.className = 'station-photo-window';
  originalPhoto.before(photoWindow);
  photoWindow.append(originalPhoto);
  let lastFit = '';
  function fitPortrait() {
    if (!dialog.open || note.hidden) return;
    const fitKey = [note.clientWidth, root.dataset.theme, document.fonts.status].join(':');
    if (lastFit === fitKey) return;
    note.classList.remove('station-photo-fit');
    const rect = note.getBoundingClientRect();
    const figure = note.querySelector('.station-portrait');
    const photo = figure.querySelector('img');
    const text = note.querySelector('[data-station-message]');
    const heading = note.querySelector('h3');
    const oldWidth = figure.getBoundingClientRect().width;
    const oldHeight = photo.getBoundingClientRect().height;
    const limit = rect.bottom - parseFloat(getComputedStyle(note).paddingBottom);
    note.style.setProperty('--note-height', rect.height + 'px');
    note.dataset.originalHeight = String(rect.height);
    note.classList.add('station-photo-fit');
    let best = {width:oldWidth,height:oldHeight,area:0};
    const maxWidth = Math.floor(Math.min(rect.width*.42, oldWidth*1.8));
    const maxHeight = Math.min(rect.height-50, oldHeight*1.8);
    const headingMargin = parseFloat(getComputedStyle(heading).marginBottom);
    // Keep the original widest-first grid: titles and captions can rewrap
    // between widths, so a narrower portrait need not be a better fit.
    for (let width = maxWidth; width >= oldWidth; width -= 2) {
      const tallest = Math.floor(Math.min(maxHeight, width * 1.3));
      if (width * tallest <= best.area) break;
      const shortest = Math.max(oldHeight, width * .87, Math.floor(best.area / width) + 1);
      let high = Math.floor((tallest - shortest) / 3);
      if (high < 0) continue;

      // At a fixed width the heading and caption stay put. A taller
      // right float can only take space away from additional text lines.
      note.style.setProperty('--photo-width', width + 'px');
      let lifted = false;
      function fits(step) {
        note.style.setProperty('--photo-height', (tallest - step * 3) + 'px');
        if (!lifted) {
          const lift = heading.getBoundingClientRect().height + headingMargin;
          note.style.setProperty('--photo-lift', -lift + 'px');
          lifted = true;
        }
        return text.getBoundingClientRect().bottom <= limit + .5 &&
          figure.getBoundingClientRect().bottom <= limit + .5;
      }
      if (width === maxWidth && fits(0)) {
        best = {width, height:tallest, area:width * tallest};
        break;
      }
      // Discard the whole column if even its shortest contender overflows.
      if (!fits(high)) continue;
      let low = 0;
      while (low < high) {
        const mid = Math.floor((low + high) / 2);
        if (fits(mid)) high = mid;
        else low = mid + 1;
      }
      const height = tallest - high * 3;
      best = {width, height, area:width * height};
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
