(() => {
  'use strict';
  const start = Date.parse('2026-12-30T00:00:00+08:00'),
    midnight = Date.parse('2027-01-01T00:00:00+08:00'),
    end = Date.parse('2027-01-04T00:00:00+08:00');

  const now = Date.now;
  const space = document.querySelector('.ny27-space');
  if (now() < start || now() >= end) {
    space?.remove();
    return;
  }
  const en = document.documentElement.lang.startsWith('en');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const tau = Math.PI * 2;
  function R(i) {
    const n = Math.sin(i * 71.759 + 3.23) * 43758.5453;
    return n - Math.floor(n);
  }
  const plane = new Path2D(
    'M32 0 Q31 -3 20 -3 L9 -3 -8 -20 -14 -20 -6 -3 -21 -2 -27 -9 -31 -9 -28 0 -31 9 -27 9 -21 2 -6 3 -14 20 -8 20 9 3 20 3 Q31 3 32 0',
  );
  function sky(c, w, h) {
    const rect = (x, y, b, a, col) => {
      c.fillStyle = col;
      c.fillRect(x, y, b, a);
    };
    const poly = (col, ...pts) => {
      c.fillStyle = col;
      c.beginPath();
      for (let i = 0; i < pts.length; i += 2) c.lineTo(pts[i], pts[i + 1]);
      c.closePath();
      c.fill();
    };
    const g = c.createLinearGradient(0, 0, 0, h);
    ['#070d29', '#162552', '#42386b', '#cf6571', '#ffc073'].forEach((v, i) =>
      g.addColorStop([0, 0.42, 0.66, 0.86, 1][i], v),
    );
    rect(0, 0, w, h, g);
    for (let i = 0; i < w * 0.32; i++) {
      const x = R(i) * w,
        y = R(i + 981) * h * 0.75,
        r = R(i + 508) ** 5 * 1.7 + 0.45;
      rect(x, y, r, r, '#fff9de99');
      if (r > 1.95) {
        rect(x - 3, y + 0.6, 8, 0.7, '#ffecca');
        rect(x + 0.6, y - 3, 0.7, 8, '#ffecca');
      }
    }
    for (let j = 0; j < 3; j++) {
      const u = j + 1;
      for (let i = 0, x = 0; x < w; i++) {
        let k = i + 419 * u,
          b = (6 + R(k) * 17) * (0.55 + 0.18 * u),
          a = (0.05 + 0.045 * j + 0.17 * R(k + 100)) * h;
        if (x < w * 0.43) a *= 0.48;
        let y = h - a,
          base = ['#594269', '#2b2851', '#101936'][j];
        rect(x, y, b, a, base);
        rect(x, y, b, 1, '#ffac8355');
        if (R(k) > 0.73) {
          rect(x + b * 0.5, y - 9, 1, 10, base);
          rect(x + b * 0.5, y - 9, 1.6, 1.6, '#ff6249');
        }
        for (let l = 2; l < b - 2; l += 4)
          for (let m = 4; m < a; m += 5)
            if (R(k * 111 + l * 32 + m) > 0.69)
              rect(x + l, y + m, 1.8, 1.4, ['#f5b19999', '#fccea997', '#a6ceeecc'][j]);
        x += b;
      }
    }
    // Taipei 101, eight flared sections with illuminated cornices
    c.save();
    c.translate(w * (w < 620 ? 0.84 : 0.805), h);
    c.scale(h / 300, h / 300);
    rect(-11, -164, 22, 164, '#101637');
    for (let i = 0; i < 8; i++) {
      let y = -64 - i * 15;
      poly('#15254a', -12, y, 12, y, 16, y - 15, -16, y - 15);
      poly('#355378', 0, y, 12, y, 16, y - 15, 0, y - 15);
      for (let j = 1; j < 5; j++) rect(-12, y - j * 3, 24, 1, '#8cd5de85');
      rect(-16, y - 15, 32, 1.7, '#ffdf99');
      rect(-1, y - 15, 2, 15, '#ffdda7');
    }
    rect(-9, -196, 18, 12, '#20305a');
    rect(-6, -205, 12, 9, '#345674');
    rect(-2, -217, 4, 18, '#ffda88');
    rect(-0.7, -234, 1.4, 22, '#ffdfaf');
    rect(-1.5, -235, 3, 3, '#ff5748');
    // control tower
    c.translate((-w * (w < 620 ? 0.26 : 0.27) * 300) / h, 0);
    poly('#0a1431', -10, 0, -5, -80, 5, -80, 10, 0);
    rect(-2, -77, 2, 70, '#4e537d');
    poly('#0a1431', -8, -69, -21, -90, 21, -90, 8, -69);
    poly('#ffbd78', -14, -80, -18, -88, 18, -88, 14, -80);
    for (let i = -12; i <= 12; i += 6) rect(i, -89, 2, 10, '#172046');
    rect(-23, -92, 46, 3, '#11162f');
    rect(-12, -96, 24, 5, '#11162f');
    rect(-6, -110, 1, 16, '#11162f');
    rect(-7, -111, 3, 2, '#ff5448');
    c.restore();
    rect(0, h - 10, w, 10, '#070e26');
    for (let i = 0; i < w; i += 16) rect(i, h - 7, 3, 1.7, i % 64 ? '#ffc583' : '#9ddcff');
    const shade = c.createLinearGradient(0, 0, w * 0.58, 0);
    shade.addColorStop(0, '#080f2be8');
    shade.addColorStop(0.56, '#0d1534bf');
    shade.addColorStop(1, '#15153500');
    rect(0, 0, w * 0.58, h, shade);
  }

  // Batch all 135 sparks into four fading trails and one layer of bright tips.
  const sparks = [];
  for (let i = 0; i < 135; i++) {
    const angle = R(i) * tau,
      v = 0.22 + 0.81 * Math.sqrt(R(i + 211));
    sparks.push([Math.cos(angle) * v, Math.sin(angle) * v]);
  }
  function burst(c, x, y, r, t, color) {
    if (t < -0.68 || t > 2.25) return;
    c.save();
    c.translate(x, y);
    c.globalCompositeOperation = 'lighter';
    if (t < 0) {
      c.fillStyle = '#ffdc83';
      for (let i = 0; i < 22; i++) {
        c.globalAlpha = 1 - i / 22;
        c.fillRect(0, r * (t * t - 1.2 * t) + i * 2, 1.8, 2);
      }
    } else {
      let f = Math.exp(-t * 3),
        glow = c.createRadialGradient(0, 0, 0, 0, 0, r);
      glow.addColorStop(0, color);
      glow.addColorStop(1, 'transparent');
      c.globalAlpha = f * 0.64 + 0.05;
      c.fillStyle = glow;
      c.fillRect(-r, -r, r * 2, r * 2);

      const fade = Math.max(0, 1 - t / 2.25);
      for (let j = 0; j < 4; j++) {
        const k = Math.max(0, t - j * 0.076),
          m = Math.max(0, k - 0.075);
        if (!k) break;
        const head = r * (1 - Math.exp(-k * 2.4)),
          tail = r * (1 - Math.exp(-m * 2.4));
        const drop = r * k * k * 0.16,
          prior = r * m * m * 0.16;
        c.strokeStyle = color;
        c.lineWidth = 1.18;
        c.globalAlpha = fade * (1 - j * 0.19) * (0.91 + 0.09 * Math.sin(t * 22));
        c.beginPath();
        for (const [dx, dy] of sparks) {
          c.moveTo(dx * head, dy * head + drop);
          c.lineTo(dx * tail, dy * tail + prior);
        }
        c.stroke();
        if (!j) {
          c.fillStyle = '#fff2be';
          c.beginPath();
          for (const [dx, dy] of sparks) c.rect(dx * head, dy * head + drop, 1.7, 1.7);
          c.fill();
        }
      }
    }
    c.restore();
  }
  function pose(t) {
    const u = ((t % 6) + 6) % 6;
    const phase = Math.min(1, Math.max(0, (u - 0.32) / 4.6));
    const turn = phase - (Math.sin(phase * tau) / tau) * 0.8;
    const a = tau * turn,
      x = Math.cos(a),
      y = Math.sin(a);
    const bounce = Math.sin((t * tau) / 2);
    const size = 0.5 + 0.5 * Math.max(0, x) ** 4 + 0.1 * Math.max(0, -y);
    return {
      x: 50 + 61 * x + 6 * Math.max(0, x) ** 4,
      y: 50 - y * 50 + 5 * bounce,
      size,
      roll: -8 - 15 * x + 8 * Math.sin(2 * a) + 5 * bounce,
      face:
        Math.cos(Math.PI * Math.min(1, Math.max(0, (u - 0.35) / 0.2))) *
        Math.cos(Math.PI * Math.min(1, Math.max(0, (u - 2.52) / 0.2))),
    };
  }
  function animateWing(el, t) {
    if (!el) return;
    const p = pose(t),
      s = el.style;
    const position = (q) =>
      'translate(' + (q.x * yearWidth) / 100 + 'px,' + (q.y * yearHeight) / 100 + 'px) translate(-50%,-50%) ';

    s.transform = position(p) + 'rotate(' + p.roll + 'deg) scale(' + p.size + ')';
    const blink = Math.min(1, ...[0.22, 1.8, 3.5, 5.36, 5.62].map((n) => Math.abs((t % 6) - n) * 11));
    s.setProperty('--blink', String(0.07 + 0.93 * blink));
    s.setProperty('--look', p.face < 0 ? '-40%' : '22%');
    s.setProperty('--tilt', 12 + 8 * Math.sin(t * tau * 1.5) + 0.6 * (pose(t - 0.16).roll - p.roll) + 'deg');
    s.setProperty('--flip', String(Math.sign(p.face || 1) * (0.42 + 0.58 * Math.abs(p.face))));

    trail.forEach((star, i) => {
      const q = pose(t - 0.13 - i * 0.086);

      const k =
        (1 - i * 0.14) *
        (0.72 + 0.28 * Math.sin(t * 10 + i)) *
        Math.min(1, Math.max(0, ((t % 6) - 0.5) * 3), Math.max(0, (4.95 - (t % 6)) * 3));
      star.style.transform = position(q) + 'scale(' + k + ') rotate(' + (t * 85 + i * 37) + 'deg)';
    });
  }

  function paint(t) {
    animateWing(wing, t);
    c.clearRect(0, 0, w, h);
    const mobile = w < 620;
    const colors = ['#ffbe63', '#ff6689', '#73dfff', '#ffdf98', '#fe8e53'];
    for (let i = 0; i < 20; i++) {
      let age = ((t + 1.08 - i * 0.6 + 12.7) % 12) - 0.7;
      let x = [0.68, 0.92, 0.56, 0.76, 0.88][i % 5];
      burst(
        c,
        w * (mobile ? 0.65 + (x - 0.54) * 0.71 : x),
        h * (0.23 + 0.22 * R(i + 23)),
        Math.min(w * 0.18, h * 0.43) * (0.74 + R(i + 65) * 0.49),
        age,
        colors[i % 5],
      );
    }
    const p = t / 12,
      X = (k) => w * ((mobile ? 0.52 : w < 940 ? 0.44 : 0.35) + k * (mobile ? 0.58 : w < 940 ? 0.66 : 0.73)),
      Y = (k) => h * (0.68 - 0.57 * k - 0.11 * Math.sin(k * 4));
    c.save();
    c.globalAlpha = Math.min(1, p * 10, (1 - p) * 12);
    c.strokeStyle = '#fff2cbcc';
    c.setLineDash([4, 5]);
    c.beginPath();
    for (let k = Math.max(0, p - 0.34); k <= p; k += 0.003) c.lineTo(X(k), Y(k));
    c.stroke();
    c.translate(X(p), Y(p));
    c.rotate(Math.atan2(Y(p + 0.01) - Y(p), X(p + 0.01) - X(p)));
    let s = mobile ? 0.38 : 0.64;
    c.scale(s, s);
    c.fillStyle = '#fff4d9';
    c.fill(plane);
    c.restore();
  }
  const slot = document.createElement('section');
  slot.id = 'ny27';
  slot.setAttribute('aria-label', en ? 'New Year in Taipei' : '臺北跨年煙火');
  slot.innerHTML = `
<div class="flight">
 <div class="show" aria-hidden="true"><canvas></canvas><canvas></canvas></div>
 <div class="greet">
   <div class="destination"></div>
   <div class="year">
    <strong>2027</strong>
    ${'<i aria-hidden="true"></i>'.repeat(5)}
    <button type="button" class="wing27" aria-label="${en ? 'Fly around 2027 again' : '再繞著 2027 飛一圈'}"><img alt=""><span></span><span></span></button>
   </div>
   <div class="time27"><b>${en ? 'TPE' : '臺北倒數'}</b><span></span></div>
 </div>
 <div class="controls27">
   <button type="button"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 10a8 8 0 1 1 1 7M4 4v6h6"/></svg>${en ? 'Replay' : '重播煙火'}</button>
   <button type="button"><svg aria-hidden="true" viewBox="0 0 24 24"></svg></button>
 </div>
</div>`;
  const find = (selector) => slot.querySelector(selector);
  find('img').src = new URL('skytical-team-mark.svg', document.currentScript.src);
  const year = find('.year'),
    wing = find('.wing27'),
    trail = year.querySelectorAll('i');
  const [bg, fg] = slot.querySelectorAll('canvas'),
    c = fg.getContext('2d');
  const [replayButton, pauseButton] = slot.querySelectorAll('.controls27 button');
  const timer = find('.time27'),
    digits = find('.time27 span'),
    title = find('.destination');
  let w,
    h,
    yearWidth,
    yearHeight,
    elapsed = 0,
    last = null,
    raf = 0,
    visible = true,
    paused = reduced.matches;
  function draw(stamp) {
    if (last !== null) elapsed = (elapsed + stamp - last) % 12000;
    last = stamp;
    paint(elapsed / 1000);
    raf = requestAnimationFrame(draw);
  }
  function sync() {
    cancelAnimationFrame(raf);
    last = null;
    if (!paused && visible && !document.hidden) raf = requestAnimationFrame(draw);
    pauseButton.setAttribute('aria-label', paused ? (en ? 'Play' : '播放') : en ? 'Pause' : '暫停');
    pauseButton.firstElementChild.innerHTML = paused
      ? '<path d="M7 4L19 12 7 20Z" fill="currentColor"/>'
      : '<path d="M8 5v14M16 5v14" stroke-width="4"/>';
  }
  function replay() {
    elapsed = 0;
    paused = false;
    sync();
  }
  function preference() {
    paused = reduced.matches;
    sync();
  }
  function resize() {
    w = slot.clientWidth;
    h = slot.clientHeight;
    yearWidth = year.offsetWidth;
    yearHeight = year.offsetHeight;
    const scale = Math.min(2, window.devicePixelRatio || 1);
    for (const canvas of [bg, fg]) {
      canvas.width = Math.round(w * scale);
      canvas.height = Math.round(h * scale);
      canvas.getContext('2d').setTransform(scale, 0, 0, scale, 0, 0);
    }
    sky(bg.getContext('2d'), w, h);
    paint(elapsed / 1000);
  }
  const sizes = new ResizeObserver(resize);
  const viewport = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    sync();
  });
  let countdown;
  function update() {
    const date = now();
    if (date >= end) {
      visible = false;
      cancelAnimationFrame(raf);
      clearInterval(clock);
      sizes.disconnect();
      viewport.disconnect();
      document.removeEventListener('visibilitychange', update);
      document.removeEventListener('visibilitychange', sync);
      reduced.removeEventListener('change', preference);
      document.documentElement.classList.remove('party27');
      slot.remove();
      return;
    }
    const left = Math.max(0, Math.ceil((midnight - date) / 1000));
    if (countdown !== Boolean(left)) {
      countdown = Boolean(left);
      title.textContent = left ? (en ? 'Next stop' : '下一站') : en ? 'Happy New Year' : '新年快樂';
      if (!left) {
        timer.textContent = en ? 'Blue skies ahead!' : '祝你新年起降平安。';
        if (!paused) elapsed = 0;
      }
    }
    if (left)
      digits.textContent = [Math.floor(left / 3600), Math.floor(left / 60) % 60, left % 60]
        .map((x) => String(x).padStart(2, '0'))
        .join(' : ');
  }
  document.documentElement.classList.add('party27');
  if (space) space.replaceWith(slot);
  else document.querySelector('.home-grid').before(slot);
  wing.onclick = replayButton.onclick = replay;
  pauseButton.onclick = () => {
    paused = !paused;
    sync();
  };
  document.addEventListener('visibilitychange', update);
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', preference);
  sizes.observe(slot);
  sizes.observe(year);
  viewport.observe(slot);
  const clock = setInterval(update, 1000);
  update();
  resize();
  sync();
})();
