import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { POST } from '../common/api.js';
import { Err, Spin, useToast } from '../common/ui.jsx';

export default function CreateCourse() {
  const nav = useNavigate(), toast = useToast();
  const [f, setF] = useState({ title: '', library: '', version: '', language: 'python', level: 'beginner', minutes: '840', repository: '', description: '' });
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false);
  const set = k => e => setF({ ...f, [k]: e.target.value });
  const submit = async e => {
    e.preventDefault(); setBusy(true); setErr('');
    try {
      const r = await POST('/api/mentor/courses', { ...f, title: f.title.trim(), library: f.library.trim(), version: f.version.trim(), minutes: +f.minutes, repository: f.repository.trim(), description: f.description.trim() });
      toast('Đã tạo khóa học. Hệ thống đang dựng môi trường và Bài 0.');
      nav(`/courses/${r.id}`);
    } catch (x) { setErr(x.message); setBusy(false); }
  };
  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<span>Tạo khóa mới</span></div>
      <h1>Tạo khóa học mới</h1>
      <p className="sub">Môi trường chạy code (sandbox) do hệ thống tự dựng cho khóa và được dạy trong Bài 0, bạn không cần cấu hình.</p>
      <form className="cd" style={{ maxWidth: 720 }} onSubmit={submit}>
        <label>Tiêu đề<input className="inp" value={f.title} onChange={set('title')} placeholder="Pandas cơ bản" required /></label>
        <div className="g" style={{ marginBottom: 0 }}>
          <label>Thư viện<input className="inp" value={f.library} onChange={set('library')} placeholder="pandas" required /></label>
          <label>Phiên bản<small>Dạng 2.2.2</small><input className="inp" value={f.version} onChange={set('version')} placeholder="2.2.2" required /></label>
        </div>
        <div className="g" style={{ marginBottom: 0 }}>
          <label>Ngôn ngữ<input className="inp" value={f.language} onChange={set('language')} /></label>
          <label>Trình độ<select className="inp" value={f.level} onChange={set('level')}><option value="beginner">Mới bắt đầu</option><option value="intermediate">Trung cấp</option></select></label>
          <label>Tổng thời lượng mục tiêu (phút)<input className="inp" inputMode="numeric" value={f.minutes} onChange={set('minutes')} /></label>
        </div>
        <label>Link repo GitHub (không bắt buộc)<input className="inp" value={f.repository} onChange={set('repository')} placeholder="https://github.com/pandas-dev/pandas" /></label>
        <label>Mô tả<textarea className="inp" value={f.description} onChange={set('description')} /></label>
        <Err>{err}</Err>
        <div className="row"><button className="b p" disabled={busy}>{busy && <Spin />}Tạo khóa học</button><Link className="b" to="/" style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center' }}>Hủy</Link></div>
      </form>
    </>
  );
}
