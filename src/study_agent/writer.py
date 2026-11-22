"""LessonWriter backed by Qwen: prompt building, JSON parsing, quiz validation."""
from __future__ import annotations

import json
import re

from learning_path import ApiItem, LearnerProfile, LESSON_PROMPT

from .fit_client import ApiError, FitClient


def parse_json_reply(text: str) -> dict:
    text = re.sub(r"(?s)<think>.*?</think>", "", text)       # Qwen reasoning blocks
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1], strict=False)   # strict=False: allow raw newlines in strings


LEVEL_NAMES = {1: "rất dễ", 2: "dễ", 3: "trung bình", 4: "khó", 5: "rất khó"}


def clamp_level(value, default: int = 3) -> int:
    """Model may return 3, "3", "3/5", "level 3"... -> int in 1..5."""
    m = re.search(r"\d", str(value))
    return min(5, max(1, int(m.group()))) if m else default


def spread_levels(n: int) -> list[int]:
    """n levels spread evenly from 1 to 5, ascending (n=3 -> [1,3,5]; n=6 -> [1,2,3,3,4,5])."""
    if n <= 1:
        return [1]
    return [1 + round(i * 4 / (n - 1)) for i in range(n)]


def _clean_question(q: dict) -> dict | None:
    qq = q.get("q") or q.get("question")
    aa = q.get("answer") or q.get("a")
    if not qq or aa in (None, ""):
        return None
    out = {"q": str(qq).strip(), "answer": str(aa).strip(),
           "type": str(q.get("type") or "short_answer"),
           "level": clamp_level(q.get("level") or q.get("difficulty"))}
    opts = q.get("options") or q.get("choices")
    if isinstance(opts, list) and len(opts) >= 2:
        opts = [str(o).strip() for o in opts]
        ans = out["answer"]
        if ans not in opts:                          # model answered with a letter / "B"
            m = re.fullmatch(r"\(?([A-Da-d])[\).:]?", ans)
            if m and ord(m.group(1).upper()) - 65 < len(opts):
                out["answer"] = opts[ord(m.group(1).upper()) - 65]
            else:
                return None                          # answer not among the options -> unusable
        out["options"] = opts
        out["type"] = "multiple_choice"
    if q.get("explanation"):
        out["explanation"] = str(q["explanation"]).strip()
    return out


def _strip_fence(text) -> str:
    if isinstance(text, list):
        text = "\n".join(map(str, text))
    return re.sub(r"^```[a-z]*\n|\n```$", "", str(text or "").strip())


def _clean_exercise(e: dict) -> dict | None:
    instr = e.get("instructions") or e.get("description") or e.get("task") or e.get("prompt")
    if not instr:
        return None
    ex = {"title": str(e.get("title") or "Bài tập").strip(),
          "level": clamp_level(e.get("level") or e.get("difficulty")),
          "instructions": str(instr).strip(),
          "starter_code": _strip_fence(e.get("starter_code") or e.get("starter")),
          "solution": _strip_fence(e.get("solution") or e.get("answer")),
          "hint": str(e.get("hint") or "").strip()}
    if e.get("expected_output") not in (None, ""):
        ex["expected_output"] = str(e["expected_output"]).strip()
    return ex


def _sort_by_level(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda x: x["level"])          # stable: giữ thứ tự gốc trong cùng mức


