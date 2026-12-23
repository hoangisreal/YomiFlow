"""Vendor CLIs installed by npm are .cmd shims on Windows.

CreateProcess does not search PATHEXT, so `agy` must be resolved to `agy.cmd` first; and a
.cmd runs through cmd.exe, which re-parses arguments (BatBadBut), so unsafe ones are refused.
"""

import pytest

from yomiflow.infra.llm.cli import resolve_argv
from yomiflow.infra.llm.errors import FatalProviderError


def which_cmd(name: str, path: str | None = None) -> str | None:
    return rf"C:\Users\u\AppData\Roaming\npm\{name}.cmd"


def which_none(name: str, path: str | None = None) -> str | None:
    return None


def test_resolves_npm_shim_on_windows() -> None:
    argv = resolve_argv(["agy", "acp"], None, windows=True, which=which_cmd)
    assert argv[0].endswith(r"\npm\agy.cmd")
    assert argv[1:] == ["acp"]


@pytest.mark.parametrize(
    "arg",
    ['model_reasoning_effort="high"', "%PATH%", "a&calc", "x|y", "line\nbreak", "!x!"],
)
def test_refuses_args_cmd_exe_would_reinterpret(arg: str) -> None:
    with pytest.raises(FatalProviderError, match=r"\.cmd"):
        resolve_argv(["codex", "-c", arg], None, windows=True, which=which_cmd)


def test_posix_and_real_exe_are_untouched() -> None:
    odd = ["agy", "--x", 'a"b%c']
    assert resolve_argv(odd, None, windows=False, which=which_cmd)[1:] == odd[1:]

    def which_exe(name: str, path: str | None = None) -> str | None:
        return rf"C:\bin\{name}.exe"

    assert resolve_argv(odd, None, windows=True, which=which_exe)[0] == r"C:\bin\agy.exe"


def test_unresolvable_binary_is_left_for_file_not_found() -> None:
    assert resolve_argv(["agy"], None, windows=True, which=which_none) == ["agy"]
