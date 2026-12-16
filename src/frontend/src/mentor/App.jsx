import { useEffect } from 'react';
import { Link, NavLink, Navigate, Outlet, Route, Routes, useMatch } from 'react-router-dom';
import { AccountMenu, LoginGate, useAuth } from '../common/auth.jsx';
import { GET } from '../common/api.js';
import { useLoad } from '../common/ui.jsx';
import CourseList from './CourseList.jsx';
import CreateCourse from './CreateCourse.jsx';
import CourseLayout from './CourseLayout.jsx';
import Roadmap from './Roadmap.jsx';
import { UpdatePage } from './Updates.jsx';
import LessonPage from './LessonPage.jsx';
import ProjectPage from './ProjectPage.jsx';
import Grading from './Grading.jsx';
import Profile from './Profile.jsx';

/* Thanh trên cùng. Ở màn hình chính chỉ có logo + tài khoản; khi vào một khóa thì có "Lộ trình" và "Chấm bài". */
function Header({ pending }) {
  const inCourse = useMatch('/courses/:cid/*');
  const cid = inCourse && inCourse.params.cid !== 'new' ? inCourse.params.cid : null;
  const grading = !!useMatch('/courses/:cid/grading'), updating = !!useMatch('/courses/:cid/update');
  return (
    <header className="top">
      <Link to="/" className="br" style={{ color: 'inherit', textDecoration: 'none' }}><i>{'{ }'}</i>LibLearn <small>Mentor</small></Link>
      <nav className="nv" aria-label="Điều hướng khóa học">
        {cid && <>
          <NavLink to={`/courses/${cid}`} className={() => grading || updating ? '' : 'active'}>Lộ trình</NavLink>
          <NavLink to={`/courses/${cid}/grading`}>Chấm bài{pending > 0 && <span className="c w" style={{ marginLeft: 6, marginRight: 0 }}>{pending}</span>}</NavLink>
        </>}
      </nav>
      <a className="b lk" href="/student" target="_blank" rel="noopener">Giao diện học viên</a>
      <AccountMenu fallback="Mentor" />
    </header>
  );
}

export default function App() {
  const { user, ready } = useAuth();
  useEffect(() => { document.title = 'LibLearn Mentor'; }, []);
  if (!ready) return null;
  if (!user) return <LoginGate title="Đăng nhập Mentor" hint="Chỉ dành cho giảng viên và người quản trị khóa học." demo={<>Mentor: <b>mentor@liblearn.demo</b> / <b>Mentor#2026</b></>} />;
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<CourseList />} />
        <Route path="profile" element={<Profile />} />
        <Route path="courses/new" element={<CreateCourse />} />
        <Route path="courses/:cid" element={<CourseLayout />}>
          <Route index element={<Roadmap />} />
          <Route path="update" element={<UpdatePage />} />
          <Route path="lessons/:lid" element={<LessonPage />} />
          <Route path="project" element={<ProjectPage />} />
          <Route path="grading" element={<Grading />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}

/* Khung chung: thanh trên + vùng nội dung. Danh sách bài nộp nạp ở đây để huy hiệu "chờ chấm" luôn đúng. */
function Shell() {
  const m = useMatch('/courses/:cid/*');
  const cid = m && m.params.cid !== 'new' ? m.params.cid : null;
  const subs = useLoad(() => cid ? GET(`/api/mentor/courses/${cid}/submissions`) : Promise.resolve([]), [cid]);
  const pending = (subs.data || []).filter(s => !s.review).length;
  return (
    <>
      <Header pending={pending} />
      <main><Outlet context={{ subs: subs.data || [], reloadSubs: subs.reload }} /></main>
    </>
  );
}
