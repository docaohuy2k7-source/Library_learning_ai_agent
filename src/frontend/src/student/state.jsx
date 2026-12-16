import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { Outlet, useParams } from 'react-router-dom';
import { GET } from '../common/api.js';
import { Err, Spin } from '../common/ui.jsx';

const Global = createContext(null), Scope = createContext({});

/* Cấp 1: danh sách khóa học viên đã tham gia + tình trạng hệ thống (dùng ở mọi trang). */
export function CourseProvider({ children }) {
  const [enr, setEnr] = useState(null), [health, setHealth] = useState(null), [err, setErr] = useState('');
  const loadList = useCallback(async () => { try { setEnr(await GET('/api/learner/enrollments')); setErr(''); } catch (e) { setErr(e.message); setEnr([]); } }, []);
  useEffect(() => { GET('/api/health').then(setHealth).catch(() => {}); loadList(); }, [loadList]);
  const joined = async r => { await loadList(); return r; };
  return <Global.Provider value={{ enr: enr || [], loaded: enr !== null, health, err, reloadList: loadList, joined }}>{children}</Global.Provider>;
}

/* Cấp 2: một khóa cụ thể, lấy từ đường dẫn /courses/:eid. Mọi trang con (bản đồ, bài học, mini-project) đọc khóa này qua useCourse(). */
export function CourseScope() {
  const { eid } = useParams();
  const [ov, setOv] = useState(null), [err, setErr] = useState('');
  const load = useCallback(async () => { try { setOv(await GET('/api/learner/enrollments/' + eid)); setErr(''); } catch (e) { setErr(e.message); } }, [eid]);
  useEffect(() => { setOv(null); load(); }, [load]);
  if (err) return <Err>{err}</Err>;
  if (!ov) return <p><Spin />Đang tải khóa học...</p>;
  const lessons = ov.chapters.flatMap(c => c.lessons.map(l => ({ ...l, ch: c.title })));
  return <Scope.Provider value={{ eid, ov, lessons, reload: load, base: `/courses/${eid}` }}><Outlet /></Scope.Provider>;
}

export const useCourse = () => ({ ...useContext(Global), ...useContext(Scope) });
export const useScope = () => useContext(Scope);

export function useGlobalReload() { const g = useContext(Global); return g ? g.reloadList : () => {}; }
