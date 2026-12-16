"""LessonWriter backed by Qwen: prompt building, JSON parsing, quiz validation."""
from __future__ import annotations

import inspect
import json
import os
import re
import sys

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


def _clean_quiz_list(out: dict) -> list[dict]:
    quiz, seen = [], set()
    for q in out.get("quiz") or out.get("questions") or []:
        c = _clean_question(q) if isinstance(q, dict) else None
        if c and c["q"] not in seen:                 # drop duplicates
            seen.add(c["q"]); quiz.append(c)
    return quiz


def _clean_exercise_list(out: dict) -> list[dict]:
    exercises, seen_ex = [], set()
    for e in out.get("exercises") or out.get("coding_exercises") or []:
        c = _clean_exercise(e) if isinstance(e, dict) else None
        if c and c["instructions"] not in seen_ex:
            seen_ex.add(c["instructions"]); exercises.append(c)
    return exercises


def _clean_body(out: dict) -> tuple[str, str]:
    code = out.get("code_example") or out.get("code") or ""
    if isinstance(code, list):
        code = "\n".join(map(str, code))
    code = re.sub(r"^```[a-z]*\n|\n```$", "", str(code).strip())      # strip markdown fences
    return str(out.get("explanation") or out.get("explain") or ""), code


def normalize_lesson(out: dict, min_quiz: int = 1, min_exercises: int = 0) -> dict:
    """Accept common variations in the model's JSON; raise ValueError if unusable."""
    expl, code = _clean_body(out)
    quiz = _clean_quiz_list(out)
    exercises = _clean_exercise_list(out)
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

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _get(obj, key, default=""):
    """ApiContext (dataclass) hoặc dict đều đọc được."""
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


