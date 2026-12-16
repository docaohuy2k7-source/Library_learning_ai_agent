import { useEffect, useState } from 'react';
import { Link, useNavigate, useOutletContext, useParams, useSearchParams } from 'react-router-dom';
import { GET, POST, PUT, when } from '../common/api.js';
import { CodeEditor, Md } from '../common/code.jsx';
import { langOf } from '../common/highlight.js';
import { Chip, Err, Spin, ask, useAct, useLoad } from '../common/ui.jsx';

const blankQ = () => ({ q: '', answer: '', level: 3, options: ['', '', '', ''], explanation: '' });
const blankEx = () => ({ title: 'Bài tập mới', level: 3, instructions: '', starter_code: '', solution: '', hint: '', expected_output: '' });

/* Nội dung một bài: mentor tạo bằng AI (một lần gọi) hoặc soạn tay, xem trước, sửa rồi học viên mới nhận được. */
export default function LessonPage() {
  const { lid } = useParams();
  const { c, reload } = useOutletContext();
  const act = useAct(), nav = useNavigate();
  const [sp] = useSearchParams();
  const st = useLoad(() => GET(`/api/mentor/courses/${c.id}/lessons/${lid}`), [c.id, lid]);
  const [d, setD] = useState(null), [mode, setMode] = useState('edit'), [busy, setBusy] = useState(''), [err, setErr] = useState('');
  const L = st.data, lang = langOf(c.language);

  useEffect(() => {                                              // nạp bản nháp để sửa mỗi khi dữ liệu máy chủ đổi
    if (!L) return;
    const x = L.doc && L.doc.content;
    setD(x ? { explanation: x.explanation || '', code_example: x.code_example || '', quiz: (x.quiz || []).map(q => ({ ...q, options: q.options || [] })), exercises: (x.exercises || []).map(e => ({ expected_output: '', ...e })) }
      : { explanation: '', code_example: '', quiz: [], exercises: [] });
    setErr('');
  }, [L]);

  if (st.error) return <><Err>{st.error}</Err><Link to={`/courses/${c.id}`}>← Về lộ trình</Link></>;
  if (!L || !d) return <p><Spin />Đang tải bài học...</p>;

  const isEnv = L.kind === 'env', gen = L.doc && L.doc.generation, hasDoc = !!(L.doc && L.doc.content);
  const frozen = !!L.frozen, lo = L.outline || {};
  // Khóa đã xuất bản: trang bài CHỈ XEM, trừ khi mở từ trang “Cập nhật khóa học” (?edit=1) hoặc là bài chưa công bố.
  const viewOnly = !isEnv && L.published && !L.pending && sp.get('edit') !== '1';
  const revise = async () => {
    const r = await act(() => POST(`/api/mentor/courses/${c.id}/updates/revise/${lid}`, {}), 'Đã tạo bản cập nhật (chưa công bố)');
    if (r) { reload(); nav(`/courses/${c.id}/lessons/${r.created}`); }
  };
  const upd = patch => setD({ ...d, ...patch });
  const setQ = (i, p) => upd({ quiz: d.quiz.map((q, k) => k === i ? { ...q, ...p } : q) });
  const setE = (i, p) => upd({ exercises: d.exercises.map((e, k) => k === i ? { ...e, ...p } : e) });

  const generate = async () => {
    const overwrite = hasDoc;
    if (overwrite && !ask(L.doc.edited_by_mentor ? 'Bạn đã chỉnh sửa bài này. Sinh lại sẽ mất các chỉnh sửa. Tiếp tục?' : 'Bài đã có nội dung. Sinh lại sẽ thay thế. Tiếp tục?')) return;
    setBusy('gen'); setErr('');
    const r = await act(() => POST(`/api/mentor/courses/${c.id}/lessons/${lid}/generate`, { overwrite }), isEnv ? 'Đã dựng lại Bài 0' : 'AI đã tạo nội dung bài');
    setBusy('');
    if (r) { st.set(r); reload(); }
  };
  const save = async () => {
    setBusy('save'); setErr('');
    const body = { explanation: d.explanation, code_example: d.code_example };
    if (!isEnv) {
      body.quiz = d.quiz.map(q => { const o = (q.options || []).map(s => s.trim()).filter(Boolean); return { ...q, options: o, type: q.type === 'true_false' && o.length ? 'true_false' : undefined }; });
      body.exercises = d.exercises;
    }
    try { const r = await PUT(`/api/mentor/courses/${c.id}/lessons/${lid}`, body); st.set(r); reload(); setMode('edit'); }
    catch (x) { setErr(x.message); }
    setBusy('');
  };

  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<Link to={`/courses/${c.id}`}>{c.title}</Link>›{(L.pending || sp.get('edit') === '1') && <><Link to={`/courses/${c.id}/update`}>Cập nhật khóa học</Link>›</>}<span>{L.id}</span></div>
      <h1>{L.id}: {L.title}</h1>
      <div className="row" style={{ marginBottom: 8 }}>
        {L.ready ? <Chip kind="ok">{L.doc.edited_by_mentor ? 'Đã chỉnh sửa' : 'Đã tạo'}</Chip> : <Chip kind="w">{hasDoc ? 'Cần tạo lại' : 'Chưa tạo'}</Chip>}
        {gen && gen.source && <Chip kind="i">Nguồn: {({ llm: 'AI', offline: 'AI offline', mentor: 'Mentor', system: 'Hệ thống' })[gen.source] || gen.source}</Chip>}
        {L.doc && L.doc.updated_at && <Chip>Cập nhật {when(L.doc.updated_at)}</Chip>}
        {lo.tag && <Chip kind="i">{lo.tag}{lo.added_at ? ' · ' + when(lo.added_at) : ''}</Chip>}
        {lo.revision_of && <Chip>Bản cập nhật của {lo.revision_of}</Chip>}
        {L.pending && <Chip kind="w">Chưa công bố</Chip>}
        {frozen ? <Chip kind="e">Đã có học viên học: khóa chỉnh sửa</Chip>
          : L.published && !L.pending && <Chip kind="w">Khóa đã xuất bản: chưa học viên nào mở bài này nên vẫn sửa được</Chip>}
      </div>
      {viewOnly && !frozen && <div className="notice" role="status"><b>Chế độ xem</b>
        Đây là nội dung học viên nhận được. Muốn thay đổi, hãy vào trang cập nhật khóa học.
        <div className="row" style={{ marginTop: 10 }}><Link className="b p" style={{ textDecoration: 'none' }} to={`/courses/${c.id}/update`}>Cập nhật khóa học ›</Link></div></div>}
      {frozen && <div className="notice" role="status"><b>Bài này không sửa được nữa</b>
        Học viên đã học nội dung này, nên bài được giữ nguyên. Muốn sửa, hãy tạo <b>bản cập nhật</b>: một bài mới đặt ngay sau bài này,
        có nhãn và thời gian, chép sẵn nội dung hiện tại để bạn sửa. Bản cập nhật chỉ tới học viên khi bạn công bố ở trang cập nhật khóa học.
        <div className="row" style={{ marginTop: 10 }}>{viewOnly
          ? <Link className="b p" style={{ textDecoration: 'none' }} to={`/courses/${c.id}/update`}>Cập nhật khóa học ›</Link>
          : <button className="b p" onClick={revise}>Tạo bản cập nhật</button>}</div></div>}
      {L.pending && gen && gen.source === 'copy' && <p className="sub">Nội dung được chép từ bài {gen.copied_from}. Sửa xong bấm “Lưu chỉnh sửa”, rồi công bố ở trang cập nhật khóa học.</p>}
      {isEnv && <p className="sub">Bài 0 do hệ thống dựng từ cấu hình môi trường của khóa nên không cần AI. Bạn có thể xem và chỉnh nội dung hướng dẫn.</p>}
      {!isEnv && !L.ready && <p className="sub">{hasDoc ? 'Bản tạo gần nhất chưa đạt chất lượng nên học viên chưa thấy. Hãy tạo lại hoặc soạn tay.' : 'Học viên mở bài này sẽ thấy thông báo “Bài học chưa được tạo, hãy liên hệ mentor”. Tạo nội dung bằng AI hoặc soạn tay.'}</p>}
      {gen && gen.warnings && gen.warnings.length > 0 && <details className="cd"><summary>Cảnh báo khi tạo ({gen.warnings.length})</summary>{gen.warnings.map((w, k) => <p className="sub" key={k}>{w}</p>)}</details>}

      {!frozen && !viewOnly && <div className="row" style={{ marginBottom: 14 }}>
        <button className="b p" disabled={!!busy} onClick={generate}>{busy === 'gen' ? <><Spin />Đang tạo...</> : isEnv ? 'Dựng lại từ cấu hình môi trường' : hasDoc ? 'Tạo lại bằng AI' : 'Tạo nội dung bằng AI'}</button>
        <button className="b" disabled={!!busy} onClick={save}>{busy === 'save' ? <Spin /> : null}Lưu chỉnh sửa</button>
        <div className="tabsmall" style={{ margin: 0 }}>
          <button className={mode === 'edit' ? 'on' : ''} onClick={() => setMode('edit')}>Chỉnh sửa</button>
          <button className={mode === 'preview' ? 'on' : ''} onClick={() => setMode('preview')}>Xem trước như học viên</button>
        </div>
      </div>}
      <Err>{err}</Err>

      {mode === 'preview' || frozen || viewOnly ? <Preview d={d} lang={lang} isEnv={isEnv} /> : (
        <>
          <div className="cd">
            <label htmlFor="ex">Phần giảng (Markdown: đoạn văn, ```code```, `inline`)</label>
            <textarea id="ex" className="inp" style={{ minHeight: 220 }} value={d.explanation} onChange={e => upd({ explanation: e.target.value })} />
            <label>Ví dụ code</label>
            <CodeEditor value={d.code_example} onChange={v => upd({ code_example: v })} lang={lang} label="Ví dụ code" minRows={5} />
          </div>
          {!isEnv && <>
            <div className="cd">
              <div className="row" style={{ justifyContent: 'space-between' }}><h2>Quiz ({d.quiz.length})</h2><button className="b s" onClick={() => upd({ quiz: [...d.quiz, blankQ()] })}>Thêm câu</button></div>
              {d.quiz.map((q, i) => (
                <div className="qcard" key={i}>
                  <label>Câu {i + 1}<textarea className="inp" style={{ minHeight: 60 }} value={q.q} onChange={e => setQ(i, { q: e.target.value })} /></label>
                  <label>Lựa chọn (để trống cả 4 ô nếu là câu trả lời ngắn)</label>
                  {[0, 1, 2, 3].map(k => <input key={k} className="inp" style={{ marginBottom: 6 }} aria-label={`Lựa chọn ${k + 1}`} value={(q.options || [])[k] || ''} onChange={e => { const o = [...(q.options || ['', '', '', ''])]; while (o.length < 4) o.push(''); o[k] = e.target.value; setQ(i, { options: o }); }} />)}
                  <div className="row">
                    <label style={{ flex: '1 1 200px', margin: 0 }}>Đáp án (trùng một lựa chọn)<input className="inp" value={q.answer} onChange={e => setQ(i, { answer: e.target.value })} /></label>
                    <label style={{ width: 90, margin: 0 }}>Mức (1-5)<input className="inp" inputMode="numeric" value={q.level} onChange={e => setQ(i, { level: +e.target.value || 3 })} /></label>
                    <button className="b s" onClick={() => upd({ quiz: d.quiz.filter((_, k) => k !== i) })}>Xóa câu</button>
                  </div>
                  <label style={{ marginTop: 8 }}>Giải thích<input className="inp" value={q.explanation || ''} onChange={e => setQ(i, { explanation: e.target.value })} /></label>
                </div>
              ))}
            </div>
            <div className="cd">
              <div className="row" style={{ justifyContent: 'space-between' }}><h2>Bài thực hành ({d.exercises.length})</h2><button className="b s" onClick={() => upd({ exercises: [...d.exercises, blankEx()] })}>Thêm bài</button></div>
              {d.exercises.map((e, i) => (
                <div className="qcard" key={i}>
                  <div className="row"><input className="inp" style={{ flex: '1 1 200px' }} aria-label="Tên bài thực hành" value={e.title} onChange={x => setE(i, { title: x.target.value })} />
                    <input className="inp" style={{ width: 80 }} aria-label="Mức" inputMode="numeric" value={e.level} onChange={x => setE(i, { level: +x.target.value || 3 })} />
                    <button className="b s" onClick={() => upd({ exercises: d.exercises.filter((_, k) => k !== i) })}>Xóa</button></div>
                  <label style={{ marginTop: 8 }}>Đề<textarea className="inp" style={{ minHeight: 70 }} value={e.instructions} onChange={x => setE(i, { instructions: x.target.value })} /></label>
                  <label>Code khởi đầu</label><CodeEditor value={e.starter_code} onChange={v => setE(i, { starter_code: v })} lang={lang} label="Code khởi đầu" minRows={3} />
                  <label>Lời giải (học viên chỉ thấy sau khi nộp)</label><CodeEditor value={e.solution} onChange={v => setE(i, { solution: v })} lang={lang} label="Lời giải" minRows={3} />
                  <label>Gợi ý<input className="inp" value={e.hint} onChange={x => setE(i, { hint: x.target.value })} /></label>
                  <label>Output mong đợi (không bắt buộc)<textarea className="inp mono" style={{ minHeight: 50 }} value={e.expected_output || ''} onChange={x => setE(i, { expected_output: x.target.value })} /></label>
                </div>
              ))}
            </div>
          </>}
        </>
      )}
    </>
  );
}

function Preview({ d, lang, isEnv }) {
  return (
    <div className="cd pv">
      <Md text={d.explanation} lang={lang} />
      {d.code_example && <><h3>Ví dụ</h3><Md text={'```\n' + d.code_example + '\n```'} lang={lang} /></>}
      {!isEnv && d.quiz.length > 0 && <><h3>Quiz</h3><ol>{d.quiz.map((q, i) => <li key={i}>{q.q}{(q.options || []).filter(Boolean).length > 0 && <ul>{q.options.filter(Boolean).map(o => <li key={o}>{o}{o === q.answer && <Chip kind="ok"> đáp án</Chip>}</li>)}</ul>}</li>)}</ol></>}
      {!isEnv && d.exercises.length > 0 && <><h3>Bài thực hành</h3>{d.exercises.map((e, i) => <div key={i}><b>{e.title}</b><Md text={e.instructions} lang={lang} />{e.starter_code && <Md text={'```\n' + e.starter_code + '\n```'} lang={lang} />}</div>)}</>}
      {!d.explanation && <p className="sub">Chưa có nội dung.</p>}
    </div>
  );
}
