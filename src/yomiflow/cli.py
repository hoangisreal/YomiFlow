"""Command-line entry point: import, prescan, translate, qa, export, serve."""

from __future__ import annotations

import argparse
import contextlib
import enum
import json
import logging
import logging.handlers
import math
import os
import re
import secrets
import sys
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO

from yomiflow import __version__
from yomiflow.awake import keep_awake
from yomiflow.config import MAX_CONCURRENCY, ConfigError, ModelChoice, Settings
from yomiflow.epub.book import EpubError
from yomiflow.formats.errors import FormatError
from yomiflow.llm.errors import LLMError
from yomiflow.llm.keys import install_log_redaction, redact
from yomiflow.llm.profiles import PLAN_KINDS
from yomiflow.secrets.store import SecretStoreError
from yomiflow.store.errors import AlreadyImportedError, StoreError

if TYPE_CHECKING:
    from yomiflow.project import ExportReport
    from yomiflow.store.repo import VolumeRow
    from yomiflow.translate.engine import RunStats


def _volume_number(text: str) -> int:
    """``--volume``: a whole number from 1 to 9999 (argparse says so and exits 2 otherwise)."""
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if not 1 <= n <= 9999:
        raise argparse.ArgumentTypeError(f"must be 1-9999, not {n}")
    return n


class ExitCode(enum.IntEnum):
    """Stable exit codes for scripts and agents (ADR-0012)."""

    OK = 0
    ERROR = 1  # anything else, including a run that left failed segments
    USAGE = 2  # bad arguments or config, or a paid command not confirmed
    NEEDS_REVIEW = 3  # the queue waits for a bible approval
    BUDGET = 4  # the volume budget would be exceeded
    QUOTA = 5  # plan quota used up or no credit left
    AUTH = 6  # missing/rejected key, signed out, secret store locked or broken
    BAD_INPUT = 7  # the input file is not a usable book
    INTERRUPTED = 130


def exit_code_for(exc: BaseException) -> ExitCode:
    from yomiflow.llm.cli import QuotaExhaustedError
    from yomiflow.llm.errors import AccountError, BudgetExceededError, MissingAPIKeyError

    if isinstance(exc, BudgetExceededError):
        return ExitCode.BUDGET
    if isinstance(exc, QuotaExhaustedError) or (
        isinstance(exc, AccountError) and exc.status == 402
    ):
        return ExitCode.QUOTA
    if isinstance(exc, MissingAPIKeyError | AccountError | SecretStoreError):
        return ExitCode.AUTH
    if isinstance(exc, EpubError | FormatError):
        return ExitCode.BAD_INPUT
    if isinstance(exc, ValueError):  # ConfigError, pydantic, refused values: fix the call
        return ExitCode.USAGE
    return ExitCode.ERROR


