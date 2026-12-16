import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { POST, when } from '../common/api.js';
import { CodeBlock, CodeEditor, Md } from '../common/code.jsx';
import { langOf } from '../common/highlight.js';
import { boom } from '../common/confetti.js';
import { Chip, Spin, useToast } from '../common/ui.jsx';
import Quiz from './Quiz.jsx';
import { Lecture, lectureBlocks, relatedBlock } from './lecture.jsx';
import { Hero } from './shared.jsx';
import { useCourse } from './state.jsx';

function ExOut({ r }) {
  const con = t => t && t.trim() ? <pre className="con">{t}</pre> : <p className="sub">(chương trình không in gì ra)</p>;
  const lab = t => <small style={{ display: 'block', margin: '6px 0 2px' }}>{t}</small>;
  const box = (cls, children) => <div className={'fb ' + cls}><div style={{ flex: 1, minWidth: 0 }}>{children}</div></div>;
  if (r.status !== 'ok') return box('bad', <><b>{r.status === 'timeout' ? 'Chạy quá thời gian cho phép' : 'Code chạy bị lỗi'}</b>{con(r.stderr || r.message)}{r.stdout && <>{lab('Đã in ra trước khi lỗi:')}{con(r.stdout)}</>}</>);
  if (!r.judged) return box('ok', <><b>Đã chạy xong</b>{lab('(bài này chưa có đáp án mẫu để chấm tự động, hãy tự so với đề bài)')}{con(r.stdout)}</>);
  if (r.passed) return box('ok', <><b>Chính xác: kết quả khớp đáp án mẫu</b>{con(r.stdout)}</>);
  return box('bad', <><b>Kết quả chưa khớp</b>{lab('Code của bạn in ra:')}{con(r.stdout)}{lab('Mong đợi:')}{con(r.expected)}{r.stderr && <>{lab('Lỗi:')}{con(r.stderr)}</>}</>);
}

/* Khung bài tập: CodeEditor tô màu cú pháp + chạy trên sandbox. */
function Exercise({ e, i, lid, lang, done, onDone }) {
  const { eid } = useCourse(), toast = useToast();
  const [code, setCode] = useState(e.starter_code || ''), [busy, setBusy] = useState(false), [res, setRes] = useState(null);
  const run = async () => {
    if (!code.trim()) return toast('Hãy viết code trước khi chạy');
    setBusy(true);
    try { const r = await POST(`/api/learner/enrollments/${eid}/lessons/${lid}/exercises/${i}/run`, { code }); setRes(r); if (r.done) onDone(r.done); if (r.passed) boom(); }
    catch (x) { toast(x.message, 5000); }
    setBusy(false);
  };
  return (
    <div className="k">
      <h3>{e.title} <Chip>Mức {e.level}</Chip>{done && <Chip kind="ok">Đã đạt</Chip>}</h3>
      <Md text={e.instructions} lang={lang} />
      <CodeEditor value={code} onChange={setCode} lang={lang} id={`ex${i}`} label={`Khung code bài thực hành ${i + 1}`} placeholder="Gõ code của bạn ở đây" />
      <div className="row">
        <button className="b p" disabled={busy} onClick={run}>{busy ? <><Spin />Đang chạy trên sandbox...</> : 'Chạy & kiểm tra'}</button>
        <button className="b" disabled={busy} onClick={() => { setCode(e.starter_code || ''); setRes(null); }}>Về code mẫu</button>
      </div>
      {res && <ExOut r={res} />}
      {e.hint && <details><summary>Gợi ý</summary><Md text={e.hint} lang={lang} /></details>}
    </div>
  );
}

const STEPS = [['lecture', 'Bài giảng'], ['practice', 'Thực hành'], ['quiz', 'Luyện tập']];

/* Bài học chia 3 bước tách riêng: Bài giảng | Thực hành (code) | Luyện tập (quiz).
   Đang làm quiz mà mở lại bài giảng thì quiz làm lại từ đầu, để không vừa xem bài vừa trả lời. */
