import { useEffect } from 'react';
import { Link, NavLink, Navigate, Outlet, Route, Routes, useMatch } from 'react-router-dom';
import { AccountMenu, LoginGate, useAuth } from '../common/auth.jsx';
import { CourseProvider, CourseScope } from './state.jsx';
import Home from './Home.jsx';
import CoursePage from './CoursePage.jsx';
import MapPage from './MapPage.jsx';
import LessonPage from './LessonPage.jsx';
import CheckpointPage from './CheckpointPage.jsx';
import ProjectPage from './ProjectPage.jsx';
import Profile from './Profile.jsx';

/* Thanh trên: ở trang chủ chỉ có logo + avatar. Khi đang ở trong một khóa mới hiện "Tổng quan | Bản đồ | Mini-project" của khóa đó. */
function Header() {
  const m = useMatch('/courses/:eid/*');
  const eid = m ? m.params.eid : null;
  const sub = m ? (m.params['*'] || '') : '';
  const on = k => sub === k || sub.startsWith(k + '/');
  const cls = active => active ? 'active' : '';
  return (
    <header className="top">
      <Link className="br" to="/" style={{ color: 'inherit', textDecoration: 'none' }}><i>{'{ }'}</i>LibLearn</Link>
      <nav className="nv" aria-label="Điều hướng khóa học">
        {eid && <>
          <NavLink end to={`/courses/${eid}`} className={() => cls(sub === '')}>Tổng quan</NavLink>
          <NavLink to={`/courses/${eid}/map`} className={() => cls(on('map') || on('lessons') || on('checkpoints'))}>Bản đồ</NavLink>
          <NavLink to={`/courses/${eid}/project`} className={() => cls(on('project'))}>Mini-project</NavLink>
        </>}
      </nav>
      <div className="me"><AccountMenu fallback="Tài khoản" profileTo="/profile" /></div>
    </header>
  );
}

function Shell() { return <><Header /><main id="v"><Outlet /></main></>; }

export default function App() {
  const { user, ready } = useAuth();
  useEffect(() => { document.title = 'LibLearn – Học thư viện lập trình'; }, []);
  if (!ready) return null;
  if (!user) return <LoginGate title="Đăng nhập để học" hint="Dùng tài khoản học viên để vào khóa học." demo={<>Học viên: <b>hocvien@liblearn.demo</b> / <b>HocVien#2026</b></>} />;
  return (
    <CourseProvider>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<Home />} />
          <Route path="profile" element={<Profile />} />
          <Route path="courses/:eid" element={<CourseScope />}>
            <Route index element={<CoursePage />} />
            <Route path="map" element={<MapPage />} />
            <Route path="lessons/:lid" element={<LessonPage />} />
            <Route path="checkpoints/:id" element={<CheckpointPage />} />
            <Route path="project" element={<ProjectPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </CourseProvider>
  );
}
