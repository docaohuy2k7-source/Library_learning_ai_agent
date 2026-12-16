import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Spin } from '../common/ui.jsx';
import { JoinCard } from './shared.jsx';
import { useCourse } from './state.jsx';

/* Trang chủ học viên: các khóa đã tham gia dạng thẻ (giống màn hình mentor) + thẻ "+" để nhập mã tham gia khóa mới. */
export default function Home() {
  const { enr, loaded, err } = useCourse();
  const [join, setJoin] = useState(false);
  return (
    <>
      <h1>Khóa học của bạn</h1>
      <p className="sub">Chọn một khóa để xem thông tin, bản đồ kiến thức và mini-project. Bấm “+” để tham gia khóa mới bằng mã của mentor.</p>
      {err && <p className="er" role="alert">{err}</p>}
      {!loaded && <p><Spin />Đang tải...</p>}
      {loaded && <div className="cgrid">
        {enr.map(e => {
          const pct = e.lessons ? Math.round(100 * e.completed / e.lessons) : 0, all = pct === 100 && e.project_status === 'completed';
          return (
            <Link key={e.id} to={`/courses/${e.id}`} className="cc" aria-label={`Mở khóa ${e.course}`}>
              <div className="row" style={{ justifyContent: 'space-between' }}>
                <span><span className={'c ' + (all ? 'ok' : 'w')}>{all ? 'Hoàn thành' : 'Đang học'}</span>{e.unread > 0 && <span className="newdot" title="Mentor vừa cập nhật khóa học">{e.unread} cập nhật mới</span>}</span>
                <span className="meta">{e.library} {e.version}</span>
              </div>
              <h2>{e.course}</h2>
              <div className="meta">{e.language}{e.level ? ' · ' + ({ beginner: 'Mới bắt đầu', intermediate: 'Trung cấp' }[e.level] || e.level) : ''}</div>
              <div className="desc">{e.description || 'Mentor chưa thêm mô tả.'}</div>
              <div className="bar" aria-hidden="true"><i style={{ width: pct + '%' }} /></div>
              <div className="meta">{e.completed}/{e.lessons} bài đã đạt · Mini-project: {({ locked: 'chưa mở', available: 'đang làm', in_progress: 'đang làm', completed: 'đã đạt' })[e.project_status] || '—'}</div>
            </Link>
          );
        })}
        <button className="cc add" onClick={() => setJoin(true)} aria-label="Tham gia khóa học mới"><b>+</b><span>Tham gia khóa mới</span></button>
      </div>}
      {loaded && !enr.length && !join && <p className="sub">Bạn chưa tham gia khóa nào. Mentor sẽ đưa cho bạn mã tham gia 6 ký tự sau khi xuất bản khóa học.</p>}
      {(join || (loaded && !enr.length)) && <JoinCard />}
    </>
  );
}
