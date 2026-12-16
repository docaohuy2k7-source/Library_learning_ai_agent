/* Tô màu cú pháp tự viết (không thêm thư viện): đủ cho Python, JavaScript/TypeScript, C/C++, Java.
   tokenize(code, lang) -> [{ t: loại, v: chuỗi }]; ghép lại đúng bằng code gốc (không mất/thêm ký tự). */
const set = s => new Set(s.split(/\s+/).filter(Boolean));

const PY_KW = set('and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case');
const PY_BI = set('print len range int float str bool list dict set tuple open input sum min max abs sorted reversed enumerate zip map filter any all isinstance type round super self cls object Exception ValueError TypeError KeyError');
const PY_CONST = set('True False None');
const JS_KW = set('break case catch class const continue debugger default delete do else export extends finally for function if import in instanceof let new of return static super switch this throw try typeof var void while with yield async await interface type enum implements readonly public private protected');
const JS_BI = set('console Math JSON Object Array String Number Boolean Promise Map Set Date RegExp Error require module process document window');
const JS_CONST = set('true false null undefined NaN Infinity');
const C_KW = set('auto break case catch char class const constexpr continue default delete do double else enum explicit extern final float for friend goto if inline int long namespace new noexcept nullptr operator override private protected public register return short signed sizeof static struct switch template this throw try typedef typename union unsigned using virtual void volatile while import package abstract boolean byte extends implements instanceof interface native synchronized throws transient var');
const C_BI = set('std string vector map set cout cin cerr endl printf scanf size_t int8_t int16_t int32_t int64_t uint8_t uint32_t uint64_t System String List ArrayList HashMap Integer Math Object');
const C_CONST = set('true false null NULL nullptr');

const LANGS = {
  python: { kw: PY_KW, bi: PY_BI, cn: PY_CONST, line: '#', block: false, dec: true, triple: true, tpl: false },
  js: { kw: JS_KW, bi: JS_BI, cn: JS_CONST, line: '//', block: true, dec: true, triple: false, tpl: true },
  clike: { kw: C_KW, bi: C_BI, cn: C_CONST, line: '//', block: true, dec: true, triple: false, tpl: false, pre: true },
  plain: null,
};

/* Tên ngôn ngữ của khóa học -> nhóm tô màu. */
export function langOf(name = '') {
  const n = String(name).toLowerCase();
  if (/^(py|python)/.test(n)) return 'python';
  if (/^(js|javascript|ts|typescript|node)/.test(n)) return 'js';
  if (/^(c\+\+|cpp|c|java|c#|csharp)$/.test(n)) return 'clike';
  return 'python';
}

const esc = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

const cache = {};
function regexFor(L, key) {
  if (cache[key]) return cache[key];
  const parts = [];                                              // thứ tự = độ ưu tiên; mỗi nhóm bắt = một loại token
  if (L.triple) parts.push(['str', `"""[\\s\\S]*?(?:"""|$)|'''[\\s\\S]*?(?:'''|$)`]);
  if (L.block) parts.push(['com', '/\\*[\\s\\S]*?(?:\\*/|$)']);
  parts.push(['com', esc(L.line) + '[^\\n]*']);
  if (L.pre) parts.push(['pre', '^[ \\t]*#[ \\t]*\\w+']);
  parts.push(['str', `"(?:\\\\.|[^"\\\\\\n])*"?|'(?:\\\\.|[^'\\\\\\n])*'?` + (L.tpl ? '|`(?:\\\\[\\s\\S]|[^`\\\\])*`?' : '')]);
  if (L.dec) parts.push(['dec', '@[A-Za-z_][\\w.]*']);
  parts.push(['num', '\\b0[xX][0-9a-fA-F_]+\\b|\\b\\d[\\d_]*(?:\\.\\d+)?(?:[eE][+-]?\\d+)?[fFlLuU]*\\b|\\.\\d+\\b']);
  parts.push(['word', '[A-Za-z_$][\\w$]*']);
  parts.push(['pun', '[{}()\\[\\];,.:+\\-*/%=<>!&|^~?]+']);
  return cache[key] = { types: parts.map(p => p[0]), re: new RegExp(parts.map(p => '(' + p[1] + ')').join('|'), 'gm') };
}

export function tokenize(code, lang = 'python') {
  const L = LANGS[lang];
  if (!L || !code) return [{ t: 'plain', v: code || '' }];
  const { types, re } = regexFor(L, lang);
  const out = [], push = (t, v) => { if (v) out.push({ t, v }); };
  let last = 0, prevWord = '';
  re.lastIndex = 0;
  for (let m; (m = re.exec(code));) {
    if (m[0] === '') { re.lastIndex++; continue; }
    push('plain', code.slice(last, m.index));
    last = m.index + m[0].length;
    let t = types[m.findIndex((x, i) => i > 0 && x !== undefined) - 1];
    if (t === 'word') {
      const w = m[0];
      if (L.cn.has(w)) t = 'cn';
      else if (L.kw.has(w)) t = 'kw';
      else if (prevWord === 'class' || prevWord === 'def' || prevWord === 'function') t = prevWord === 'class' ? 'cls' : 'fn';
      else if (/^\s*\(/.test(code.slice(last, last + 4))) t = L.bi.has(w) ? 'bi' : 'fn';
      else if (L.bi.has(w)) t = 'bi';
      else t = 'plain';
      prevWord = w;
    } else if (t !== 'pun') prevWord = '';
    push(t, m[0]);
  }
  push('plain', code.slice(last));
  return out;
}
