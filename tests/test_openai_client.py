import asyncio
import threading
import time

try:  # openai>=3 ships its HTTP client as "httpx2"
    import httpx2 as httpx
except ImportError:  # pragma: no cover
    import httpx
import openai
import pytest

from app.ai.openai_client import AnswerCallbacks, AnswerEngine, AnswerRequest, FakeBackend, describe_error


class Recorder:
    def __init__(self):
        self.events = []
        self.done = threading.Event()

    def callbacks(self):
        return AnswerCallbacks(
            on_started=lambda rid: self.events.append(("start", rid)),
            on_delta=lambda rid, t: self.events.append(("delta", rid, t)),
            on_first_token=lambda rid, ms: self.events.append(("first", rid, ms)),
            on_done=lambda rid, ms, full: (self.events.append(("done", rid, full)), self.done.set()),
            on_error=lambda rid, msg: (self.events.append(("error", rid, msg)), self.done.set()),
        )


def _req(engine, text="Jane: What is CQRS?"):
    return AnswerRequest(engine.next_request_id(), "system", f"Interviewer's latest words (live captions):\n{text}",
                         "test-model", 500)


def test_streaming_and_metrics():
    rec = Recorder()
    eng = AnswerEngine(lambda: FakeBackend(delay_s=0.001, first_delay_s=0.01), rec.callbacks())
    try:
        eng.submit(_req(eng))
        assert rec.done.wait(5)
        kinds = [e[0] for e in rec.events]
        assert kinds[0] == "start" and "first" in kinds and kinds[-1] == "done"
        assert kinds.index("first") < kinds.index("delta") + 1
        full = rec.events[-1][2]
        assert "What is CQRS?" in full
        assert full == "".join(e[2] for e in rec.events if e[0] == "delta")
    finally:
        eng.shutdown()


def test_new_request_cancels_obsolete_one():
    rec = Recorder()
    eng = AnswerEngine(lambda: FakeBackend(delay_s=0.02, first_delay_s=0.05), rec.callbacks())
    try:
        first = _req(eng, "first question")
        eng.submit(first)
        time.sleep(0.15)  # first request is streaming
        second = _req(eng, "second question")
        eng.submit(second)
        assert rec.done.wait(10)
        done = [e for e in rec.events if e[0] == "done"]
        assert len(done) == 1 and done[0][1] == second.request_id
        assert "second question" in done[0][2]
        # no deltas from the first request after the second one started
        idx_start2 = rec.events.index(("start", second.request_id))
        assert not any(e[0] == "delta" and e[1] == first.request_id for e in rec.events[idx_start2:])
    finally:
        eng.shutdown()


def test_cancel_stops_generation():
    rec = Recorder()
    eng = AnswerEngine(lambda: FakeBackend(delay_s=0.02), rec.callbacks())
    try:
        eng.submit(_req(eng))
        time.sleep(0.3)
        eng.cancel()
        n = len(rec.events)
        time.sleep(0.4)
        assert len(rec.events) == n
        assert not any(e[0] == "done" for e in rec.events)
    finally:
        eng.shutdown()


def test_backend_error_reported():
    rec = Recorder()
    eng = AnswerEngine(lambda: FakeBackend(first_delay_s=0.01, fail_with=RuntimeError("boom")), rec.callbacks())
    try:
        eng.submit(_req(eng))
        assert rec.done.wait(5)
        assert rec.events[-1][0] == "error" and "boom" in rec.events[-1][2]
    finally:
        eng.shutdown()


def test_missing_api_key_reported():
    from app.ai.openai_client import OpenAIBackend

    def factory():
        return OpenAIBackend("")
    rec = Recorder()
    eng = AnswerEngine(factory, rec.callbacks())
    try:
        eng.submit(_req(eng))
        assert rec.done.wait(5)
        assert rec.events[-1][0] == "error" and "API key" in rec.events[-1][2]
    finally:
        eng.shutdown()


def _resp(status):
    return httpx.Response(status, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))


@pytest.mark.parametrize("exc,needle", [
    (lambda: openai.AuthenticationError("bad", response=_resp(401), body=None), "API key"),
    (lambda: openai.NotFoundError("nf", response=_resp(404), body=None), "not available"),
    (lambda: openai.RateLimitError("You exceeded your current quota", response=_resp(429), body=None), "quota"),
    (lambda: openai.RateLimitError("slow down", response=_resp(429), body=None), "Rate limited"),
    (lambda: openai.APITimeoutError(request=httpx.Request("POST", "https://x")), "timed out"),
    (lambda: openai.APIConnectionError(request=httpx.Request("POST", "https://x")), "network"),
])
def test_error_mapping(exc, needle):
    try:
        e = exc()
    except TypeError as te:  # SDK constructor signature differs
        pytest.skip(f"SDK exception signature changed: {te}")
    assert needle.lower() in describe_error(e, "gpt-x").lower()


def test_openai_backend_streams_with_mock_transport():
    """Exercise the real OpenAIBackend against a mocked HTTP server (SSE)."""
    from app.ai.openai_client import OpenAIBackend

    chunks = ["**Key", " term**", "\n\nAnswer."]
    sse = "".join(
        'data: {"id":"c","object":"chat.completion.chunk","created":1,"model":"m","choices":'
        '[{"index":0,"delta":{"content":%s},"finish_reason":null}]}\n\n' % __import__("json").dumps(c)
        for c in chunks) + "data: [DONE]\n\n"
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = request.content.decode()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode())

    backend = OpenAIBackend("sk-test-123456789", "https://api.example.test/v1")
    try:
        transport = httpx.MockTransport(handler)
        backend._client = backend._client.with_options(http_client=httpx.AsyncClient(transport=transport))
    except Exception as exc:  # pragma: no cover - depends on SDK internals
        pytest.skip(f"cannot inject mock transport: {exc}")

    async def run():
        out = []
        async for t in backend.stream(AnswerRequest(1, "sys", "user", "gpt-test", 300, "low")):
            out.append(t)
        await backend.aclose()
        return out

    assert asyncio.run(run()) == chunks
    assert '"stream": true' in seen["body"].replace(" ", "").replace('"stream":true', '"stream": true')
    assert "reasoning_effort" in seen["body"]
