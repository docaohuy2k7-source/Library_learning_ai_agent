import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';

/* ---------- Toast ---------- */
const ToastCtx = createContext(() => {});
export const useToast = () => useContext(ToastCtx);
export function ToastProvider({ children }) {
  const [msg, setMsg] = useState(''); const timer = useRef(0);
  const toast = useCallback((m, ms = 2600) => { setMsg(m); clearTimeout(timer.current); timer.current = setTimeout(() => setMsg(''), ms); }, []);
  return <ToastCtx.Provider value={toast}>{children}{msg && <div className="ts" role="status">{msg}</div>}</ToastCtx.Provider>;
}

/* Chạy một thao tác bất đồng bộ; lỗi thì báo bằng toast thay vì làm hỏng trang. */
export function useAct() {
  const toast = useToast();
  return useCallback(async (fn, okMsg) => {
    try { const r = await fn(); if (okMsg) toast(okMsg); return r; }
    catch (e) { toast(e.message, 5000); return undefined; }
  }, [toast]);
}

/* ---------- Thành phần nhỏ ---------- */
export const Chip = ({ kind = '', title, children }) => <span className={'c ' + kind} title={title}>{children}</span>;
export const Spin = () => <span className="spin" />;
export const Err = ({ children }) => children ? <p className="er" role="alert">{children}</p> : null;
export const Issues = ({ list }) => list.length
  ? list.map((i, k) => <p key={k}><Chip kind={i.level === 'error' ? 'e' : 'w'}>{i.level === 'error' ? 'Lỗi' : 'Lưu ý'}</Chip>{i.message}</p>)
  : <Chip kind="ok">Hợp lệ</Chip>;

/* Tải dữ liệu khi vào trang: { data, error, reload, set } */
export function useLoad(fn, deps) {
  const [st, setSt] = useState({ data: undefined, error: '' });
  const alive = useRef(true);
  const run = useCallback(async () => {
    try { const d = await fn(); if (alive.current) setSt({ data: d, error: '' }); return d; }
    catch (e) { if (alive.current) setSt({ data: undefined, error: e.message, status: e.status, code: e.data && e.data.code }); }
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { alive.current = true; setSt({ data: undefined, error: '' }); run(); return () => { alive.current = false; }; }, [run]);
  return { ...st, reload: run, set: d => setSt({ data: d, error: '' }) };
}

/* Hộp xác nhận bằng confirm() của trình duyệt, gói lại để dễ thay thế khi test. */
export const ask = m => window.confirm(m);
