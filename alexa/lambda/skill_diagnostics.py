"""One content-free summary per ASK invocation, shared by both skill hosts."""
from contextvars import ContextVar
from functools import wraps
from threading import Lock
import time


_turn = ContextVar("notification_turn", default=None)
_verification_lock = Lock()
_next_warning = 0


def mark(**labels):
    """Only pass fixed code labels, never request, response or exception data."""
    turn = _turn.get()
    if turn is not None:
        turn.update(labels)


def _write(line):
    # The app deliberately disables general SDK/HTTP logging. Keep it that way.
    try:
        print("notification_skill " + line, flush=True)
    except (OSError, ValueError):
        pass  # A closed log stream must not lose an answer.


def verification_failed():
    # Unauthenticated traffic must not be able to flood the app log.
    global _next_warning
    with _verification_lock:
        now = time.monotonic()
        if now < _next_warning:
            return
        _next_warning = now + 60
    _write("result=verification_failed")


def trace(handler):
    @wraps(handler)
    def invoke(event, context):
        started = time.monotonic()
        turn = dict(turn="unknown", number="none", action="none", ha="none", result="sdk_error")
        token = _turn.set(turn)
        try:
            envelope = handler(event, context)
            response = envelope.get("response") or {}
            ending = response.get("shouldEndSession")
            turn["session"] = {True: "close", False: "open"}.get(ending, "unspecified")
            if turn["result"] == "sdk_error":
                turn["result"] = "response_ready"
            return envelope
        finally:
            _turn.reset(token)
            elapsed = int((time.monotonic() - started) * 1000)
            _write(" ".join(f"{key}={value}" for key, value in turn.items()) + f" ms={elapsed}")

    return invoke
