import { CodeBlock, inline } from '../common/code.jsx';

/* Bài giảng được chia thành các khối (đoạn văn / code) có id, để từ kết quả quiz nhảy thẳng tới phần cần xem lại. */
export function lectureBlocks(explanation, codeExample) {
  const out = [];
  String(explanation || '').split(/```(?:\w+)?\n?/).forEach((p, i) => {
    if (i % 2) { if (p.trim()) out.push({ kind: 'code', text: p.replace(/\n$/, '') }); return; }
    p.split(/\n{2,}/).filter(x => x.trim()).forEach(x => out.push({ kind: 'text', text: x }));
  });
  if (codeExample && codeExample.trim()) out.push({ kind: 'code', text: codeExample, example: true });
  return out.map((b, k) => ({ ...b, id: `sec-${k}` }));
}

const STOP = new Set(('the and for with that this what which from into when then than your will are not was đây này của các những một cho với khi được thì là và có không trong nào sau đúng sai đây gì như theo nếu hay hoặc bạn hãy câu đáp án ra kết quả code đoạn sau').split(' '));

export function tokens(s) {
  const t = String(s || '').toLowerCase();
  const out = new Set();
  // định danh code: numpy.matrix.T -> numpy.matrix.t, numpy, matrix, t
  for (const m of t.match(/[a-z_][\w.]*\w/g) || []) {
    out.add(m);
    m.split('.').forEach(p => p.length >= 2 && out.add(p));
  }
  for (const w of t.split(/[^\p{L}\p{N}_]+/u)) if (w.length >= 3 && !STOP.has(w)) out.add(w);
  return out;
}

/* Chọn khối bài giảng liên quan nhất tới một câu hỏi: trùng từ/định danh, từ hiếm (ít khối có) được tính nặng hơn. */
export function relatedBlock(blocks, ...texts) {
  if (!blocks.length) return null;
  const q = tokens(texts.join(' '));
  const bt = blocks.map(b => tokens(b.text));
  const df = new Map();
  bt.forEach(s => s.forEach(w => df.set(w, (df.get(w) || 0) + 1)));
  let best = null, bestScore = 0;
  bt.forEach((s, k) => {
    let sc = 0;
    q.forEach(w => { if (s.has(w)) sc += Math.log(1 + blocks.length / df.get(w)) * (w.includes('.') ? 2 : 1); });
    if (blocks[k].kind === 'text') sc *= 1.15;                     // ưu tiên phần giải thích hơn code
    if (sc > bestScore) { bestScore = sc; best = blocks[k].id; }
  });
  return best;
}

export function Lecture({ blocks, lang, hl }) {
  return <>{blocks.map(b => (
    <div key={b.id} id={b.id} className={'secblk' + (hl === b.id ? ' flash' : '')}>
      {b.kind === 'code' ? <>{b.example && <small className="sub">Ví dụ</small>}<CodeBlock code={b.text} lang={lang} /></> : <p>{inline(b.text)}</p>}
    </div>))}</>;
}
