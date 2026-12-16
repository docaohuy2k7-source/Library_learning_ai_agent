import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { POST } from '../common/api.js';
import { Err, useToast } from '../common/ui.jsx';
import { useCourse } from './state.jsx';

export const LBL = { locked: 'Đang khóa', available: 'Có thể học', in_progress: 'Đang học', completed: 'Đã đạt' };
export const st5 = n => '★'.repeat(Math.round(n)) + '☆'.repeat(5 - Math.round(n));
export const Hero = ({ k, t, s }) => <div className="hero"><span className="c">{k}</span><h1>{t}</h1><p>{s}</p></div>;

export function JoinCard() {
  const { joined } = useCourse(), nav = useNavigate(), toast = useToast();
  const [f, setF] = useState({ code: '', level: 'beginner', days: '14', minutes: '60' }), [err, setErr] = useState('');
  const set = k => e => setF({ ...f, [k]: e.target.value });
  const submit = async e => {
    e.preventDefault();
    if (!f.code.trim()) return setErr('Nhập mã tham gia do mentor cung cấp.');
    try {
      const r = await POST('/api/learner/join', { code: f.code.trim(), level: f.level, days: +f.days, minutes_per_day: +f.minutes });
      setErr(''); await joined(r); toast('Đã tham gia: ' + r.course); nav(`/courses/${r.id}`);
    } catch (x) { setErr(x.message); }
  };
  return (
    <form className="cd" style={{ maxWidth: 520 }} onSubmit={submit} id="join">
      <h2>Tham gia khóa học</h2>
      <label>Mã tham gia<input className="inp mono" placeholder="ABC123" style={{ textTransform: 'uppercase' }} value={f.code} onChange={set('code')} /></label>
      <label>Trình độ<select className="inp" value={f.level} onChange={set('level')}><option value="beginner">Mới bắt đầu</option><option value="intermediate">Trung cấp</option></select></label>
      <div className="row"><label style={{ flex: 1 }}>Số ngày dự kiến<input className="inp" value={f.days} onChange={set('days')} /></label><label style={{ flex: 1 }}>Phút mỗi ngày<input className="inp" value={f.minutes} onChange={set('minutes')} /></label></div>
      <Err>{err}</Err>
      <button className="b p">Tham gia</button>
    </form>
  );
}
