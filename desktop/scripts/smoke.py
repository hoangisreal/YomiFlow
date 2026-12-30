"""Smoke test of the built desktop app (run on every OS in CI).

1. Normal run: the page fetches /api/v1/health through CSP+CORS with the token (and checks a
   wrong token gets 401), reports SMOKE OK, the app quits, and the sidecar must be gone.
2. Crash run: the shell is killed hard (SIGKILL / TerminateProcess); the sidecar must notice
   stdin EOF and exit on its own — no orphan server holding the port.
3. macOS only: Cmd+Q while the page holds unsaved words must ask, not quit. The page has none to
   show here, so the second Cmd+Q quits, as it does when a page hangs.

Usage: python desktop/scripts/smoke.py <path-to-app-binary>
"""

import os
import subprocess
import sys
import time

DEADLINE_S = 120
ORPHAN_WAIT_S = 15


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); on Linux treat state Z as dead.
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError:
        return True  # macOS: no /proc, kill(0) succeeded


def wait_gone(pid: int) -> bool:
    end = time.monotonic() + ORPHAN_WAIT_S
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.2)
    return False


def run(app: str, mode: str) -> tuple[subprocess.Popen[str], int, str]:
    env = {**os.environ, "YOMIFLOW_SMOKE": mode}
    proc = subprocess.Popen([app], stdout=subprocess.PIPE, text=True, env=env)
    assert proc.stdout is not None
    pid, verdict = 0, ""
    end = time.monotonic() + DEADLINE_S
    while time.monotonic() < end:
        line = proc.stdout.readline()
        if not line:
            break
        print(f"  app: {line.rstrip()}")
        if line.startswith("SIDECAR_PID "):
            pid = int(line.split()[1])
        if line.startswith("SMOKE "):
            verdict = line.strip()
            break
    return proc, pid, verdict


def press_cmd_q(pid: int) -> None:
    script = f"""tell application "System Events"
        set frontmost of (first process whose unix id is {pid}) to true
        delay 1
        keystroke "q" using command down
    end tell"""
    subprocess.run(["osascript", "-e", script], check=True, timeout=30)


def check_cmd_q(app: str) -> list[str]:
    proc, pid, verdict = run(app, "unsaved")
    try:
        if not verdict.startswith("SMOKE OK"):
            return [f"Cmd+Q run: {verdict or 'no verdict'}"]
        press_cmd_q(proc.pid)
        time.sleep(3)
        if proc.poll() is not None:
            return ["Cmd+Q closed the app without asking about unsaved words"]
        press_cmd_q(proc.pid)
        code = proc.wait(timeout=30)
        print(f"Cmd+Q run: asked, then exit={code}")
        if code != 0 or not wait_gone(pid):
            return [f"Cmd+Q run: exit={code}, sidecar {pid} alive: {alive(pid)}"]
        return []
    except (subprocess.SubprocessError, OSError) as exc:
        return [f"Cmd+Q run: {exc}"]
    finally:
        proc.kill()


def main() -> int:
    app = sys.argv[1]
    failures = []

    proc, pid, verdict = run(app, "1")
    code = proc.wait(timeout=30)
    print(f"normal run: {verdict!r} exit={code} sidecar_pid={pid}")
    if not verdict.startswith("SMOKE OK") or code != 0:
        failures.append(f"normal run: {verdict or 'no verdict'} exit={code}")
    if pid and not wait_gone(pid):
        failures.append(f"sidecar {pid} still alive after normal quit")

    proc, pid, verdict = run(app, "hold")
    print(f"crash run: {verdict!r} sidecar_pid={pid}; killing shell {proc.pid}")
    proc.kill()
    proc.wait(timeout=30)
    if not verdict.startswith("SMOKE OK"):
        failures.append(f"crash run: {verdict or 'no verdict'}")
    if not pid:
        failures.append("crash run: no SIDECAR_PID line")
    elif not wait_gone(pid):
        failures.append(f"sidecar {pid} orphaned after the shell was killed")

    if sys.platform == "darwin":
        failures += check_cmd_q(app)

    for f in failures:
        print(f"FAIL {f}")
    print("SMOKE PASS" if not failures else "SMOKE FAIL")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
