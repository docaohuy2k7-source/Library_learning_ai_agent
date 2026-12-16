import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { POST } from '../common/api.js';
import { inline } from '../common/code.jsx';
import { boom } from '../common/confetti.js';
import { Chip, useAct, useToast } from '../common/ui.jsx';
import { st5 } from './shared.jsx';
import { useCourse } from './state.jsx';

const qtype = q => q.options && q.options.length ? (q.type === 'true_false' ? 'tf' : 'mc') : 'fill';
const Lib = () => <svg className="av" style={{ flex: 'none' }} viewBox="0 0 40 40"><rect width="40" height="40" fill="#2F7D62" /><path d="M15 10c-4 0-4 3-4 7 0 2-2 3-3 3 1 0 3 1 3 3 0 4 0 7 4 7M25 10c4 0 4 3 4 7 0 2 2 3 3 3-1 0-3 1-3 3 0 4 0 7-4 7" fill="none" stroke="#E1F0E9" strokeWidth="2.2" /><circle cx="20" cy="20" r="2.4" fill="#E1F0E9" /></svg>;
const fresh = () => ({ i: 0, sel: null, fv: '', tries: 0, wn: false, ck: false, ok: false, res: {}, att: {}, fb: null, fin: false, result: null, busy: false });

/* Quiz chấm sao: đúng lần 1 = 5 sao, đúng lần 2 = 3 sao, bỏ qua = 1 sao. Dùng cho cả bài học và bài kiểm tra nhỏ (kind="cp"). */
export default function Quiz({ quiz, kind, id, onState, reviewFor, onReview }) {
  const { eid, reload, base } = useCourse(), act = useAct(), toast = useToast(), nav = useNavigate();
  const cp = kind === 'cp';
  const [q, setQ] = useState(fresh);
  const patch = p => setQ(s => ({ ...s, ...p }));
  const started = q.i > 0 || q.ck || q.wn || q.tries > 0 || q.sel !== null || !!q.fv || Object.keys(q.att).length > 0;
  const state = q.fin ? 'done' : started ? 'running' : 'idle';
  useEffect(() => { if (onState) onState(state); }, [state]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!quiz.length) return <p>Bài này chưa có câu hỏi.</p>;
  if (q.fin) return cp ? <CpResult r={q.result} quiz={quiz} nav={nav} base={base} /> : <LessonResult r={q.result} quiz={quiz} nav={nav} base={base} again={() => setQ(fresh())} reviewFor={reviewFor} onReview={onReview} />;

  const i = q.i, x = quiz[i], t = qtype(x), dis = q.ck || q.wn || q.busy;
  const call = (ans, reveal) => cp
    ? POST(`/api/learner/enrollments/${eid}/checkpoints/${id}/check`, { ref: x.ref, answer: ans, reveal })
    : POST(`/api/learner/enrollments/${eid}/lessons/${id}/check`, { index: i, answer: ans, reveal });

  const check = async e => {
    let ans;
    if (t === 'fill') { ans = (q.fv || '').trim(); if (!ans) return toast('Hãy nhập đáp án'); }
    else { if (q.sel === null) return toast('Hãy chọn một đáp án'); ans = x.options[q.sel]; }
    const cx = e.clientX, cy = e.clientY;
    patch({ busy: true });
    const r = await act(() => call(ans, q.tries >= 1));
    if (!r) return patch({ busy: false });
    const att = { ...q.att, [i]: [...(q.att[i] || []), ans] };
    if (r.correct) { boom(cx, cy); patch({ busy: false, att, res: { ...q.res, [i]: q.tries ? 3 : 5 }, ok: true, ck: true, fb: r }); }
    else if (!q.tries) patch({ busy: false, att, tries: 1, wn: true });
    else patch({ busy: false, att, res: { ...q.res, [i]: 1 }, ok: false, ck: true, fb: r });
  };
  const skip = async () => {
    patch({ busy: true });
    const r = await act(() => call('', true));
    patch({ busy: false, res: { ...q.res, [i]: 1 }, ok: false, wn: false, ck: true, fb: r || null });
  };
  const next = async () => {
    const n = quiz.length;
    if (i + 1 < n) return patch({ i: i + 1, sel: null, fv: '', ck: false, wn: false, tries: 0, fb: null });
    patch({ busy: true });
    const answers = {}; for (let k = 0; k < n; k++) answers[cp ? quiz[k].ref : k] = q.att[k] || [];
    const r = await act(() => POST(cp ? `/api/learner/enrollments/${eid}/checkpoints/${id}/submit` : `/api/learner/enrollments/${eid}/lessons/${id}/quiz`, { answers }));
    if (!r) return patch({ busy: false });
    if (r.passed) boom();
    patch({ busy: false, fin: true, result: r }); reload();
  };

  return (
    <>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h2>Luyện tập: câu {i + 1} trên {quiz.length}</h2>
        <div><Chip>Mức {x.level || 1}</Chip><Chip>{t === 'mc' ? 'Trắc nghiệm' : t === 'tf' ? 'Đúng/Sai' : 'Điền đáp án'}</Chip></div>
      </div>
      <div className="bar"><i style={{ width: (i + (q.ck ? 1 : 0)) / quiz.length * 100 + '%' }} /></div>
      {cp && <small className="sub">Bài: {x.lesson_title}</small>}
      <p style={{ fontSize: 18 }}>{inline(x.q)}</p>
      {t === 'fill'
        ? <input className="inp mono" aria-label="Đáp án" placeholder="Nhập đáp án" value={q.fv} disabled={dis} onChange={e => patch({ fv: e.target.value })} />
        : x.options.map((tx, j) => {
          let c = 'opt'; const right = q.fb && q.fb.answer === tx;
          if (q.ck) { if (right) c += ' good'; else if (j === q.sel) c += ' bad'; } else if (q.wn && j === q.sel) c += ' bad'; else if (j === q.sel) c += ' sel';
          const picked = j === q.sel;
          return <button key={j} className={c} aria-pressed={picked} disabled={dis} onClick={() => patch({ sel: j })}><b>{'ABCD'[j] || j + 1}</b><span className="otx">{inline(tx)}</span>{picked && !q.ck && !q.wn && <span className="pick">Đã chọn</span>}</button>;
        })}
      {q.wn && <div className="fb bad"><Lib /><div><b>Chưa chính xác</b><p>Còn một lần thử: đúng lần này được 3 sao, hoặc bỏ qua để nhận 1 sao. Bạn không bị chặn ở câu này.</p>
        <div className="row" style={{ marginTop: 10 }}><button className="b p" onClick={() => patch({ sel: null, fv: '', wn: false })}>Thử lại</button><button className="b" onClick={skip}>Bỏ qua, nhận 1 sao</button></div></div></div>}
      {q.ck && <div className={'fb ' + (q.ok ? 'ok' : 'bad')}><Lib /><div><b>{q.ok ? 'Chính xác' : 'Đáp án đúng đã hiển thị'}</b> <span className="stars">{st5(q.res[i])}</span>
        {q.fb && q.fb.explanation && <p>{inline(q.fb.explanation)}</p>}
        {t === 'fill' && !q.ok && q.fb && <p>Đáp án: <code>{q.fb.answer}</code></p>}</div></div>}
      <div className="row">
        {q.ck ? <button className="b p" disabled={q.busy} onClick={next}>{i + 1 >= quiz.length ? 'Xem kết quả' : 'Câu tiếp theo'}</button>
          : q.wn ? null : <button className="b p" disabled={q.busy} onClick={check}>Kiểm tra</button>}
        <Chip>Đạt khi trung bình từ 3,5 sao</Chip>
      </div>
    </>
  );
}

