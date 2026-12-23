"""Sign in with ChatGPT (ADR-0009)."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from yomiflow.shared.errors import code_of
from yomiflow.usecases.services.secret_store import _open_store, secrets_dir

SIGN_IN_PORT: int | None = None  # None: siwc's fixed port for the first registration
HOST_ID_FILE = "chatgpt-host.json"
SIGN_IN_URL_WAIT_S = 15.0


def _open_browser(url: str) -> None:
    """Best effort: the page also shows the link in case no browser opens. Through the opener,
    whose child gets the system libraries: webbrowser in a frozen sidecar opened nothing."""
    from yomiflow.infra.system import opener

    with contextlib.suppress(OSError, ValueError):  # no opener; not an https link
        opener.open_link(url)


class ChatGptSignIn(BaseModel):
    """The app's one sign-in at a time, polled by the Settings page."""

    state: Literal["idle", "waiting", "done", "failed"] = "idle"
    url: str = ""
    detail: str = ""
    code: str = ""
    params: dict[str, str | int | float] = Field(default_factory=dict)


_sign_in_lock = threading.Lock()
_sign_in = ChatGptSignIn()
_sign_in_run = 0  # bumped per start/sign-out so a stale login thread cannot overwrite state


def chatgpt_login(
    open_browser: Callable[[str], object], keep: Callable[[], bool] | None = None
) -> None:
    """One blocking sign-in (`yomiflow chatgpt login`, and the app's background thread)."""
    from yomiflow.infra.llm import siwc

    siwc.sign_in(
        siwc.endpoints(),
        _open_store(),
        secrets_dir() / HOST_ID_FILE,
        open_browser=open_browser,
        port=SIGN_IN_PORT,
        keep=keep,
    )


def _set_sign_in(run: int, **changes: Any) -> None:
    global _sign_in
    with _sign_in_lock:
        if run == _sign_in_run:
            _sign_in = _sign_in.model_copy(update=changes)


def chatgpt_sign_in_state() -> ChatGptSignIn:
    with _sign_in_lock:
        return _sign_in.model_copy()


def start_chatgpt_sign_in() -> ChatGptSignIn:
    """Start the browser sign-in in the background; returns once the link is known."""
    global _sign_in, _sign_in_run
    _open_store()  # a closed store fails here, as a 409, not later in the thread
    with _sign_in_lock:
        if _sign_in.state == "waiting":
            return _sign_in.model_copy()
        _sign_in_run += 1
        run = _sign_in_run
        _sign_in = ChatGptSignIn(state="waiting")
    linked = threading.Event()

    def opened(url: str) -> None:
        _set_sign_in(run, url=url)
        linked.set()
        _open_browser(url)

    def work() -> None:
        try:
            # A sign-out (or a newer start) meanwhile: the late browser reply is not saved.
            chatgpt_login(opened, keep=lambda: _sign_in_run == run)
        except Exception as exc:  # any failure is shown on the page, by code
            code, params = code_of(exc) or ("", {})
            _set_sign_in(run, state="failed", detail=str(exc)[:300], code=code, params=params)
        else:
            _set_sign_in(run, state="done")
        finally:
            linked.set()

    threading.Thread(target=work, name="chatgpt-sign-in", daemon=True).start()
    linked.wait(SIGN_IN_URL_WAIT_S)
    return chatgpt_sign_in_state()


def chatgpt_sign_out() -> ChatGptSignIn:
    """Forget the saved tokens (the account stays signed in at OpenAI's side)."""
    from yomiflow.infra.llm import siwc

    global _sign_in, _sign_in_run
    store = _open_store()
    # One step for a login thread's `keep()` (asked under the same lock): no tokens saved
    # between the delete and the bump.
    with siwc._STORE_LOCK:
        siwc.forget_tokens(store)
        with _sign_in_lock:
            _sign_in_run += 1
            _sign_in = ChatGptSignIn()
            return _sign_in.model_copy()
