"""Chống 502/504 khi sinh bài: streaming, chia bài thành 3 lần gọi, thử lại có giới hạn. Không gọi mạng thật."""
import io
import json
import urllib.error

import pytest

from learning_path import ApiItem, LearnerProfile
from study_agent import fit_client
from study_agent.fit_client import ApiError, FitClient
from study_agent.writer import QwenWriter

ITEM = ApiItem("torch.cuda.device", "Chọn GPU", "CUDA", 1)
PROFILE = LearnerProfile("torch", "2.3", "beginner")
BODY = json.dumps({"explanation": "torch.cuda.device đổi GPU hiện hành.", "code_example": "with torch.cuda.device(0): pass"})
QUIZ = json.dumps({"quiz": [{"q": f"Câu {i}?", "answer": "A", "options": ["A", "B"], "level": i + 1} for i in range(3)]})
EXER = json.dumps({"exercises": [{"title": "t", "level": 2, "instructions": "dùng device", "solution": "x"}]})


class Fake:
    def __init__(self, replies):
        self.replies, self.prompts, self.limits = list(replies), [], []

    def chat(self, prompt, temperature=0.2, max_tokens=10000):
        self.prompts.append(prompt); self.limits.append(max_tokens)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


EXPL = json.dumps({"explanation": "torch.cuda.device đổi GPU hiện hành."})
CODE = json.dumps({"code_example": "with torch.cuda.device(0): pass"})


def quiz(*ids):
    return json.dumps({"quiz": [{"q": f"Câu {i}?", "answer": "A", "options": ["A", "B"], "level": 3} for i in ids]})


def ex(title, level=2):
    return json.dumps({"exercises": [{"title": title, "level": level, "instructions": f"làm {title}", "solution": "x"}]})


def W(c, **kw):
    return QwenWriter(c, split=True, log=lambda m: None, **kw)


def test_split_uses_many_small_calls_with_small_token_limit():
    # 6 câu quiz -> 2 lô x 3 câu; 2 bài tập -> 2 lần gọi; + giải thích + code = 6 lần gọi
    c = Fake([EXPL, CODE, quiz(1, 2, 3), quiz(4, 5, 6), ex("a", 1), ex("b", 5)])
    out = W(c, quiz_count=6, exercise_count=2, max_tokens=1200).write([ITEM], PROFILE)
    assert len(c.prompts) == 6 and set(c.limits) == {1200}
    assert all("đổi GPU hiện hành" in p for p in c.prompts[1:])          # các phần sau dựa trên bài đã dạy
    assert "with torch.cuda.device(0)" in c.prompts[2]                     # quiz thấy cả code ví dụ
    assert "Câu 1?" in c.prompts[3]                                        # lô 2 được dặn không lặp câu lô 1
    assert len(out["quiz"]) == 6 and [e["title"] for e in out["exercises"]] == ["a", "b"]


def test_split_keeps_good_parts_and_flags_failed_batch():
    busy = ApiError("HTTP 504 on POST /chat/completions: máy chủ AI quá thời gian chờ", code=504)
    c = Fake([EXPL, CODE, quiz(1, 2, 3), busy, busy, ex("a")])
    w = W(c, quiz_count=6, exercise_count=1)
    out = w.write([ITEM], PROFILE)
    assert out["explanation"] and out["code_example"] and len(out["quiz"]) == 3 and out["exercises"]
    assert len(w.failures) == 1 and "quiz lô 2" in w.failures[0]          # service sẽ đánh dấu degraded
    assert len(c.prompts) == 6                                             # quá tải: lô hỏng chỉ thử lại 1 lần


def test_split_retries_only_the_broken_piece_on_bad_json():
    c = Fake([EXPL, CODE, "không phải JSON", quiz(1, 2), ex("a")])
    w = W(c, quiz_count=2, exercise_count=1)
    out = w.write([ITEM], PROFILE)
    assert not w.failures and len(out["quiz"]) == 2 and len(c.prompts) == 5


def test_duplicate_questions_across_batches_are_dropped():
    c = Fake([EXPL, CODE, quiz(1, 2, 3), quiz(1, 2, 3), quiz(4, 5, 6)])
    out = W(c, quiz_count=6, exercise_count=0).write([ITEM], PROFILE)
    assert len(out["quiz"]) == 6 and len(c.prompts) == 5                  # lô trùng hết bị coi là lỗi, thử lại


def test_body_failure_returns_fallback():
    w = W(Fake([ApiError("x", fatal=True)]))
    out = w.write([ITEM], PROFILE)
    assert w.fatal and out["quiz"] == [] and w.failures


