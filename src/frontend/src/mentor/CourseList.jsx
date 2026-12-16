import { Link } from 'react-router-dom';
import { GET } from '../common/api.js';
import { Chip, Err, Spin, useLoad } from '../common/ui.jsx';

const LEVEL = { beginner: 'Mới bắt đầu', intermediate: 'Trung cấp' };

/* Màn hình chính: các khóa mentor quản lý dưới dạng thẻ; thẻ cuối "+" dẫn tới trang tạo khóa. */
export default function CourseList() {
  const list = useLoad(() => GET('/api/mentor/courses'), []);
  const health = useLoad(() => GET('/api/health'), []);
  const hl = health.data;
  return (
    <>
      <h1>Khóa học của bạn</h1>
      <p className="sub">Chọn một khóa để xem lộ trình, soạn bài và chấm bài. Bấm “+” để tạo khóa mới.</p>
      {hl && <div className="row" style={{ marginBottom: 6 }}>
        <Chip kind={hl.ai === 'llm' ? 'ok' : 'w'}>AI: {hl.ai === 'llm' ? 'đang dùng LLM' : 'offline (chưa có FIT_API_KEY)'}</Chip>
        <Chip kind={hl.sandbox_ok ? 'ok' : 'w'}>Sandbox: {hl.sandbox_ok ? 'sẵn sàng' : (hl.sandbox ? 'không kết nối được' : 'chưa cấu hình')}</Chip>
      </div>}
      <Err>{list.error}</Err>
      {!list.data && !list.error && <p><Spin />Đang tải...</p>}
      {list.data && <div className="cgrid">
        {list.data.map(c => {
          const pct = c.lessons ? Math.round(100 * c.lessons_ready / c.lessons) : 0;
          return (
            <Link key={c.id} to={`/courses/${c.id}`} className="cc" aria-label={`Mở khóa ${c.title}`}>
              <div className="row" style={{ justifyContent: 'space-between' }}>
                <Chip kind={c.status === 'published' ? 'ok' : 'w'}>{c.status === 'published' ? 'Đã xuất bản' : 'Bản nháp'}</Chip>
                {c.join_code ? <span className="code" title="Mã tham gia">{c.join_code}</span> : <span className="meta">Chưa có mã</span>}
              </div>
              <h2>{c.title}</h2>
              <div className="meta">{c.library} {c.version} · {c.language} · {LEVEL[c.level] || c.level}</div>
              <div className="desc">{c.description || 'Chưa có mô tả.'}</div>
              <div className="bar" aria-hidden="true"><i style={{ width: pct + '%' }} /></div>
              <div className="meta">{c.lessons_ready}/{c.lessons} bài đã soạn · {c.learners} học viên</div>
            </Link>
          );
        })}
        <Link to="/courses/new" className="cc add" aria-label="Tạo khóa học mới"><b>+</b><span>Tạo khóa học mới</span></Link>
      </div>}
    </>
  );
}
