/* Gọi API JSON của máy chủ Python. Lỗi máy chủ -> ném Error(message tiếng Việt) để giao diện hiện thông báo. */
export const authEvents = new EventTarget();

export async function api(method, url, body) {
  let r;
  try {
    r = await fetch(url, {
      method, credentials: 'same-origin',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) { throw new Error('Không kết nối được máy chủ. Hãy kiểm tra máy chủ web còn chạy không.'); }
  let d = {};
  try { d = await r.json(); } catch (e) { /* thân rỗng */ }
  if (r.status === 401 && !url.startsWith('/api/login') && !url.startsWith('/api/me')) authEvents.dispatchEvent(new Event('unauthorized'));
  if (!r.ok) { const er = new Error(d.error || ('Lỗi ' + r.status)); er.status = r.status; er.data = d; throw er; }
  return d;
}
export const GET = u => api('GET', u);
export const POST = (u, b) => api('POST', u, b ?? {});
export const PUT = (u, b) => api('PUT', u, b);
export const DEL = u => api('DELETE', u);

/* Đọc file người dùng chọn: văn bản (UTF-8) hoặc base64 (file nhị phân như PDF). */
export const readText = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(new Error('Không đọc được file.')); r.readAsText(f); });
export const readBase64 = f => new Promise((ok, no) => {
  const r = new FileReader();
  r.onload = () => ok(String(r.result).split(',')[1] || '');
  r.onerror = () => no(new Error('Không đọc được file.'));
  r.readAsDataURL(f);
});

/* Tải một chuỗi về máy dưới dạng file (dùng cho file dữ liệu của mini-project). */
export function downloadText(name, text) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
  a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export const when = t => t ? t.replace('T', ' ').slice(0, 16) : '';
export const kb = n => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB';