def test_counts_and_limit_come_from_env(monkeypatch):
    monkeypatch.setenv("LESSON_QUIZ_COUNT", "3")
    monkeypatch.setenv("LESSON_EXERCISE_COUNT", "1")
    monkeypatch.setenv("FIT_MAX_TOKENS", "900")
    w = QwenWriter(Fake([]), split=True, log=lambda m: None)
    assert (w.quiz_count, w.exercise_count, w.max_tokens) == (3, 1, 900)


def test_progress_is_logged():
    msgs = []
    c = Fake([EXPL, CODE, quiz(1), ex("a")])
    QwenWriter(c, split=True, quiz_count=1, exercise_count=1, log=msgs.append).write([ITEM], PROFILE)
    assert msgs[0].endswith("phần 1/4 (giải thích)") and "bài tập 1/1" in msgs[-1]


def test_single_call_mode_still_works():
    full = json.dumps({**json.loads(BODY), **json.loads(QUIZ), **json.loads(EXER)})
    c = Fake([full])
    out = QwenWriter(c, quiz_count=1, exercise_count=1, split=False, log=lambda m: None).write([ITEM], PROFILE)
    assert len(c.prompts) == 1 and out["quiz"] and out["exercises"]


# ------------------------------------------------------------------ FitClient (urlopen giả)
class Resp(io.BytesIO):
    def __init__(self, body: bytes, ctype: str):
        super().__init__(body)
        self.headers = {"Content-Type": ctype}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body=b"<html><body>504 Gateway Time-out</body></html>"):
    return urllib.error.HTTPError("u", code, "err", {}, io.BytesIO(body))


@pytest.fixture
def opener(monkeypatch):
    calls = []
    monkeypatch.setattr(fit_client.time, "sleep", lambda s: None)

    def install(responses):
        def fake(req, timeout=0):
            calls.append(json.loads(req.data) if req.data else None)
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        monkeypatch.setattr(fit_client.urllib.request, "urlopen", fake)
        return calls
    return install


def sse(*pieces):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}\n\n" for p in pieces]
    return Resp(("".join(lines) + "data: [DONE]\n\n").encode(), "text/event-stream")


def test_stream_joins_deltas(opener):
    calls = opener([sse('{"a"', ': 1}')])
    assert FitClient("http://x", "m", "k", stream=True, no_think=False).chat("hi") == '{"a": 1}'
    assert calls[0]["stream"] is True


def test_stream_unsupported_falls_back_to_plain(opener):
    plain = Resp(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode(), "application/json")
    calls = opener([http_error(400, b'{"error":"stream not supported"}'), plain])
    c = FitClient("http://x", "m", "k", stream=True, no_think=False)
    assert c.chat("hi") == "ok" and c.stream is False and "stream" not in calls[1]


def test_server_ignoring_stream_flag_is_accepted(opener):
    opener([Resp(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode(), "application/json")])
    assert FitClient("http://x", "m", "k", stream=True, no_think=False).chat("hi") == "ok"


def test_504_retried_once_then_readable_error(opener):
    calls = opener([http_error(504), http_error(504), http_error(504)])
    with pytest.raises(ApiError) as e:
        FitClient("http://x", "m", "k", stream=False, no_think=False).chat("hi")
    assert len(calls) == 2 and e.value.code == 504 and e.value.overloaded
    assert "<html" not in str(e.value) and "quá thời gian" in str(e.value)


def plain(text="ok"):
    return Resp(json.dumps({"choices": [{"message": {"content": text}}]}).encode(), "application/json")


def test_no_think_sends_flag_and_prompt_prefix(opener):
    calls = opener([plain()])
    FitClient("http://x", "m", "k", stream=False, no_think=True).chat("hi")
    assert calls[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert calls[0]["messages"][0]["content"].startswith("/no_think")


def test_no_think_field_rejected_is_dropped_but_prefix_kept(opener):
    calls = opener([http_error(400, b'{"error":"unknown field chat_template_kwargs"}'), plain()])
    c = FitClient("http://x", "m", "k", stream=False, no_think=True)
    assert c.chat("hi") == "ok" and c.template_kwargs is False
    assert "chat_template_kwargs" not in calls[1] and calls[1]["messages"][0]["content"].startswith("/no_think")


def test_stream_stays_on_after_overload_502(opener):
    opener([http_error(502), http_error(502), http_error(502)])
    c = FitClient("http://x", "m", "k", stream=True, no_think=False)
    with pytest.raises(ApiError):
        c.chat("hi")
    assert c.stream is True                                     # 502 do quá tải, không phải do stream


def test_client_settings_read_when_created(monkeypatch):
    monkeypatch.setenv("FIT_API_KEY", "k")
    monkeypatch.setenv("FIT_BASE_URL", "https://example.test/v1/")
    monkeypatch.setenv("FIT_MODEL", "other-model")
    monkeypatch.setenv("FIT_STREAM", "0")
    c = fit_client.make_client()
    assert (c.base, c.model, c.stream) == ("https://example.test/v1", "other-model", False)
