// Evaluated once in the main window (FLIPTRACK_PROBE). Reports through document.title.
(async () => {
  const out = {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const limit = (p, ms = 5000) =>
    Promise.race([p, sleep(ms).then(() => { throw new Error('timed out'); })]);
  const step = async (key, fn) => {
    try { out[key] = await fn(); } catch (e) { out[key] = 'error: ' + e.name + ': ' + e.message; }
  };

  out.origin = location.origin;
  out.isSecureContext = window.isSecureContext;
  out.userAgent = navigator.userAgent;
  out.mediaDevices = !!navigator.mediaDevices;
  out.getUserMedia = !!navigator.mediaDevices?.getUserMedia;
  await step('enumerateDevices', async () =>
    (await limit(navigator.mediaDevices.enumerateDevices())).map((d) => d.kind));
  await step('cameraRequest', async () => {
    const s = await limit(navigator.mediaDevices.getUserMedia({ video: true }));
    const tracks = s.getTracks().map((t) => t.kind);
    s.getTracks().forEach((t) => t.stop());
    return tracks;
  });
  // No user gesture here; a real click may be allowed where this is not.
  await step('clipboardWriteText', async () => {
    await limit(navigator.clipboard.writeText('fliptrack-probe'));
    return 'ok';
  });
  out.BarcodeDetector = 'BarcodeDetector' in window;
  out.PublicKeyCredential = 'PublicKeyCredential' in window;
  out.windowPrint = typeof window.print === 'function';

  await step('pages', async () => {
    const r = {};
    for (const p of ['/', '/deals', '/inventory', '/testing', '/data']) {
      r[p] = (await limit(fetch(p))).status;
    }
    return r;
  });

  await step('jsQR', async () => {
    if (!window.jsQR) {
      await new Promise((ok, fail) => {
        const s = document.createElement('script');
        s.src = '/static/jsQR.js'; s.onload = ok; s.onerror = () => fail(new Error('load failed'));
        document.head.append(s);
      });
    }
    const canvas = Object.assign(document.createElement('canvas'), { width: 1280, height: 720 });
    const g = canvas.getContext('2d', { willReadFrequently: true });
    g.fillStyle = '#fff';
    g.fillRect(0, 0, 1280, 720);
    // A label-style QR for http://127.0.0.1:8093/I/1 (the app may have no items yet).
    const qr = [
      '1111111001101001101111111', '1000001011010000001000001', '1011101000101010101011101',
      '1011101001000010001011101', '1011101010100110001011101', '1000001001110001001000001',
      '1111111010101010101111111', '0000000000111001000000000', '1010101000111110100010010',
      '1101000000010101010110001', '0110111000011010011110111', '0000100101000001001100010',
      '1101001101001010000011011', '0100010000111100101101001', '1011101001011011001000111',
      '0110000100001100100101010', '1000101001110010111110000', '0000000010010001100011011',
      '1111111001000100101010111', '1000001000110000100011110', '1011101010101001111110011',
      '1011101001111101100010110', '1011101011111011010101001', '1000001001101111100010110',
      '1111111010110010100110011',
    ];
    g.fillStyle = '#000';
    qr.forEach((row, y) => [...row].forEach((c, x) => { if (c === '1') g.fillRect(515 + x * 10, 235 + y * 10, 10, 10); }));
    const frame = g.getImageData(0, 0, 1280, 720);
    const times = [];
    let found;
    for (let i = 0; i < 5; i++) {
      const t = performance.now();
      found = window.jsQR(frame.data, 1280, 720);
      times.push(Math.round(performance.now() - t));
    }
    return { ms: times, decoded: found ? found.data : null };
  });

  const click = async (href, attrs = {}) => {
    const a = Object.assign(document.createElement('a'), { href, textContent: 'probe' }, attrs);
    document.body.append(a);
    a.click();
    a.remove();
    await sleep(2000);
  };
  await click('/data/export/inventory.csv');
  await click(URL.createObjectURL(new Blob(['fliptrack probe\n'], { type: 'text/plain' })),
    { download: 'fliptrack-probe.txt' });
  await click('/inventory/reconcile.pdf', { target: '_blank', rel: 'noopener' });
  await click('/deals', { target: '_blank', rel: 'noopener' });
  await click('https://example.com/', { target: '_blank', rel: 'noopener' });
  out.stillOn = location.pathname;

  document.title = 'PROBE:' + JSON.stringify(out);
})();