function LessonResult({ r, quiz, nav, base, again, reviewFor, onReview }) {
  const next = (r.unlocked_lessons || [])[0];
  const target = v => reviewFor && onReview ? reviewFor(quiz[v.index].q, v.answer, v.explanation || '') : null;
  return (
    <>
      <h2>Điểm trung bình: {r.avg_stars.toFixed(1)} trên 5 sao</h2>
      <Chip kind={r.passed ? 'ok' : 'w'}>{r.passed ? 'Đạt' + (next ? ': đã mở bài tiếp theo' : '') + (r.project_unlocked ? ' · đã mở mini-project' : '') : 'Chưa đạt: cần trung bình từ 3,5 sao'}</Chip>
      {r.review.map(v => { const tg = v.stars < 4 ? target(v) : null; return <div className="m" key={v.index}><span>Câu {v.index + 1}: {inline(quiz[v.index].q)}{v.stars < 4 && <><br /><small>Đáp án: {inline(v.answer)}{v.explanation ? <> · {inline(v.explanation)}</> : null}</small></>}</span>
        {tg && <button className="b s" onClick={() => onReview(tg)}>Xem lại phần này</button>}<span className="stars">{st5(v.stars)}</span></div>; })}
      {r.weak_apis.length > 0 && <><h3 style={{ marginTop: 16 }}>Kiến thức cần ôn</h3>{r.weak_apis.map(a => <Chip key={a} kind="w">{a}</Chip>)}<p className="sub">Các bài sau sẽ nhắc lại ngắn gọn những phần này.</p></>}
      <div className="row" style={{ marginTop: 14 }}>
        <button className="b p" onClick={again}>Làm lại</button>
        {next && <button className="b p" onClick={() => nav(`${base}/lessons/${next}`)}>Bài tiếp theo</button>}
        {r.project_unlocked && <button className="b p" onClick={() => nav(`${base}/project`)}>Tới mini-project</button>}
        <button className="b" onClick={() => nav(`${base}/map`)}>Về bản đồ</button>
      </div>
    </>
  );
}

function CpResult({ r, quiz, nav, base }) {
  return (
    <>
      <h2>Điểm trung bình: {r.avg_stars.toFixed(1)} trên 5 sao</h2>
      <Chip kind={r.passed ? 'ok' : 'w'}>{r.passed ? 'Đạt bài kiểm tra nhỏ' : 'Chưa đạt: cần trung bình từ 3,5 sao (bạn vẫn học tiếp được)'}</Chip>
      {r.review.map(v => <div className="m" key={v.ref}><span>{v.lesson_title}: {inline((quiz.find(x => x.ref === v.ref) || {}).q)}{v.stars < 4 && <><br /><small>Đáp án: {inline(v.answer)}{v.explanation ? <> · {inline(v.explanation)}</> : null}</small></>}</span><span className="stars">{st5(v.stars)}</span></div>)}
      {r.review_lessons.length > 0 && <><h3 style={{ marginTop: 16 }}>Nên xem lại</h3>{r.review_lessons.map(w => <button key={w.id} className="b s" style={{ margin: 2 }} onClick={() => nav(`${base}/lessons/${w.id}`)}>{w.title}</button>)}</>}
      <div className="row" style={{ marginTop: 14 }}><button className="b p" onClick={() => window.location.reload()}>Làm lại (câu hơi khác)</button><button className="b" onClick={() => nav(`${base}/map`)}>Về bản đồ</button></div>
    </>
  );
}