def normalize_lesson(out: dict, min_quiz: int = 1, min_exercises: int = 0) -> dict:
    """Accept common variations in the model's JSON; raise ValueError if unusable."""
    code = out.get("code_example") or out.get("code") or ""
    if isinstance(code, list):
        code = "\n".join(map(str, code))
    code = re.sub(r"^```[a-z]*\n|\n```$", "", str(code).strip())      # strip markdown fences
    expl = out.get("explanation") or out.get("explain") or ""
    quiz, seen = [], set()
    for q in out.get("quiz") or []:
        c = _clean_question(q) if isinstance(q, dict) else None
        if c and c["q"] not in seen:                 # drop duplicates
            seen.add(c["q"]); quiz.append(c)
    exercises, seen_ex = [], set()
    for e in out.get("exercises") or out.get("coding_exercises") or []:
        c = _clean_exercise(e) if isinstance(e, dict) else None
        if c and c["instructions"] not in seen_ex:
            seen_ex.add(c["instructions"]); exercises.append(c)
    missing = [k for k, v in (("explanation", expl), ("code_example", code), ("quiz", quiz)) if not v]
    if missing:
        raise ValueError(f"reply missing/empty: {', '.join(missing)}; keys={list(out)}")
    if len(quiz) < min_quiz:
        raise ValueError(f"only {len(quiz)} valid quiz questions, need >= {min_quiz}")
    if len(exercises) < min_exercises:
        raise ValueError(f"only {len(exercises)} valid coding exercises, need >= {min_exercises}")
    return {"explanation": str(expl), "code_example": code,
            "quiz": _sort_by_level(quiz), "exercises": _sort_by_level(exercises)}   # dễ trước, khó sau


# ---------- 3. LessonWriter backed by Qwen, grounded in research evidence ----------

def _get(obj, key, default=""):
    """ApiContext (dataclass) hoặc dict đều đọc được."""
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


