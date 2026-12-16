import pytest

from learning_path import (ApiItem, OutlineEditor, OutlineError, TimeSlotDetail, build_outline, validate_outline)

ITEMS = [ApiItem("p.a", "A", "T1", 1), ApiItem("p.b", "B", "T1", 2, ["p.a"]), ApiItem("p.c", "C", "T2", 3, ["p.b"]),
         ApiItem("p.d", "D", "T3", 5, essential=False)]


# mỗi API một chủ đề => mỗi chương đúng một bài (L1, L2, L3)
SPREAD = [ApiItem("p.a", "A", "T1", 1), ApiItem("p.b", "B", "T2", 2, ["p.a"]), ApiItem("p.c", "C", "T3", 3, ["p.b"])]


def test_build_pins_and_orders():
    o = build_outline(ITEMS, "beginner", 600, pinned=["p.d"])
    names = [a for l in o.all_lessons() for a in l.api_names]
    assert "p.d" in names                                    # API được ghim không bị bỏ dù khó
    assert names.index("p.a") < names.index("p.b") < names.index("p.c")
    assert all(5 <= l.minutes <= 90 for l in o.all_lessons())


def test_validate_order_and_project_coverage():
    o = build_outline(ITEMS[:3], "beginner", 600)
    OutlineEditor(o).move_chapter("C1", 1)                   # đặt p.a/p.b sau p.c
    codes = {i.code for i in validate_outline(o, ITEMS[:3], ["p.zzz"])}
    assert {"order", "project_api_uncovered"} <= codes


def test_editor_errors_do_not_lose_content():
    o = build_outline(SPREAD, "beginner", 600)
    e = OutlineEditor(o)
    with pytest.raises(OutlineError):
        e.update_lesson("L1", minutes=2)
    with pytest.raises(OutlineError):
        e.remove_chapter("C1")                               # còn bài => phải chọn chương nhận
    with pytest.raises(OutlineError):
        e.move_lesson("L1", "C2", 99)                        # vị trí sai: bài vẫn phải còn nguyên
    with pytest.raises(OutlineError):
        e.move_chapter("C1", 99)                             # tương tự với chương
    assert len(o.all_lessons()) == 3 and len(o.chapters) == 3 and o.revision == 1
    e.move_lesson("L1", "C1", 0)                             # di chuyển trong cùng chương
    e.remove_chapter("C1", move_lessons_to="C2")
    assert [c.id for c in o.chapters] == ["C2", "C3"] and len(o.all_lessons()) == 3


def test_new_ids_never_reuse():
    o = build_outline(SPREAD, "beginner", 600)
    e = OutlineEditor(o)
    e.remove_lesson("L3")                                    # xóa id lớn nhất rồi thêm: không được cấp lại L3
    assert e.add_lesson("C1", "Mới") == "L4"
    e.remove_chapter("C3")
    assert e.add_chapter("Chương mới") == "C4"


def test_timeslot_parse():
    assert TimeSlotDetail.parse("Thứ 3 19:00-21:00").session == "Tối"
    with pytest.raises(ValueError):
        TimeSlotDetail.parse("Thứ 3 21:00-19:00")