class _JsonOut:
    """``--json``: stdout carries only JSON Lines; human text goes to stderr meanwhile."""

    def __init__(self) -> None:
        # Progress comes from parallel chapter workers: one locked write per line, or two
        # objects could share a line.
        self._lock = threading.Lock()
        self.reset(enabled=False)

    def reset(self, *, enabled: bool) -> None:
        self.enabled = enabled
        self.stream: TextIO = sys.stdout  # taken before stdout is redirected to stderr
        self.data: Any = None
        self.error: dict[str, str] | None = None

    def emit(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with self._lock:
            self.stream.write(line)
            self.stream.flush()

    def fail(self, kind: str, message: str) -> None:
        self.error = {"type": kind, "message": redact(message)}


_OUT = _JsonOut()


def _result(data: Any) -> None:
    """The ``data`` of the ``--json`` result line (models and dataclasses are dumped)."""
    from pydantic import TypeAdapter

    _OUT.data = TypeAdapter(Any).dump_python(data, mode="json")


# Commands that call a model; off a terminal they need --budget or --yes (ADR-0012).
PAID_COMMANDS = frozenset(
    {
        "prescan",
        "translate",
        "retranslate-scene",
        "retranslate-lines",
        "bible-retranslate",
        "probe",
        "fix-pronouns",
        "refine",
        "run",
        "queue",
    }
)


# Commands that can run for hours: the computer must not sleep under them.
_LONG_COMMANDS = PAID_COMMANDS - {"probe"}


def _spends(settings: Settings, command: str, refine_mode: str | None = None) -> bool:
    """True when a model this command uses costs money or plan quota."""
    route = [
        settings.translate,
        *settings.translate_chain,
        *([settings.fallback] if settings.fallback else []),
    ]
    prescan = [settings.prescan_map, settings.prescan_reduce]
    choices = {
        "prescan": prescan,
        # editor mode uses prescan_reduce, or the translate model when --model is given
        "refine": [settings.translate]
        + ([settings.prescan_reduce] if refine_mode == "editor" else []),
        "run": route + prescan,
        "queue": route + prescan,
    }.get(command, route)
    for choice in choices:
        profile = settings.providers.get(choice.provider)
        if profile is None or profile.kind in PLAN_KINDS:
            return True
        if profile.kind != "echo" and profile.requires_key:
            return True
    return False


def _budget(text: str) -> float:
    """A USD cap: nan compares false to every cost, so it (and inf) would switch the cap off."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite amount of USD ≥ 0, got {text!r}")
    return value


def _concurrency(text: str) -> int:
    value = _at_least_one(text)
    if value > MAX_CONCURRENCY:
        raise argparse.ArgumentTypeError(f"at most {MAX_CONCURRENCY}, got {text!r}")
    return value


def _at_least_one(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yomiflow",
        description="Translate English Light Novel EPUBs into Vietnamese EPUB 3.",
        # "--js" would set --json inside argparse, past the stripping in main().
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"yomiflow {__version__}")
    parser.add_argument("--data-dir", type=Path, help="state/library folder (YOMIFLOW_DATA_DIR)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="use the offline 'echo' provider everywhere (no API key, no cost, no translation)",
    )
    parser.add_argument(
        "--model", help="Phase 2 model as provider:model, e.g. deepseek:deepseek-flash"
    )
    parser.add_argument(
        "--all-models",
        metavar="PROVIDER:MODEL",
        help="one model for every stage (prescan, translate) and no fallback",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help=(
            "config.toml (default: YOMIFLOW_CONFIG, else config.toml in ~/.config/yomiflow on "
            "Linux, %%LOCALAPPDATA%%\\YomiFlow on Windows, "
            "~/Library/Application Support/YomiFlow on macOS)"
        ),
    )
    parser.add_argument("--budget", type=_budget, help="USD cap per volume (default 5)")
    parser.add_argument(
        "--concurrency",
        type=_concurrency,
        help=f"parallel chapters (default 4, at most {MAX_CONCURRENCY})",
    )
    parser.add_argument(
        "--thinking",
        choices=("off", "low", "medium", "high"),
        help="reasoning effort for translate/refine (overrides config.toml [run])",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--json",
        action="store_true",
        help="machine output on stdout: JSON Lines of progress, then one result object "
        "(accepted anywhere on the command line)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="confirm a paid command when not run from a terminal (or pass --budget)",
    )
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("status", help="progress, cost and recent jobs of a volume")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser("inspect", help="show chapters/scenes/segments of a book (no state)")
    p.add_argument("epub", type=Path)
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")

    p = sub.add_parser(
        "import", help="add a book to the library (EPUB, TXT; MOBI/AZW3/DOCX/FB2 via Calibre)"
    )
    p.add_argument("epub", type=Path)
    p.add_argument("--series", required=True)
    p.add_argument("--volume", type=_volume_number, help="1-9999 (default: from the title)")
    p.add_argument("--title")
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")
    p.add_argument(
        "--force", action="store_true", help="import even if this file is already in the series"
    )

    p = sub.add_parser("list", help="list imported volumes")
    p.add_argument("--all", action="store_true", help="also removed and replaced volumes")

    p = sub.add_parser("remove", help="archive a volume (hidden and locked; nothing is deleted)")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser("restore", help="bring back a removed volume")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser("prescan", help="Phase 1: build/update the series bible")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser("bible", help="print the series bible of a volume as JSON")
    p.add_argument("volume_id", type=int)
    p.add_argument("-o", "--output", type=Path, help="write the JSON to a file instead")
    p.add_argument(
        "--review",
        action="store_true",
        help="list address pairs to review (unsure ones first) instead of the JSON",
    )

    p = sub.add_parser("bible-import", help="replace a series bible with a JSON file")
    p.add_argument("volume_id", type=int)
    p.add_argument("file", type=Path)
    p.add_argument(
        "--force",
        action="store_true",
        help="replace it even if the bible changed since the file was exported",
    )

    p = sub.add_parser(
        "queue", help="translate a whole series in order: Phase 1, bible review, Phase 2"
    )
    p.add_argument("series")
    p.add_argument(
        "--auto-approve", action="store_true", help="skip the bible review (unattended runs)"
    )
    p.add_argument(
        "--series-budget",
        type=_budget,
        help="USD cap for the whole series, every run counted (each volume keeps --budget too)",
    )

    p = sub.add_parser("approve", help="mark a volume's bible as reviewed (the queue needs it)")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser(
        "address-style",
        help="address-term convention of the series: modern light novel or classic novel",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument(
        "style", nargs="?", choices=["modern", "classic"], help="omit to show the current one"
    )

    p = sub.add_parser(
        "bible-retranslate",
        help="retranslate every scene where these characters appear (after a notebook change)",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("characters", nargs="+", help="character ids from the notebook")

    p = sub.add_parser(
        "rules",
        help="post-translation replacement rules: list (default), add, rm, apply",
    )
    p.add_argument("volume_id", type=int)
    rules_sub = p.add_subparsers(dest="rules_cmd")
    rp = rules_sub.add_parser("add", help="append a rule (machine text only, never hand edits)")
    rp.add_argument("pattern")
    rp.add_argument("replacement")
    rp.add_argument("--regex", action="store_true", help="pattern is a regular expression")
    rp.add_argument("--case-sensitive", action="store_true")
    rp.add_argument("--global", dest="global_rule", action="store_true", help="every series")
    rp.add_argument("--note", default="")
    rp = rules_sub.add_parser("rm", help="delete a rule")
    rp.add_argument("rule_id", type=int)
    rp = rules_sub.add_parser("preview", help="show what the rules would change (changes nothing)")
    rp = rules_sub.add_parser(
        "apply", help="change existing machine text with --write; without it only previews"
    )
    rp.add_argument("--write", action="store_true", help="really change the text")

    p = sub.add_parser(
        "notebook",
        help="notebook stats and shared term sets: usage (default), lines, termsets, "
        "import, export",
    )
    p.add_argument("volume_id", type=int)
    nb_sub = p.add_subparsers(dest="notebook_cmd")
    np_ = nb_sub.add_parser("lines", help="lines of this volume mentioning one entry")
    np_.add_argument("kind", choices=["character", "term"])
    np_.add_argument("key", help="character id or glossary source")
    np_.add_argument("--limit", type=int, default=50)
    nb_sub.add_parser("termsets", help="list shared CSV term sets in <data>/termsets/")
    np_ = nb_sub.add_parser("import", help="add a set's entries the series lacks (never overwrite)")
    np_.add_argument("name")
    np_ = nb_sub.add_parser("export", help="save the series glossary as a shared set")
    np_.add_argument("name")
    np_.add_argument("--overwrite", action="store_true")

    p = sub.add_parser(
        "style", help="style-note presets: list (default), apply to a series, save, rm"
    )
    p.add_argument("volume_id", type=int)
    st_sub = p.add_subparsers(dest="style_cmd")
    sp = st_sub.add_parser("apply", help="fill the series' style notes from a preset")
    sp.add_argument("name")
    sp.add_argument("--append", action="store_true", help="add after the current notes")
    sp = st_sub.add_parser("save", help="save your own preset (text, or @file)")
    sp.add_argument("name")
    sp.add_argument("text")
    sp = st_sub.add_parser("rm", help="delete one of your presets")
    sp.add_argument("name")

    p = sub.add_parser(
        "probe", help="try a model for real: translate one fixed line (one paid call)"
    )
    # Own dest: sharing the global --model's would let this option's default (None) erase
    # `yomiflow --model X probe`, and the probe would silently try the paid default instead.
    p.add_argument(
        "--model", dest="probe_model", help="provider:model (default: the translate model)"
    )

    p = sub.add_parser("backup", help="copy the database (translations, hand edits, bibles)")
    p.add_argument("-o", "--output", type=Path, help="default: <data dir>/backups/<timestamp>.db")

    p = sub.add_parser("translate", help="Phase 2: translate (or resume) a volume")
    p.add_argument("volume_id", type=int)
    p.add_argument("--chapters", type=int, nargs="*", help="chapter ordinals (default: all)")

    p = sub.add_parser("retranslate-scene", help="redo one scene, replaying earlier turns")
    p.add_argument("scene_id", type=int)

    p = sub.add_parser("estimate", help="estimate cost and time of Phase 1 and the rest of Phase 2")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("volume_id", type=int, nargs="?")
    which.add_argument("--series", help="every active volume of this series, and the total")

    p = sub.add_parser("qa", help="run automatic QA and print the inbox")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser("fix-pronouns", help="redo lines with open pronoun QA warnings")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser(
        "retranslate-lines",
        help="translate chosen lines again in their scene (ids and/or an open QA code)",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("segment_ids", type=int, nargs="*")
    p.add_argument("--issue", help="also every line with this open QA code (echo, english, …)")
    p.add_argument("--note", default="", help="why, sent to the model (default: QA findings)")

    p = sub.add_parser(
        "replace", help="find/replace in the translations (preview; --apply writes them)"
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("find")
    p.add_argument("replacement")
    p.add_argument("--series", action="store_true", help="every volume of the series")
    p.add_argument("--ignore-case", action="store_true")
    p.add_argument("--whole-word", action="store_true")
    p.add_argument("--apply", action="store_true", help="write every valid match")
    p.add_argument("--lock", action="store_true", help="with --apply: lock the lines as hand edits")

    p = sub.add_parser(
        "refine", help="diff-only editorial pass to fix meaning, idioms, pronouns and style"
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("--chapters", type=int, nargs="*", help="chapter ordinals (default: all)")
    p.add_argument("--force", action="store_true", help="re-refine scenes already checkpointed")
    p.add_argument(
        "--mode",
        choices=["session", "editor"],
        default="session",
        help="session: self-review in the cached translation session (cheap, default); "
        "editor: standalone strong editor model (prescan_reduce, ~5x the cost)",
    )

    p = sub.add_parser("export", help="write the Vietnamese EPUB")
    p.add_argument("volume_id", type=int)
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        help="an .epub file, or a folder (created if missing) that gets '<series> - T01 (vi).epub'",
    )
    p.add_argument("--title", help="Vietnamese title for the exported book")

    p = sub.add_parser(
        "reimport", help="re-segment a volume (its source or a fixed EPUB), keeping translations"
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("epub", type=Path, nargs="?", help="fixed book (e.g. Sigil); default: source")
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")
    p.add_argument(
        "--force", action="store_true", help="replace the volume even with a book that differs"
    )

    p = sub.add_parser("run", help="import + prescan + translate + export in one go")
    p.add_argument("epub", type=Path)
    p.add_argument("--series", required=True)
    p.add_argument("--volume", type=_volume_number, help="1-9999 (default: from the title)")
    p.add_argument("-o", "--output", type=Path)
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")

    sub.add_parser(
        "providers", help="list providers, models per stage and where each key would come from"
    )

    p = sub.add_parser(
        "secrets",
        help="choose where API keys/tokens are kept (OS keyring, vault, session) and store keys",
    )
    p.add_argument("action", choices=["status", "setup", "set", "delete"])
    p.add_argument("name", nargs="?", help="secret name for set/delete, e.g. DEEPSEEK_API_KEY")
    p.add_argument(
        "--backend",
        choices=["keyring", "vault", "session"],
        help="setup: default is the OS keyring when it works",
    )

    p = sub.add_parser(
        "chatgpt", help="sign in with ChatGPT to translate on the plan (experimental)"
    )
    p.add_argument("action", choices=["status", "login", "logout"])

    p = sub.add_parser(
        "serve", help="start the local HTTP API (/api/v1) with a bearer token printed at startup"
    )
    p.add_argument("--host", default="127.0.0.1", help="a loopback address only")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument(
        "--origin",
        action="append",
        default=[],
        help="allow a browser origin over CORS, e.g. http://localhost:5173 for `pnpm dev`",
    )
    return parser


def settings_from(args: argparse.Namespace) -> Settings:
    # The default config file may be absent (defaults apply); a file the user named must exist,
    # or a typo would run on the default (paid) models without a word.
    if args.config is not None and not args.config.is_file():
        raise ConfigError(f"{args.config}: not found")
    env_config = os.environ.get("YOMIFLOW_CONFIG")
    if args.config is None and env_config and not Path(env_config).is_file():
        # Not an error: a fresh setup points it where the app will write its settings later.
        print(
            f"warning: YOMIFLOW_CONFIG={env_config} does not exist; using the defaults",
            file=sys.stderr,
        )
    settings = Settings.load(args.config)
    if args.data_dir:
        settings = settings.model_copy(update={"data_dir": args.data_dir})
    if args.all_models:
        mc = ModelChoice.parse(args.all_models)
        settings = settings.all_on(mc.provider, mc.model)
    if args.model:
        settings = settings.model_copy(update={"translate": ModelChoice.parse(args.model)})
    if args.budget is not None:
        settings = settings.model_copy(update={"budget_usd": args.budget})
    if args.concurrency:
        settings = settings.model_copy(update={"concurrency": args.concurrency})
    if args.thinking:
        settings = settings.model_copy(update={"thinking": args.thinking})
    if args.dry_run:
        settings = settings.all_on("echo")
    if args.all_models or args.model or args.dry_run:
        settings = settings.pin_models()
    settings.check_models()
    return settings


# Progress texts are a fixed protocol the app translates (desktop/app/src/lib/progress.ts) and
# --json passes on as sent; a person at the terminal reads them in the CLI's language.
_PROGRESS_EN: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"cảnh (\d+)/(\d+)"), r"scene \1/\2"),
    (
        re.compile(r"chờ giờ thấp điểm DeepSeek \(~(\d+) phút\)"),
        r"waiting for DeepSeek off-peak (~\1 min)",
    ),
    (re.compile(r"Đọc trước:"), "Read ahead:"),
    (re.compile(r"Dịch:"), "Translate:"),
    (re.compile(r"Soát xưng hô:"), "Pronoun fix:"),
    (re.compile(r"Biên tập:"), "Refine:"),
    (re.compile(r"Kiểm tra:"), "QA:"),
)


def _progress_en(msg: str) -> str:
    for pattern, english in _PROGRESS_EN:
        msg = pattern.sub(english, msg)
    return msg


def _progress(frac: float, msg: str) -> None:
    if _OUT.enabled:
        _OUT.emit({"event": "progress", "fraction": round(frac, 4), "message": msg})
        return
    print(f"\r[{frac * 100:5.1f}%] {_progress_en(msg):<40}", end="", file=sys.stderr, flush=True)
    if frac >= 1.0:
        print(file=sys.stderr)


class _PrivateLog(logging.handlers.RotatingFileHandler):
    """Log files hold book titles and model replies: readable by this user only (0600)."""

    def _open(self):  # type: ignore[no-untyped-def]  # the supertype's return type is private
        # Created 0600 first (also after each rotation), then opened as usual.
        os.close(os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
        return super()._open()


def _add_file_log(settings: Settings) -> None:
    """Keep a log of long runs in the data dir (the terminal scrolls away), keys redacted."""
    path = (settings.data_dir / "logs" / "yomiflow.log").resolve()
    root = logging.getLogger()
    if any(getattr(h, "baseFilename", None) == str(path) for h in root.handlers):
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    console_level = root.level or logging.WARNING
    for existing in root.handlers:  # raising the root level below must not flood the console
        if existing.level == logging.NOTSET:
            existing.setLevel(console_level)
    handler = _PrivateLog(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.setLevel(logging.INFO)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)  # the file wants INFO; the console handler keeps its level
    install_log_redaction()  # the filter is per handler: cover the one just added


def _utf8_streams() -> None:
    """Write UTF-8 even when redirected: Windows would use its ANSI code page and fail on
    Vietnamese ("yomiflow list > out.txt"); a console already gets UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        reconfigure = getattr(stream, "reconfigure", None)
        if encoding != "utf8" and callable(reconfigure):
            reconfigure(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_streams()
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    # --json/--yes are global but agents put them after the subcommand too: accept both.
    json_mode = "--json" in raw
    yes = "--yes" in raw
    raw = [a for a in raw if a not in {"--json", "--yes"}]
    _OUT.reset(enabled=json_mode)
    if not json_mode:
        args = parser.parse_args(raw)
        if args.command is None:
            parser.print_help()
            return 0
        args.json, args.yes = False, yes
        return _dispatch(args)
    # --json: whatever happens, stdout ends with exactly one result line.
    with contextlib.redirect_stdout(sys.stderr):  # --help/--version text included
        try:
            args = parser.parse_args(raw)
        except SystemExit as exc:
            parsed = ExitCode.OK if exc.code in (0, None) else ExitCode.USAGE
            if parsed:
                _OUT.fail("UsageError", "invalid arguments (see stderr)")
            _OUT.emit(_final(None, parsed))
            return parsed
        if args.command is None:
            parser.print_help()
            _OUT.fail("UsageError", "no command given")
            _OUT.emit(_final(None, ExitCode.USAGE))
            return ExitCode.USAGE
        args.json, args.yes = True, yes
        try:
            code = _dispatch(args)
        except Exception as exc:  # unexpected: still a result line, with a typed code
            logging.getLogger(__name__).exception("%s failed", args.command)
            _OUT.fail(type(exc).__name__, str(exc))
            code = exit_code_for(exc)
    if code and _OUT.error is None:  # a handler path that only wrote to stderr
        _OUT.fail("Error", "see stderr")
    _OUT.emit(_final(args.command, code))
    return code


def _final(command: str | None, code: int) -> dict[str, Any]:
    return {
        "event": "result",
        "ok": code == 0,
        "exit_code": code,
        "command": command,
        "data": _OUT.data,
        "error": _OUT.error,
    }


def _one_line(exc: BaseException) -> str:
    """A pydantic error as `field: reason; …` (its default text spans lines and links docs)."""
    from pydantic import ValidationError

    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'value'}: {e['msg']}" for e in exc.errors()
        )
    return str(exc) or type(exc).__name__


