// The slow ASCII starfield behind the desktop UI (ported from Orbit's src/ui/sky.ts).
// Kept light for WebKitGTK: ~10 frames a second, 1x canvas, nothing at all while the window is hidden,
// and a single still picture when the system asks for reduced motion.
(() => {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const canvas = document.createElement('canvas');
  canvas.id = 'sky';
  canvas.setAttribute('aria-hidden', 'true');
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  document.body.prepend(canvas);

  let seed = 926159;
  const rand = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
  const stars = [];
  for (let j = 0; j < 11; j++) {
    for (let i = 0; i < 17; i++) {
      const x = ((i + 0.1 + rand() * 0.8) * 100) / 17;
      const y = ((j + 0.1 + rand() * 0.8) * 100) / 11;
      const band = Math.exp(-(((y - (76 - 0.52 * x)) / 18) ** 2));
      if (rand() > 0.68 + 0.23 * band) continue;
      const d = rand();
      const depth = d < 0.64 ? 0 : d < 0.92 ? 1 : 2;
      const r = rand();
      const glyph = depth === 0 ? (r < 0.91 ? '.' : ':') : depth === 1 ? (r < 0.58 ? '.' : '+') : r < 0.23 ? '*' : '+';
      const size = [9, 12, 14][depth] + rand() * [3, 2, 3][depth];
      const alpha = [0.15, 0.3, 0.54][depth] + rand() * 0.16;
      stars.push({ x, y, glyph, size, alpha, speed: [0.25, 0.46, 0.77][depth] + rand() * 0.12, phase: rand() * Math.PI * 2 });
    }
  }

  const wrap = (v) => ((((v + 3) % 106) + 106) % 106) - 3;
  const paint = () => {
    const w = innerWidth, h = innerHeight;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    // Clock time, so the stars carry on where they were when you move between pages.
    const t = reduced.matches ? 0 : (Date.now() / 1000) % 100000;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#d9e2df';
    ctx.textAlign = 'center';
    for (const s of stars) {
      ctx.globalAlpha = s.alpha * (0.82 + 0.09 * (1 + Math.sin(t * 0.43 + s.phase)));
      ctx.font = `${Math.round(s.size)}px "Orbit Mono", ui-monospace, monospace`;
      ctx.fillText(s.glyph, (wrap(s.x - t * s.speed) * w) / 100, (wrap(s.y - t * s.speed * 0.26) * h) / 100);
    }
  };

  let timer = 0;
  const run = () => {
    clearInterval(timer);
    timer = 0;
    if (document.hidden) return;
    paint();
    if (!reduced.matches) timer = setInterval(paint, 100);
  };
  document.addEventListener('visibilitychange', run);
  reduced.addEventListener('change', run);
  addEventListener('resize', paint);
  run();
})();
