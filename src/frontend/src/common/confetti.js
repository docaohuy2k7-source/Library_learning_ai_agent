/* Pháo giấy khi đạt: vẽ lên một canvas phủ toàn trang, tự dọn sau ~1,2 giây. Tôn trọng prefers-reduced-motion. */
export function boom(x = innerWidth / 2, y = innerHeight / 3) {
  if (typeof matchMedia !== 'function' || matchMedia('(prefers-reduced-motion:reduce)').matches) return;
  let c = document.getElementById('cf');
  if (!c) { c = document.createElement('canvas'); c.id = 'cf'; document.body.appendChild(c); }
  const g = c.getContext && c.getContext('2d'); if (!g) return;
  c.width = innerWidth; c.height = innerHeight;
  const cl = ['#1F6F5C', '#3B5BA9', '#B58F2E', '#8A8F98', '#15181D'];
  const p = Array.from({ length: 40 }, () => ({ x, y, vx: (Math.random() - .5) * 11, vy: -Math.random() * 10 - 3, s: 5 + Math.random() * 6, c: cl[Math.random() * 5 | 0], r: Math.random() * 6 }));
  let t = 0;
  (function f() {
    g.clearRect(0, 0, c.width, c.height);
    p.forEach(a => { a.x += a.vx; a.y += a.vy; a.vy += .35; a.r += .2; g.save(); g.translate(a.x, a.y); g.rotate(a.r); g.fillStyle = a.c; g.fillRect(-a.s / 2, -a.s / 2, a.s, a.s * .6); g.restore(); });
    if (++t < 75) requestAnimationFrame(f); else g.clearRect(0, 0, c.width, c.height);
  })();
}
