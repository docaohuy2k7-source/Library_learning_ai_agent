import { Link, Outlet, useOutletContext, useParams } from 'react-router-dom';
import { GET } from '../common/api.js';
import { Err, Spin, useLoad } from '../common/ui.jsx';

/* Tải khóa học một lần cho mọi trang con (lộ trình, bài, mini-project, chấm bài) và chia sẻ qua Outlet context. */
export default function CourseLayout() {
  const { cid } = useParams();
  const shell = useOutletContext();
  const st = useLoad(() => GET('/api/mentor/courses/' + cid), [cid]);
  if (st.error) return <><Err>{st.error}</Err><Link to="/">← Về danh sách khóa</Link></>;
  if (!st.data) return <p><Spin />Đang tải khóa học...</p>;
  return <Outlet context={{ c: st.data, setC: st.set, reload: st.reload, subs: shell.subs, reloadSubs: shell.reloadSubs }} />;
}
