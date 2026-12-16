import { useRef, useState } from 'react';
import { Link, useOutletContext } from 'react-router-dom';
import { POST, PUT, DEL, downloadText, kb, readBase64, readText } from '../common/api.js';
import { CodeEditor } from '../common/code.jsx';
import { langOf } from '../common/highlight.js';
import { Chip, Err, Issues, Spin, useAct, useToast } from '../common/ui.jsx';

const clone = o => JSON.parse(JSON.stringify(o));

/* Mini-project là một "bài" của lộ trình. Mentor ra đề, đặt test, và có thể tải file lên (test case, đề bài, tài liệu yêu cầu). */
export default function ProjectPage() {
  const { c, setC, reload } = useOutletContext();
  const act = useAct(), toast = useToast();
  const [p, setP] = useState(() => ({ ...clone(c.mini_project), allowed: (c.mini_project.allowed_apis || []).join(', ') }));
  const [res, setRes] = useState(null), [busy, setBusy] = useState(''), [err, setErr] = useState('');
  const testsIn = useRef(null), stmtIn = useRef(null), attIn = useRef(null);
  const draft = c.status === 'draft', dis = draft ? {} : { disabled: true };
  const lang = langOf(c.language), pyTests = c.language.toLowerCase().startsWith('py');
  const upd = patch => setP({ ...p, ...patch });
  const setT = (i, patch) => upd({ test_cases: p.test_cases.map((t, k) => k === i ? { ...t, ...patch } : t) });
  const setF = (i, patch) => upd({ files: p.files.map((f, k) => k === i ? { ...f, ...patch } : f) });
  const att = c.mini_project.attachments || [];

  const save = async () => {
    const body = clone(p); body.allowed_apis = p.allowed.split(',').map(s => s.trim()).filter(Boolean); delete body.allowed; delete body.attachments;
    body.attachments = c.mini_project.attachments;               // giữ nguyên file đã tải lên
    const r = await act(() => PUT(`/api/mentor/courses/${c.id}/project`, body), 'Đã lưu mini-project');
    if (r) { setRes({ issues: r.issues }); reload(); }
  };
  const check = async () => {
    setBusy('check');
    const r = await act(() => POST(`/api/mentor/courses/${c.id}/check-tests`));
    setBusy('');
    if (r) setRes({ check: true, issues: r.issues });
  };
  const take = r => { if (r) { setC(r); } return r; };

  /* Tải file lên: đọc phía trình duyệt rồi gửi JSON; máy chủ kiểm tra loại file, kích thước, nội dung. */
  const importTests = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    const r = await act(async () => POST(`/api/mentor/courses/${c.id}/project/import-tests`, { filename: f.name, content: await readText(f) }));
    if (r) { setC(r.course); setP(x => ({ ...x, test_cases: clone(r.course.mini_project.test_cases) })); toast(`Đã nhập ${r.imported.length} test từ ${f.name}`); }
  };
  const importStatement = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    const r = take(await act(async () => POST(`/api/mentor/courses/${c.id}/project/import-statement`, { filename: f.name, content: await readText(f), append: false }), `Đã nhập đề bài từ ${f.name}`));
    if (r) setP(x => ({ ...x, statement: r.mini_project.statement, title: r.mini_project.title || x.title }));
  };
  const addAttachment = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    setErr('');
    try { setC(await POST(`/api/mentor/courses/${c.id}/project/attachments`, { name: f.name, data: await readBase64(f), role: 'requirements' })); toast('Đã tải lên ' + f.name); }
    catch (x) { setErr(x.message); }
  };
  const rmAttachment = async a => { take(await act(() => DEL(`/api/mentor/courses/${c.id}/project/attachments/${a.id}`), 'Đã xóa file')); };
  const totalW = p.test_cases.reduce((a, t) => a + (+t.weight || 0), 0);

  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<Link to={`/courses/${c.id}`}>{c.title}</Link>›<span>Mini-project</span></div>
      <h1>Mini-project</h1>
      <p className="sub">Bạn ra đề và đặt test. Test ẩn giúp tránh học viên viết code chỉ để qua test; học viên vẫn thấy tên và mô tả test ẩn. Học viên có thể làm trên web hoặc nộp file.</p>
      {!draft && <p className="er">Khóa đã xuất bản nên mini-project bị khóa. Hãy nhân bản khóa để sửa.</p>}
      <Err>{err}</Err>

      <div className="g">
        <div className="cd">
          <h2>Đề bài</h2>
          <label>Tên<input className="inp" {...dis} value={p.title} onChange={e => upd({ title: e.target.value })} /></label>
          <label>Mô tả đề bài (Markdown)<textarea className="inp" style={{ minHeight: 160 }} {...dis} value={p.statement} onChange={e => upd({ statement: e.target.value })} /></label>
          <label>Code khởi đầu</label>
          <CodeEditor value={p.starter_code} onChange={v => upd({ starter_code: v })} lang={lang} label="Code khởi đầu" minRows={5} disabled={!draft} />
          <label>Lời giải tham chiếu (chỉ mentor thấy)</label>
          <CodeEditor value={p.reference_solution} onChange={v => upd({ reference_solution: v })} lang={lang} label="Lời giải tham chiếu" minRows={5} disabled={!draft} />
          <label>API bắt buộc phải dạy (cách nhau bằng dấu phẩy)<input className="inp" {...dis} value={p.allowed} onChange={e => upd({ allowed: e.target.value })} placeholder="DataFrame.groupby, GroupBy.mean" /></label>
          <label>Thời lượng ước tính (phút)<input className="inp" {...dis} inputMode="numeric" value={p.estimated_minutes} onChange={e => upd({ estimated_minutes: +e.target.value || 0 })} /></label>

          <h3>File dữ liệu đi kèm đề (hiện trong sandbox)</h3>
          {p.files.map((f, i) => (
            <div className="m" key={i}>
              <input className="inp" style={{ flex: '1 1 140px' }} {...dis} aria-label="Tên file" value={f.path} onChange={e => setF(i, { path: e.target.value })} />
              <button className="b s" {...dis} onClick={() => upd({ files: p.files.filter((_, k) => k !== i) })}>Xóa</button>
              <textarea className="inp mono" style={{ flex: '1 1 100%' }} {...dis} aria-label="Nội dung file" value={f.content} onChange={e => setF(i, { content: e.target.value })} />
            </div>
          ))}
          <button className="b s" {...dis} onClick={() => upd({ files: [...p.files, { path: 'data.csv', content: '' }] })}>Thêm file</button>
        </div>

        <div className="cd">
          <h2>Tải file lên</h2>
          <p className="sub">Cách nhanh nhất để đưa đề và test vào: tải file lên thay vì gõ tay.</p>
          <div className="drop" style={{ marginBottom: 12 }}>
            <b>Test case</b> (.json hoặc .py)<br /><small>.json: danh sách test hoặc {'{"tests": [...]}'}; .py: một file pytest = một test</small><br />
            <input ref={testsIn} type="file" accept=".json,.py" hidden onChange={importTests} />
            <button className="b s" style={{ marginTop: 8 }} {...dis} onClick={() => testsIn.current.click()}>Chọn file test</button>
          </div>
          <div className="drop" style={{ marginBottom: 12 }}>
            <b>Đề bài / yêu cầu</b> (.md hoặc .txt)<br /><small>Thay nội dung ô “Mô tả đề bài”</small><br />
            <input ref={stmtIn} type="file" accept=".md,.txt,.markdown" hidden onChange={importStatement} />
            <button className="b s" style={{ marginTop: 8 }} {...dis} onClick={() => stmtIn.current.click()}>Chọn file đề bài</button>
          </div>
          <div className="drop">
            <b>File đính kèm cho học viên</b> (PDF, DOCX, ZIP, CSV, ảnh... tối đa 5 MB)<br />
            <input ref={attIn} type="file" hidden onChange={addAttachment} />
            <button className="b s" style={{ marginTop: 8 }} {...dis} onClick={() => attIn.current.click()}>Tải file lên</button>
          </div>
          {att.length > 0 && <div style={{ marginTop: 12 }}>{att.map(a => (
            <div className="m" key={a.id}>
              <span className="f"><a href={`/api/mentor/courses/${c.id}/project/attachments/${a.id}`} download>{a.name}</a> <small>({kb(a.size)})</small></span>
              <button className="b s" {...dis} onClick={() => rmAttachment(a)}>Xóa</button>
            </div>))}</div>}
          {p.files.length > 0 && <p className="sub" style={{ marginTop: 10 }}>Mẹo: <button className="b s" onClick={() => p.files.forEach(f => downloadText(f.path, f.content))}>Tải các file dữ liệu về máy</button></p>}
        </div>
      </div>

      <div className="cd">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <h2>Test case</h2><Chip kind="i">{p.test_cases.length} test · tổng trọng số {totalW}</Chip>
        </div>
        {p.test_cases.map((t, i) => (
          <div className="ch" style={{ marginTop: 10 }} key={i}>
            <div className="row">
              <input className="inp" style={{ width: 90 }} {...dis} aria-label="Id" value={t.id} onChange={e => setT(i, { id: e.target.value })} />
              <input className="inp" style={{ flex: '1 1 160px' }} {...dis} aria-label="Tên test" value={t.name} onChange={e => setT(i, { name: e.target.value })} />
              <select className="inp" style={{ width: 150 }} {...dis} value={t.kind} onChange={e => setT(i, { kind: e.target.value })}><option value="io">io (so stdout)</option><option value="pytest">pytest</option></select>
            </div>
            <label style={{ marginTop: 8 }}>Mô tả (học viên thấy)<input className="inp" {...dis} value={t.description} onChange={e => setT(i, { description: e.target.value })} /></label>
            {t.kind === 'pytest'
              ? <><label>Code test (hàm test_* nhận fixture <code>submission</code>)</label><CodeEditor value={t.code} onChange={v => setT(i, { code: v })} lang="python" label="Code test" minRows={4} disabled={!draft} /></>
              : <><label>Input (stdin)<textarea className="inp mono" {...dis} value={t.stdin} onChange={e => setT(i, { stdin: e.target.value })} /></label>
                <label>Output mong đợi (stdout)<textarea className="inp mono" {...dis} value={t.expected_stdout} onChange={e => setT(i, { expected_stdout: e.target.value })} /></label></>}
            <div className="row">
              <label style={{ margin: 0 }}>Trọng số <input className="inp" style={{ width: 80, display: 'inline-block' }} {...dis} value={t.weight} onChange={e => setT(i, { weight: +e.target.value || 0 })} /></label>
              <label style={{ margin: 0, display: 'flex', gap: 6, alignItems: 'center' }}><input type="checkbox" {...dis} checked={!!t.hidden} onChange={e => setT(i, { hidden: e.target.checked })} /> Test ẩn</label>
              <button className="b s" {...dis} onClick={() => upd({ test_cases: p.test_cases.filter((_, k) => k !== i) })}>Xóa test</button>
            </div>
          </div>
        ))}
        <button className="b s" style={{ marginTop: 12 }} {...dis} onClick={() => upd({ test_cases: [...p.test_cases, { id: 't' + (p.test_cases.length + 1), name: 'Test mới', kind: 'io', code: '', stdin: '', expected_stdout: '', description: '', weight: 1, hidden: false }] })}>Thêm test</button>
        <div className="row" style={{ marginTop: 14 }}>
          <button className="b p" {...dis} onClick={save}>Lưu mini-project</button>
          <button className="b" disabled={!!busy} onClick={check}>{busy === 'check' && <Spin />}Kiểm tra test bằng lời giải mẫu</button>
        </div>
        {res && <div style={{ marginTop: 10 }}>
          {res.check && res.issues.length === 0 ? <Chip kind="ok">Lời giải mẫu qua hết test trên sandbox</Chip>
            : <>{res.check && <p><b>Lời giải mẫu chưa qua hết test:</b></p>}<Issues list={res.issues} /></>}
        </div>}
      </div>
    </>
  );
}
