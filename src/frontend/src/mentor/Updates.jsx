import { useState } from 'react';
import { Link, useNavigate, useOutletContext } from 'react-router-dom';
import { DEL, POST, PUT, when } from '../common/api.js';
import { Chip, ask, useAct, useToast } from '../common/ui.jsx';

/* Khóa ĐÃ xuất bản: bài đã công bố giữ nguyên (không sửa, không xóa).
   Mentor chỉ THÊM: bài/chương mới, hoặc "bản cập nhật" của một bài (bài mới ngay sau bài cũ, có nhãn + thời gian).
   Mọi thứ thêm vào nằm ở trạng thái "Chưa công bố" cho tới khi bấm Công bố cập nhật: lúc đó học viên mới thấy và nhận thông báo. */

function rowsOf(ch, pending) {
  const mine = pending.filter(p => p.chapter === ch.id);
  const out = [];
  const placed = new Set();
  const after = id => {
    mine.filter(p => p.after === id && !placed.has(p.lesson.id)).forEach(p => {
      placed.add(p.lesson.id); out.push({ l: p.lesson, pending: true }); after(p.lesson.id);
    });
  };
  (ch.lessons || []).forEach(l => { out.push({ l, pending: false }); after(l.id); });
  mine.filter(p => !placed.has(p.lesson.id)).forEach(p => out.push({ l: p.lesson, pending: true }));
  return out;
}

export function TagChip({ l }) {
  if (!l.tag) return null;
  return <Chip kind="i" title={l.added_at ? 'Công bố lúc ' + when(l.added_at) : 'Chưa công bố'}>{l.tag}{l.added_at ? ' · ' + when(l.added_at).slice(0, 10) : ''}</Chip>;
}

export function PublishedLessons({ c, setC, LessonChip }) {
  const act = useAct(), toast = useToast();
  const [chName, setChName] = useState('');
  const o = c.outline, pend = c.pending_lessons || [];
  const base = `/api/mentor/courses/${c.id}/updates`;
  const take = r => { if (r) setC(r); return r; };
  const all = o.chapters.flatMap(ch => ch.lessons);
  const titleOf = id => (all.find(l => l.id === id) || {}).title || id;
  const hasPendingRev = id => pend.some(p => p.lesson.revision_of === id);
  const revisedBy = id => all.filter(l => l.revision_of === id);

  const addLesson = ch => act(() => POST(base + '/lessons', { chapter: ch, title: 'Bài mới', minutes: 30 }), 'Đã thêm bài (chưa công bố), hãy đặt tên').then(take);
  const revise = l => act(() => POST(`${base}/revise/${l.id}`, {}), `Đã tạo bản cập nhật cho ${l.id} (chưa công bố)`).then(take);
  const edit = (l, patch) => act(() => PUT(`${base}/lessons/${l.id}`, patch)).then(take);
  const rm = l => ask(`Xóa bài chưa công bố “${l.title}”?`) && act(() => DEL(`${base}/lessons/${l.id}`), 'Đã xóa').then(take);
  const rmCh = ch => act(() => DEL(`${base}/chapters/${ch.id}`), 'Đã xóa chương').then(take);
  const addCh = async () => {
    if (!chName.trim()) return toast('Nhập tên chương');
    if (await act(() => POST(base + '/chapters', { title: chName.trim() }), 'Đã thêm chương (chưa công bố)').then(take)) setChName('');
  };
  const minutes = (l, e) => { const v = +e.target.value; if (!Number.isInteger(v) || v < 5 || v > 240) { toast('Số phút từ 5 đến 240'); e.target.value = l.minutes; return; } edit(l, { minutes: v }); };

  const chapters = [...o.chapters.map(ch => ({ ...ch, pending: false })),
    ...(c.pending_chapters || []).map(pc => ({ id: pc.id, title: pc.title, lessons: [], pending: true }))];

  return <>
    {chapters.map(ch => (
      <div className={'ch' + (ch.pending ? ' pend' : '')} key={ch.id} style={{ marginTop: 14 }}>
        <div className="row">
          <h3 style={{ margin: 0, flex: '1 1 240px' }}>{ch.title}</h3><Chip>{ch.id}</Chip>
          {ch.pending && <><Chip kind="w">Chương mới · chưa công bố</Chip><button className="b s" onClick={() => rmCh(ch)}>Xóa chương</button></>}
        </div>
        {rowsOf(ch, pend).map(({ l, pending }) => pending ? (
          <div className="lr pend" key={l.id}>
            <Chip>{l.id}</Chip>
            <span className="t">
              <input className="inp" aria-label="Tên bài" defaultValue={l.title} key={l.title} onBlur={e => e.target.value !== l.title && edit(l, { title: e.target.value })} />
              <small className="sub">{l.revision_of ? <>Bản cập nhật của {l.revision_of} “{titleOf(l.revision_of)}” · </> : null}Chưa công bố: học viên chưa thấy</small>
            </span>
            <input className="inp" style={{ width: 120 }} aria-label="Nhãn" title="Nhãn hiển thị cho học viên" defaultValue={l.tag} key={'t' + l.tag} onBlur={e => e.target.value !== l.tag && edit(l, { tag: e.target.value })} />
            <input className="inp" style={{ width: 70 }} aria-label="Số phút" defaultValue={l.minutes} key={'m' + l.minutes} onBlur={e => +e.target.value !== l.minutes && minutes(l, e)} />
            <LessonChip c={c} id={l.id} />
            <span className="row" style={{ gap: 4 }}>
              <button className="b s" onClick={() => rm(l)}>Xóa</button>
              <Link className="b s p" style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center' }} to={`/courses/${c.id}/lessons/${l.id}?edit=1`}>Soạn nội dung ›</Link>
            </span>
          </div>
        ) : (
          <div className="lr" key={l.id}>
            <Chip>{l.id}</Chip>
            <span className="t">{l.title}
              {revisedBy(l.id).length > 0 && <small className="sub"><br />Đã có bản cập nhật: {revisedBy(l.id).map(x => x.id).join(', ')}</small>}
            </span>
            <TagChip l={l} />
            <Chip>{l.minutes} phút</Chip>
            <LessonChip c={c} id={l.id} />
            <span className="row" style={{ gap: 4 }}>
              <button className="b s" disabled={hasPendingRev(l.id)} title={hasPendingRev(l.id) ? 'Đã có một bản cập nhật chưa công bố' : 'Thêm bài mới ngay sau bài này, chép sẵn nội dung để sửa'} onClick={() => revise(l)}>Tạo bản cập nhật</button>
              <Link className="b s" style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center' }} to={`/courses/${c.id}/lessons/${l.id}?edit=1`} title="Chỉ sửa được khi chưa học viên nào mở bài này">Sửa nội dung ›</Link>
            </span>
          </div>
        ))}
        <div className="row" style={{ marginTop: 12 }}>
          <button className="b s" onClick={() => addLesson(ch.id)}>Thêm bài vào cuối chương</button>
        </div>
      </div>
    ))}
    <div className="row" style={{ marginTop: 14 }}>
      <input className="inp" style={{ maxWidth: 320 }} placeholder="Tên chương mới" value={chName} onChange={e => setChName(e.target.value)} />
      <button className="b" onClick={addCh}>Thêm chương (cuối lộ trình)</button>
    </div>
  </>;
}

