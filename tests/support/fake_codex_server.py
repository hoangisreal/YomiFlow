"""A scripted ``codex`` for offline tests of llm/codex_server.py, spoken to over real stdio.

``python fake_codex_server.py <behaviour> <log file> [codex arguments]``. It answers
``mcp list`` and ``app-server`` and appends every message it gets to the log file, one JSON
object per line. No network, no model.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

ERRORS = {
    "quota": {"message": "You've hit your usage limit.", "codexErrorInfo": "usageLimitExceeded"},
    "busy": {
        "message": "stream closed",
        "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": 502}},
    },
    "too-long": {"message": "too long", "codexErrorInfo": "contextWindowExceeded"},
    "logged-out": {"message": "Not logged in", "codexErrorInfo": "other"},
}


def _say(message: dict[str, Any]) -> None:
    print(json.dumps(message), flush=True)


def _note(log: Path, entry: dict[str, Any]) -> None:
    with log.open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry) + "\n")


def _turn(behaviour: str, number: int, params: dict[str, Any], total: dict[str, int]) -> None:
    thread, turn = params["threadId"], f"turn-{number}"
    _say({"id": number, "result": {"turn": {"id": turn, "status": "inProgress"}}})
    if behaviour == "dies":
        print("panicked: out of memory", file=sys.stderr, flush=True)
        sys.exit(1)
    if behaviour == "silent":
        return
    if behaviour in ERRORS:
        failed = {"id": turn, "status": "failed", "error": ERRORS[behaviour]}
        _say({"method": "turn/completed", "params": {"threadId": thread, "turn": failed}})
        return
    # Codex may ask its client something first; the turn goes on once it is answered.
    _say({"id": 9000 + number, "method": "item/commandExecution/requestApproval", "params": {}})
    text = f"answer to {params['input'][0]['text'].splitlines()[0]}"
    total["inputTokens"] += 100
    total["cachedInputTokens"] += 80
    total["outputTokens"] += 7
    usage = {"total": dict(total), "last": {}}
    where = {"threadId": thread, "turnId": turn}
    _say({"method": "item/completed", "params": {**where, "item": {"type": "reasoning"}}})
    item = {"type": "agentMessage", "text": text}
    _say({"method": "item/completed", "params": {**where, "item": item}})
    _say({"method": "thread/tokenUsage/updated", "params": {**where, "tokenUsage": usage}})
    done = {"id": turn, "status": "completed"}
    _say({"method": "turn/completed", "params": {"threadId": thread, "turn": done}})


def main() -> int:
    behaviour, log, args = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
    if args[:2] == ["mcp", "list"]:
        print(json.dumps([{"name": "notes"}]))
        return 0
    _note(log, {"start": args})
    if behaviour == "too-old":
        print("error: unrecognized subcommand 'app-server'", file=sys.stderr)
        return 2
    if behaviour == "renamed" and "features.goals=false" in args:
        print(
            "Error: unknown configuration field `features.goals` for -c/--config.", file=sys.stderr
        )
        return 1
    totals: dict[str, dict[str, int]] = {}
    for line in sys.stdin:
        message = json.loads(line)
        _note(log, message)
        number, method = message.get("id"), message.get("method")
        if number is None or method is None:
            continue
        params = message["params"]
        if method == "thread/start":
            thread = f"thread-{len(totals) + 1}"
            totals[thread] = {"inputTokens": 0, "cachedInputTokens": 0, "outputTokens": 0}
            _say({"id": number, "result": {"thread": {"id": thread}}})
            if behaviour == "deaf":  # never reads its input again
                time.sleep(60)
        elif method == "thread/inject_items" and behaviour == "no-inject":
            _say({"id": number, "error": {"code": -32601, "message": "Method not found"}})
        elif method == "turn/start":
            if behaviour == "slow":
                time.sleep(0.2)
            _turn(behaviour, number, params, totals[params["threadId"]])
        else:
            _say({"id": number, "result": {}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
