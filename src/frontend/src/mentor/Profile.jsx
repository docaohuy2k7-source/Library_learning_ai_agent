import { Link } from 'react-router-dom';
import { GET } from '../common/api.js';
import { useAuth } from '../common/auth.jsx';
import { Chip, Err, Spin, useLoad } from '../common/ui.jsx';

/* Hồ sơ mentor: mở từ menu avatar (đường dẫn /mentor/profile). */
export default function Profile() {
  const { user } = useAuth();
  const list = useLoad(() => GET('/api/mentor/courses'), []);
  const rows = list.data || [];
  const pub = rows.filter(c => c.status === 'published').length;
  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<span>Hồ sơ</span></div>
      <h1>Hồ sơ mentor</h1>
      <div className="g">
        <div className="cd">
          <div className="row"><svg className="av" style={{ width: 64, height: 64 }} viewBox="0 0 40 40"><rect width="40" height="40" fill="#4F46C8" /><circle cx="20" cy="15" r="6" fill="#EEF0FF" /><path d="M8 36c0-8 5-12 12-12s12 4 12 12z" fill="#EEF0FF" /></svg>
            <div><h2>{user.name}</h2><small>{user.email}</small><br /><Chip kind="i">Mentor</Chip></div></div>
        </div>
        <div className="g3" style={{ margin: 0 }}>
          <div><b>{rows.length}</b><span>khóa học quản lý</span></div>
          <div><b>{pub}</b><span>đã xuất bản</span></div>
          <div><b>{rows.reduce((a, c) => a + c.learners, 0)}</b><span>học viên</span></div>
        </div>
      </div>
      <div className="cd"><h2>Khóa của tôi</h2>
        <Err>{list.error}</Err>
        {!list.data && !list.error && <Spin />}
        {list.data && (rows.length ? <table><thead><tr><th>Khóa</th><th>Thư viện</th><th>Trạng thái</th><th>Mã</th><th>Học viên</th></tr></thead><tbody>
          {rows.map(c => <tr key={c.id}><td><Link to={`/courses/${c.id}`}>{c.title}</Link></td><td>{c.library} {c.version}</td><td><Chip kind={c.status === 'published' ? 'ok' : 'w'}>{c.status === 'published' ? 'Đã xuất bản' : 'Bản nháp'}</Chip></td><td>{c.join_code || '—'}</td><td>{c.learners}</td></tr>)}</tbody></table>
          : <p className="sub">Chưa có khóa nào. <Link to="/courses/new">Tạo khóa đầu tiên</Link></p>)}
      </div>
    </>
  );
}