/* Trang “Cập nhật khóa học”: (1) thêm bài/chương, tạo bản cập nhật; (2) xem lại những gì chờ công bố; (3) CUỐI CÙNG mới viết lời nhắn và công bố. */
export function UpdatePage() {
  const { c, setC } = useOutletContext();
  const act = useAct(), nav = useNavigate();
  const [msg, setMsg] = useState('');
  if (c.status !== 'published' || !c.outline) return <div className="cd"><p>Khóa chưa xuất bản: hãy sửa trực tiếp ở trang lộ trình.</p><Link to={`/courses/${c.id}`}>← Về lộ trình</Link></div>;
  const pend = c.pending_lessons || [], pch = c.pending_chapters || [];
  const notReady = pend.filter(p => !(c.lesson_docs[p.lesson.id] && c.lesson_docs[p.lesson.id].ready));
  const release = async () => {
    const what = pend.length ? `${pend.length} bài mới${pch.length ? ` và ${pch.length} chương mới` : ''}` : 'thông báo';
    if (!ask(`Công bố ${what} cho mọi học viên? Sau khi công bố, các bài này không sửa hay xóa được nữa.`)) return;
    const r = await act(() => POST(`/api/mentor/courses/${c.id}/updates/release`, { message: msg }), 'Đã công bố cập nhật cho học viên');
    if (r) { setC(r); setMsg(''); nav(`/courses/${c.id}`); }
  };
  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<Link to={`/courses/${c.id}`}>{c.title}</Link>›<span>Cập nhật khóa học</span></div>
      <h1>Cập nhật khóa học</h1>
      <p className="sub">Bài đã công bố được giữ nguyên. Bạn thêm bài/chương mới, hoặc bấm “Tạo bản cập nhật” ở một bài để thêm phiên bản đã sửa ngay sau bài đó.
        Mọi thay đổi ở đây chỉ tới học viên khi bạn công bố ở cuối trang.</p>

      <div className="cd">
        <h2><span className="stepno">1</span>Thêm bài, chương hoặc bản cập nhật</h2>
        <PublishedLessons c={c} setC={setC} LessonChip={ContentChip} />
      </div>

      <div className="cd">
        <h2><span className="stepno">2</span>Kiểm tra trước khi công bố</h2>
        {pend.length + pch.length === 0 ? <p className="sub">Chưa có thay đổi nào. Bạn vẫn có thể chỉ gửi một thông báo cho học viên.</p> : <>
          {pch.map(x => <div className="m" key={x.id}><span>Chương mới: {x.title}</span><Chip kind="w">Chưa công bố</Chip></div>)}
          {pend.map(p => <div className="m" key={p.lesson.id}><span>{p.lesson.id} · {p.lesson.title}{p.lesson.revision_of ? ` (cập nhật của ${p.lesson.revision_of})` : ''}</span>
            <span className="row" style={{ gap: 6 }}><Chip kind="i">{p.lesson.tag}</Chip><ContentChip c={c} id={p.lesson.id} /></span></div>)}
          {notReady.length > 0 && <p className="sub" style={{ marginTop: 8 }}>⚠ {notReady.map(p => p.lesson.id).join(', ')} chưa có nội dung. Vẫn công bố được: học viên mở bài sẽ thấy thông báo liên hệ mentor.</p>}
        </>}
      </div>

      <div className="cd">
        <h2><span className="stepno">3</span>Lời nhắn và công bố</h2>
        <label>Lời nhắn gửi học viên (không bắt buộc)
          <textarea className="inp" rows={3} value={msg} onChange={e => setMsg(e.target.value)} placeholder="Vd: Thêm bài về merge; sửa lỗi ví dụ ở bài L2." /></label>
        <div className="row" style={{ marginTop: 10 }}>
          <button className="b p" disabled={!pend.length && !msg.trim()} onClick={release}>{pend.length ? 'Công bố cập nhật' : 'Gửi thông báo'}</button>
          <Link className="b" style={{ textDecoration: 'none' }} to={`/courses/${c.id}`}>Để sau</Link>
        </div>
      </div>
    </>
  );
}

