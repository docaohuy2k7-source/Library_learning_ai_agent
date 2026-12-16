import { createContext, useContext, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { GET, POST, PUT, authEvents } from './api.js';

const AuthCtx = createContext(null);
export const useAuth = () => useContext(AuthCtx);

/* Nền sáng/tối: lưu theo TÀI KHOẢN trên máy chủ; localStorage chỉ để trang mở ra đúng màu ngay, trước khi máy chủ trả lời. */
const THEME_KEY = 'liblearn.theme';
function applyTheme(t) {
  if (t !== 'dark' && t !== 'light') return;
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem(THEME_KEY, t); } catch (e) { /* trình duyệt chặn lưu trữ */ }
}
try { applyTheme(localStorage.getItem(THEME_KEY)); } catch (e) { /* bỏ qua */ }
let themeRole = null;

export function AuthProvider({ role, children }) {            // role: 'mentor' | 'learner' (cookie riêng cho từng vai trò)
  const [user, setUser] = useState(null), [ready, setReady] = useState(false);
  themeRole = role;
  const take = u => { setUser(u); if (u && u.prefs) applyTheme(u.prefs.theme); };
  useEffect(() => {
    GET('/api/me?role=' + role).then(d => { if (d.user && d.user.role === role) take(d.user); }).catch(() => {}).finally(() => setReady(true));
    const off = () => setUser(null);
    authEvents.addEventListener('unauthorized', off);
    return () => authEvents.removeEventListener('unauthorized', off);
  }, [role]);
  const login = async (email, password) => { const d = await POST('/api/login', { email, password, role }); take(d.user); };
  const logout = async () => { try { await POST('/api/logout', { role }); } catch (e) { /* bỏ qua */ } setUser(null); };
  return <AuthCtx.Provider value={{ user, ready, login, logout, role }}>{children}</AuthCtx.Provider>;
}

export function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  if (themeRole) PUT('/api/me/prefs?role=' + themeRole, { theme: next }).catch(() => {});   // lưu vào tài khoản
}

export function LoginGate({ title, hint, demo }) {
  const { login } = useAuth();
  const [em, setEm] = useState(''), [pw, setPw] = useState(''), [err, setErr] = useState('');
  const submit = async e => {
    e.preventDefault();
    const mail = em.trim().toLowerCase();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(mail)) return setErr('Email không hợp lệ.');
    if (pw.length < 8) return setErr('Mật khẩu cần ít nhất 8 ký tự.');
    try { await login(mail, pw); } catch (x) { setErr(x.message); }
  };
  return (
    <div id="lg" role="dialog" aria-modal="true" aria-labelledby="lt">
      <form className="lc" onSubmit={submit}>
        <div className="br"><i>{'{ }'}</i>LibLearn</div>
        <h1 id="lt">{title}</h1>
        <p className="mut" style={{ color: 'var(--mut)', margin: 0 }}>{hint}</p>
        <label htmlFor="le">Email</label>
        <input className="inp" id="le" type="email" autoComplete="username" placeholder="ten@email.com" value={em} onChange={e => setEm(e.target.value)} autoFocus />
        <label htmlFor="lp">Mật khẩu</label>
        <input className="inp" id="lp" type="password" autoComplete="current-password" value={pw} onChange={e => setPw(e.target.value)} />
        <div id="ler" role="alert">{err}</div>
        <button className="b p" style={{ width: '100%', marginTop: 12 }} type="submit">Đăng nhập</button>
        <div className="dm">Tài khoản demo của buổi trình diễn:<br />{demo}</div>
      </form>
    </div>
  );
}

/* Nút tài khoản + menu (đổi nền sáng/tối, đăng xuất). `extra` = các mục thêm của từng trang. */
export function AccountMenu({ fallback, extra, profileTo = '/profile' }) {
  const { user, logout } = useAuth();
  const [open, setOpen] = useState(false);
  useEffect(() => { const f = e => { if (!e.target.closest('.acc')) setOpen(false); }; document.addEventListener('click', f); return () => document.removeEventListener('click', f); }, []);
  const dark = document.documentElement.dataset.theme === 'dark';
  return (
    <div className="acc">
      <button className="ac" aria-haspopup="true" aria-expanded={open} onClick={() => setOpen(!open)}>
        <svg className="av" viewBox="0 0 40 40"><rect width="40" height="40" fill="#4F46C8" /><circle cx="20" cy="15" r="6" fill="#EEF0FF" /><path d="M8 36c0-8 5-12 12-12s12 4 12 12z" fill="#EEF0FF" /></svg>
        <span>{user ? user.name : fallback}</span>
      </button>
      {open && <div className="am" onClick={() => setOpen(false)}>
        <small>{user ? user.email : ''}</small>
        <Link className="al" to={profileTo} role="menuitem">Hồ sơ của tôi</Link>
        {extra}
        <button onClick={() => { toggleTheme(); setOpen(false); }}>{dark ? 'Chuyển nền sáng' : 'Chuyển nền tối'}</button>
        <button onClick={logout}>Đăng xuất</button>
      </div>}
    </div>
  );
}
