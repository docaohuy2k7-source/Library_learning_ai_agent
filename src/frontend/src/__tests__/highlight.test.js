import { describe, expect, it } from 'vitest';
import { langOf, tokenize } from '../common/highlight.js';

const join = t => t.map(x => x.v).join('');
const types = (code, lang) => Object.fromEntries(tokenize(code, lang).filter(t => t.t !== 'plain' && t.t !== 'pun').map(t => [t.v, t.t]));

describe('highlighter', () => {
  it('khôi phục đúng mã nguồn (không mất/thêm ký tự)', () => {
    const py = 'import os\n\ndef f(x, y=2):\n    """doc\n    string"""\n    return x + 0x1F  # xong\n\nclass A: pass\n@dec\nprint(f"a{1}", \'b\')\n';
    expect(join(tokenize(py, 'python'))).toBe(py);
    const c = '#include <stdio.h>\nint main(void){ /* c */ printf("hi\\n"); return 0; } // end\n';
    expect(join(tokenize(c, 'clike'))).toBe(c);
    expect(join(tokenize('', 'python'))).toBe('');
    expect(join(tokenize('chuỗi chưa đóng "abc', 'python'))).toBe('chuỗi chưa đóng "abc');
  });
  it('gán đúng loại token Python', () => {
    const t = types('def run(n):\n    return "s" + str(n) # c\nTrue 12', 'python');
    expect(t.def).toBe('kw'); expect(t.return).toBe('kw'); expect(t.run).toBe('fn');
    expect(t['"s"']).toBe('str'); expect(t['# c']).toBe('com'); expect(t.True).toBe('cn'); expect(t['12']).toBe('num'); expect(t.str).toBe('bi');
  });
  it('C-like: chú thích khối và chỉ thị tiền xử lý', () => {
    const t = types('#include <x>\nint a; /* hi */ // yo', 'clike');
    expect(t['#include']).toBe('pre'); expect(t.int).toBe('kw'); expect(t['/* hi */']).toBe('com'); expect(t['// yo']).toBe('com');
  });
  it('chọn nhóm ngôn ngữ theo tên khóa', () => {
    expect(langOf('Python')).toBe('python'); expect(langOf('javascript')).toBe('js'); expect(langOf('C++')).toBe('clike'); expect(langOf('java')).toBe('clike');
  });
});
