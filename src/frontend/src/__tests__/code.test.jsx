import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { CodeEditor, Md } from '../common/code.jsx';

function Harness({ init = '' }) { const [v, setV] = useState(init); return <CodeEditor value={v} onChange={setV} label="code" />; }

describe('CodeEditor', () => {
  it('tô màu khi gõ và giữ nguyên văn bản', () => {
    const { container } = render(<Harness />);
    const ta = screen.getByLabelText('code');
    fireEvent.change(ta, { target: { value: 'def f():\n    return 1  # x' } });
    expect(container.querySelector('.ce-hl .tk-kw').textContent).toBe('def');
    expect(container.querySelector('.ce-hl .tk-com').textContent).toBe('# x');
    expect(ta.value).toBe('def f():\n    return 1  # x');
  });
  it('Tab thụt 4 dấu cách', () => {
    render(<Harness init="x" />);
    const ta = screen.getByLabelText('code'); ta.setSelectionRange(0, 0);
    fireEvent.keyDown(ta, { key: 'Tab' });
    expect(ta.value).toBe('    x');
  });
  it('Enter giữ thụt dòng và thụt thêm sau dấu hai chấm', () => {
    render(<Harness init="if x:" />);
    const ta = screen.getByLabelText('code'); ta.setSelectionRange(5, 5);
    fireEvent.keyDown(ta, { key: 'Enter' });
    expect(ta.value).toBe('if x:\n    ');
  });
});

describe('Md', () => {
  it('không chèn HTML thô từ nội dung AI', () => {
    const { container } = render(<Md text={'Xin chào <img src=x onerror=alert(1)> `code`\n\n```python\nprint("<b>")\n```'} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('p code').textContent).toBe('code');
    expect(container.querySelector('pre').textContent).toContain('<b>');
    expect(container.querySelector('b')).toBeNull();
  });
});
