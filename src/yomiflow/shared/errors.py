"""Stable codes on user-facing errors, so a client can say them in its own language (ADR-0011).

An exception keeps its Vietnamese message for the CLI and as the fallback; :func:`coded` adds a
snake_case code and the values the message names. The API sends them as ``{"detail", "code",
"params"}`` and a failed job stores them in ``outcome_data``; the desktop app looks the code up
under ``errors.<code>`` in ``desktop/app/src/locales/`` (a test keeps both in step).
"""

from __future__ import annotations

type Param = str | int
type Params = dict[str, Param]

_CODE = "yomiflow_error_code"
_PARAMS = "yomiflow_error_params"
# Names a failed job's outcome_data already uses; params must not overwrite them.
RESERVED = frozenset({"detail", "error_code"})


class Cancelled(Exception):
    """The user stopped the run; what was finished is kept.

    Not a kind of failure: no error class of ours is its parent, so a handler that records a
    failed call, chapter or scene never sees it.
    """


def coded[E: BaseException](err: E, code: str, /, **params: Param) -> E:
    """Tag ``err`` with ``code`` and the values its message names; returns it for ``raise``."""
    if clash := RESERVED & params.keys():
        raise ValueError(f"reserved error param names: {sorted(clash)}")
    setattr(err, _CODE, code)
    setattr(err, _PARAMS, params)
    return err


def code_of(err: BaseException) -> tuple[str, Params] | None:
    """The code and params :func:`coded` put on ``err``, or on the error it was raised from."""
    seen: set[int] = set()
    cur: BaseException | None = err
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(cur, _CODE, None)
        if isinstance(code, str):
            params = getattr(cur, _PARAMS, {})
            return code, dict(params)
        cur = cur.__cause__
    return None
