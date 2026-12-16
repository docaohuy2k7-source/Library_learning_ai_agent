import { useState } from 'react';
import { DEL, POST } from '../common/api.js';
import { Chip, Err, useAct, useToast } from '../common/ui.jsx';

const KIND = { doc: 'Tài liệu chính thức', tutorial: 'Bài viết / tutorial', repo: 'Repo GitHub', library: 'Thư viện', other: 'Khác' };

/* Nguồn tài liệu do mentor chọn; AI chỉ dựa vào các nguồn này khi dựng lộ trình và sinh bài. */
export default function Materials({ c, reload }) {
  const toast = useToast(), act = useAct();
  const [f, setF] = useState({ title: '', url: '', kind: 'doc', note: '' }), [err, setErr] = useState('');
  const set = k => e => setF({ ...f, [k]: e.target.value });
  const add = async e => {
    e.preventDefault();
    try { await POST(`/api/mentor/courses/${c.id}/materials`, { ...f, title: f.title.trim(), url: f.url.trim(), note: f.note.trim() }); setF({ title: '', url: '', kind: 'doc', note: '' }); setErr(''); await reload(); toast('Đã thêm tài liệu'); }
    catch (x) { setErr(x.message); }
  };
  return (
    <details className="cd">
      <summary><b>Tài liệu nguồn ({c.materials.length})</b></summary>
      <p className="sub" style={{ marginTop: 8 }}>Bạn là người chọn nguồn. AI chỉ dựa vào các nguồn này (và nguồn tự research) khi dựng lộ trình và sinh bài.</p>
      <div className="g" style={{ marginTop: 10 }}>
        <form onSubmit={add}>
          <label>Tiêu đề<input className="inp" value={f.title} onChange={set('title')} /></label>
          <label>Link (https)<input className="inp" value={f.url} onChange={set('url')} placeholder="https://..." /></label>
          <label>Loại<select className="inp" value={f.kind} onChange={set('kind')}>{Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
          <label>Ghi chú cho học viên<input className="inp" value={f.note} onChange={set('note')} /></label>
          <Err>{err}</Err>
          <button className="b p">Thêm tài liệu</button>
        </form>
        <div>
          {c.materials.map(d => (
            <div className="m" key={d.id}>
              <span className="f"><b>{d.title}</b><br /><small>{d.url}{d.note ? ' · ' + d.note : ''}</small></span>
              <Chip kind="i">{KIND[d.kind] || d.kind}</Chip>
              <button className="b s" onClick={async () => { await act(() => DEL(`/api/mentor/courses/${c.id}/materials/${d.id}`)); reload(); }}>Xóa</button>
            </div>
          ))}
          {!c.materials.length && <p>Chưa có tài liệu.</p>}
        </div>
      </div>
    </details>
  );
}
