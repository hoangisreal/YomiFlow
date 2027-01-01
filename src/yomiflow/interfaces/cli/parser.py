"""The argparse definition of every command, with Vietnamese usage errors."""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from typing import NoReturn, get_args

from yomiflow import __version__
from yomiflow.infra.llm.types import Thinking
from yomiflow.interfaces.cli.output import ExitCode
from yomiflow.usecases.config import MAX_CONCURRENCY

_SOURCE_LANG_HELP = "language of the book: auto (default: dc:language and the text), en, ja"


def _volume_number(text: str) -> int:
    """``--volume``: a whole number from 1 to 9999 (argparse says so and exits 2 otherwise)."""
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"không phải số nguyên: {text!r}") from None
    if not 1 <= n <= 9999:
        raise argparse.ArgumentTypeError(f"phải từ 1 đến 9999, không phải {n}")
    return n


def _budget(text: str) -> float:
    """A USD cap: nan compares false to every cost, so it (and inf) would switch the cap off."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"không phải số: {text!r}") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"phải là một số USD hữu hạn ≥ 0, không phải {text!r}")
    return value


def _concurrency(text: str) -> int:
    value = _at_least_one(text)
    if value > MAX_CONCURRENCY:
        raise argparse.ArgumentTypeError(f"tối đa {MAX_CONCURRENCY}, không phải {text!r}")
    return value


def _at_least_one(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"không phải số nguyên: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"phải từ 1 trở lên, không phải {text!r}")
    return value


# argparse's own error texts (Python 3.14), in Vietnamese; anything not listed stays as is.
_ARGPARSE_VI: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), repl)
    for pattern, repl in (
        (r"^unrecognized arguments: ", "tham số không nhận ra: "),
        (r"^the following arguments are required: ", "thiếu tham số bắt buộc: "),
        (r"^one of the arguments (.*) is required$", r"cần một trong các tham số \1"),
        (r"^argument (\S+): ", r"tham số \1: "),
        (
            r"invalid choice: (.*), maybe you meant (.*)\? \(choose from (.*)\)$",
            r"lựa chọn không hợp lệ: \1, có phải ý bạn là \2? (chọn một trong: \3)",
        ),
        (
            r"invalid choice: (.*) \(choose from (.*)\)$",
            r"lựa chọn không hợp lệ: \1 (chọn một trong: \2)",
        ),
        (r"invalid int value: (.*)$", r"không phải số nguyên: \1"),
        (r"invalid float value: (.*)$", r"không phải số: \1"),
        (r"invalid (\S+) value: (.*)$", r"giá trị không hợp lệ: \2"),
        (r"expected one argument$", "cần một giá trị"),
        (r"expected at most one argument$", "cần nhiều nhất một giá trị"),
        (r"expected at least one argument$", "cần ít nhất một giá trị"),
        (r"not allowed with argument (\S+)$", r"không dùng chung được với \1"),
        (r"ignored explicit argument (.*)$", r"không nhận giá trị \1"),
        (r"^ambiguous option: (\S+) could match (.*)$", r"tùy chọn mơ hồ: \1 có thể là \2"),
    )
)


def _argparse_vi(message: str) -> str:
    for pattern, repl in _ARGPARSE_VI:
        message = pattern.sub(repl, message)
    return message


class _Parser(argparse.ArgumentParser):
    """argparse with the CLI's Vietnamese error prefix and texts (subcommands inherit it)."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(ExitCode.USAGE, f"{self.prog}: lỗi: {_argparse_vi(message)}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="yomiflow",
        description="Translate English and Japanese light-novel EPUBs into Vietnamese EPUBs.",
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
        choices=get_args(Thinking),
        help="reasoning effort for translate/refine/review (overrides [run] and [effort])",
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
        help="confirm a paid command without being asked (or pass --budget)",
    )
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("status", help="progress, cost and recent jobs of a volume")
    p.add_argument("volume_id", type=int)

    p = sub.add_parser("inspect", help="show chapters/scenes/segments of a book (no state)")
    p.add_argument("epub", type=Path)
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")
    p.add_argument(
        "--source-lang", choices=["auto", "en", "ja"], default="auto", help=_SOURCE_LANG_HELP
    )

    p = sub.add_parser(
        "import", help="add a book to the library (EPUB, TXT; MOBI/AZW3/DOCX/FB2 via Calibre)"
    )
    p.add_argument("epub", type=Path)
    p.add_argument("--series", required=True)
    p.add_argument("--volume", type=_volume_number, help="1-9999 (default: from the title)")
    p.add_argument("--title")
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")
    p.add_argument(
        "--source-lang", choices=["auto", "en", "ja"], default="auto", help=_SOURCE_LANG_HELP
    )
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
    p.add_argument(
        "--compact-reduce",
        action="store_true",
        help="use the compact reduce prompt (red-v5-compact) for token savings / A/B testing",
    )

    p = sub.add_parser("bible", help="print the series bible of a volume as JSON")
    p.add_argument("volume_id", type=int)
    p.add_argument("-o", "--output", type=Path, help="write the JSON to a file instead")
    what = p.add_mutually_exclusive_group()
    what.add_argument(
        "--review",
        action="store_true",
        help="list address pairs to review (unsure ones first) instead of the JSON",
    )
    what.add_argument(
        "--share",
        action="store_true",
        help="a file for somebody else: no quotes of the book (read it with bible-import --merge)",
    )

    p = sub.add_parser("bible-import", help="replace a series bible with a JSON file")
    p.add_argument("volume_id", type=int)
    p.add_argument("file", type=Path)
    how = p.add_mutually_exclusive_group()
    how.add_argument(
        "--force",
        action="store_true",
        help="replace it even if the bible changed since the file was exported",
    )
    how.add_argument(
        "--merge",
        action="store_true",
        help="add what a shared file (bible --share) has and this one lacks; yours is kept",
    )

    p = sub.add_parser(
        "bible-suggest",
        help="paid: a model turns what you ask for into changes to the bible, shown first",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument(
        "request",
        nargs="?",
        help="what the bible should say, in your own words; without it: the last answer, free",
    )
    p.add_argument("--apply", action="store_true", help="save the changes, except deletions")
    p.add_argument(
        "--proposal",
        metavar="ID",
        help="with --apply and no request: the answer to save, by the id it was shown with",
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
        "translator-notes",
        help="translator's notes as EPUB footnotes for the series (off by default)",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("state", nargs="?", choices=["on", "off"], help="omit to show the current one")

    p = sub.add_parser(
        "bible-retranslate",
        help="retranslate every scene where these characters appear (after a notebook change)",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("characters", nargs="+", help="character ids or names from the notebook")

    p = sub.add_parser(
        "rules",
        help="post-translation replacement rules: list (default), add, rm, apply, suggest",
        usage="yomiflow rules VOLUME_ID [list|add|rm|preview|apply|suggest] ...",
    )
    p.add_argument("volume_id", type=int)
    rules_sub = p.add_subparsers(dest="rules_cmd")
    rules_sub.add_parser("list", help="list the rules (the default)")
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
    rp = rules_sub.add_parser(
        "suggest",
        help="rules and notebook terms suggested by your repeated hand edits (free, offline)",
    )
    rp.add_argument(
        "--min-count", type=int, default=2, help="lines a change must appear in (default 2)"
    )

    p = sub.add_parser(
        "notebook",
        help="notebook stats and shared term sets: usage (default), lines, termsets, "
        "import, export",
        usage="yomiflow notebook VOLUME_ID [usage|lines|termsets|import|export] ...",
    )
    p.add_argument("volume_id", type=int)
    nb_sub = p.add_subparsers(dest="notebook_cmd")
    nb_sub.add_parser("usage", help="how often each notebook entry appears (the default)")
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
        "style",
        help="style-note presets: list (default), apply to a series, save, rm",
        usage="yomiflow style VOLUME_ID [list|apply|save|rm] ...",
    )
    p.add_argument("volume_id", type=int)
    st_sub = p.add_subparsers(dest="style_cmd")
    st_sub.add_parser("list", help="list the presets (the default)")
    sp = st_sub.add_parser("apply", help="fill the series' style notes from a preset")
    sp.add_argument("name")
    sp.add_argument("--append", action="store_true", help="add after the current notes")
    sp = st_sub.add_parser("save", help="save your own preset (text, or @file)")
    sp.add_argument("name")
    sp.add_argument("text")
    sp = st_sub.add_parser("rm", help="delete one of your presets")
    sp.add_argument("name")

    p = sub.add_parser(
        "reference",
        help="learn from your own Vietnamese translation of a volume: status (default), add, "
        "learn (paid), examples, remove",
    )
    p.add_argument("volume_id", type=int)
    ref_sub = p.add_subparsers(dest="reference_cmd")
    rp = ref_sub.add_parser(
        "add", help="align an EPUB/TXT translation from your disk with the volume (free, local)"
    )
    rp.add_argument("path", type=Path)
    ref_sub.add_parser(
        "learn", help="paid: names, terms and address words → notebook proposals to review"
    )
    rp = ref_sub.add_parser("examples", help="style examples for the translate prompt")
    group = rp.add_mutually_exclusive_group()
    group.add_argument("--auto", action="store_true", help="pick a few dialogue-rich passages")
    group.add_argument("--set", nargs="+", metavar="ID", help="use these candidate ids, in order")
    group.add_argument("--clear", action="store_true", help="no style examples")
    ref_sub.add_parser("remove", help="delete the stored alignment (the notebook keeps entries)")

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
    p.add_argument(
        "--chapters",
        type=int,
        nargs="+",
        action="extend",
        help="chapter ordinals (default: all)",
    )
    p.add_argument(
        "--core-v2",
        action="store_true",
        help="experimental native scene windows (requires yf_context)",
    )
    p.add_argument(
        "--dynamic-bible",
        action="store_true",
        help="keep core characters/glossary in system prompt; match rare entries per scene",
    )
    p.add_argument(
        "--compact-tags",
        action="store_true",
        help="use compact utterance-tag rules (-compact) for token savings / A/B testing",
    )
    p.add_argument(
        "--start-over",
        choices=["keep", "reread"],
        help="translate again from nothing, hand edits aside: with the notebook as it is, or "
        "after reading the volume ahead again; run again, it goes on where it stopped",
    )
    p.add_argument(
        "--fresh",
        action="store_true",
        help="with --start-over: do every line again even if an earlier start-over is unfinished",
    )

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
    p.add_argument(
        "--standalone",
        action="store_true",
        help="use compact ±2-line windows when <=12 lines/scene are flagged (avoids full replay)",
    )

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
    p.add_argument(
        "--chapters",
        type=int,
        nargs="+",
        action="extend",
        help="chapter ordinals (default: all)",
    )
    p.add_argument("--force", action="store_true", help="re-refine scenes already checkpointed")
    p.add_argument(
        "--mode",
        choices=["session", "editor", "both"],
        default=None,
        help="session: self-review in the cached translation session (cheap); "
        "editor: standalone strong editor model (review/prescan_reduce, ~5x the cost); "
        "both: session, then the editor model on scenes that still have a finding; "
        "default: settings.refine_mode",
    )
    p.add_argument(
        "--policy",
        choices=["all", "flagged", "dialogue"],
        default=None,
        help="which scenes to refine (default: settings.refine_policy)",
    )

    p = sub.add_parser(
        "review",
        help="autonomous AI review: editor refine, Auto-Resolve QA loop, consistency, audit",
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("--no-editor", action="store_true", help="skip the standalone editor pass")
    p.add_argument("--no-resolve", action="store_true", help="skip the Auto-Resolve QA loop")
    p.add_argument(
        "--read",
        choices=["sample", "whole"],
        help="score a few lines of each chapter, or read every line and list what is wrong "
        "(default: settings.review_depth)",
    )
    p.add_argument(
        "--no-audit", action="store_true", help="skip LLM chapter quality scoring and --read"
    )
    p.add_argument("--max-rounds", type=int, default=2, help="max Auto-Resolve rounds (default 2)")

    p = sub.add_parser("export", help="write the Vietnamese EPUB")
    p.add_argument("volume_id", type=int)
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        help="an .epub file, or a folder (created if missing) that gets '<series> - T01 (vi).epub'",
    )
    p.add_argument("--title", help="Vietnamese title for the exported book")
    p.add_argument(
        "--bilingual",
        action="store_true",
        help="keep each original paragraph above its translation; file '... (vi) (song ngữ).epub'",
    )
    p.add_argument(
        "--font",
        help="embedded font preset: book, liberation-serif, open-sans, or custom:<id> (ADR-0022)",
    )
    p.add_argument("--font-size", type=int, help="base body font size in %% (80-150)")
    p.add_argument("--line-height", type=float, help="body line height (1.1-2.4)")
    p.add_argument("--align", choices=["default", "justify", "left"], help="paragraph alignment")
    p.add_argument("--indent", type=float, help="first-line paragraph indent in em (0-3.5)")
    p.add_argument("--paragraph-gap", type=float, help="space below paragraphs in em (0-2.0)")
    p.add_argument(
        "--no-subset", action="store_true", help="embed the full font without subsetting"
    )

    p = sub.add_parser(
        "reimport", help="re-segment a volume (its source or a fixed EPUB), keeping translations"
    )
    p.add_argument("volume_id", type=int)
    p.add_argument("epub", type=Path, nargs="?", help="fixed book (e.g. Sigil); default: source")
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")
    p.add_argument(
        "--source-lang",
        choices=["auto", "en", "ja"],
        default="auto",
        help="language of the book: auto (default: keep the volume's), en, ja",
    )
    p.add_argument(
        "--force", action="store_true", help="replace the volume even with a book that differs"
    )

    p = sub.add_parser("run", help="import + prescan + translate + export in one go")
    p.add_argument("epub", type=Path)
    p.add_argument("--series", required=True)
    p.add_argument("--volume", type=_volume_number, help="1-9999 (default: from the title)")
    p.add_argument("-o", "--output", type=Path)
    p.add_argument("--encoding", help="text encoding of a TXT file (default: detect)")
    p.add_argument(
        "--source-lang", choices=["auto", "en", "ja"], default="auto", help=_SOURCE_LANG_HELP
    )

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

    p = sub.add_parser(
        "share",
        help="share exported books (out/) read-only over OPDS on the home network until Ctrl+C",
    )
    p.add_argument(
        "--port", type=int, default=None, help="LAN port (default: [run] opds_port, 8789)"
    )
    return parser


# Commands written `<command> VOLUME_ID <action>`; people also type `<command> <action> VOLUME_ID`.
_VOLUME_FIRST: dict[str, frozenset[str]] = {
    "rules": frozenset({"list", "add", "rm", "preview", "apply", "suggest"}),
    "notebook": frozenset({"usage", "lines", "termsets", "import", "export"}),
    "style": frozenset({"list", "apply", "save", "rm"}),
}


def _volume_first(raw: list[str]) -> list[str]:
    """Accept `notebook usage 1` as `notebook 1 usage` (the help used to read that way)."""
    for i, token in enumerate(raw[:-2]):
        actions = _VOLUME_FIRST.get(token)
        if actions is None or (i and raw[i - 1] == "--data-dir"):
            continue
        if raw[i + 1] in actions and raw[i + 2].isdigit():
            raw[i + 1], raw[i + 2] = raw[i + 2], raw[i + 1]
        break
    return raw
