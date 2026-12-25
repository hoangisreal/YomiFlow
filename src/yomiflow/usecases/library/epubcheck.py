"""Optional run of the epubcheck the user has installed."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from yomiflow.infra.llm.cli import resolve_argv
from yomiflow.infra.llm.errors import FatalProviderError
from yomiflow.infra.llm.keys import scrubbed_env


def _key_env_names(extra_env_names: Iterable[str] | None = None) -> set[str]:
    from yomiflow.infra.llm.profiles import PRESETS

    names = {p.api_key_env for p in PRESETS.values() if p.api_key_env}
    if extra_env_names:
        names.update(n for n in extra_env_names if n)
    return names


# How a report starts when the tool found nothing because it never looked.
NOT_RUN = ("epubcheck skipped", "epubcheck did not run")


def epubcheck_report(path: Path, *, extra_env_names: Iterable[str] | None = None) -> str | None:
    """Optional validation; only reports, never blocks the export."""
    exe = shutil.which("epubcheck")
    if exe is None:
        return None
    env = scrubbed_env(extra_names=_key_env_names(extra_env_names))  # no API keys needed
    try:
        argv = resolve_argv(
            [exe, "--quiet", str(path)],
            env.get("PATH"),
            windows=sys.platform == "win32",
            which=lambda name, **_k: name,
        )
    except (FatalProviderError, ValueError) as exc:
        return f"{NOT_RUN[0]}: {exc}"
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{NOT_RUN[1]}: {exc}"
    said = (done.stdout + done.stderr).strip()[-4000:]
    # Java killed, a broken wrapper: silence is not a clean book.
    if done.returncode and said.upper() in ("", "OK"):
        return f"epubcheck failed without saying why (exit code {done.returncode})"
    return said or "OK"