export default function LessonPage() {
  const { lid } = useParams(), { ov, eid, lessons, reload, base } = useCourse(), nav = useNavigate(), toast = useToast();
  const [sp, setSp] = useSearchParams();
  const [st, setSt] = useState({ loading: true });
  const [quizState, setQuizState] = useState('idle');            // idle | running | done
  const [quizKey, setQuizKey] = useState(0);
  const [hl, setHl] = useState(null);
  const meta = lid === 'L0' ? ov && { title: ov.lesson0.title, ch: 'Bài 0', minutes: ov.lesson0.minutes } : lessons.find(l => l.id === lid);

  useEffect(() => {
    if (!ov || !meta) return;
    if (meta.status === 'locked') { toast('Đạt quiz của bài trước (trung bình từ 3,5 sao) để mở bài này'); nav(`${base}/map`, { replace: true }); return; }
    let alive = true;
    setSt({ loading: true }); setQuizState('idle'); setHl(null);
    POST(`/api/learner/enrollments/${eid}/lessons/${lid}/start`)
      .then(r => { if (alive) { setSt({ r, done: r.exercises_done || [] }); reload(); } })
      .catch(e => { if (alive) setSt({ error: e.message, notGenerated: e.data && e.data.code === 'lesson_not_generated' }); });
    return () => { alive = false; };
  }, [eid, lid, !!ov]); // eslint-disable-line react-hooks/exhaustive-deps

  const d = st.r && st.r.lesson;
  const blocks = useMemo(() => d ? lectureBlocks(d.explanation, d.code_example) : [], [d]);

  useEffect(() => {                                              // cuộn tới khối cần xem lại
    if (!hl) return;
    const t = setTimeout(() => { const el = document.getElementById(hl); if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' }); }, 60);
    const off = setTimeout(() => setHl(null), 4000);
    return () => { clearTimeout(t); clearTimeout(off); };
  }, [hl]);

  if (!meta) return <><Hero k="Bài học" t="Không có bài này" s="Chọn một bài ở bản đồ." /><Link className="b p" to={`${base}/map`}>Về bản đồ</Link></>;
  const lang = langOf(ov.course.language || 'python');
  if (st.loading) return <><Hero k={meta.ch || ''} t={meta.title} s="" /><div className="cd"><Spin />Đang mở bài...</div></>;
  if (st.error) return (
    <>
      <Hero k={meta.ch || ''} t={meta.title} s="" />
      {st.notGenerated
        ? <div className="notice" role="status"><b>Bài học chưa được tạo</b>Lesson haven't been generated, contact your mentor. (Bài học chưa được tạo, hãy liên hệ mentor của bạn.)</div>
        : <p className="er" role="alert">{st.error}</p>}
      <Link className="b p" to={`${base}/map`}>Về bản đồ</Link>
    </>
  );
  const { r } = st, g = r.generation || {}, isEnv = r.kind === 'env';
  const hasEx = !isEnv && d.exercises && d.exercises.length > 0;
  const steps = isEnv ? [] : STEPS.filter(([k]) => k !== 'practice' || hasEx);
  const step = steps.some(([k]) => k === sp.get('step')) ? sp.get('step') : 'lecture';

  const go = (k, block) => {
    if (k === 'lecture' && step === 'quiz' && quizState === 'running') {
      if (!window.confirm('Bạn đang làm luyện tập. Mở bài giảng bây giờ thì phần luyện tập sẽ làm lại từ đầu. Tiếp tục?')) return;
      setQuizKey(x => x + 1); setQuizState('idle');
    }
    setSp(k === 'lecture' ? {} : { step: k }, { replace: false });
    if (block) setHl(block); else window.scrollTo({ top: 0, behavior: 'smooth' });
  };
  const review = (...texts) => relatedBlock(blocks, ...texts);
  const idx = steps.findIndex(([k]) => k === step), nextStep = steps[idx + 1];

  return (
    <>
      <Hero k={meta.ch || ''} t={meta.title} s={isEnv ? 'Hệ thống đã dựng sẵn môi trường chạy code cho khóa này. Đọc bài này để biết cách dựng cùng môi trường trên máy bạn.' : 'Học bài giảng, thực hành code, rồi làm phần luyện tập. Khi làm luyện tập, bài giảng được ẩn.'} />
      {meta.tag && <p className="sub" style={{ marginTop: -8 }}><span className="tagchip" style={{ marginLeft: 0 }}>{meta.tag}</span> Mentor thêm lúc {when(meta.added_at)}{meta.revision_of ? ` · bản cập nhật của bài “${(lessons.find(x => x.id === meta.revision_of) || {}).title || meta.revision_of}”` : ''}</p>}
      {meta.revised_by && meta.revised_by.length > 0 && <div className="notice" role="status"><b>Bài này đã có bản cập nhật</b>
        Mentor đã thêm phiên bản sửa đổi. Bạn mở được ngay, không cần học xong bài này; đạt quiz ở bản mới cũng được tính là đạt bài này.{' '}
        {meta.revised_by.map(id => { const x = lessons.find(y => y.id === id); return x ? <Link key={id} to={`${base}/lessons/${id}`}>Xem bản cập nhật “{x.title}” ›</Link> : null; })}</div>}
      {steps.length > 0 && <nav className="steps" aria-label="Các phần của bài">
        {steps.map(([k, t], n) => <button key={k} className={k === step ? 'on' : ''} aria-current={k === step ? 'step' : undefined} onClick={() => go(k)}><b>{n + 1}</b>{t}{k === 'quiz' && quizState === 'done' && <span className="tick" aria-label="đã làm">✓</span>}</button>)}
      </nav>}

      {step === 'lecture' && <div className="cd">
        <div className="row"><Chip>{d.minutes} phút</Chip>
          {g.source === 'offline' && <Chip kind="w" title="Không dùng AI">Nội dung offline (chưa có AI)</Chip>}
          {!isEnv && (d.verified ? <Chip kind="ok">Code đã kiểm chứng</Chip> : <Chip kind="w" title="Mentor đã sửa hoặc chưa kiểm chứng">Code chưa kiểm chứng</Chip>)}
        </div>
        {isEnv ? <><Md text={d.explanation} lang={lang} />{d.code_example && <CodeBlock code={d.code_example} lang={lang} />}</> : <Lecture blocks={blocks} lang={lang} hl={hl} />}
        {(g.warnings || []).length > 0 && <p className="sub">{g.warnings.map((w, i) => <span key={i}>{w}<br /></span>)}</p>}
        {d.sources && d.sources.length > 0 && <p className="sub">Nguồn: {d.sources.map(u => <a key={u} href={u} target="_blank" rel="noopener noreferrer">{u} </a>)}</p>}
        {nextStep && <div className="row" style={{ marginTop: 12 }}><button className="b p" onClick={() => go(nextStep[0])}>Tiếp: {nextStep[1]}</button></div>}
      </div>}

      {step === 'practice' && hasEx && <div className="cd">
        <h2>Thực hành</h2>
        {d.exercises.map((e, i) => <Exercise key={lid + i} e={e} i={i} lid={lid} lang={lang} done={st.done.includes(i)} onDone={x => setSt(s => ({ ...s, done: x }))} />)}
        <div className="row"><button className="b" onClick={() => go('lecture')}>Xem lại bài giảng</button><button className="b p" onClick={() => go('quiz')}>Tiếp: Luyện tập</button></div>
      </div>}

      {!isEnv && <div className="cd" id="quiz" hidden={step !== 'quiz'}>
        <Quiz key={lid + ':' + quizKey} quiz={d.quiz || []} kind="lesson" id={lid}
          onState={setQuizState} reviewFor={review} onReview={block => go('lecture', block)} />
      </div>}

      {isEnv && <div className="cd"><h2>Xong rồi?</h2><p>Khi môi trường chạy được lệnh kiểm tra, bạn đã sẵn sàng học bài đầu tiên.</p><Link className="b p" to={`${base}/map`} style={{ textDecoration: 'none' }}>Về bản đồ</Link></div>}
    </>
  );
}
