"""Streaming answer generation on a dedicated asyncio thread.

* One AsyncOpenAI client, reused (keeps the HTTPS connection warm).
* Each request gets an id; a new request cancels the previous one and any
  late chunks from superseded requests are dropped.
* Errors are mapped to short, actionable messages.
* Question/answer text is never logged — only ids, lengths and timings.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable, Protocol

log = logging.getLogger(__name__)


@dataclass
class AnswerRequest:
    request_id: int
    system_prompt: str
    user_prompt: str
    model: str
    max_output_tokens: int
    reasoning_effort: str = ""
    pressed_at: float = field(default_factory=time.perf_counter)  # hotkey time, for latency metrics


@dataclass
class AnswerCallbacks:
    on_started: Callable[[int], None]
    on_delta: Callable[[int, str], None]
    on_first_token: Callable[[int, float], None]          # ms since hotkey
    on_done: Callable[[int, float, str], None]            # total ms, full text
    on_error: Callable[[int, str], None]
    on_submitted: Callable[[int, float], None] = lambda rid, ms: None  # ms hotkey -> request sent


class AnswerBackend(Protocol):
    def stream(self, req: AnswerRequest) -> AsyncIterator[str]: ...
    async def check(self, model: str) -> str: ...
    async def aclose(self) -> None: ...


def describe_error(exc: BaseException, model: str = "") -> str:
    try:
        import openai
    except Exception:  # pragma: no cover
        return f"{type(exc).__name__}: {exc}"
    if isinstance(exc, openai.AuthenticationError):
        return "OpenAI rejected the API key (401). Check the key in Settings."
    if isinstance(exc, openai.PermissionDeniedError):
        return f"This API key has no access to model '{model}' (403)."
    if isinstance(exc, openai.NotFoundError):
        return f"Model '{model}' is not available for this API key. Pick another model in Settings."
    if isinstance(exc, openai.RateLimitError):
        msg = str(exc)
        if "quota" in msg.lower():
            return "OpenAI quota exceeded — check billing for this API key."
        return "Rate limited by OpenAI — wait a moment and press Ctrl+Enter again."
    if isinstance(exc, openai.APITimeoutError):
        return "OpenAI request timed out. Check the network and try again."
    if isinstance(exc, openai.APIConnectionError):
        return "Cannot reach OpenAI (network/connection error)."
    if isinstance(exc, openai.BadRequestError):
        detail = getattr(exc, "message", "") or str(exc)
        return f"OpenAI rejected the request for model '{model}': {detail[:200]}"
    if isinstance(exc, openai.APIStatusError):
        return f"OpenAI error {getattr(exc, 'status_code', '')}: {str(exc)[:200]}"
    return f"{type(exc).__name__}: {str(exc)[:200]}"


class OpenAIBackend:
    def __init__(self, api_key: str, base_url: str = "", timeout_s: float = 45.0):
        from openai import AsyncOpenAI
        if not api_key:
            raise ValueError("OpenAI API key is not set. Add it in Settings or OPENAI_API_KEY in .env.")
        kwargs = {"api_key": api_key, "timeout": timeout_s, "max_retries": 1}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = AsyncOpenAI(**kwargs)

    async def stream(self, req: AnswerRequest) -> AsyncIterator[str]:
        params = dict(
            model=req.model,
            messages=[{"role": "system", "content": req.system_prompt},
                      {"role": "user", "content": req.user_prompt}],
            stream=True,
            max_completion_tokens=req.max_output_tokens,
        )
        if req.reasoning_effort:
            params["reasoning_effort"] = req.reasoning_effort
        stream = await self._client.chat.completions.create(**params)
        try:
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                text = getattr(delta, "content", None)
                if text:
                    yield text
        finally:
            close = getattr(stream, "close", None)
            if close:
                try:
                    await close()
                except Exception:
                    pass

    async def check(self, model: str) -> str:
        """Validates the key and model and warms up the connection."""
        m = await self._client.models.retrieve(model)
        return getattr(m, "id", model)

    async def aclose(self) -> None:
        try:
            await self._client.close()
        except Exception:
            pass


class FakeBackend:
    """Offline backend for test mode and unit tests."""

    def __init__(self, delay_s: float = 0.03, first_delay_s: float = 0.2, fail_with: Exception | None = None):
        self.delay = delay_s
        self.first_delay = first_delay_s
        self.fail_with = fail_with
        self.calls: list[AnswerRequest] = []

    async def stream(self, req: AnswerRequest) -> AsyncIterator[str]:
        self.calls.append(req)
        await asyncio.sleep(self.first_delay)
        if self.fail_with:
            raise self.fail_with
        q = req.user_prompt.rsplit("live captions):\n", 1)[-1].split("\n\nWrite the answer")[0]
        text = ("**Simulated answer (test mode)**\n\nThis is a simulated answer so you can test the "
                "window without an API key.\n\nThe captured question was: " + q.strip() +
                "\n\n**Technical depth**\n- Streaming works token by token.\n- Ctrl+Enter again supersedes "
                "this answer.\n- Ctrl+Shift+R regenerates it.")
        for word in text.split(" "):
            yield word + " "
            await asyncio.sleep(self.delay)

    async def check(self, model: str) -> str:
        return model

    async def aclose(self) -> None:
        pass


class AnswerEngine:
    """Runs answer generation on its own event-loop thread."""

    def __init__(self, backend_factory: Callable[[], AnswerBackend], callbacks: AnswerCallbacks):
        self._backend_factory = backend_factory
        self._backend: AnswerBackend | None = None
        self._cb = callbacks
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="AnswerEngine", daemon=True)
        self._task: asyncio.Task | None = None
        self._current_id = 0
        self._id_lock = threading.Lock()
        self._thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    # ---------------------------------------------------------------- API
    def next_request_id(self) -> int:
        with self._id_lock:
            self._current_id += 1
            return self._current_id

    @property
    def current_id(self) -> int:
        return self._current_id

    def submit(self, req: AnswerRequest) -> None:
        """Start generating; supersedes (cancels) any running request."""
        asyncio.run_coroutine_threadsafe(self._start(req), self._loop)

    def cancel(self) -> None:
        with self._id_lock:
            self._current_id += 1  # invalidate any in-flight request
        asyncio.run_coroutine_threadsafe(self._cancel_current(), self._loop)

    def reset_backend(self) -> None:
        """Recreate the client on next request (e.g. API key or base URL changed)."""
        async def _reset():
            if self._backend is not None:
                await self._backend.aclose()
            self._backend = None
        asyncio.run_coroutine_threadsafe(_reset(), self._loop)

    def check(self, model: str, on_result: Callable[[bool, str], None],
              backend_factory: Callable[[], AnswerBackend] | None = None) -> None:
        """Validate key + model (also warms the connection). A temporary backend
        can be supplied to test an API key that has not been saved yet."""
        async def _check():
            temp = None
            try:
                if backend_factory is not None:
                    temp = backend_factory()
                backend = temp or self._get_backend()
                mid = await backend.check(model)
                on_result(True, f"Connected. Model '{mid}' is available.")
            except Exception as exc:
                on_result(False, describe_error(exc, model))
            finally:
                if temp is not None:
                    await temp.aclose()
        asyncio.run_coroutine_threadsafe(_check(), self._loop)

    def shutdown(self, timeout: float = 3.0) -> None:
        async def _shutdown():
            await self._cancel_current()
            if self._backend is not None:
                await self._backend.aclose()
        try:
            fut = asyncio.run_coroutine_threadsafe(_shutdown(), self._loop)
            fut.result(timeout)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout)

    # ---------------------------------------------------------- internals
    def _get_backend(self) -> AnswerBackend:
        if self._backend is None:
            self._backend = self._backend_factory()
        return self._backend

    async def _cancel_current(self) -> None:
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _start(self, req: AnswerRequest) -> None:
        await self._cancel_current()
        if req.request_id != self._current_id:
            return  # superseded before it started
        self._task = asyncio.create_task(self._generate(req))

    async def _generate(self, req: AnswerRequest) -> None:
        rid = req.request_id
        parts: list[str] = []
        first = True
        try:
            backend = self._get_backend()
            self._cb.on_started(rid)
            self._cb.on_submitted(rid, (time.perf_counter() - req.pressed_at) * 1000)
            log.info("Request %d sent (model=%s, prompt chars=%d)", rid, req.model, len(req.user_prompt))
            async for text in backend.stream(req):
                if rid != self._current_id:
                    return  # superseded; stop consuming
                if first:
                    first = False
                    ms = (time.perf_counter() - req.pressed_at) * 1000
                    self._cb.on_first_token(rid, ms)
                    log.info("Request %d first text after %.0f ms", rid, ms)
                parts.append(text)
                self._cb.on_delta(rid, text)
            if rid == self._current_id:
                total = (time.perf_counter() - req.pressed_at) * 1000
                full = "".join(parts)
                log.info("Request %d done in %.0f ms (%d chars)", rid, total, len(full))
                if not full.strip():
                    self._cb.on_error(rid, f"Model '{req.model}' returned no text. "
                                           "For reasoning models raise max output tokens or lower reasoning effort.")
                else:
                    self._cb.on_done(rid, total, full)
        except asyncio.CancelledError:
            log.info("Request %d cancelled", rid)
            raise
        except Exception as exc:
            msg = describe_error(exc, req.model)
            log.warning("Request %d failed: %s", rid, msg)
            if rid == self._current_id:
                self._cb.on_error(rid, msg)