class QwenWriter:
    """LessonWriter dùng Qwen. Sinh MỘT bài mỗi lần gọi, dựa trên căn cứ (ApiContext) lưu trong khóa học.

    Một instance dùng được cho nhiều bài/nhiều người học: `failures` tích lũy, còn `fatal` chỉ phản ánh LẦN GỌI GẦN NHẤT
    (lỗi 401 hôm nay không được chặn mọi bài về sau)."""

    source = "llm"

    def __init__(self, client: FitClient, language: str = "Vietnamese", retries: int = 2, quiz_count: int = 6,
                 exercise_count: int = 3):
        self.client, self.retries, self.language = client, retries, language
        self.quiz_count = max(1, quiz_count)
        self.exercise_count = max(0, exercise_count)
        self.failures: list[str] = []
        self.fatal: str | None = None

    @staticmethod
    def _docs(group: list[ApiItem], contexts: dict | None) -> str:
        chunks = []
        for it in group:
            ctx = (contexts or {}).get(it.name)
            if ctx is None:
                chunks.append(f"### {it.name}\n- (tóm tắt) {it.summary}")      # không có căn cứ: chỉ có tóm tắt từ lộ trình
                continue
            lines = [f"### {_get(ctx, 'name') or it.name}  [{_get(ctx, 'kind')}]", f"Signature: {_get(ctx, 'signature')}"]
            for e in _get(ctx, "excerpts", []):
                lines.append(f"- ({e.get('source_type', 'docs')}) {e.get('excerpt', '')}")
            for e in _get(ctx, "examples", []):
                lines.append(f"- (usage in {e.get('path', '')}:{e.get('line', '')}) {e.get('excerpt', '')}")
            chunks.append("\n".join(lines))
        return "\n\n".join(chunks)[:6000]

    @staticmethod
    def _fallback(group: list[ApiItem]) -> dict:
        """Chỉ để không vỡ giao diện khi LLM lỗi. Service đánh dấu degraded và cho người học sinh lại."""
        return {"explanation": "TODO: " + "; ".join(g.summary for g in group),
                "code_example": "# TODO: lesson generation failed\n",
                "quiz": [], "exercises": []}

    def _extra_instructions(self, n_apis: int) -> str:
        n = self.quiz_count * max(1, n_apis)
        plan_q = ", ".join(f"câu {i + 1}=level {lv}" for i, lv in enumerate(spread_levels(n)))
        text = (
            f"\n\nViết nội dung bằng {self.language}; giữ nguyên tên hàm/code bằng tiếng Anh."
            f"\nTạo ĐÚNG {n} câu hỏi quiz, trộn các dạng, mỗi API có ít nhất {self.quiz_count} câu:"
            "\n- multiple_choice: có \"options\" (4 lựa chọn) và \"answer\" là NGUYÊN VĂN một lựa chọn;"
            "\n- true_false: options [\"Đúng\", \"Sai\"];"
            "\n- fill_blank: câu có chỗ trống ____, answer là từ cần điền;"
            "\n- code_output: cho đoạn code ngắn, hỏi kết quả/hành vi."
            "\nChỉ hỏi những gì có trong TÀI LIỆU hoặc code_example; không hỏi tham số/hàm không có trong tài liệu."
            "\nMỗi câu có \"level\" là số nguyên 1-5 (1=rất dễ: nhớ khái niệm/tên hàm; 2=dễ: hiểu tác dụng; "
            "3=trung bình: áp dụng; 4=khó: đoán kết quả/xử lý tham số; 5=rất khó: tình huống kết hợp/ngoại lệ)."
            f"\nPhân bố level quiz theo thứ tự từ dễ đến khó: {plan_q}."
            "\nMỗi câu: {\"q\": str, \"type\": str, \"level\": int, \"options\": [str] (nếu có), "
            "\"answer\": str, \"explanation\": str}.")
        if self.exercise_count:
            m = self.exercise_count * max(1, n_apis)
            plan_e = ", ".join(f"bài {i + 1}=level {lv}" for i, lv in enumerate(spread_levels(m)))
            text += (
                f"\n\nTạo ĐÚNG {m} bài tập coding trong trường \"exercises\", mỗi API có ít nhất "
                f"{self.exercise_count} bài. Mức độ tăng dần: level 1 = điền/sửa một dòng gọi hàm; "
                "2 = gọi hàm với tham số cơ bản; 3 = viết đoạn code ngắn dùng API; "
                "4 = kết hợp tham số/xử lý lỗi; 5 = mini-task kết hợp nhiều API trong bài."
                f"\nPhân bố level bài tập theo thứ tự từ dễ đến khó: {plan_e}."
                "\nMỗi bài chỉ dùng hàm/tham số có trong TÀI LIỆU, solution phải chạy đúng, và có dạng: "
                "{\"title\": str, \"level\": int, \"instructions\": str, \"starter_code\": str, "
                "\"solution\": str, \"hint\": str, \"expected_output\": str (nếu có)}.")
        return text + "\nChỉ trả về JSON, không thêm chữ nào ngoài JSON."

    def write(self, group: list[ApiItem], profile: LearnerProfile, extra: str = "",
              contexts: dict | None = None) -> dict:
        self.fatal = None
        prompt = LESSON_PROMPT.format(
            level=profile.level, library=profile.library, version=profile.version,
            apis=", ".join(g.name for g in group), docs=self._docs(group, contexts))
        if extra.strip():
            prompt += "\n\nBỐI CẢNH CỦA KHÓA VÀ NGƯỜI HỌC (làm theo, nhưng KHÔNG dùng để bịa API ngoài TÀI LIỆU):\n" + extra.strip()
        prompt += self._extra_instructions(len(group))
        last_err = ""
        for _ in range(self.retries + 1):
            raw = ""
            try:
                raw = self.client.chat(prompt)
                return normalize_lesson(parse_json_reply(raw), min_quiz=max(1, self.quiz_count * len(group) // 2),
                                        min_exercises=1 if self.exercise_count else 0)
            except ApiError as exc:
                last_err = str(exc)
                if exc.fatal:
                    self.fatal = last_err
                    break
            except (ValueError, KeyError) as exc:
                snippet = raw.strip().replace("\n", "\\n")
                last_err = f"{exc} | reply starts: {snippet[:150]!r} ... ends: {snippet[-100:]!r} (len={len(raw)})"
        self.failures.append(f"LLM failed for [{', '.join(g.name for g in group)}]: {last_err}")
        return self._fallback(group)
