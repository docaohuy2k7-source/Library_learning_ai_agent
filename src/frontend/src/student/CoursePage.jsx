import { Link } from 'react-router-dom';
import { POST, when } from '../common/api.js';
import { Chip } from '../common/ui.jsx';
import { LBL, st5 } from './shared.jsx';
import { useCourse, useGlobalReload } from './state.jsx';

/* Trang giới thiệu một khóa: thông tin khóa + hai lối vào "Bản đồ" và "Mini-project" (mỗi cái là một đường dẫn riêng). */
export default function CoursePage() {
  const { ov, lessons, base, eid, reload } = useCourse();
  const reloadList = useGlobalReload();
  const done = lessons.filter(l => l.status === 'completed'), cur = lessons.find(l => l.status === 'in_progress' || l.status === 'available');
  const avg = done.length ? (done.reduce((a, l) => a + l.avg_stars, 0) / done.length).toFixed(1) : '—';
  const p = ov.project, pst = p.status === 'available' ? 'in_progress' : p.status;
  const env = ov.environment;
  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<span>{ov.course.title}</span></div>
      <small className="gr">{ov.course.library.toUpperCase()} {ov.course.version}</small>
      <h1>{ov.course.title}</h1>
      <p className="sub">{ov.course.description || 'Học từng bài, làm quiz chấm sao, rồi hoàn thành mini-project.'}</p>
      <div className="st">
        <div><b>{ov.chapters.length}</b><span>chương</span></div>
        <div><b>{done.length}/{lessons.length}</b><span>bài đã đạt</span></div>
        <div><b>{avg}</b><span>sao trung bình</span></div>
      </div>
      {ov.notes.map((n, i) => <p key={i} className="sub" style={{ fontSize: 14, marginTop: 12 }}>{n}</p>)}
      <Announcements ov={ov} base={base} onRead={async () => { await POST(`/api/learner/enrollments/${eid}/announcements/read`); reload(); reloadList(); }} />

      <div className="g2" style={{ marginTop: 24 }}>
        <Link className="li" to={`${base}/map`} style={{ textDecoration: 'none' }}>
          <span className="th" style={{ background: '#171A2B' }}>Map</span>
          <span><small>BẢN ĐỒ</small><b>Bản đồ kiến thức</b><em>{cur ? `Tiếp theo: ${cur.title} (${cur.minutes} phút)` : 'Bạn đã học xong mọi bài'}</em></span>
        </Link>
        <Link className="li" to={`${base}/project`} style={{ textDecoration: 'none' }}>
          <span className="th" style={{ background: '#1F3D36' }}>MP</span>
          <span><small>MINI-PROJECT</small><b>{p.title || 'Mini-project'}</b><em>{LBL[pst]}{p.attempts ? ` · ${p.attempts} lần nộp` : ''}</em></span>
        </Link>
        <Link className="li" to={`${base}/lessons/L0`} style={{ textDecoration: 'none' }}>
          <span className="th" style={{ background: '#2F7D62' }}>L0</span>
          <span><small>BÀI 0</small><b>{ov.lesson0.title}</b><em>{ov.lesson0.minutes} phút · Cài môi trường học</em></span>
        </Link>
      </div>

      <div className="g" style={{ marginTop: 24 }}>
        <div className="cd"><h2>Môi trường học</h2><p><b>{env.runtime}</b></p>
          {env.packages && env.packages.length > 0 && <p>Gói: {env.packages.map(x => <code key={x}>{x} </code>)}</p>}
          {env.verify_command && <p>Kiểm tra: <code>{env.verify_command}</code></p>}
          <p><Link to={`${base}/lessons/L0`}>Xem Bài 0: hướng dẫn dựng môi trường ›</Link></p></div>
        <div className="cd"><h2>Tài liệu mentor chọn</h2>
          {ov.materials.map(m => <div className="m" key={m.id}><span><b>{m.title}</b><br /><small>{m.url && <a href={m.url} target="_blank" rel="noopener noreferrer">{m.url}</a>} {m.note}</small></span></div>)}
          {!ov.materials.length && <p className="sub">Mentor chưa thêm tài liệu.</p>}</div>
      </div>
    </>
  );
}

/* Thông báo cập nhật khóa của mentor: bài mới, bản cập nhật của bài cũ (có nhãn + thời gian). */
function Announcements({ ov, base, onRead }) {
  const list = ov.announcements || [];
  if (!list.length) return null;
  return (
    <div className="cd" style={{ marginTop: 20 }} id="updates">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h2 style={{ margin: 0 }}>Thông báo từ mentor{ov.unread > 0 && <span className="newdot">{ov.unread} mới</span>}</h2>
        {ov.unread > 0 && <button className="b s" onClick={onRead}>Đánh dấu đã xem</button>}
      </div>
      {list.slice(0, 5).map(a => (
        <div className={'ann' + (a.read ? '' : ' unread')} key={a.id}>
          <div className="when">{when(a.at)}{!a.read && <span className="newdot">Mới</span>}</div>
          {a.message && <p style={{ margin: '4px 0' }}>{a.message}</p>}
          {a.chapters.length > 0 && <p className="sub" style={{ margin: '4px 0' }}>Chương mới: {a.chapters.join(', ')}</p>}
          {a.lessons.map(l => <div key={l.id}><Link to={`${base}/lessons/${l.id}`}>{l.title}</Link><span className="tagchip">{l.tag}</span>
            {l.revision_of && <small className="sub"> · bản cập nhật của “{l.revision_title || l.revision_of}”</small>}
            <small className="sub"> · {l.chapter}</small></div>)}
        </div>))}
      {list.length > 5 && <details><summary className="sub">Thông báo cũ hơn ({list.length - 5})</summary>{list.slice(5).map(a => <p className="sub" key={a.id}>{when(a.at)} · {a.message || a.lessons.map(l => l.title).join(', ')}</p>)}</details>}
    </div>
  );
}
