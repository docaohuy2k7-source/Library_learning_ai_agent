import { useState } from 'react';
import { Link, useOutletContext } from 'react-router-dom';
import { GET, PUT, when } from '../common/api.js';
import { CodeBlock } from '../common/code.jsx';
import { langOf } from '../common/highlight.js';
import { Chip, Err, Spin, useAct } from '../common/ui.jsx';

const stInfo = r => !r ? ['w', 'Chờ chấm'] : r.status === 'ok' ? ['ok', 'Mentor đã chốt: đạt'] : ['e', 'Mentor đã chốt: cần sửa'];

export default function Grading() {
  const { c, subs, reloadSubs } = useOutletContext();
  const act = useAct();
  const [sel, setSel] = useState(null), [data, setData] = useState(null);
  const [score, setScore] = useState(''), [comment, setComment] = useState(''), [err, setErr] = useState('');
  const s = sel !== null ? subs[sel] : null;

  const open = async i => {
    setSel(i); setData(null); setErr('');
    const x = subs[i];
    const d = await act(() => GET(`/api/mentor/courses/${c.id}/submissions/${x.enrollment}/${x.n}`));
    if (d) { setData(d); setScore(String(d.review ? d.review.score : Math.round(x.score * 100))); setComment(d.review ? d.review.comment : ''); }
  };
  const review = async k => {
    const sc = score.trim(), cm = comment.trim();
    if (!/^\d+$/.test(sc) || +sc > 100) return setErr('Điểm phải là số nguyên từ 0 đến 100.');
    if (k === 'fix' && cm.length < 10) return setErr('Khi yêu cầu sửa, hãy ghi nhận xét ít nhất 10 ký tự.');
    setErr('');
    const r = await act(() => PUT(`/api/mentor/courses/${c.id}/submissions/${s.enrollment}/${s.n}`, { score: +sc, comment: cm, status: k }), k === 'ok' ? 'Đã chốt: đạt' : 'Đã chốt: cần sửa');
    if (r) { setData({ ...data, review: r }); reloadSubs(); }
  };

  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<Link to={`/courses/${c.id}`}>{c.title}</Link>›<span>Chấm bài</span></div>
      <h1>Chấm bài nộp</h1>
      <p className="sub">Sandbox chạy test tự động rồi báo kết quả; bạn xem code, quyết định điểm cuối và nhận xét gửi học viên. Học viên chỉ thấy kết quả bạn chốt.</p>
      <div className="cd">
        <div className="row" style={{ justifyContent: 'space-between' }}><h2>Bài nộp ({subs.length})</h2><button className="b s" onClick={reloadSubs}>Tải lại</button></div>
        {subs.length ? <table><thead><tr><th>Học viên</th><th>Lần</th><th>Nộp lúc</th><th>Test tự động</th><th>Trạng thái</th></tr></thead><tbody>
          {subs.map((x, i) => <tr key={x.enrollment + x.n} className={'cl ' + (sel === i ? 'sl' : '')} tabIndex={0} onClick={() => open(i)} onKeyDown={e => e.key === 'Enter' && open(i)}>
            <td>{x.learner}</td><td>#{x.n}</td><td>{when(x.at)}</td><td>{x.passed}/{x.total}</td><td><Chip kind={stInfo(x.review)[0]}>{stInfo(x.review)[1]}</Chip></td></tr>)}</tbody></table>
          : <p className="sub">Chưa có bài nộp nào.</p>}
      </div>
      {s && !data && <p><Spin />Đang tải...</p>}
      {s && data && <div className="g">
        <div className="cd">
          <h2>{s.learner}: lần nộp #{s.n}</h2>
          {data.attempt && data.attempt.filename && <p><Chip kind="i">Nộp bằng file: {data.attempt.filename}</Chip></p>}
          <CodeBlock code={data.code || '(không lưu được code)'} lang={langOf(c.language)} />
          <p className="sub">Kết quả sandbox: {s.passed}/{s.total} test đạt, điểm theo trọng số {Math.round(s.score * 100)}/100.</p>
          {data.attempt && data.attempt.feedback && <p className="sub">Gợi ý AI cho học viên: {data.attempt.feedback.cause || ''}</p>}
        </div>
        <div className="cd">
          <h2>Quyết định của mentor</h2>
          <label>Điểm chốt (0 đến 100)<input className="inp" value={score} onChange={e => setScore(e.target.value)} /></label>
          <label>Nhận xét gửi học viên<textarea className="inp" value={comment} onChange={e => setComment(e.target.value)} /></label>
          <Err>{err}</Err>
          <div className="row"><button className="b p" onClick={() => review('ok')}>Chốt: đạt</button><button className="b" onClick={() => review('fix')}>Chốt: yêu cầu sửa lại</button></div>
          {data.review && <p className="sub" style={{ marginTop: 8 }}>Đã chốt lúc {when(data.review.at)} bởi {data.review.by}.</p>}
        </div>
      </div>}
      {!s && subs.length > 0 && <p className="sub">Chọn một bài nộp để xem code và chốt điểm.</p>}
    </>
  );
}
