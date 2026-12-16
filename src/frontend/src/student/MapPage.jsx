import { Link, useNavigate } from 'react-router-dom';
import { when } from '../common/api.js';
import { Chip, useToast } from '../common/ui.jsx';
import { LBL, st5 } from './shared.jsx';
import { useCourse } from './state.jsx';

const nodeCls = s => s === 'completed' ? 'done' : s === 'locked' ? 'lock' : 'cur';

export default function MapPage() {
  const { ov, base } = useCourse(), toast = useToast(), nav = useNavigate();
    const p = ov.project, pst = p.status === 'locked' ? 'locked' : p.status === 'completed' ? 'completed' : 'in_progress';
  const open = (l, to) => l.status === 'locked' ? toast('Đạt quiz của bài trước (trung bình từ 3,5 sao) để mở bài này') : nav(to);
  const cps = lid => (ov.checkpoints || []).filter(k => k.after === lid);
  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<Link to={base}>{ov.course.title}</Link>›<span>Bản đồ</span></div>
      <h1>Bản đồ kiến thức</h1>
      <p className="sub">Hoàn thành quiz của bài (trung bình từ 3,5 sao) để mở bài kế tiếp. Nội dung bài do mentor soạn và duyệt.</p>
      <div className="cd">
        <h2>Khóa {ov.course.library} {ov.course.version}: {ov.course.title}</h2>
        <div className="tr">
          <div className="nd"><h3>Bắt đầu</h3><div className="tr"><div className="nd">
            <Link className="ls cur sys" to={`${base}/lessons/L0`} style={{ textDecoration: 'none', color: 'inherit' }}><b>{ov.lesson0.title}</b> <Chip kind="w">Làm trước</Chip> <Chip>{ov.lesson0.minutes} phút</Chip></Link>
          </div></div></div>
          {ov.chapters.map(c => (
            <div className="nd" key={c.id}><h3>{c.title}</h3>
              <div className="tr">{c.lessons.map(l => (
                <div key={l.id}>
                  <div className="nd"><button className={'ls ' + nodeCls(l.status)} onClick={() => open(l, `${base}/lessons/${l.id}`)}>
                    <b>{l.title}</b> <Chip kind={l.status === 'completed' ? 'ok' : l.status === 'locked' ? '' : 'w'}>{LBL[l.status]}</Chip> <Chip>{l.minutes} phút</Chip>
                    {!l.generated && l.status !== 'completed' && <Chip title="Mentor chưa tạo nội dung bài này">Chưa có nội dung</Chip>}
                    {l.tag && <span className="tagchip" title={'Mentor thêm lúc ' + when(l.added_at)}>{l.tag} · {when(l.added_at).slice(0, 10)}</span>}
                    {l.new && <span className="newdot">Mới</span>}
                    {l.revised_by && l.revised_by.length > 0 && <small className="sub" style={{ display: 'block', fontWeight: 400 }}>Đã có bản cập nhật ngay bên dưới, mở được ngay</small>}
                    {l.avg_stars ? <> <span className="stars">{st5(l.avg_stars)}</span> {l.avg_stars}</> : null}
                  </button></div>
                  {cps(l.id).map(k => (
                    <div className="nd" key={k.id}><button className={'ls ' + nodeCls(k.status)} onClick={() => k.status === 'locked' ? toast('Đạt quiz của tất cả bài trong nhóm để mở bài kiểm tra nhỏ') : nav(`${base}/checkpoints/${k.id}`)}>
                      <b>{k.title}</b> <Chip>Ôn lại {k.lessons.length} bài</Chip> <Chip kind={k.status === 'completed' ? 'ok' : k.status === 'locked' ? '' : 'w'}>{k.status === 'completed' ? 'Đã đạt' : k.status === 'locked' ? 'Chưa mở' : 'Nên làm'}</Chip>
                      {k.attempts ? <> <span className="stars">{st5(k.best_avg)}</span> {k.best_avg}</> : null}
                    </button></div>))}
                </div>))}
              </div>
            </div>))}
          <div className="nd"><button className={'ls ' + nodeCls(pst)} onClick={() => p.status === 'locked' ? toast('Hoàn thành mọi bài học để mở mini-project') : nav(`${base}/project`)}>
            <b>Mini-project: {p.title}</b> <Chip kind={pst === 'completed' ? 'ok' : pst === 'locked' ? '' : 'w'}>{LBL[pst]}</Chip>{p.attempts ? <Chip>{p.attempts} lần nộp</Chip> : null}
          </button></div>
        </div>
      </div>
    </>
  );
}
