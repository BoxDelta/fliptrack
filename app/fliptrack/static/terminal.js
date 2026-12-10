// Terminal theme: profit series are green, not the amber accent.
// flipdesk's charts use FD.palette()[0] for net profit (dashboard, lot detail).
if (window.FD) {
  const base = FD.palette.bind(FD);
  FD.palette = () => { const p = base(); p.splice(0, 1, FD.css('--profit') || p[0], FD.css('--accent')); p.splice(2, 1); return p; };
}
