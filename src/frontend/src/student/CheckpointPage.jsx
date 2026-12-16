import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { GET } from '../common/api.js';
import { Spin, useToast } from '../common/ui.jsx';
import Quiz from './Quiz.jsx';
import { Hero } from './shared.jsx';
import { useCourse } from './state.jsx';

export default function CheckpointPage() {
  const { id } = useParams(), { ov, eid, base } = useCourse(), nav = useNavigate(), toast = useToast();
  const [r, setR] = useState(null), [err, setErr] = useState('');
  useEffect(() => {
    if (!ov) return;
    const k = (ov.checkpoints || []).find(x => x.id === id);
    if (k && k.status === 'locked') { toast('Đạt quiz của tất cả bài trong nhóm để mở bài kiểm tra nhỏ'); nav(`${base}/map`, { replace: true }); return; }
    GET(`/api/learner/enrollments/${eid}/checkpoints/${id}`).then(setR).catch(e => setErr(e.message));
  }, [eid, id, !!ov]); // eslint-disable-line react-hooks/exhaustive-deps
  if (err) return <><p className="er" role="alert">{err}</p><Link to={`${base}/map`}>Về bản đồ</Link></>;
  if (!r) return <div className="cd"><Spin />Đang soạn bài kiểm tra...</div>;
  return (
    <>
      <Hero k="Bài kiểm tra nhỏ" t={r.title} s={`Ôn lại ${r.lessons.length} bài vừa học. ${r.source === 'ai' ? 'Câu hỏi mới dựa trên nội dung bạn đã học và chỗ bạn còn yếu.' : 'Câu hỏi lấy lại từ quiz các bài.'} Bài này không chặn việc học tiếp.`} />
      <div className="cd" id="quiz"><Quiz quiz={r.questions} kind="cp" id={id} /></div>
    </>
  );
}
