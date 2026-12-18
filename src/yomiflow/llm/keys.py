"""API key sources, log redaction and child-process env scrubbing (ADR-0010).

Order: the process environment, then a provider's ``api_key_cmd`` (a password manager or OS
keyring printing the key on stdout), then the app's secret store (``secrets/``, entry named
after ``api_key_env``; the caller picks the backend with :func:`set_secret_store`), then
``.env`` files. Keys never come from config files or
command-line arguments (``/proc/<pid>/cmdline`` is world-readable). Values read from ``.env`` stay
in a private dict instead of ``os.environ`` so child processes do not inherit them.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import stat
import subprocess
import threading
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from yomiflow.errors import coded
from yomiflow.llm.errors import MissingAPIKeyError
from yomiflow.secrets.store import SecretStore, SecretStoreError

logger = logging.getLogger(__name__)

KEY_CMD_TIMEOUT_S = 30
_MIN_SECRET_LEN = 8  # shorter values would redact ordinary words from logs
# Env names that look like credentials; scrubbed from child processes and never echoed.
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL", re.I)

_lock = threading.RLock()
_dotenv: dict[str, str] = {}
_dotenv_loaded = False
_known: set[str] = set()
# api_key_cmd output per command, so a password manager prompts once per process, not per runner.
_cmd_cache: dict[tuple[str, ...], str] = {}
# None until the user (CLI/GUI) has chosen a backend; never picked here, so no silent fallback.
_store: SecretStore | None = None


def set_secret_store(store: SecretStore | None) -> None:
    global _store
    with _lock:
        _store = store


def secret_store() -> SecretStore | None:
    with _lock:
        return _store


def _from_store(env_var: str | None) -> tuple[str, str]:
    """``(value, error)`` from the secret store; read outside the lock (a keyring may prompt)."""
    store = secret_store()
    if store is None or not env_var:
        return "", ""
    try:
        return (store.get(env_var) or "").strip(), ""
    except SecretStoreError as err:
        return "", f"{store.backend}: {err}"


def default_dotenv_paths() -> list[Path]:
    """``./.env`` first (project-local), then the per-user one under the config dir."""
    from yomiflow.config import config_dir  # local import: config imports llm.profiles

    return [Path.cwd() / ".env", config_dir() / ".env"]


def parse_dotenv(text: str) -> dict[str, str]:
    """``KEY=value`` lines; ``export`` prefix, comments and single/double quotes are accepted.

    No variable expansion and no multi-line values: keys are single tokens, and expansion
    would let one file read other secrets from the environment.
    """
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = re.sub(r"^export\s+", "", name.strip())
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue
        value = value.strip()
        if value[:1] in {'"', "'"} and value.find(value[0], 1) > 0:
            value = value[
                1 : value.find(value[0], 1)
            ]  # anything after the closing quote is a comment
        else:
            value = re.split(r"\s#", value, maxsplit=1)[0].rstrip()
        out[name] = value
    return out


def _shared(path: Path) -> bool:
    if os.name != "posix":
        return False
    try:
        return bool(path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    except OSError:
        return False


def load_dotenv(paths: Iterable[Path] | None = None) -> None:
    """Read ``.env`` files once; earlier paths win. Missing files are fine."""
    global _dotenv_loaded
    warnings: list[str] = []
    with _lock:
        if _dotenv_loaded and paths is None:
            return
        merged: dict[str, str] = {}
        for path in reversed(list(paths if paths is not None else default_dotenv_paths())):
            try:
                # utf-8-sig: Notepad's BOM would otherwise hide the first key's name.
                text = path.read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                continue
            except OSError as exc:
                warnings.append(f"không đọc được {path}: {exc.strerror}")
                continue
            if _shared(path):
                warnings.append(
                    f"{path} để người dùng khác đọc được; hãy chạy: chmod 600 "
                    f"{shlex.quote(str(path))}"
                )
            merged.update(parse_dotenv(text))
        _dotenv.clear()
        _dotenv.update(merged)
        _dotenv_loaded = True
    # Logged outside the lock: the redacting log filter takes the same lock.
    for message in warnings:
        logger.warning("%s", message)


def reset_for_tests() -> None:
    global _dotenv_loaded, _store
    with _lock:
        _dotenv.clear()
        _dotenv_loaded = False
        _store = None
        _known.clear()
        _cmd_cache.clear()


def register_secret(value: str) -> None:
    if len(value) >= _MIN_SECRET_LEN:
        with _lock:
            _known.add(value)


def redact(text: str) -> str:
    with _lock:
        known = sorted(_known, key=len, reverse=True)
    for secret in known:
        if secret in text:
            text = text.replace(secret, "***")
    return text


def split_cmd(cmd: str, *, windows: bool | None = None) -> list[str]:
    """``api_key_cmd`` as argv. On Windows a backslash separates path parts rather than escaping,
    so the line is split without POSIX escapes and only the quotes around a word are dropped."""
    if not (os.name == "nt" if windows is None else windows):
        return shlex.split(cmd)
    words = shlex.split(cmd, posix=False)
    return [w[1:-1] if len(w) >= 2 and w[0] == w[-1] and w[0] in "\"'" else w for w in words]


def _run_key_cmd(cmd: str | Sequence[str], who: str) -> str:
    argv = split_cmd(cmd) if isinstance(cmd, str) else list(cmd)
    if not argv:
        raise coded(
            MissingAPIKeyError(f"api_key_cmd của {who} đang trống"), "api_key_cmd_empty", who=who
        )
    with _lock:
        cached = _cmd_cache.get(tuple(argv))
    if cached:
        return cached
    try:
        # No shell: the command line is data from the config file, not a script.
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=KEY_CMD_TIMEOUT_S,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        kind = type(exc).__name__
        raise coded(
            MissingAPIKeyError(f"không chạy được api_key_cmd của {who} ({kind})"),
            "api_key_cmd_not_run",
            who=who,
            reason=kind,
        ) from None
    if done.returncode != 0:
        # stderr is not echoed: some tools print hints that include the secret's path or value.
        raise coded(
            MissingAPIKeyError(f"api_key_cmd của {who} bị lỗi (mã thoát {done.returncode})"),
            "api_key_cmd_failed",
            who=who,
            exit=done.returncode,
        )
    key = done.stdout.strip().splitlines()[0].strip() if done.stdout.strip() else ""
    if not key:
        raise coded(
            MissingAPIKeyError(f"api_key_cmd của {who} không in ra gì"),
            "api_key_cmd_no_output",
            who=who,
        )
    with _lock:
        _cmd_cache[tuple(argv)] = key
    return key


def key_source(env_var: str | None, cmd: str | Sequence[str] | None) -> str:
    """Where a key would come from, without running commands or revealing it."""
    if env_var and os.environ.get(env_var, "").strip():
        return f"env {env_var}"
    if cmd:
        return "api_key_cmd"
    value, error = _from_store(env_var)
    store = secret_store()
    if store is not None and value:
        return f"{store.backend} {env_var}"
    # Same fallthrough as resolve_key: an unreadable store still lets a .env key work.
    note = f" ({store.backend} unavailable)" if store is not None and error else ""
    load_dotenv()
    if env_var and _dotenv.get(env_var, "").strip():
        return f".env {env_var}{note}"
    return f"{store.backend} unavailable" if store is not None and error else "missing"


def resolve_key(env_var: str | None, cmd: str | Sequence[str] | None = None, *, who: str) -> str:
    """The key for ``who``; raises :class:`MissingAPIKeyError` naming sources, never values."""
    key = os.environ.get(env_var, "").strip() if env_var else ""
    if not key and cmd:
        key = _run_key_cmd(cmd, who)
    store_error = ""
    if not key:
        key, store_error = _from_store(env_var)
    if not key and env_var:
        load_dotenv()
        key = _dotenv.get(env_var, "").strip()
        if key and store_error:
            logger.warning("không đọc được kho bí mật (%s); dùng %s từ .env", store_error, env_var)
    if not key:
        raise _missing_key(who, env_var, cmd_set=bool(cmd), store_error=store_error)
    register_secret(key)
    return key


def _missing_key(
    who: str, env_var: str | None, *, cmd_set: bool, store_error: str
) -> MissingAPIKeyError:
    """Where the key can come from, in Vietnamese for the CLI; the app says it by code."""
    if env_var:
        message = f"chưa có khóa API cho {who}: đặt {env_var} (biến môi trường hoặc tệp .env)"
        message += "" if cmd_set else " hoặc api_key_cmd trong config.toml"
        message += f"; hoặc chạy `yomiflow secrets set {env_var}`"
    else:
        message = f"chưa có khóa API cho {who}: chưa có nguồn khóa nào"
        message += "" if cmd_set else "; đặt api_key_cmd trong config.toml"
    if store_error:
        message += f"; không đọc được kho bí mật ({store_error})"
    err = MissingAPIKeyError(message)
    if env_var:
        return coded(err, "api_key_missing", who=who, env=env_var)
    return coded(err, "api_key_no_source", who=who)


class RedactingFilter(logging.Filter):
    """Replaces loaded keys with ``***`` in every record, args and tracebacks included."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format string must not hide the log line
            return True
        clean = redact(message)
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if clean != message:
            record.msg, record.args = clean, None
        return True


def install_log_redaction(*loggers: logging.Logger) -> None:
    """Attach the filter to every handler of ``loggers`` (root by default).

    Loggers that do not propagate (uvicorn's) keep their own handlers and must be listed.
    """
    for target in loggers or (logging.getLogger(),):
        for handler in target.handlers:
            if not any(isinstance(f, RedactingFilter) for f in handler.filters):
                handler.addFilter(RedactingFilter())


def scrubbed_env(
    base: Mapping[str, str] | None = None, extra_names: Iterable[str] = ()
) -> dict[str, str]:
    """The environment minus anything that may be a credential, for child processes.

    Drops credential-looking names, the providers' declared ``api_key_env`` names, and any
    variable whose value is a key we loaded (custom names like ``MY_LLM`` included).
    """
    env = os.environ if base is None else base
    drop = set(extra_names)
    with _lock:
        known = set(_known)
    return {
        k: v
        for k, v in env.items()
        if k not in drop and not _SECRET_NAME.search(k) and v.strip() not in known
    }
