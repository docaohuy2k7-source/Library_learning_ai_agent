import { Link } from 'react-router-dom';
import { useAuth } from '../common/auth.jsx';
import { Chip } from '../common/ui.jsx';
import { LBL } from './shared.jsx';
import { useCourse } from './state.jsx';

/* Hồ sơ: chỉ mở từ menu avatar (đường dẫn /student/profile). Tổng hợp tiến độ ở mọi khóa đã tham gia. */
export default function Profile() {
  const { user } = useAuth(), { enr } = useCourse();
  const done = enr.reduce((a, e) => a + e.completed, 0), total = enr.reduce((a, e) => a + e.lessons, 0);
  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<span>Hồ sơ</span></div>
      <h1>Hồ sơ của bạn</h1>
      <div className="g">
        <div className="cd">
          <div className="row"><svg className="av" style={{ width: 64, height: 64 }} viewBox="0 0 40 40"><rect width="40" height="40" fill="#3B5BA9" /><circle cx="20" cy="15" r="6" fill="#E6ECF8" /><path d="M8 36c0-8 5-12 12-12s12 4 12 12z" fill="#E6ECF8" /></svg>
            <div><h2>{user.name}</h2><small>{user.email}</small><br /><Chip kind="i">Học viên</Chip></div></div>
          <p style={{ fontSize: 40, fontWeight: 700, marginTop: 12 }}>{done}/{total} bài</p>
          <p className="sub">đã đạt trên {enr.length} khóa học</p>
        </div>
      </div>
      <div className="cd"><h2>Khóa của tôi</h2>
        {enr.length ? <table><thead><tr><th>Khóa</th><th>Thư viện</th><th>Bài đã đạt</th><th>Mini-project</th></tr></thead><tbody>
          {enr.map(e => <tr key={e.id}><td><Link to={`/courses/${e.id}`}>{e.course}</Link></td><td>{e.library} {e.version}</td><td>{e.completed}/{e.lessons}</td><td>{LBL[e.project_status === 'available' ? 'in_progress' : e.project_status] || '—'}</td></tr>)}</tbody></table>
          : <p className="sub">Chưa tham gia khóa nào. <Link to="/">Về trang chủ để tham gia.</Link></p>}
      </div>
    </>
  );
}
