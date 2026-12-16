import { useState } from 'react';
import { Link, useOutletContext } from 'react-router-dom';
import { GET, POST, when } from '../common/api.js';
import { Chip, Issues, Spin, ask, useAct, useLoad, useToast } from '../common/ui.jsx';
import Materials from './Materials.jsx';
import { PublishedOverview } from './Updates.jsx';

/* Trạng thái nội dung của một bài đối với mentor */
export function LessonChip({ c, id }) {
  const d = c.lesson_docs && c.lesson_docs[id];
  if (!d) return <Chip kind="w">Chưa tạo</Chip>;
  if (!d.ready) return <Chip kind="e">Cần tạo lại</Chip>;
  return <Chip kind="ok">{d.edited ? 'Đã chỉnh sửa' : 'Đã tạo'}</Chip>;
}

function EnvChip({ s }) {
  const m = { ready: ['ok', 'Môi trường sẵn sàng'], pending: ['w', 'Đang dựng môi trường...'], failed: ['e', 'Dựng môi trường lỗi'], unavailable: ['w', 'Sandbox chưa chạy'] }[s && s.state] || ['w', 'Chưa dựng'];
  return <Chip kind={m[0]} title={s && s.message}>{m[1]}</Chip>;
}

export default function Roadmap() {
  const { c, setC, reload, subs } = useOutletContext();
  const act = useAct(), toast = useToast();
  const [busy, setBusy] = useState(''), [chName, setChName] = useState('');
  const draft = c.status === 'draft', o = c.outline;
  const dash = useLoad(() => GET(`/api/mentor/courses/${c.id}/dashboard`), [c.id]);
  const lessons = o ? o.chapters.flatMap(x => x.lessons) : [];
  const ready = lessons.filter(l => c.lesson_docs[l.id] && c.lesson_docs[l.id].ready).length;
  const total = lessons.reduce((a, l) => a + l.minutes, 0);
  const errs = c.issues.filter(i => i.level === 'error'), warns = c.issues.filter(i => i.level !== 'error');
  const issuesBy = id => c.issues.filter(i => i.ref === id);
  const wait = subs.filter(s => !s.review).length;

  const take = r => { if (r) setC(r); return !!r; };
  const ops = (list, okMsg) => act(() => POST(`/api/mentor/courses/${c.id}/outline`, { ops: list }), okMsg).then(take);
  const publish = () => act(() => POST(`/api/mentor/courses/${c.id}/publish`), 'Đã xuất bản khóa học').then(take);
  const unpublish = () => act(() => POST(`/api/mentor/courses/${c.id}/unpublish`), 'Đã gỡ xuất bản').then(take);
  const retryEnv = () => act(() => POST(`/api/mentor/courses/${c.id}/env/setup`), 'Đang dựng lại môi trường').then(() => setTimeout(reload, 1500));
  const aiRoadmap = async () => {
    if (o && o.chapters.length && !ask('Tạo lại lộ trình sẽ thay thế lộ trình hiện tại. Tiếp tục?')) return;
    setBusy('ai');
    take(await act(() => POST(`/api/mentor/courses/${c.id}/roadmap`, { overwrite: !!(o && (o.chapters.length || o.edited_by_mentor)) }), 'AI đã đề xuất lộ trình'));
    setBusy('');
  };
  const blank = () => act(() => POST(`/api/mentor/courses/${c.id}/roadmap/blank`)).then(take);
  const dup = async () => { const r = await act(() => POST(`/api/mentor/courses/${c.id}/duplicate`), 'Đã nhân bản'); if (r) window.location.assign(`/mentor/courses/${r.id}`); };
  const rmChapter = (ch) => {
    if (ch.lessons.length && !ask(`Chương có ${ch.lessons.length} bài. Xóa chương sẽ xóa luôn các bài này. Tiếp tục?`)) return;
    ops([...ch.lessons.map(l => ({ op: 'remove_lesson', id: l.id })), { op: 'remove_chapter', id: ch.id }]);
  };
  const minutes = (l, e) => { const v = +e.target.value; if (!Number.isInteger(v) || v < 5 || v > 240) { toast('Số phút từ 5 đến 240'); e.target.value = l.minutes; return; } ops([{ op: 'update_lesson', id: l.id, minutes: v }]); };
  const dis = draft ? {} : { disabled: true };
  const mp = c.mini_project;

  return (
    <>
      <div className="crumb"><Link to="/">Khóa học</Link>›<span>{c.title}</span></div>
      <h1>{c.title}</h1>
      <p className="sub">{c.library} {c.version} · {c.language}. {c.description}</p>
      <div className="g3">
        <div><b>{lessons.length + 2}</b><span>bài (gồm Bài 0 và mini-project)</span></div>
        <div><b>{ready}/{lessons.length}</b><span>bài đã có nội dung</span></div>
        <div><b>{dash.data ? dash.data.learners.length : 0}</b><span>học viên tham gia</span></div>
        <div><b>{wait}</b><span>bài nộp chờ chấm</span></div>
      </div>

      <div className="cd">
        <h2>Xuất bản</h2>
        {errs.length ? errs.map((i, k) => <div className="m" key={k}><span className="f">{i.message}</span><Chip kind="e">Chưa đạt</Chip></div>)
          : <div className="m"><span className="f">Không còn lỗi chặn xuất bản.</span><Chip kind="ok">Đạt</Chip></div>}
        {warns.length > 0 && <><h3 style={{ marginTop: 14 }}>Lưu ý (không chặn)</h3>{warns.map((i, k) => <div className="m" key={k}><span className="f">{i.message}</span><Chip kind="w">Lưu ý</Chip></div>)}</>}
        <div className="row" style={{ marginTop: 14 }}>
          {draft ? <button className="b p" disabled={errs.length > 0} onClick={publish}>Xuất bản khóa học</button> : <button className="b" onClick={unpublish}>Gỡ xuất bản</button>}
          <button className="b" onClick={dup}>Nhân bản thành bản nháp mới</button>
          {c.join_code && <Chip kind="ok">Mã tham gia: {c.join_code}</Chip>}
        </div>
        <p className="sub" style={{ marginTop: 10 }}>{draft
          ? 'Bạn có thể xuất bản dù chưa tạo hết nội dung bài. Bài chưa tạo sẽ hiện thông báo cho học viên và bạn vẫn tạo bổ sung sau khi xuất bản.'
          : 'Khóa đã xuất bản: trang này chỉ để xem. Muốn thêm bài/chương hoặc sửa một bài, bấm “Cập nhật khóa học” ở cuối lộ trình.'}</p>
      </div>

      <Materials c={c} reload={reload} />

      <div className="cd">
        <h2>Lộ trình</h2>
        <p className="sub">{draft ? 'Bấm vào một bài để tạo nội dung bằng AI hoặc chỉnh sửa trước khi học viên nhìn thấy. Học viên không thể gọi AI.' : 'Bấm vào một bài để xem nội dung học viên nhận được.'}</p>
        {draft && <div className="row">
          <button className="b p" disabled={!draft || !!busy} onClick={aiRoadmap}>{busy ? <><Spin />Đang research...</> : 'AI đề xuất lộ trình'}</button>
          {!(o && o.chapters.length) && <button className="b" disabled={!draft} onClick={blank}>Lộ trình trống (tự soạn)</button>}
          <Chip kind="i">Tổng thời lượng bài: {total} phút</Chip>
        </div>}
        {o && o.warnings.length > 0 && <details style={{ marginTop: 10 }}><summary>Ghi chú của AI ({o.warnings.length})</summary>{o.warnings.map((w, k) => <p className="sub" key={k}>{w}</p>)}</details>}

        <h3 style={{ marginTop: 18 }}>Bài 0 · Dựng môi trường</h3>
        <Link className="lr sys" to="lessons/L0">
          <Chip>L0</Chip><span className="t">Cài đặt môi trường học {c.language}<br /><small style={{ color: 'var(--mut)', fontWeight: 400 }}>Hệ thống tự dựng sandbox và soạn bài hướng dẫn cho học viên</small></span>
          <EnvChip s={c.env_status} /><Chip kind="ok">Tự động</Chip><span>›</span>
        </Link>
        {c.env_status && ['failed', 'unavailable'].includes(c.env_status.state) && <p className="er" style={{ marginTop: 8 }}>{c.env_status.message} <button className="b s" onClick={retryEnv}>Thử dựng lại</button></p>}

        {(!o || !o.chapters.length) && <p className="sub" style={{ marginTop: 14 }}>{o ? 'Lộ trình đang trống. Thêm chương đầu tiên bên dưới.' : 'Chưa có lộ trình. Bấm “AI đề xuất lộ trình” hoặc “Lộ trình trống”.'}</p>}
        {!draft && o ? <PublishedOverview c={c} LessonChip={LessonChip} /> : <>
        {o && o.chapters.map((ch, i) => (
          <div className="ch" key={ch.id} style={{ marginTop: 14 }}>
            <div className="row">
              <input className="inp" style={{ flex: '1 1 240px' }} aria-label="Tên chương" defaultValue={ch.title} key={ch.title} {...dis}
                onBlur={e => e.target.value !== ch.title && ops([{ op: 'rename_chapter', id: ch.id, title: e.target.value }])} />
              <Chip>{ch.id}</Chip>
              <button className="b s" {...dis} aria-label="Lên" onClick={() => ops([{ op: 'move_chapter', id: ch.id, position: i - 1 }])}>↑</button>
              <button className="b s" {...dis} aria-label="Xuống" onClick={() => ops([{ op: 'move_chapter', id: ch.id, position: i + 1 }])}>↓</button>
              <button className="b s" {...dis} onClick={() => rmChapter(ch)}>Xóa chương</button>
            </div>
            {ch.lessons.map((l, j) => (
              <div key={l.id}>
                <div className="lr">
                  <Chip>{l.id}</Chip>
                  <span className="t">
                    <input className="inp" aria-label="Tên bài" defaultValue={l.title} key={l.title} {...dis}
                      onBlur={e => e.target.value !== l.title && ops([{ op: 'rename_lesson', id: l.id, title: e.target.value }])} />
                  </span>
                  <input className="inp" style={{ width: 70 }} aria-label="Số phút" defaultValue={l.minutes} key={l.minutes} {...dis} onBlur={e => +e.target.value !== l.minutes && minutes(l, e)} />
                  <LessonChip c={c} id={l.id} />
                  <span className="row" style={{ gap: 4 }}>
                    <button className="b s" {...dis} aria-label="Lên" onClick={() => ops([{ op: 'move_lesson', id: l.id, to_chapter: ch.id, position: j - 1 }])}>↑</button>
                    <button className="b s" {...dis} aria-label="Xuống" onClick={() => ops([{ op: 'move_lesson', id: l.id, to_chapter: ch.id, position: j + 1 }])}>↓</button>
                    <button className="b s" {...dis} onClick={() => ops([{ op: 'remove_lesson', id: l.id }])}>Xóa</button>
                    <Link className="b s p" style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center' }} to={`lessons/${l.id}`}>Nội dung ›</Link>
                  </span>
                </div>
                <details style={{ margin: '4px 0 0 4px' }}>
                  <summary className="sub">Chi tiết bài {l.id}{issuesBy(l.id).length > 0 && <> · <Chip kind="w">{issuesBy(l.id).length} lưu ý</Chip></>}</summary>
                  <label style={{ marginTop: 8 }}>API dạy trong bài (cách nhau bằng dấu phẩy)
                    <input className="inp" defaultValue={l.api_names.join(', ')} key={l.api_names.join()} {...dis} onBlur={e => ops([{ op: 'update_lesson', id: l.id, api_names: e.target.value.split(',').map(s => s.trim()).filter(Boolean) }])} /></label>
                  <label>Mục tiêu học tập (mỗi dòng một mục tiêu)
                    <textarea className="inp" defaultValue={l.objectives.join('\n')} key={l.objectives.join()} {...dis} onBlur={e => ops([{ op: 'update_lesson', id: l.id, objectives: e.target.value.split('\n').map(s => s.trim()).filter(Boolean) }])} /></label>
                  <label>Ghi chú cho AI khi sinh bài
                    <textarea className="inp" defaultValue={l.notes} key={l.notes} {...dis} onBlur={e => e.target.value !== l.notes && ops([{ op: 'update_lesson', id: l.id, notes: e.target.value }])} /></label>
                  {issuesBy(l.id).length > 0 && <Issues list={issuesBy(l.id)} />}
                </details>
              </div>
            ))}
            <div className="row" style={{ marginTop: 12 }}>
              <button className="b s" {...dis} onClick={() => ops([{ op: 'add_lesson', chapter: ch.id, title: 'Bài mới', minutes: 30 }], 'Đã thêm bài, hãy đặt tên')}>Thêm bài</button>
              <Chip>{ch.lessons.reduce((a, l) => a + l.minutes, 0)} phút</Chip>
            </div>
          </div>
        ))}
        {o && <div className="row" style={{ marginTop: 14 }}>
          <input className="inp" style={{ maxWidth: 320 }} placeholder="Tên chương mới" value={chName} onChange={e => setChName(e.target.value)} {...dis} />
          <button className="b" {...dis} onClick={async () => { if (!chName.trim()) return toast('Nhập tên chương'); if (await ops([{ op: 'add_chapter', title: chName.trim() }], 'Đã thêm chương')) setChName(''); }}>Thêm chương</button>
        </div>}

        </>}

        <h3 style={{ marginTop: 18 }}>Mini-project (bài cuối khóa)</h3>
        <Link className="lr" to="project">
          <Chip kind="i">MP</Chip>
          <span className="t">{mp.title || 'Mini-project chưa đặt tên'}<br /><small style={{ color: 'var(--mut)', fontWeight: 400 }}>{mp.test_cases.length} test · {mp.attachments.length} file đính kèm · ~{mp.estimated_minutes} phút</small></span>
          {mp.statement ? <Chip kind="ok">Có đề</Chip> : <Chip kind="w">Chưa có đề</Chip>}<span /><span>›</span>
        </Link>
      </div>

      {dash.data && <div className="cd"><h2>Tiến độ học viên</h2>
        {dash.data.learners.length ? <table><thead><tr><th>Học viên</th><th>Bài đã xong</th><th>Sao TB</th><th>Mini-project</th><th>Lần nộp</th></tr></thead><tbody>
          {dash.data.learners.map(r => <tr key={r.name}><td>{r.name}</td><td>{r.completed}/{r.lessons}</td><td>{r.avg_stars || '—'}</td><td>{r.project}</td><td>{r.project_attempts}</td></tr>)}</tbody></table>
          : <p className="sub">Chưa có học viên. Đưa mã tham gia cho học viên sau khi xuất bản.</p>}
        {dash.data.common_weak_apis.length > 0 && <p style={{ marginTop: 10 }}>API nhiều người còn yếu: {dash.data.common_weak_apis.map(x => <Chip key={x[0]} kind="w">{x[0]} ({x[1]})</Chip>)}</p>}
      </div>}
    </>
  );
}
