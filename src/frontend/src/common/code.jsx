import { useRef } from 'react';
import { tokenize } from './highlight.js';
import './code.css';

const Tokens = ({ code, lang }) => tokenize(code, lang).map((t, i) => t.t === 'plain' ? t.v : <span key={i} className={'tk-' + t.t}>{t.v}</span>);

/* Khối code chỉ đọc có tô màu (ví dụ trong bài, file dữ liệu, code học viên nộp). */
export const CodeBlock = ({ code, lang = 'python', className = '' }) =>
  <pre className={'hl ' + className}><code><Tokens code={code} lang={lang} /></code></pre>;

const LINE = 21, PAD = 28;

/* Khung gõ code có tô màu: textarea trong suốt nằm đè lên <pre> đã tô màu (kỹ thuật "overlay").
   Cuộn đồng bộ, không tự xuống dòng nên hai lớp luôn khớp từng ký tự. Tab = thụt 4 dấu cách, Enter giữ thụt dòng. */
export function CodeEditor({ value, onChange, lang = 'python', id, label, placeholder, minRows = 8, maxRows = 24, disabled }) {
  const pre = useRef(null);
  const lines = (value || '').split('\n').length;
  const height = Math.min(maxRows, Math.max(minRows, lines + 1)) * LINE + PAD;
  const sync = e => { if (pre.current) { pre.current.scrollTop = e.target.scrollTop; pre.current.scrollLeft = e.target.scrollLeft; } };
  const key = e => {
    const t = e.target, a = t.selectionStart, b = t.selectionEnd, v = t.value;
    const set = (nv, pos) => { onChange(nv); requestAnimationFrame(() => { t.selectionStart = t.selectionEnd = pos; }); };
    if (e.key === 'Tab') {
      e.preventDefault();
      if (e.shiftKey) {                                            // Shift+Tab: bỏ tối đa 4 dấu cách đầu dòng
        const s = v.lastIndexOf('\n', a - 1) + 1, m = /^ {1,4}/.exec(v.slice(s));
        if (m) set(v.slice(0, s) + v.slice(s + m[0].length), Math.max(s, a - m[0].length));
      } else set(v.slice(0, a) + '    ' + v.slice(b), a + 4);
    } else if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
      const s = v.lastIndexOf('\n', a - 1) + 1, ind = /^[ \t]*/.exec(v.slice(s, a))[0];
      const more = /[:{(\[]\s*$/.test(v.slice(s, a)) ? '    ' : '';
      if (ind || more) { e.preventDefault(); set(v.slice(0, a) + '\n' + ind + more + v.slice(b), a + 1 + ind.length + more.length); }
    }
  };
  return (
    <div className={'ce' + (disabled ? ' off' : '')} style={{ height }}>
      <pre className="ce-hl" ref={pre} aria-hidden="true"><code><Tokens code={value || ''} lang={lang} />{'\n'}</code></pre>
      <textarea className="ce-ta" id={id} value={value || ''} spellCheck={false} autoCapitalize="off" autoComplete="off" wrap="off"
        aria-label={label} placeholder={placeholder} disabled={disabled}
        onChange={e => onChange(e.target.value)} onScroll={sync} onKeyDown={key} />
    </div>
  );
}

/* Văn bản bài học: đoạn văn, ```code``` và `inline`. Dựng bằng React nên không chèn HTML thô từ AI. */
export function Md({ text, lang = 'python' }) {
  const parts = String(text || '').split(/```(?:\w+)?\n?/);
  return <>{parts.map((p, i) => i % 2
    ? <CodeBlock key={i} code={p.replace(/\n$/, '')} lang={lang} />
    : p.split(/\n{2,}/).filter(x => x.trim()).map((x, j) => <p key={i + '-' + j}>{inline(x)}</p>))}</>;
}
export function inline(t) {
  return String(t ?? '').split(/`([^`]+)`/).map((s, i) => i % 2 ? <code key={i}>{s}</code> : s.split('\n').flatMap((l, k) => k ? [<br key={k} />, l] : [l]));
}
