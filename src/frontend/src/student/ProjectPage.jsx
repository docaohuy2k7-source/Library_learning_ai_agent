import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { GET, POST, kb, readText, when } from '../common/api.js';
import { CodeBlock, CodeEditor, Md, inline } from '../common/code.jsx';
import { boom } from '../common/confetti.js';
import { langOf } from '../common/highlight.js';
import { Chip, Spin, useToast } from '../common/ui.jsx';
import { Hero } from './shared.jsx';
import { useCourse } from './state.jsx';

const EXT = { python: '.py', 'c++': '.cpp,.cc,.cxx', cpp: '.cpp,.cc,.cxx', java: '.java', javascript: '.js,.mjs', typescript: '.ts' };

export default function ProjectPage() {
  const { ov, eid, health, reload, base } = useCourse(), toast = useToast();
  const [p, setP] = useState(null), [code, setCode] = useState(''), [fn, setFn] = useState('');
  const [run, setRun] = useState(null), [busy, setBusy] = useState(''), [hint, setHint] = useState(1), [err, setErr] = useState('');
  const fileIn = useRef(null);
  const locked = ov && ov.project.status === 'locked';

  const load = async () => { const r = await GET(`/api/learner/enrollments/${eid}/project`); setP(r); return r; };
  useEffect(() => {
    if (!ov || locked) return;
    load().then(r => setCode(c => c || r.starter_code || '')).catch(e => setErr(e.message));
  }, [eid, !!ov, locked]); // eslint-disable-line react-hooks/exhaustive-deps

  const lang = langOf(ov.course.language || 'python'), accept = EXT[(ov.course.language || 'python').toLowerCase()] || '';
  if (locked) return <><Hero k="Mini-project" t="Chưa mở" s="Hoàn thành quiz của mọi bài học (từ 3,5 sao) để mở mini-project." /><Link className="b p" to={`${base}/map`}>Về bản đồ</Link></>;
  if (err) return <p className="er" role="alert">{err}</p>;
  if (!p) return <div className="cd"><Spin />Đang tải...</div>;

  const after = async (r, x) => {
    setRun(r); if (r.total && r.passed === r.total) boom(x, undefined);
    await load(); reload();
  };
  /* Nộp code đang gõ trên web */
  const submitWeb = async e => {
    if (!code.trim()) return toast('Hãy viết hoặc tải code lên trước');
    setBusy('run'); const x = e.clientX;
    try { await after(await POST(`/api/learner/enrollments/${eid}/submit`, { code, hint_level: hint }), x); } catch (er) { toast(er.message, 5000); }
    setBusy('');
  };
  /* Nộp thẳng file làm trên máy: không cần mở khung gõ code */
  const submitFile = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    if (f.size > 200000) return toast('File quá lớn (tối đa 200 KB)');
    setBusy('file');
    try { const text = await readText(f); setFn(f.name); setCode(text); await after(await POST(`/api/learner/enrollments/${eid}/submit-file`, { filename: f.name, content: text, hint_level: hint }), innerWidth / 2); toast('Đã nộp file ' + f.name); }
    catch (er) { toast(er.message, 5000); }
    setBusy('');
  };
  /* Mở file vào khung để xem/sửa trước khi nộp */
  const loadFile = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    if (f.size > 200000) return toast('File quá lớn (tối đa 200 KB)');
    setCode(await readText(f)); setFn(f.name); setRun(null);
  };

  const res = run ? run.tests : null, nOk = res ? res.filter(t => t.passed).length : 0;
  return (
    <>
      <Hero k="Mini-project" t={p.title} s="Làm trên web hoặc ngay trên máy của bạn rồi nộp file. Chạy test trên sandbox, sửa rồi nộp lại." />
      <div className="g">
        <div className="cd">
          <h2>Đề bài</h2>
          <Md text={p.statement} lang={lang} />
          {p.attachments.length > 0 && <><h3>File đề bài do mentor đưa</h3>{p.attachments.map(a => <div className="m" key={a.id}><span><a href={`/api/learner/enrollments/${eid}/project/attachments/${a.id}`} download>{a.name}</a> <small>({kb(a.size)})</small></span></div>)}</>}
          {p.files.length > 0 && <><h3>File dữ liệu</h3>{p.files.map(f => <details key={f.path}><summary><code>{f.path}</code></summary><CodeBlock code={f.content} lang="plain" /></details>)}</>}
          {p.allowed_apis.length > 0 && <p>API nên dùng: {p.allowed_apis.map(a => <Chip key={a}>{a}</Chip>)}</p>}
          <h3 style={{ marginTop: 14 }}>Yêu cầu / test {res && (res.length ? <Chip kind={nOk === res.length ? 'ok' : 'w'}>{nOk} trên {res.length} đạt</Chip> : <Chip kind="w">Sandbox chưa chạy được test, hãy báo mentor</Chip>)}</h3>
          {p.tests.map(t => {
            const r = res && res.find(x => x.id === t.id);
            return <div className="m" key={t.id}><span><b>{t.name}</b>{t.hidden && <Chip> ẩn</Chip>}<small style={{ display: 'block' }}>{t.description}</small>
              {r && !r.passed && <small style={{ display: 'block', color: 'var(--er)' }}>{r.message}{r.expected ? <><br />Mong đợi: <code>{r.expected}</code><br />Thực tế: <code>{r.actual}</code></> : null}</small>}</span>
              {!r ? <Chip>Chưa chạy</Chip> : r.passed ? <Chip kind="ok">Đạt</Chip> : <Chip kind="w">Chưa đạt</Chip>}</div>;
          })}
          {health && health.ai === 'llm' && <div className="row" style={{ marginTop: 12 }}><label style={{ margin: 0 }}>Mức gợi ý (1 nhẹ - 4 chi tiết) <select className="inp" style={{ width: 90, display: 'inline-block' }} value={hint} onChange={e => setHint(+e.target.value)}>{[1, 2, 3, 4].map(n => <option key={n}>{n}</option>)}</select></label></div>}
        </div>
        <div className="cd">
          <div className="dz" style={{ marginBottom: 12 }}>
            <b>Đã làm xong trên máy? Nộp thẳng file</b><br /><small>{accept ? `File ${accept.replace(/,/g, ' / ')}, tối đa 200 KB` : 'Tối đa 200 KB'}. Hệ thống chạy test ngay và ghi nhận một lần nộp.</small><br />
            <input ref={fileIn} type="file" accept={accept} hidden aria-label="Chọn file để nộp" onChange={submitFile} />
            <button className="b p" style={{ marginTop: 8 }} disabled={!!busy} onClick={() => fileIn.current.click()}>{busy === 'file' ? <><Spin />Đang nộp...</> : 'Chọn file và nộp'}</button>
          </div>
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <b>Hoặc viết trực tiếp trên web</b>
            <label className="b s" style={{ margin: 0, cursor: 'pointer' }}>Mở file vào khung<input type="file" accept={accept + ',.txt'} hidden aria-label="Mở file vào khung code" onChange={loadFile} /></label>
          </div>
          {fn && <p><span className="filechip">Đang mở: {fn}</span></p>}
          <CodeEditor value={code} onChange={setCode} lang={lang} id="mc" label="Khung code mini-project" placeholder="Gõ code mini-project ở đây" minRows={12} />
          <div className="row">
            <button className="b p" disabled={!!busy} onClick={submitWeb}>{busy === 'run' ? <><Spin />Đang chạy trên sandbox...</> : 'Chạy test và nộp'}</button>
            <button className="b" onClick={() => { setCode(''); setFn(''); setRun(null); }}>Xóa code</button>
          </div>
          {run && run.feedback && <div className="fb bad"><div><b>{run.feedback.cause}</b><p>{inline(run.feedback.explanation)}</p>{(run.feedback.doc_refs || []).length > 0 && <p className="sub">Tài liệu: {run.feedback.doc_refs.join(', ')}</p>}</div></div>}
          {p.status === 'completed' && <div className="fb ok"><b>Đã hoàn thành mini-project</b></div>}
        </div>
      </div>
      <div className="cd">
        <h2>Các lần nộp</h2>
        {p.attempts.length ? <table><thead><tr><th>#</th><th>Lúc</th><th>Cách nộp</th><th>Test</th><th>Điểm</th><th>Nhận xét của mentor</th></tr></thead><tbody>
          {p.attempts.slice().reverse().map(a => <tr key={a.n}><td>{a.n}</td><td>{when(a.submitted_at)}</td><td>{a.filename ? <Chip kind="i">File: {a.filename}</Chip> : 'Trên web'}</td><td>{a.passed}/{a.total}</td><td>{Math.round(a.score * 100)}</td>
            <td>{a.review ? <><Chip kind={a.review.status === 'ok' ? 'ok' : 'e'}>{a.review.status === 'ok' ? 'Đạt' : 'Cần sửa'} · {a.review.score}/100</Chip> {a.review.comment}</> : <small>Chưa chấm</small>}</td></tr>)}</tbody></table>
          : <p className="sub">Chưa có lần nộp nào.</p>}
      </div>
    </>
  );
}