class QwenWriter:
    """LessonWriter dùng Qwen. Sinh MỘT bài mỗi lần (mặc định chia nhiều lần gọi ngắn, xem _write_split), dựa trên căn cứ (ApiContext) lưu trong khóa học.

    Một instance dùng được cho nhiều bài/nhiều người học: `failures` tích lũy, còn `fatal` chỉ phản ánh LẦN GỌI GẦN NHẤT
    (lỗi 401 hôm nay không được chặn mọi bài về sau)."""

    source = "llm"

    # Trần token cho chế độ một lần gọi (split=False)
    MAX_TOKENS = {"full": 10000}
    QUIZ_BATCH = 3                     # số câu quiz mỗi lần gọi

    def __init__(self, client: FitClient, language: str = "Vietnamese", retries: int = 2, quiz_count: int | None = None,
                 exercise_count: int | None = None, split: bool | None = None, max_tokens: int | None = None,
                 log=None):
        self.client, self.retries, self.language = client, retries, language
        # split=True: sinh bài bằng nhiều lần gọi NGẮN (giải thích, ví dụ, quiz theo lô 3 câu, từng bài tập)
        # để mỗi request xong trước giới hạn thời gian của gateway (nginx 502/504).
        self.split = (os.getenv("FIT_SPLIT_LESSON", "1").strip().lower() not in ("0", "false", "no", "off")
                      if split is None else split)
        self.quiz_count = max(1, quiz_count if quiz_count is not None else _env_int("LESSON_QUIZ_COUNT", 6))
        self.exercise_count = max(0, exercise_count if exercise_count is not None else _env_int("LESSON_EXERCISE_COUNT", 3))
        self.max_tokens = max(256, max_tokens if max_tokens is not None else _env_int("FIT_MAX_TOKENS", 1500))
        self.log = log if log is not None else (lambda msg: print(f"[llm] {msg}", file=sys.stderr, flush=True))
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
        """Hướng dẫn cho chế độ một lần gọi (split=False)."""
        text = f"\n\nViết nội dung bằng {self.language}; giữ nguyên tên hàm/code bằng tiếng Anh." + self._quiz_instructions(n_apis)
        if self.exercise_count:
            text += "\n" + self._exercise_instructions(n_apis, "\"exercises\"")
        return text + "\nChỉ trả về JSON, không thêm chữ nào ngoài JSON."

    def _quiz_instructions(self, n_apis: int) -> str:
        n = self.quiz_count * max(1, n_apis)
        plan_q = ", ".join(f"câu {i + 1}=level {lv}" for i, lv in enumerate(spread_levels(n)))
        return (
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

    def _exercise_instructions(self, n_apis: int, field: str = "\"exercises\"") -> str:
        m = self.exercise_count * max(1, n_apis)
        plan_e = ", ".join(f"bài {i + 1}=level {lv}" for i, lv in enumerate(spread_levels(m)))
        return (
                f"\nTạo ĐÚNG {m} bài tập coding trong trường {field}, mỗi API có ít nhất "
                f"{self.exercise_count} bài. Mức độ tăng dần: level 1 = điền/sửa một dòng gọi hàm; "
                "2 = gọi hàm với tham số cơ bản; 3 = viết đoạn code ngắn dùng API; "
                "4 = kết hợp tham số/xử lý lỗi; 5 = mini-task kết hợp nhiều API trong bài."
                f"\nPhân bố level bài tập theo thứ tự từ dễ đến khó: {plan_e}."
                "\nsolution phải in ra KẾT QUẢ XÁC ĐỊNH (số, chuỗi, bảng nhỏ). KHÔNG bắt in trực tiếp một đối tượng có địa chỉ bộ nhớ "
                "(như print(df.groupby('a')) cho ra <... object at 0x...>); hãy yêu cầu in kết quả cụ thể, ví dụ .sum(), .mean(), .size()."
                "\nMỗi bài chỉ dùng hàm/tham số có trong TÀI LIỆU, solution phải chạy đúng, và có dạng: "
                "{\"title\": str, \"level\": int, \"instructions\": str, \"starter_code\": str, "
                "\"solution\": str, \"hint\": str, \"expected_output\": str (nếu có)}.")

    def write_exam(self, lessons: list[dict], profile: LearnerProfile, contexts: dict | None = None,
                   per_lesson: int = 2) -> list[dict]:
        """Ra bài kiểm tra nhỏ cho các bài ĐÃ HỌC: câu mới (không lặp quiz cũ), ưu tiên chỗ người học còn yếu.
        Mỗi câu gắn `lesson_id` để biết bài nào cần xem lại. Trả [] khi LLM lỗi (service dùng bản dự phòng)."""
        self.fatal = None
        ids = [l["id"] for l in lessons]
        n = per_lesson * len(lessons)
        parts = []
        for l in lessons:
            weak = f"\nNgười học còn yếu: {', '.join(l['weak'])}" if l.get("weak") else ""
            parts.append(f"## Bài {l['id']}: {l['title']}\nAPI: {', '.join(g.name for g in l['group'])}{weak}"
                         f"\nNội dung đã dạy: {str(l['explanation'])[:700]}\nVí dụ đã dạy:\n{str(l['code_example'])[:500]}"
                         f"\nTÀI LIỆU:\n{self._docs(l['group'], contexts)[:1500]}")
        known = [q for l in lessons for q in l.get("known", [])][:30]
        plan = ", ".join(f"câu {i + 1}=level {lv}" for i, lv in enumerate(spread_levels(n)))
        prompt = (f"Bạn ra BÀI KIỂM TRA NHỎ cho người {profile.level} vừa học xong các bài về thư viện {profile.library} "
                  f"{profile.version}. Mục đích: kiểm tra họ còn nhớ và hiểu những gì đã học, không dạy thêm kiến thức mới.\n\n"
                  + "\n\n".join(parts)
                  + f"\n\nViết bằng {self.language}; giữ nguyên tên hàm/code bằng tiếng Anh. Chỉ hỏi những gì có trong nội dung, "
                    f"ví dụ hoặc TÀI LIỆU ở trên, không bịa hàm/tham số."
                  f"\nTạo ĐÚNG {n} câu, mỗi bài ít nhất {per_lesson} câu, ưu tiên phần người học còn yếu; trộn các dạng: "
                  "multiple_choice (có \"options\" 4 lựa chọn, answer là NGUYÊN VĂN một lựa chọn), true_false (options [\"Đúng\", \"Sai\"]), "
                  "fill_blank (có chỗ trống ____), code_output (đoạn code ngắn, hỏi kết quả). Level 1-5, phân bố từ dễ đến khó: "
                  f"{plan}. Ưu tiên câu vận dụng/đoán kết quả hơn câu thuộc lòng."
                  + ("\nKHÔNG lặp lại các câu quiz đã làm:\n" + "\n".join(f"- {q}" for q in known) if known else "")
                  + "\nTrả về JSON: {\"questions\": [{\"lesson_id\": str (một trong " + ", ".join(ids) + "), \"q\": str, \"type\": str, "
                    "\"level\": int, \"options\": [str] (nếu có), \"answer\": str, \"explanation\": str}]}. Chỉ trả về JSON.")
        last_err = ""
        for _ in range(self.retries + 1):
            raw = ""
            try:
                raw = self.client.chat(prompt)
                data = parse_json_reply(raw)
                out, seen = [], set()
                for k, q in enumerate(data.get("questions") or []):
                    c = _clean_question(q) if isinstance(q, dict) else None
                    if not c or c["q"] in seen:
                        continue
                    seen.add(c["q"])
                    lid = str(q.get("lesson_id") or "").strip()
                    c["lesson_id"] = lid if lid in ids else ids[len(out) % len(ids)]
                    out.append(c)
                if len(out) < max(1, n // 2):
                    raise ValueError(f"only {len(out)} valid exam questions, need >= {max(1, n // 2)}")
                return _sort_by_level(out)[:n + len(ids)]
            except ApiError as exc:
                last_err = str(exc)
                if exc.fatal:
                    self.fatal = last_err
                    break
            except (ValueError, KeyError) as exc:
                last_err = f"{exc} | reply starts: {raw.strip()[:150]!r}"
        self.failures.append(f"LLM failed to write exam for [{', '.join(ids)}]: {last_err}")
        return []

    def write(self, group: list[ApiItem], profile: LearnerProfile, extra: str = "",
              contexts: dict | None = None) -> dict:
        self.fatal = None
        if self.split:
            return self._write_split(group, profile, extra, contexts)
        prompt = self._base_prompt(group, profile, extra, contexts) + self._extra_instructions(len(group))
        min_quiz = max(1, self.quiz_count * len(group) // 2)
        ok, out, err = self._ask(prompt, "full", lambda d: normalize_lesson(
            d, min_quiz=min_quiz, min_exercises=1 if self.exercise_count else 0))
        if ok:
            return out
        self.failures.append(f"LLM failed for [{', '.join(g.name for g in group)}]: {err}")
        return self._fallback(group)

    # ----------------------------------------------------------------- helpers
    def _base_prompt(self, group: list[ApiItem], profile: LearnerProfile, extra: str, contexts: dict | None) -> str:
        prompt = LESSON_PROMPT.format(
            level=profile.level, library=profile.library, version=profile.version,
            apis=", ".join(g.name for g in group), docs=self._docs(group, contexts))
        if extra.strip():
            prompt += "\n\nBỐI CẢNH CỦA KHÓA VÀ NGƯỜI HỌC (làm theo, nhưng KHÔNG dùng để bịa API ngoài TÀI LIỆU):\n" + extra.strip()
        return prompt

    def _context_prompt(self, group: list[ApiItem], profile: LearnerProfile, extra: str, contexts: dict | None) -> str:
        """Như _base_prompt nhưng không kèm khuôn JSON của bài đầy đủ (mỗi phần tự nêu khuôn JSON riêng)."""
        prompt = (f"Bạn soạn bài học cho người {profile.level} về thư viện {profile.library} {profile.version}.\n"
                  "Chỉ dùng thông tin trong TÀI LIỆU dưới đây, không bịa hàm/tham số.\n"
                  f"API cần dạy: {', '.join(g.name for g in group)}\nTÀI LIỆU: {self._docs(group, contexts)}")
        if extra.strip():
            prompt += "\n\nBỐI CẢNH CỦA KHÓA VÀ NGƯỜI HỌC (làm theo, nhưng KHÔNG dùng để bịa API ngoài TÀI LIỆU):\n" + extra.strip()
        return prompt + f"\n\nViết nội dung bằng {self.language}; giữ nguyên tên hàm/code bằng tiếng Anh."

    def _call(self, prompt: str, part: str) -> str:
        try:
            takes_limit = "max_tokens" in inspect.signature(self.client.chat).parameters
        except (TypeError, ValueError):
            takes_limit = False
        if takes_limit:                                     # client giả trong test có thể không nhận max_tokens
            return self.client.chat(prompt, max_tokens=self.MAX_TOKENS.get(part, self.max_tokens))
        return self.client.chat(prompt)

    def _ask(self, prompt: str, part: str, parse) -> tuple[bool, object, str]:
        """Gọi LLM và parse, thử lại khi JSON hỏng. Lỗi máy chủ quá tải/timeout chỉ thử lại thêm MỘT lần ở tầng này
        (FitClient đã tự thử lại), để không dồn hàng chục request dài lên máy chủ đang quá tải."""
        last_err, overloaded = "", 0
        for _ in range(self.retries + 1):
            raw = ""
            try:
                raw = self._call(prompt, part)
                return True, parse(parse_json_reply(raw)), ""
            except ApiError as exc:
                last_err = str(exc)
                if exc.fatal:
                    self.fatal = last_err
                    break
                if getattr(exc, "overloaded", False) or getattr(exc, "code", 0) == 0:
                    overloaded += 1
                    if overloaded >= 2:
                        break
            except (ValueError, KeyError) as exc:
                snippet = raw.strip().replace("\n", "\\n")
                last_err = f"{exc} | reply starts: {snippet[:150]!r} ... ends: {snippet[-100:]!r} (len={len(raw)})"
        return False, None, last_err

    def _write_split(self, group: list[ApiItem], profile: LearnerProfile, extra: str, contexts: dict | None) -> dict:
        """Nhiều lần gọi NGẮN, mỗi lần một phần nhỏ:
        (1) giải thích, (2) code ví dụ, (3) quiz theo lô QUIZ_BATCH câu, (4) từng bài tập một.
        Phần sau dựa trên nội dung phần trước để khớp với điều đã dạy. Phần nào lỗi thì ghi vào failures
        (bài bị đánh dấu degraded, mentor sinh lại); phần đã sinh được vẫn giữ để mentor xem."""
        names = ", ".join(g.name for g in group)
        ctx = self._context_prompt(group, profile, extra, contexts)
        n_q = self.quiz_count * max(1, len(group))
        n_e = self.exercise_count * max(1, len(group)) if self.exercise_count else 0
        q_levels = spread_levels(n_q)
        batches = [q_levels[i:i + self.QUIZ_BATCH] for i in range(0, n_q, self.QUIZ_BATCH)]
        e_levels = spread_levels(n_e) if n_e else []
        total = 2 + len(batches) + n_e
        step = [0]
        only_json = "\nChỉ trả về JSON, không thêm chữ nào ngoài JSON."
        short = f"\nTrả lời NGẮN GỌN (tối đa khoảng {int(self.max_tokens * 0.6)} token) để kịp trong một lần gọi."

        def ask(label: str, prompt: str, parse):
            step[0] += 1
            self.log(f"{names}: phần {step[0]}/{total} ({label})")
            return self._ask(prompt + short + only_json, "part", parse)

        # (1) giải thích
        def expl_parse(d):
            expl, _ = _clean_body(d)
            if not expl:
                raise ValueError(f"reply missing/empty: explanation; keys={list(d)}")
            return expl
        ok, expl, err = ask("giải thích", ctx + "\n\nNHIỆM VỤ: viết phần giải thích cho người mới: API dùng để làm gì, "
                            "các tham số chính, lưu ý thường gặp. Khoảng 200-350 từ, có thể dùng gạch đầu dòng."
                            "\nTrả về JSON: {\"explanation\": str}.", expl_parse)
        if not ok:
            self.failures.append(f"LLM failed for [{names}] (phần giải thích): {err}")
            return self._fallback(group)
        lesson = {"explanation": expl, "code_example": "", "quiz": [], "exercises": []}
        taught = f"\n\nNỘI DUNG ĐÃ DẠY:\n{expl[:2000]}"

        # (2) code ví dụ
        def code_parse(d):
            _, code = _clean_body(d)
            if not code:
                raise ValueError(f"reply missing/empty: code_example; keys={list(d)}")
            return code
        ok, code, err = ask("code ví dụ", ctx + taught + "\n\nNHIỆM VỤ: viết MỘT code_example chạy được (tối đa ~30 dòng, "
                            "có chú thích ngắn) minh họa nội dung đã dạy.\nTrả về JSON: {\"code_example\": str}.", code_parse)
        if ok:
            lesson["code_example"] = code
            taught += f"\n\nVÍ DỤ ĐÃ DẠY:\n{code[:1200]}"
        else:
            self.failures.append(f"LLM failed for [{names}] (phần code ví dụ): {err}")
            if self.fatal:
                return lesson

        # (3) quiz theo lô
        quiz, seen, quiz_failed = [], set(), False
        for bi, levels in enumerate(batches, 1):
            k = len(levels)
            avoid = "\nKHÔNG lặp lại các câu đã có:\n" + "\n".join(f"- {q['q']}" for q in quiz[-12:]) if quiz else ""

            def quiz_parse(d, k=k):
                got = [c for c in _clean_quiz_list(d) if c["q"] not in seen]
                if not got:
                    raise ValueError("no valid quiz questions in reply")
                return got[:k]
            ok, got, err = ask(f"quiz lô {bi}/{len(batches)}", ctx + taught
                               + f"\n\nNHIỆM VỤ: tạo ĐÚNG {k} câu hỏi quiz về nội dung đã dạy, level lần lượt: "
                               + ", ".join(map(str, levels)) + " (1=rất dễ ... 5=rất khó)."
                               "\nDạng: multiple_choice (4 \"options\", answer là NGUYÊN VĂN một lựa chọn), "
                               "true_false (options [\"Đúng\", \"Sai\"]), fill_blank (có ____), code_output (đoạn code ngắn, hỏi kết quả)."
                               "\nChỉ hỏi điều có trong TÀI LIỆU/nội dung đã dạy." + avoid
                               + "\nTrả về JSON: {\"quiz\": [{\"q\": str, \"type\": str, \"level\": int, "
                               "\"options\": [str] (nếu có), \"answer\": str, \"explanation\": str}]}.", quiz_parse)
            if ok:
                for c in got:
                    seen.add(c["q"]); quiz.append(c)
            else:
                self.failures.append(f"LLM failed for [{names}] (quiz lô {bi}): {err}")
                quiz_failed = True
                if self.fatal:
                    break
        lesson["quiz"] = _sort_by_level(quiz)

        # (4) bài tập, mỗi lần một bài
        exercises = []
        for ei, lv in enumerate(e_levels, 1):
            if self.fatal:
                break
            prev = "\nKHÔNG trùng các bài đã có: " + "; ".join(e["title"] for e in exercises) if exercises else ""

            def ex_parse(d):
                items = _clean_exercise_list(d)
                if not items and isinstance(d, dict):
                    one = _clean_exercise(d)
                    items = [one] if one else []
                if not items:
                    raise ValueError("no valid coding exercise in reply")
                return items[0]
            ok, ex, err = ask(f"bài tập {ei}/{n_e}", ctx + taught
                              + f"\n\nNHIỆM VỤ: tạo MỘT bài tập coding level {lv} (1=điền/sửa một dòng gọi hàm; "
                              "2=gọi hàm với tham số cơ bản; 3=viết đoạn code ngắn dùng API; 4=kết hợp tham số/xử lý lỗi; "
                              "5=mini-task kết hợp nhiều API trong bài). Chỉ dùng hàm/tham số có trong TÀI LIỆU; "
                              "solution phải chạy đúng và in ra KẾT QUẢ XÁC ĐỊNH (không in đối tượng có địa chỉ bộ nhớ)." + prev
                              + "\nTrả về JSON: {\"exercises\": [{\"title\": str, \"level\": int, \"instructions\": str, "
                              "\"starter_code\": str, \"solution\": str, \"hint\": str, \"expected_output\": str (nếu có)}]}.",
                              ex_parse)
            if ok:
                exercises.append(ex)
            else:
                self.failures.append(f"LLM failed for [{names}] (bài tập {ei}): {err}")
        lesson["exercises"] = _sort_by_level(exercises)

        min_quiz = max(1, n_q // 2)
        if len(quiz) < min_quiz and not quiz_failed:
            self.failures.append(f"LLM failed for [{names}] (quiz): chỉ có {len(quiz)} câu hợp lệ, cần >= {min_quiz}")
        return lesson
