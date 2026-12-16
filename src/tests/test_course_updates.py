"""Cập nhật khóa ĐÃ xuất bản: chỉ thêm bài/chương; "sửa" bài cũ = thêm bản cập nhật có nhãn + thời gian; công bố tới học viên."""
import pytest

from course import CourseError, CourseLocked, LearnerService, LessonGenerator, MentorService
from test_course_flow import LEARNER, CountingWriter, env, generate_all, publish  # noqa: F401  (env là fixture)


def setup(store, m, cid):
    c = publish(m, cid)
    generate_all(store, m, cid)
    ln = LearnerService(store, LEARNER)
    e = ln.join(c.join_code)
    return ln, e, store.load_course(cid).outline.all_lessons()


def pass_quiz(ln, e, lid):
    ln.start_lesson(e.id, lid)
    full = ln.store.load_enrollment(e.id).lessons[lid].content.quiz
    return ln.submit_quiz(e.id, lid, {i: [q["answer"]] for i, q in enumerate(full)})


def test_pending_lessons_are_invisible_until_released(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    ch = store.load_course(cid).outline.chapters[0].id
    new = m.add_update_lesson(cid, ch, "Bài bổ sung", minutes=20, api_names=["DataFrame.groupby"])
    ov = ln.overview(e.id)
    assert new.id not in [l["id"] for c in ov["chapters"] for l in c["lessons"]]       # học viên chưa thấy
    assert m.get_lesson(cid, new.id)["pending"]
    m.generate_lesson(cid, new.id, LessonGenerator(CountingWriter()))                    # mentor soạn trước khi công bố
    m.update_pending_lesson(cid, new.id, {"title": "Bài bổ sung (sửa tên)", "tag": "Mở rộng"})
    ann = m.release_updates(cid, "Thêm một bài về groupby nâng cao")
    ov = ln.overview(e.id)
    row = next(l for c in ov["chapters"] for l in c["lessons"] if l["id"] == new.id)
    assert row["tag"] == "Mở rộng" and row["added_at"] == ann.at and row["new"]
    assert row["status"] == "locked"                                                    # nằm sau các bài chưa học
    assert ov["unread"] == 1 and ov["announcements"][0]["message"].startswith("Thêm một bài")
    ln.mark_announcements_read(e.id)
    assert ln.overview(e.id)["unread"] == 0


def test_released_lessons_cannot_be_edited_or_removed(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    first = old[0].id
    ln.start_lesson(e.id, first)
    with pytest.raises(CourseLocked):
        m.save_lesson(cid, first, {"explanation": "sửa"})
    with pytest.raises(CourseLocked):
        m.edit_outline(cid, [{"op": "remove_lesson", "id": first}])
    with pytest.raises(CourseLocked):
        m.update_pending_lesson(cid, first, {"title": "x"})
    with pytest.raises(CourseLocked):
        m.remove_pending_lesson(cid, first)


def test_revision_is_added_after_the_original_with_tag_time_and_copied_content(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    first, second = old[0].id, old[1].id
    rev = m.revise_lesson(cid, first)
    assert rev.revision_of == first and rev.tag == "Cập nhật" and rev.id not in (first, second)
    with pytest.raises(CourseError):                                                      # một bài chỉ có một bản chờ
        m.revise_lesson(cid, first)
    draft = m.get_lesson(cid, rev.id)
    assert draft["doc"]["edited_by_mentor"] and draft["doc"]["generation"]["copied_from"] == first
    quiz = draft["doc"]["content"]["quiz"]
    m.save_lesson(cid, rev.id, {"explanation": "Bản đã sửa lỗi", "quiz": quiz})        # bản chờ thì sửa thoải mái
    ann = m.release_updates(cid, "Sửa lỗi bài 1")
    c = store.load_course(cid)
    order = [l.id for l in c.outline.all_lessons()]
    assert order.index(rev.id) == order.index(first) + 1                                  # ngay sau bài gốc
    assert c.lesson_docs[first].content.explanation != "Bản đã sửa lỗi"                   # bài gốc giữ nguyên
    assert ann.lessons[0]["revision_of"] == first and ann.lessons[0]["revision_title"]
    ov = ln.overview(e.id)
    orig = next(l for ch in ov["chapters"] for l in ch["lessons"] if l["id"] == first)
    assert orig["revised_by"] == [rev.id]


def test_release_unlocks_new_lesson_for_students_who_already_passed_the_previous_one(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    first = old[0].id
    assert pass_quiz(ln, e, first)["passed"]
    rev = m.revise_lesson(cid, first)
    m.release_updates(cid)
    got = store.load_enrollment(e.id).lessons
    assert got[rev.id].status == "available"                                               # đã qua bài gốc => mở ngay
    assert got[old[1].id].status == "available"                                            # tiến độ cũ không bị khóa lại
    later = LearnerService(store, LEARNER)
    assert later.overview(e.id)["chapters"][0]["lessons"][1]["id"] == rev.id


def test_new_chapter_goes_to_the_end_and_needs_a_lesson(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    pc = m.add_update_chapter(cid, "Chương mới")
    with pytest.raises(CourseError):
        m.release_updates(cid, "x")                                                        # chương rỗng
    l1 = m.add_update_lesson(cid, pc.id, "Bài A")
    l2 = m.add_update_lesson(cid, pc.id, "Bài B")
    ann = m.release_updates(cid, "Thêm chương mới")
    c = store.load_course(cid)
    assert c.outline.chapters[-1].title == "Chương mới" and ann.chapters == ["Chương mới"]
    assert [l.id for l in c.outline.chapters[-1].lessons] == [l1.id, l2.id]
    groups = __import__("course.service", fromlist=["x"]).checkpoint_groups(c)
    assert groups[-1]["id"] == f"K{ann.id}" and groups[-1]["lessons"] == [l1.id, l2.id]    # kiểm tra riêng cho đợt cập nhật
    assert not c.pending_lessons and not c.pending_chapters


def test_pending_items_can_be_removed_and_ids_are_never_reused(env):
    store, m, cid = env
    setup(store, m, cid)
    ch = store.load_course(cid).outline.chapters[0].id
    a = m.add_update_lesson(cid, ch, "Tạm")
    m.remove_pending_lesson(cid, a.id)
    b = m.add_update_lesson(cid, ch, "Thật")
    assert b.id != a.id


def test_new_student_sees_updates_as_already_read(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    m.release_updates(cid, "Chào mừng")
    other = LearnerService(store, type(LEARNER)("l2", "Learner 2", LEARNER.role))
    e2 = other.join(store.load_course(cid).join_code)
    assert other.overview(e2.id)["unread"] == 0 and ln.overview(e.id)["unread"] == 1


def test_draft_course_cannot_use_update_flow(env):
    store, m, cid = env
    with pytest.raises(CourseError):
        m.add_update_chapter(cid, "x")


def test_revision_is_open_even_before_the_original_is_passed(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    second = old[1].id
    assert store.load_enrollment(e.id).lessons[second].status == "locked"        # học viên mới ở bài 1
    rev = m.revise_lesson(cid, second)
    m.release_updates(cid, "Sửa bài 2")
    assert store.load_enrollment(e.id).lessons[rev.id].status == "available"      # xem được ngay bản mới
    ln.start_lesson(e.id, rev.id)                                                  # mở được, không báo khóa


def test_passing_the_revision_counts_for_the_original(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    first, second = old[0].id, old[1].id
    rev = m.revise_lesson(cid, first)
    m.release_updates(cid)
    assert pass_quiz(ln, e, rev.id)["passed"]
    got = store.load_enrollment(e.id).lessons
    assert got[second].status == "available" and got[first].status != "completed"   # không bắt học lại bài cũ


def test_project_unlocks_without_doing_every_version(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    rev = m.revise_lesson(cid, old[0].id)
    m.release_updates(cid)
    pass_quiz(ln, e, rev.id)
    for l in old[1:]:
        r = pass_quiz(ln, e, l.id)
    assert r["project_unlocked"] and store.load_enrollment(e.id).project_status == "available"


def test_old_enrollments_with_locked_revisions_are_repaired(env):
    store, m, cid = env
    ln, e, old = setup(store, m, cid)
    rev = m.revise_lesson(cid, old[1].id)
    m.release_updates(cid)
    x = store.load_enrollment(e.id)
    x.lessons[rev.id].status = "locked"                                            # dữ liệu theo quy tắc cũ
    store.save_enrollment(x)
    ln.overview(e.id)
    assert store.load_enrollment(e.id).lessons[rev.id].status == "available"