function ContentChip({ c, id }) {
  const d = c.lesson_docs && c.lesson_docs[id];
  if (!d) return <Chip kind="w">Chưa có nội dung</Chip>;
  if (!d.ready) return <Chip kind="e">Cần tạo lại</Chip>;
  return <Chip kind="ok">Có nội dung</Chip>;
}

/* Trang lộ trình của khóa đã xuất bản: CHỈ XEM. Muốn thay đổi thì bấm nút sang trang cập nhật. */
export function PublishedOverview({ c, LessonChip }) {
  const pend = c.pending_lessons || [], pch = c.pending_chapters || [], anns = [...(c.announcements || [])].reverse();
  return <>
    {c.outline.chapters.map(ch => (
      <div className="ch" key={ch.id} style={{ marginTop: 14 }}>
        <div className="row"><h3 style={{ margin: 0, flex: '1 1 240px' }}>{ch.title}</h3><Chip>{ch.id}</Chip></div>
        {ch.lessons.map(l => (
          <Link className="lr" key={l.id} to={`lessons/${l.id}`}>
            <Chip>{l.id}</Chip>
            <span className="t">{l.title}{l.revision_of && <small className="sub">Bản cập nhật của {l.revision_of}</small>}</span>
            <TagChip l={l} /><Chip>{l.minutes} phút</Chip><LessonChip c={c} id={l.id} /><span>›</span>
          </Link>))}
      </div>))}
    <div className="upd-cta">
      <div><b>Muốn thêm bài hoặc sửa một bài?</b>
        <span className="sub">{pend.length + pch.length > 0 ? `Có ${pend.length} bài${pch.length ? `, ${pch.length} chương` : ''} đang chờ công bố.` : 'Thêm bài/chương mới hoặc tạo bản cập nhật ở trang cập nhật.'}</span></div>
      <Link className="b p" style={{ textDecoration: 'none' }} to="update">Cập nhật khóa học ›</Link>
    </div>
    {anns.length > 0 && <details style={{ marginTop: 14 }}><summary>Các lần đã công bố ({anns.length})</summary>
      {anns.map(a => <div className="m" key={a.id}><span><b>{when(a.at)}</b>{a.message ? ' · ' + a.message : ''}
        {a.lessons.length > 0 && <small className="sub"><br />{a.lessons.map(l => `${l.id} ${l.title}${l.revision_of ? ` (cập nhật ${l.revision_of})` : ''}`).join(' · ')}</small>}</span>
        <Chip kind="ok">{a.lessons.length} bài</Chip></div>)}</details>}
  </>;
}
