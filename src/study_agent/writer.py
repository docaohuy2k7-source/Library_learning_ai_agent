"""LessonWriter backed by Qwen: prompt building, JSON parsing, quiz validation."""
from __future__ import annotations

import json
import re

from learning_path import ApiItem, LearnerProfile, LESSON_PROMPT

from .fit_client import ApiError, FitClient
from .research_api import ApiRecord


def parse_json_reply(text: str) -> dict:
    text = re.sub(r"(?s)<think>.*?</think>", "", text)       # Qwen reasoning blocks
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1], strict=False)   # strict=False: allow raw newlines in strings


def _clean_question(q: dict) -> dict | None:
    qq = q.get("q") or q.get("question")
    aa = q.get("answer") or q.get("a")
    if not qq or aa in (None, ""):
        return None
    out = {"q": str(qq).strip(), "answer": str(aa).strip(),
           "type": str(q.get("type") or "short_answer")}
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


def normalize_lesson(out: dict, min_quiz: int = 1) -> dict:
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
    missing = [k for k, v in (("explanation", expl), ("code_example", code), ("quiz", quiz)) if not v]
    if missing:
        raise ValueError(f"reply missing/empty: {', '.join(missing)}; keys={list(out)}")
    if len(quiz) < min_quiz:
        raise ValueError(f"only {len(quiz)} valid quiz questions, need >= {min_quiz}")
    return {"explanation": str(expl), "code_example": code, "quiz": quiz}


# ---------- 3. LessonWriter backed by Qwen, grounded in research evidence ----------

class QwenWriter:
    def __init__(self, client: FitClient, records: list[ApiRecord],
                 language: str = "Vietnamese", retries: int = 2, quiz_count: int = 6):
        self.client, self.retries, self.language = client, retries, language
        self.quiz_count = max(1, quiz_count)
        self.by_name = {r.qualified_name: r for r in records}
        self.failures: list[str] = []
        self.fatal: str | None = None          # once set, stop calling the API

    def _docs(self, group: list[ApiItem]) -> str:
        chunks = []
        for it in group:
            r = self.by_name.get(it.name)
            if r is None:
                continue
            lines = [f"### {r.qualified_name}  [{r.kind}]", f"Signature: {r.signature}"]
            seen = set()
            for e in r.evidence:
                if e.excerpt and e.excerpt not in seen and e.source_type != "declaration":
                    seen.add(e.excerpt)
                    lines.append(f"- ({e.source_type}) {e.excerpt}")
            for e in r.examples:
                lines.append(f"- (usage in {e.source_path}:{e.line}) {e.excerpt}")
            chunks.append("\n".join(lines))
        return "\n\n".join(chunks)[:6000]

    @staticmethod
    def _fallback(group: list[ApiItem]) -> dict:
        return {"explanation": "TODO: " + "; ".join(g.summary for g in group),
                "code_example": "# TODO: lesson generation failed\n",
                "quiz": [{"q": f"{g.name} dùng để làm gì?", "answer": g.summary} for g in group]}

    def _extra_instructions(self, n_apis: int) -> str:
        n = self.quiz_count * max(1, n_apis)
        return (
            f"\n\nViết nội dung bằng {self.language}; giữ nguyên tên hàm/code bằng tiếng Anh."
            f"\nTạo ĐÚNG {n} câu hỏi quiz, trộn các dạng, mỗi API có ít nhất {self.quiz_count} câu:"
            "\n- multiple_choice: có \"options\" (4 lựa chọn) và \"answer\" là NGUYÊN VĂN một lựa chọn;"
            "\n- true_false: options [\"Đúng\", \"Sai\"];"
            "\n- fill_blank: câu có chỗ trống ____, answer là từ cần điền;"
            "\n- code_output: cho đoạn code ngắn, hỏi kết quả/hành vi."
            "\nChỉ hỏi những gì có trong TÀI LIỆU hoặc code_example; không hỏi tham số/hàm không có trong tài liệu."
            "\nMỗi câu: {\"q\": str, \"type\": str, \"options\": [str] (nếu có), \"answer\": str, \"explanation\": str}."
            "\nChỉ trả về JSON, không thêm chữ nào ngoài JSON.")

    def write(self, group: list[ApiItem], profile: LearnerProfile) -> dict:
        if self.fatal:                         # don't hammer a server that rejects us
            return self._fallback(group)
        prompt = LESSON_PROMPT.format(
            level=profile.level, library=profile.library, version=profile.version,
            apis=", ".join(g.name for g in group), docs=self._docs(group),
        ) + self._extra_instructions(len(group))
        last_err = ""
        for _ in range(self.retries + 1):
            raw = ""
            try:
                raw = self.client.chat(prompt)
                return normalize_lesson(parse_json_reply(raw), min_quiz=max(1, self.quiz_count * len(group) // 2))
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