def _dispatch(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    install_log_redaction()
    try:
        settings = settings_from(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        _OUT.fail("ConfigError", str(exc))
        return ExitCode.USAGE
    try:
        settings.ensure_dirs()
    except OSError as exc:  # e.g. --data-dir names a file: one line, not a traceback
        message = f"cannot use data folder {settings.data_dir}: {exc.strerror or exc}"
        print(f"error: {message}", file=sys.stderr)
        _OUT.fail("DataDirError", message)
        return ExitCode.USAGE
    _add_file_log(settings)
    if (
        args.command in PAID_COMMANDS
        and not (args.yes or args.budget is not None)
        and not sys.stdin.isatty()
        and _spends(settings, args.command, getattr(args, "mode", None))
    ):
        # A script or agent must say how much it may spend; a person at a terminal sees the
        # budget from config.toml and can stop with Ctrl-C.
        message = (
            f"`{args.command}` spends money or plan quota and is not run from a terminal: "
            "pass --budget USD (cap per volume) or --yes (use the configured budget)"
        )
        print(f"error: {message}", file=sys.stderr)
        _OUT.fail("ConfirmationRequired", message)
        return ExitCode.USAGE
    from yomiflow.services import init_secret_store

    # Late-bound name so a vault prompt goes through whatever _ask_secret is at call time.
    # `serve` gets no prompt: a hidden getpass on the server terminal would block a web worker
    # with no sign to the client; clients unlock the vault through the API. --json never prompts
    # either: an agent's open stdin would block forever (a locked vault then exits with 6).
    init_secret_store(
        ask_password=None
        if args.command == "serve" or args.json
        else lambda: _ask_secret("Mật khẩu chủ của kho bí mật: ")
    )
    handler = _COMMANDS[args.command]
    try:
        if args.command in _LONG_COMMANDS:
            with keep_awake(f"yomiflow {args.command}"):
                return handler(args, settings)
        return handler(args, settings)
    except (LLMError, EpubError, FormatError, StoreError, SecretStoreError) as exc:
        # Typed errors carry no secrets (keys are named, never shown) and no traceback is useful.
        # The class name is for agents (--json "type"), not for the person reading the line.
        message = str(exc)
        if isinstance(exc, AlreadyImportedError):
            message += (
                f"; `yomiflow reimport {exc.volume_id}` để tách đoạn lại, --force để nhập thêm "
                "một bản"
            )
        print(f"\nerror: {message}", file=sys.stderr)
        _OUT.fail(type(exc).__name__, message)
        return exit_code_for(exc)
    except (ValueError, OSError) as exc:
        # A rejected value (pydantic, ConfigError) or an unreadable path: one line for a person,
        # the traceback only with -v. Values are the caller's to fix → USAGE.
        if args.verbose:
            raise
        message = _one_line(exc)
        print(f"\nerror: {message}", file=sys.stderr)
        _OUT.fail(type(exc).__name__, message)
        return exit_code_for(exc)
    except KeyboardInterrupt:
        print(
            "\nstopped; progress is checkpointed, run the same command to resume", file=sys.stderr
        )
        _OUT.fail("Interrupted", "stopped; progress is checkpointed")
        return ExitCode.INTERRUPTED


# ------------------------------------------------------------------ commands
def _inspect(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.epub.book import EpubBook
    from yomiflow.epub.css import clean_book
    from yomiflow.epub.fonts import fix_fonts
    from yomiflow.formats import ensure_epub
    from yomiflow.segment.structure import coverage_gaps, segment_book

    # Same conversion as import (TXT, DOCX…): inspect must accept what import accepts.
    with tempfile.TemporaryDirectory(prefix="yomiflow-inspect-") as work:
        converted = ensure_epub(args.epub, Path(work), encoding=args.encoding)
        book = EpubBook.open(converted.path)
    report = clean_book(book)
    chapters = segment_book(book, cap=settings.session_token_cap)
    gaps = coverage_gaps(book, chapters)
    fonts = fix_fonts(book)
    print(f"{book.title}: {len(chapters)} chapters")
    print(
        f"span cleanup: inline {report.inline_before} -> {report.inline_after} "
        f"(unwrapped {report.unwrapped}, merged {report.merged}, kept {report.kept_uncertain})"
    )
    print(
        f"fonts removed: {fonts.removed_families or '-'}; "
        f"special: {list(fonts.special_missing) or '-'}"
    )
    total_seg = total_utt = 0
    for i, ch in enumerate(chapters, start=1):
        segs = ch.segments
        utts = sum(len(s.utterances) for s in segs)
        total_seg += len(segs)
        total_utt += utts
        print(
            f"  {i:>3}. {ch.title[:40]:<40} scenes {len(ch.scenes):>3}  segments {len(segs):>4}  "
            f"utterances {utts:>4}  ~{ch.tokens} tok"
        )
    print(f"total: {total_seg} segments, {total_utt} utterances")
    for gap in gaps:
        print(f"WARNING {gap.doc_path}: {gap.missing}/{gap.total} letters not segmented")
    return 0


def _import(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.project import import_epub
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    with open_db(settings.db_path) as conn:
        vol = import_epub(
            conn,
            args.epub,
            books_dir=settings.books_dir,
            series=args.series,
            volume=args.volume,
            title=args.title,
            session_cap=settings.session_token_cap,
            force=args.force,
            encoding=args.encoding,
        )
        chapters = repo.list_chapters(conn, vol)
        segs = repo.list_segments(conn, volume_id=vol)
        coverage = repo.latest_event(conn, volume_id=vol, kind="coverage")
    print(f"volume {vol}: {len(chapters)} chapters, {len(segs)} segments")
    gaps = (coverage or {}).get("documents", [])
    for doc in gaps:
        print(f"WARNING {doc['doc']}: {doc['missing']}/{doc['total']} letters not segmented")
    _result(
        {"volume_id": vol, "chapters": len(chapters), "segments": len(segs), "coverage_gaps": gaps}
    )
    return 0


def _remove(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    with open_db(settings.db_path) as conn:  # the number before archiving frees it
        before = repo.get_volume(conn, args.volume_id)
    vol = services.remove_volume(settings, args.volume_id)
    print(
        f"volume {vol.id} ({vol.series_name} T{before.ordinal}) archived; its data is kept "
        f"(`yomiflow restore {vol.id}` brings it back)"
    )
    return 0


def _restore(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    vol = services.restore_volume(settings, args.volume_id)
    print(f"volume {vol.id} restored as {vol.series_name} T{vol.ordinal}")
    _result(vol)
    return 0


def _label(v: VolumeRow) -> str:
    """ "S T2", or "S (archived)": an archived volume's ordinal is a placeholder (-id)."""
    return f"{v.series_name} (archived)" if v.archived_at else f"{v.series_name} T{v.ordinal}"


def _list(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    rows: list[dict[str, Any]] = []
    with open_db(settings.db_path) as conn:
        for v in repo.list_volumes(conn, archived=args.all):
            cost = repo.volume_cost(conn, v.id)
            state = "archived" if v.archived_at else v.status
            print(f"{v.id:>4}  {_label(v)}  [{state}]  {v.title}  ${cost.cost_usd:.3f}")
            rows.append({**v.model_dump(mode="json"), "cost_usd": cost.cost_usd})
    _result(rows)
    return 0


def _status(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    s = services.volume_summary(settings, args.volume_id)
    v = s.volume
    print(f"volume {v.id}: {_label(v)} [{v.status}] {v.title}")
    print(
        f"translated {s.translated}/{s.segments} segments, {s.open_issues} open QA issues, "
        f"${s.cost.cost_usd:.4f} over {s.cost.calls} calls"
    )
    if s.dry_run:
        print(f"{s.dry_run} segments hold a --dry-run's English echo (not translated)")
    for j in s.jobs:
        print(f"job {j.id} {j.kind} [{j.status}] {j.progress * 100:.0f}% {j.message}")
    dupes = services.duplicate_series(settings)
    for group in dupes:
        names = ", ".join(f"#{r.id} {r.name!r}" for r in group)
        print(
            f"warning: series {names} differ only in Unicode form (one notebook each); import "
            "the book again with `--series` set to the one to keep, then `remove` the old volume",
            file=sys.stderr,
        )
    _result({**s.model_dump(mode="json"), "duplicate_series": dupes})
    return 0


def _prescan(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    bible = services.prescan(settings, args.volume_id, progress=_progress)
    print(
        f"bible: {len(bible.characters)} characters, {len(bible.edges)} edges, "
        f"{len(bible.glossary)} terms, {len(bible.proposals)} proposals"
    )
    failed = services.prescan_map_failures(settings, args.volume_id)
    _result(
        {
            "characters": len(bible.characters),
            "edges": len(bible.edges),
            "terms": len(bible.glossary),
            "proposals": len(bible.proposals),
            "map_failed_chapters": failed,
        }
    )
    if failed:
        print(f"WARNING: map failed for chapters {failed}; run prescan again to retry them")
        _OUT.fail("MapFailed", f"map failed for chapters {failed}; run prescan again")
        return 1
    return 0


def _bible(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.bible.io import load_bible
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    if args.review:
        from yomiflow import services

        review = services.address_review(settings, args.volume_id)
        _result(review)
        if args.output is not None:
            args.output.write_text(review.model_dump_json(indent=2), encoding="utf-8")
            print(f"review written to {args.output}")
            return 0
        for r in review.rows:
            mark = "!" if r.needs_review else "📌" if r.status == "pinned" else " "
            since = f" (từ ch {r.chapter})" if r.chapter else ""
            print(
                f"{mark} {r.src_name} → {r.dst_name}{since}: {r.self_term}/{r.other_term}"
                f" · {r.relation_label or '—'} · {r.source} · {r.lines} lượt"
            )
        print("sửa quan hệ: trang bible (web) hoặc PUT /api/v1/volumes/<id>/bible/address")
        return 0
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, args.volume_id).series_id)
    # The revision lets bible-import refuse the file if the bible changes before it comes back.
    dumped = json.loads(bible.model_dump_json())
    text = json.dumps({"revision": bible.digest(), **dumped}, ensure_ascii=False, indent=2)
    _result(bible)
    if args.output is not None:
        args.output.write_text(text, encoding="utf-8")
        print(f"bible written to {args.output}")
    else:
        print(text)
    return 0


def _bible_import(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.bible.model import Bible

    try:
        raw = json.loads(args.file.read_text(encoding="utf-8-sig"))
        new = Bible.model_validate(raw)
    except (OSError, ValueError) as exc:  # JSONDecodeError and ValidationError included
        why = f"{args.file} is not a bible: {str(exc).splitlines()[0]}"
        print(f"error: {why}", file=sys.stderr)
        _OUT.fail("BadBible", why)
        return 1
    # `bible -o` writes the revision it exported; a hand-made file has none and replaces.
    revision = raw.get("revision") if isinstance(raw, dict) else None
    if args.force or not isinstance(revision, str):
        revision = None
    # Through the same checks as the app's save (duplicate ids/codes, dangling edges → USAGE).
    try:
        saved = services.replace_bible(settings, args.volume_id, new, revision=revision)
    except services.BibleConflictError:
        why = (
            "the bible changed after this file was exported (Phase 1 or an edit in the app); "
            "export it again and redo your edits, or add --force to replace it anyway"
        )
        print(f"error: {why}", file=sys.stderr)
        _OUT.fail("BibleConflictError", why)
        return ExitCode.ERROR
    print(
        f"imported: {len(new.characters)} characters, {len(new.edges)} edges; "
        f"{len(saved.changed_characters)} changed"
    )
    _hint_bible_retranslate(args.volume_id, saved.changed_characters)
    _result(saved)
    return 0


def _queue(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    result = services.run_queue(
        settings,
        args.series,
        auto_approve=args.auto_approve,
        progress=_progress,
        series_budget_usd=args.series_budget,
    )
    print(f"\ntranslated volumes: {result.translated or 'none this run'}")
    result.error = redact(result.error)
    _result(result)
    if result.failed is not None:
        print(f"stopped at volume {result.failed}: {result.error}", file=sys.stderr)
        kind = type(result.cause).__name__ if result.cause else "VolumeFailed"
        _OUT.fail(kind, f"volume {result.failed}: {result.error}")
        # Budget, quota and key problems keep their own codes: they need the user.
        return exit_code_for(result.cause) if result.cause else ExitCode.ERROR
    if result.waiting_for is not None:
        print(
            f"waiting for the bible of volume {result.waiting_for}: review it "
            f"(UI or `bible {result.waiting_for}`), then `approve {result.waiting_for}` and "
            "run queue again"
        )
        _OUT.fail("NeedsReview", f"the bible of volume {result.waiting_for} needs review")
        return ExitCode.NEEDS_REVIEW
    return 0


def _approve(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    done = services.approve_bible(settings, args.volume_id)
    print("bible approved" if done else "bible was already approved")
    _result({"approved": True, "already_approved": not done})
    return 0


def _address_style(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    if args.style is None:
        style = services.bible_view(settings, args.volume_id).bible.address_style
        print(f"address style: {style} (change: address-style {args.volume_id} modern|classic)")
        _result({"address_style": style})
        return 0
    saved = services.set_address_style(settings, args.volume_id, args.style, revision=None)
    print(f"address style: {saved.address_style}; {saved.changed_edges} pairs changed")
    _hint_bible_retranslate(args.volume_id, saved.changed_characters)
    _result(saved)
    return 0


def _hint_bible_retranslate(volume_id: int, characters: Sequence[str]) -> None:
    if characters:
        print(
            "retranslate their scenes: yomiflow bible-retranslate "
            f"{volume_id} {' '.join(characters)}"
        )


def _bible_retranslate(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    stats = services.retranslate_for_bible(
        settings, args.volume_id, set(args.characters), progress=_progress
    )
    print(f"retranslated {stats.scenes} scenes, {stats.segments_failed} segments failed")
    _result({"stats": stats})
    return _stats_code(stats)


def _rules(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.translate.rules import RuleError

    try:
        if args.rules_cmd == "add":
            body = services.RuleInput(
                pattern=args.pattern,
                replacement=args.replacement,
                is_regex=args.regex,
                case_sensitive=args.case_sensitive,
                note=args.note,
            )
            scope: Literal["global", "series"] = "global" if args.global_rule else "series"
            rule = services.add_rule(settings, args.volume_id, body, scope=scope)
            print(f"rule {rule.id} added ({scope})")
            _result(rule)
            return 0
    except RuleError as exc:
        print(f"error: invalid rule: {exc}", file=sys.stderr)
        _OUT.fail("RuleError", str(exc))
        return ExitCode.USAGE
    if args.rules_cmd == "rm":
        services.delete_rule(settings, args.rule_id)
        print(f"rule {args.rule_id} deleted")
        _result({"deleted": args.rule_id})
        return 0
    if args.rules_cmd in ("apply", "preview"):
        write = args.rules_cmd == "apply" and args.write
        if not write:
            print("preview only, nothing is changed (`rules <id> apply --write` changes the text)")
        applied = services.apply_rules(settings, args.volume_id, write=write)
        for c in applied.changes:
            print(f"#{c.segment_id}: {c.before}\n   → {c.after}")
        verb = "changed" if applied.written else "would change (preview; --write to apply)"
        print(f"{len(applied.changes)} lines {verb}")
        _result(applied)
        return 0
    view = services.list_rules(settings, args.volume_id)
    for r in view.rules:
        scope = "global" if r.series_id is None else "series"
        flags = "".join(
            f for f, on in (("R", r.is_regex), ("C", r.case_sensitive), ("-", not r.enabled)) if on
        )
        print(f"{r.id:>4} {scope:<6} {flags:<3} {r.pattern!r} → {r.replacement!r}")
    if not view.rules:
        print("no rules")
    _result(view)
    return 0


def _notebook(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.bible.termsets import TermsetError

    cmd = args.notebook_cmd
    try:
        if cmd == "termsets":
            sets = services.list_termsets(settings)
            for t in sets:
                print(f"{t.name}: {t.entries if t.entries >= 0 else 'unreadable'}")
            if not sets:
                print(f"no term sets in {settings.data_dir / 'termsets'}")
            _result(sets)
            return 0
        if cmd == "import":
            imported = services.import_termset(settings, args.volume_id, args.name)
            print(f"{len(imported.added)} added, {len(imported.skipped)} already in the notebook")
            _result(imported)
            return 0
        if cmd == "export":
            saved = services.export_termset(
                settings, args.volume_id, args.name, overwrite=args.overwrite
            )
            print(f"{saved.entries} entries saved to term set {saved.name!r}")
            _result(saved)
            return 0
    except (TermsetError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        _OUT.fail(type(exc).__name__, str(exc))
        return ExitCode.USAGE
    if cmd == "lines":
        lines = services.notebook_lines(
            settings, args.volume_id, args.kind, args.key, limit=args.limit
        )
        for ln in lines:
            print(f"#{ln.segment_id}: {ln.source}\n   → {ln.text or '(chưa dịch)'}")
        _result(lines)
        return 0
    usage = services.notebook_usage(settings, args.volume_id)
    for e in usage.entries:
        miss = f", {e.missing} thiếu “{e.target}”" if e.missing else ""
        print(f"{e.kind:<9} {e.label}: {e.hits} dòng{miss}")
    for n in usage.nested:
        print(f"! “{n.inner}” ({n.inner_entry}) nằm trong “{n.outer}” ({n.outer_entry})")
    _result(usage)
    return 0


def _style(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.bible.style_presets import PresetError

    try:
        if args.style_cmd == "apply":
            view = services.bible_view(settings, args.volume_id)
            mode: Literal["replace", "append"] = "append" if args.append else "replace"
            saved = services.apply_style_preset(
                settings, args.volume_id, args.name, revision=view.revision, mode=mode
            )
            print(f"style notes set from {args.name!r}")
            _result(saved)
            return 0
        if args.style_cmd == "save":
            text = args.text
            if text.startswith("@"):
                text = Path(text[1:]).read_text(encoding="utf-8")
            preset = services.save_style_preset(settings, args.name, text)
            print(f"preset {preset.name!r} saved")
            _result(preset)
            return 0
        if args.style_cmd == "rm":
            services.delete_style_preset(settings, args.name)
            print(f"preset {args.name!r} deleted")
            _result({"deleted": args.name})
            return 0
    except PresetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        _OUT.fail("PresetError", str(exc))
        return ExitCode.USAGE
    presets = services.list_style_presets(settings)
    for p in presets:
        kind = "có sẵn" if p.builtin else "của bạn"
        print(f"{p.name} ({kind}) — {p.label}\n   {p.text}")
    _result(presets)
    return 0


def _probe(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    res = services.probe_model(settings, args.probe_model or args.model)
    print(
        f"{res.model}: {'OK' if res.ok else 'LỖI'} · {res.latency_ms} ms · "
        f"{res.input_tokens}+{res.output_tokens} token · {res.cost_usd:.5f} USD"
    )
    print(f"   {res.text or res.problem}")
    _result(res)
    if res.ok:
        return 0
    _OUT.fail("ProbeFailed", res.problem)
    return ExitCode.ERROR


def _backup(args: argparse.Namespace, settings: Settings) -> int:
    from datetime import datetime

    from yomiflow.store.db import backup_db, open_db

    dest = (
        args.output or settings.data_dir / "backups" / f"yomiflow-{datetime.now():%Y%m%d-%H%M%S}.db"
    )
    with open_db(settings.db_path) as conn:
        written = backup_db(conn, dest)
    print(written)
    _result({"path": str(written)})
    return 0


def _chapter_ids(
    settings: Settings, volume_id: int, ordinals: list[int] | None
) -> list[int] | None:
    """``--chapters`` ordinals → chapter ids; None = every chapter, [] = none of them exist."""
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    if not ordinals:
        return None
    with open_db(settings.db_path) as conn:
        by_ord = {c.ordinal: c.id for c in repo.list_chapters(conn, volume_id)}
    return [by_ord[n] for n in ordinals if n in by_ord]


def _no_chapters(ordinals: list[int]) -> int:
    print(f"error: no matching chapters in {ordinals}", file=sys.stderr)
    _OUT.fail("UsageError", f"no matching chapters in {ordinals}")
    return 2


def _translate(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    chapter_ids = _chapter_ids(settings, args.volume_id, args.chapters)
    if chapter_ids == []:  # a typo must not report a successful run of nothing
        return _no_chapters(args.chapters)
    vid = args.volume_id
    with open_db(settings.db_path) as conn:
        # README's order is prescan → approve → translate; skipping it is allowed, not silent.
        dry = settings.prescan_map.provider == repo.DRY_RUN_MODEL
        if repo.prescan_done(conn, vid, dry_run=dry) is None:
            print(
                "note: no notebook yet, so names and forms of address are guessed scene by "
                f"scene; run `yomiflow prescan {vid}` (then `yomiflow approve {vid}`) first"
            )
        elif not repo.bible_approved(conn, vid):
            print(
                f"note: the notebook is not reviewed yet; check it (`yomiflow bible {vid}`) "
                f"and run `yomiflow approve {vid}`"
            )
    stats = services.translate(
        settings, args.volume_id, chapter_ids=chapter_ids, progress=_progress
    )
    # One line like `run`; the full counters are in --json.
    print(
        f"translated {stats.segments_written} segments ({stats.segments_cached} from cache, "
        f"{stats.scenes_reused} scenes already done, {stats.segments_locked} hand edits kept), "
        f"{stats.segments_failed} failed"
    )
    with open_db(settings.db_path) as conn:
        cost = repo.volume_cost(conn, args.volume_id)
    print(
        f"cost so far: ${cost.cost_usd:.4f} "
        f"({cost.calls} calls, cache hit {cost.cache_hit_tokens} tok)"
    )
    _result({"stats": stats, "volume_cost": cost})
    return _stats_code(stats)


def _stats_code(stats: RunStats) -> int:
    """ERROR when segments failed: an agent reading ok=true would take the job as finished."""
    if stats.segments_failed == 0:
        return ExitCode.OK
    message = f"{stats.segments_failed} segments failed; rerun the same command to retry them"
    print(f"WARNING: {message}", file=sys.stderr)
    _OUT.fail("SegmentsFailed", message)
    return ExitCode.ERROR


def _retranslate_scene(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    stats = services.retranslate_scene(settings, args.scene_id)
    print(f"retranslated {stats.segments_written} segments, {stats.segments_failed} failed")
    _result({"stats": stats})
    return _stats_code(stats)


def _usd_guess(v: float | None) -> str:
    return "no price known" if v is None else f"~{v:.3f} USD"


def _estimate_series(name: str, settings: Settings) -> int:
    from yomiflow import services

    s = services.estimate_series(settings, name)
    for e in s.volumes:
        cost = None if e.phase1_usd is None or e.phase2_usd is None else e.phase1_usd + e.phase2_usd
        mins = e.phase1_minutes + e.phase2_minutes
        print(f"T{e.ordinal:02d}  {e.title}: {_usd_guess(cost)}, ~{mins:.0f} min")
    local = sorted({c for e in s.volumes for c in e.local})
    print(
        f"series total ({s.series}, {len(s.volumes)} volumes): {_usd_guess(s.total_usd)}, "
        f"~{s.minutes:.0f} min; spent so far {s.spent_usd:.3f} USD"
    )
    if local:
        print(f"runs on this machine, free: {', '.join(local)}")
    print("a guide from measured ratios, not a quote; cap it with queue --series-budget")
    _result(s)
    return 0


def _estimate(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.estimate import estimate_volume
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    if args.series is not None:
        return _estimate_series(args.series, settings)
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, args.volume_id)
        e = estimate_volume(conn, settings, args.volume_id)

    usd = _usd_guess

    print(f"source {e.source_tokens} tokens, {e.untranslated_tokens} still untranslated")
    if e.dry_run:
        print("dry run: the echo provider costs nothing and calls no model")
    else:
        if e.phase1_done:
            print("Phase 1: done already (rerun prescan only to rebuild the notebook)")
        else:
            print(
                f"Phase 1 ({settings.prescan_map}, {settings.prescan_reduce}): "
                f"{usd(e.phase1_usd)}, ~{e.phase1_minutes:.0f} min"
            )
        print(f"Phase 2 ({settings.translate}): {usd(e.phase2_usd)}, ~{e.phase2_minutes:.0f} min")
        if e.local:
            print(f"runs on this machine, free: {', '.join(e.local)}")
        if e.measured_speed:
            print(f"time from the measured speed of {settings.translate} on earlier runs")
        stages = (settings.prescan_map, settings.prescan_reduce, settings.translate)
        deepseek = any(c.provider == "deepseek" for c in stages)
        print(
            "a guide from measured ratios, not a quote"
            + ("; DeepSeek off-peak is 50% less" if deepseek else "")
        )
    if e.unpriced:
        print(f"WARNING: no price for {', '.join(e.unpriced)}: the budget cap cannot protect these")
    _result(e)
    return 0


def _qa(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    issues = services.qa(settings, args.volume_id)
    for i in issues:
        loc = f"seg {i.segment_id}" if i.segment_id is not None else "vol"
        print(f"[{i.severity}] {loc} {i.code}: {i.message}")
    print(f"{len(issues)} issues")
    _result(issues)
    return 0


def _export(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    report = services.export(settings, args.volume_id, args.output, title=args.title)
    print(report.model_dump_json(indent=2))
    _warn_export(report)
    _result(report)
    return 0


def _warn_export(report: ExportReport) -> None:
    """What export and run say about lines that stay English (one wording for both)."""
    _warn_stale(report)
    if report.untranslated:
        print(
            f"WARNING: {report.untranslated} segments have no translation yet and stay in "
            "English; translate the volume before sharing the book."
        )
    if report.dry_run:
        print(
            f"WARNING: {report.dry_run} segments hold a --dry-run's English echo, not a "
            "translation; translate the volume for real before sharing the book."
        )
    if report.stale:
        print(
            f"WARNING: {report.stale} segments kept their old text after a failed "
            "re-translation (QA code 'stale'); retranslate them before sharing the book."
        )


def _warn_stale(report: ExportReport) -> None:
    if not report.pipeline_stale:
        return
    if report.mismatched:
        print(
            f"WARNING: imported by pipeline {report.imported_pipeline}, current is "
            f"{report.pipeline}; {report.mismatched} segments no longer match and stay in English. "
            "Reimport the volume."
        )
    else:
        print(
            f"note: imported by pipeline {report.imported_pipeline}; all segments still match "
            f"pipeline {report.pipeline}, volume re-stamped."
        )


def _fix_pronouns(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    stats = services.fix_pronouns(settings, args.volume_id, progress=_progress)
    print(f"fixed {stats.segments_written} segments")
    _result({"stats": stats})
    return _stats_code(stats)


def _retranslate_lines(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    if not args.segment_ids and not args.issue:
        print("error: give segment ids and/or --issue CODE", file=sys.stderr)
        _OUT.fail("UsageError", "no lines chosen")
        return ExitCode.USAGE
    stats = services.retranslate_segments(
        settings,
        args.volume_id,
        args.segment_ids,
        issue_code=args.issue,
        note=args.note,
        progress=_progress,
    )
    skipped = [
        f"{n} {why}"
        for n, why in (
            (stats.skipped_locked, "hand-edited (unlock them first)"),
            (stats.skipped_untranslated, "untranslated (use translate)"),
            (stats.skipped_missing, f"not in volume {args.volume_id}"),
        )
        if n
    ]
    print(
        f"retranslated {stats.segments_written} lines, {stats.segments_failed} failed"
        + (f"; skipped {', '.join(skipped)}" if skipped else "")
    )
    _result({"stats": stats})
    return _stats_code(stats)


def _replace(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    query = services.ReplaceQuery(
        find=args.find,
        replace=args.replacement,
        scope="series" if args.series else "volume",
        ignore_case=args.ignore_case,
        whole_word=args.whole_word,
    )
    preview = services.find_replace(settings, args.volume_id, query)
    for m in preview.matches:
        bad = f"  ✗ {m.error}" if m.error else ""
        print(f"#{m.segment_id}: {m.before}\n   → {m.after}{bad}")
    if args.apply:
        ids = [m.segment_id for m in preview.matches if m.error is None]
        done = services.apply_replace(settings, args.volume_id, query, ids, lock=args.lock)
        how = " (locked as hand edits)" if args.lock else ""
        print(f"{done.applied} replaced{how}, {done.skipped} skipped")
        _result(done)
        return 0
    more = " (truncated)" if preview.truncated else ""
    print(f"{len(preview.matches)} matches{more}; --apply to write")
    _result(preview)
    return 0


def _refine(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.store import repo
    from yomiflow.store.db import open_db

    chapter_ids = _chapter_ids(settings, args.volume_id, args.chapters)
    if chapter_ids == []:
        return _no_chapters(args.chapters)
    # --model given on the CLI wins; otherwise services.refine picks the model for the mode.
    override = settings.translate if args.model else None
    stats = services.refine(
        settings,
        args.volume_id,
        chapter_ids=chapter_ids,
        model=override,
        force=args.force,
        mode=args.mode,
        progress=_progress,
    )
    print(
        f"refine: {stats.edits_accepted} edits accepted, {stats.edits_rejected} refused by the "
        f"checks (draft kept), {stats.scenes_reused} scenes already refined, "
        f"{stats.segments_locked} hand edits left alone"
    )
    with open_db(settings.db_path) as conn:
        cost = repo.volume_cost(conn, args.volume_id)
    print(
        f"cost so far: ${cost.cost_usd:.4f} ({cost.calls} calls, "
        f"cache hit {cost.cache_hit_tokens} tok)"
    )
    _result({"stats": stats, "volume_cost": cost})
    return _stats_code(stats)


def _reimport(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services

    r = services.reimport(
        settings, args.volume_id, args.epub, encoding=args.encoding, force=args.force
    )
    print(
        f"volume {r.volume_id} replaces volume {r.archived_volume_id} (archived): "
        f"kept {r.kept} (locked {r.locked_kept}), dropped {r.dropped}, lost {r.lost}, "
        f"untranslated {r.untranslated}"
    )
    if r.locked_tag_mismatch:
        print(f"WARNING: hand edits whose tags no longer fit, segments {r.locked_tag_mismatch}")
    for sid in r.locked_moved:
        print(f"WARNING: hand edit placed on a repeated or moved paragraph; check segment {sid}")
    for e in r.locked_lost:
        print(f"WARNING: hand edit lost its source paragraph: {e.source[:60]!r} -> {e.text[:60]!r}")
    _result(r)
    return 0


def _run(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.project import import_epub
    from yomiflow.store import repo
    from yomiflow.store.db import open_db
    from yomiflow.store.errors import AlreadyImportedError

    resumed = False
    with open_db(settings.db_path) as conn:
        try:
            vol = import_epub(
                conn,
                args.epub,
                books_dir=settings.books_dir,
                series=args.series,
                volume=args.volume,
                session_cap=settings.session_token_cap,
                encoding=args.encoding,
            )
        except AlreadyImportedError as exc:
            # Rerunning the same command is how an interrupted run resumes (Ctrl-C says so):
            # the earlier volume keeps its checkpoints, so continue it rather than refuse.
            vol, resumed = exc.volume_id, True
        dry = settings.prescan_map.provider == repo.DRY_RUN_MODEL
        prescanned = repo.prescan_done(conn, vol, dry_run=dry) is not None
    print(f"resuming volume {vol}" if resumed else f"imported volume {vol}")
    # A finished Phase 1 is not redone (the reduce call would be paid again and could undo a
    # reviewed bible); one with failed chapters reruns, and prescan retries only those.
    if not prescanned or services.prescan_map_failures(settings, vol):
        services.prescan(settings, vol, progress=_progress)
    if failed := services.prescan_map_failures(settings, vol):
        # A partial bible would translate names and pronouns wrong (as the desktop pipeline).
        message = f"map failed for chapters {failed}; run the same command again to retry them"
        print(f"WARNING: {message}", file=sys.stderr)
        _result(
            {
                "volume_id": vol,
                "resumed": resumed,
                "map_failed_chapters": failed,
                "stats": None,
                "export": None,
            }
        )
        _OUT.fail("MapFailed", message)
        return ExitCode.ERROR
    stats = services.translate(settings, vol, progress=_progress)
    report = services.export(settings, vol, args.output)
    done = stats.segments_written + stats.segments_cached
    # The echo double copies the English source: never call that "translated".
    verb = (
        "dry run: {} segments echoed in English (not translated)"
        if settings.translate.provider == repo.DRY_RUN_MODEL
        else "translated {} segments"
    )
    print(f"{verb.format(done)}, failed {stats.segments_failed}; wrote {report.output}")
    _warn_export(report)
    _result(
        {
            "volume_id": vol,
            "resumed": resumed,
            "map_failed_chapters": [],
            "stats": stats,
            "export": report,
        }
    )
    return _stats_code(stats)


def _providers(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.llm.keys import key_source
    from yomiflow.llm.pricing import price_for
    from yomiflow.llm.profiles import vendor_of

    chain = [("  then", c) for c in settings.translate_chain]
    stages = [(s, getattr(settings, s)) for s in ("translate", "prescan_map", "prescan_reduce")]
    for stage, choice in [stages[0], *chain, *stages[1:], ("fallback", settings.fallback)]:
        if choice is None:
            print(f"{stage:<15} (none)")
            continue
        profile = settings.providers[choice.provider]
        priced = (
            price_for(choice.model, extra=profile.prices, vendor=vendor_of(profile)) is not None
        )
        note = "  (subscription plan quota)" if profile.kind in PLAN_KINDS else ""
        if not priced and not note:
            note = "  (no price: budget cannot cap it)"
        print(f"{stage:<15} {choice}{note}")
    print()
    for name, p in sorted(settings.providers.items()):
        if p.kind == "echo":
            continue
        if p.kind in {"cli", "acp"}:
            from yomiflow.llm.cli import cli_available

            found = "found" if cli_available(p) else "NOT installed"
            where = f"{p.binary or p.cli} {'ACP' if p.kind == 'acp' else 'CLI'} ({found})"
            print(f"{name:<11} {p.kind:<7} {where:<40} login: the CLI's own sign-in")
            continue
        if p.kind == "siwc":
            where = "Sign in with ChatGPT (experimental)"
            print(f"{name:<11} {p.kind:<7} {where:<40} login: yomiflow chatgpt login")
            continue
        source = key_source(p.api_key_env, p.api_key_cmd) if p.requires_key else "not needed"
        print(f"{name:<11} {p.kind:<7} {p.base_url or '(SDK default)':<40} key: {source}")
    from yomiflow.llm.connections import list_connections

    print("\nconnections (✅ official · ⚠️ conditional · ⛔ blocked):")
    conns = list_connections(settings.providers)
    for c in conns:
        note = f"  — {c.note}" if c.note else ""
        print(f"{c.badge} {c.id:<11} {c.kind:<13} {c.status:<17} {c.label}{note}")
    _result(
        {
            "translate": [str(c) for c in (settings.translate, *settings.translate_chain)],
            "prescan_map": str(settings.prescan_map),
            "prescan_reduce": str(settings.prescan_reduce),
            "fallback": str(settings.fallback) if settings.fallback else None,
            "connections": conns,
        }
    )
    return 0


def _ask_secret(prompt: str) -> str:
    """Hidden prompt on a terminal; one line of stdin otherwise (pipes, password managers).

    Never from argv: ``/proc/<pid>/cmdline`` is world-readable.
    """
    if sys.stdin.isatty():
        import getpass

        return getpass.getpass(prompt).strip()
    return sys.stdin.readline().strip()


def _chatgpt(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow import services
    from yomiflow.llm.connections import chatgpt_connection

    if args.action == "login":
        if args.json:
            message = "`chatgpt login` waits for a browser: run it without --json"
            print(f"error: {message}", file=sys.stderr)
            _OUT.fail("UsageError", message)
            return ExitCode.USAGE

        def show(url: str) -> None:
            print(f"Đăng nhập ChatGPT trong trình duyệt (nếu không tự mở, mở link này):\n{url}")
            services._open_browser(url)

        try:
            services.chatgpt_login(show)
            print("Đã đăng nhập ChatGPT.")
        except services.SecretActionError as exc:
            # No secret store to keep the tokens in: say how to choose one.
            message = f"{exc}; run `yomiflow secrets setup` first"
            print(f"\nerror: {message}", file=sys.stderr)
            _OUT.fail(type(exc).__name__, message)
            return ExitCode.AUTH
    elif args.action == "logout":
        try:
            services.chatgpt_sign_out()
        except services.SecretActionError as exc:
            print(f"\nerror: {exc}", file=sys.stderr)
            _OUT.fail(type(exc).__name__, str(exc))
            return ExitCode.AUTH
        if not args.json:
            print("Đã quên phiên ChatGPT trên máy này.")
    conn = chatgpt_connection()
    _result({"status": conn.status, "note": conn.note})
    if args.action == "status" and not args.json:
        print(f"chatgpt: {conn.status}  {conn.note}".rstrip())
    return 0


def _secrets(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import (
        VAULT_FILE,
        BackendChoiceNeeded,
        DeferredStore,
        load_state,
        setup,
    )
    from yomiflow.secrets.store import SecretStoreError
    from yomiflow.services import MIN_NEW_PASSWORD_LEN, secrets_dir

    root = secrets_dir()
    if args.json and (args.action == "set" or (args.action == "setup" and args.backend == "vault")):
        # These read a password or a key from the user; --json promises no prompt.
        message = f"`secrets {args.action}` asks for input: run it without --json"
        print(f"error: {message}", file=sys.stderr)
        _OUT.fail("UsageError", message)
        return ExitCode.USAGE
    try:
        if args.action == "status":
            state = load_state(root)
            if state.choice is None:
                print("backend: (chưa chọn) — chạy `yomiflow secrets setup`")
            else:
                probe = state.probe
                note = f" (probe {probe.backend}, {probe.max_size} ký tự)" if probe else ""
                print(f"backend: {state.choice}{note}")
            _result({"choice": state.choice, "probe": state.probe})
            return 0
        if args.action == "setup":
            previous = load_state(root).choice
            # No --backend re-checks the current choice; changing it must be explicit.
            backend = args.backend or previous
            password = None
            if backend == "vault":
                # An existing vault is unlocked with the password, never re-created.
                exists = (root / VAULT_FILE).exists()
                password = _ask_secret(
                    "Mật khẩu chủ của kho bí mật: " if exists else "Mật khẩu chủ mới: "
                )
                if not password:
                    print("error: mật khẩu chủ không được để trống", file=sys.stderr)
                    return 2
                if not exists and len(password) < MIN_NEW_PASSWORD_LEN:
                    print(
                        f"error: mật khẩu chủ mới cần ít nhất {MIN_NEW_PASSWORD_LEN} ký tự",
                        file=sys.stderr,
                    )
                    return 2
                if not exists and password != _ask_secret("Nhập lại mật khẩu chủ: "):
                    print("error: mật khẩu nhập lại không khớp", file=sys.stderr)
                    return 2
            store = setup(root, backend, password=password)
            keys.set_secret_store(store)
            print(f"backend: {store.backend}")
            if previous and previous != store.backend:
                print(f"lưu ý: khóa đã lưu trong {previous} không được chuyển sang; nhập lại")
            return 0
        if not args.name:
            print(f"error: secrets {args.action} needs a NAME", file=sys.stderr)
            return 2
        current = keys.secret_store()
        if current is None:
            chosen = load_state(root).choice
            why = (
                f"kho đã chọn ({chosen}) chưa mở được (xem cảnh báo ở trên)"
                if chosen
                else "chưa chọn kho bí mật; chạy `yomiflow secrets setup`"
            )
            print(f"error: {why}", file=sys.stderr)
            return 2
        if args.action == "set":
            if current.backend == "session":
                print(
                    "error: kho `session` chỉ sống trong một tiến trình, lệnh này thoát là mất; "
                    "dùng keyring hoặc vault",
                    file=sys.stderr,
                )
                return 2
            if isinstance(current, DeferredStore):
                # Password first: in a pipe both lines come from the same stdin.
                current.open()
            value = _ask_secret(f"Giá trị cho {args.name}: ")
            if not value:
                print("error: giá trị trống", file=sys.stderr)
                return 2
            keys.register_secret(value)
            current.set(args.name, value)
            # Short values would be mostly revealed by their last 4 characters.
            tail = f" (…{value[-4:]})" if len(value) >= 12 else ""
            print(f"{args.name}: đã lưu vào {current.backend}{tail}")
        else:
            current.delete(args.name)
            print(f"{args.name}: đã xóa khỏi {current.backend}")
        return 0
    except BackendChoiceNeeded as err:
        print(
            f"error: {err}. Chọn `yomiflow secrets setup --backend vault` (mật khẩu chủ) hoặc "
            "`--backend session` (chỉ trong phiên, mất khi thoát)",
            file=sys.stderr,
        )
        return 2
    except SecretStoreError as err:
        print(f"error: {err}", file=sys.stderr)
        _OUT.fail(type(err).__name__, str(err))
        return exit_code_for(err)
    except KeyboardInterrupt:
        print("\nđã hủy", file=sys.stderr)  # not main()'s "progress is checkpointed"
        return 130


LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def _serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    from yomiflow.sidecar import LOOPBACK_ORIGIN
    from yomiflow.web.app import create_app

    if args.host not in LOOPBACK:
        # The API spends your keys and reads your secret store: never on the network.
        print(f"refusing to listen on {args.host}: use a loopback address", file=sys.stderr)
        return ExitCode.USAGE
    bad = [o for o in args.origin if not LOOPBACK_ORIGIN.fullmatch(o)]
    if bad:
        print(f"--origin must be a loopback http origin, got {bad[0]!r}", file=sys.stderr)
        return ExitCode.USAGE
    # Loopback is not a guard against other local programs; the token is (as for the sidecar).
    token = secrets.token_urlsafe(32)
    netloc = f"[{args.host}]" if ":" in args.host else args.host  # IPv6 needs brackets in URLs
    base = f"http://{netloc}:{args.port}"
    print(f"YomiFlow API: {base}/api/v1  (header: Authorization: Bearer {token})")
    if args.origin:
        dev = f"VITE_API_BASE={base} VITE_API_TOKEN={token}"
        print(f"browser dev: {dev} pnpm --dir desktop/app dev")
    app = create_app(settings, access_token=token, origins=args.origin)
    # log_config=None: uvicorn adds no handlers of its own, so its records reach the root
    # handler that carries the key-redacting filter. An open /api/v1/events stream never ends by
    # itself, so Ctrl-C would wait on it without a shutdown cap (same as the sidecar).
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="warning",
        log_config=None,
        timeout_graceful_shutdown=1,
    )
    return 0


_COMMANDS = {
    "status": _status,
    "inspect": _inspect,
    "reimport": _reimport,
    "estimate": _estimate,
    "bible-import": _bible_import,
    "backup": _backup,
    "queue": _queue,
    "approve": _approve,
    "address-style": _address_style,
    "bible-retranslate": _bible_retranslate,
    "rules": _rules,
    "notebook": _notebook,
    "style": _style,
    "probe": _probe,
    "remove": _remove,
    "restore": _restore,
    "fix-pronouns": _fix_pronouns,
    "retranslate-lines": _retranslate_lines,
    "replace": _replace,
    "refine": _refine,
    "import": _import,
    "list": _list,
    "prescan": _prescan,
    "bible": _bible,
    "translate": _translate,
    "retranslate-scene": _retranslate_scene,
    "qa": _qa,
    "export": _export,
    "run": _run,
    "providers": _providers,
    "secrets": _secrets,
    "chatgpt": _chatgpt,
    "serve": _serve,
}
