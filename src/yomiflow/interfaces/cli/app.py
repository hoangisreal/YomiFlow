"""Entry point: parse, load settings, refuse an unconfirmed paid run, call the handler."""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.infra.llm.errors import LLMError
from yomiflow.infra.llm.keys import install_log_redaction
from yomiflow.infra.secrets.store import SecretStoreError
from yomiflow.infra.store.errors import (
    AlreadyImportedError,
    NotFoundError,
    StoreError,
    disk_full_named,
)
from yomiflow.infra.system.awake import keep_awake
from yomiflow.interfaces.cli.common import _ask_secret
from yomiflow.interfaces.cli.connections import _probe, _providers, _secrets
from yomiflow.interfaces.cli.exports import _export
from yomiflow.interfaces.cli.log_setup import _console_logging
from yomiflow.interfaces.cli.notebook import (
    _address_style,
    _approve,
    _bible,
    _bible_import,
    _bible_suggest,
    _notebook,
    _prescan,
    _reference,
    _style,
    _translator_notes,
)
from yomiflow.interfaces.cli.output import (
    _OUT,
    ExitCode,
    _final,
    _one_line,
    _say_error,
    _say_warning,
    _utf8_streams,
    exit_code_for,
)
from yomiflow.interfaces.cli.parser import _volume_first, build_parser
from yomiflow.interfaces.cli.review import _qa, _refine, _replace, _review, _rules
from yomiflow.interfaces.cli.servers import _serve, _share
from yomiflow.interfaces.cli.spending import (
    _LONG_COMMANDS,
    _can_ask,
    _confirm_spend,
    _not_confirmed,
    _paid,
    _will_spend,
)
from yomiflow.interfaces.cli.translation import (
    _bible_retranslate,
    _fix_pronouns,
    _queue,
    _retranslate_lines,
    _retranslate_scene,
    _run,
    _translate,
)
from yomiflow.interfaces.cli.volumes import (
    _backup,
    _estimate,
    _import,
    _inspect,
    _list,
    _reimport,
    _remove,
    _restore,
    _status,
)
from yomiflow.usecases.config import ConfigError, ModelChoice, Settings, StepEffort
from yomiflow.usecases.file_log import add_file_log


def settings_from(args: argparse.Namespace) -> Settings:
    # The default config file may be absent (defaults apply); a file the user named must exist,
    # or a typo would run on the default (paid) models without a word.
    if args.config is not None and not args.config.is_file():
        raise ConfigError(f"{args.config}: không tìm thấy tệp")
    env_config = os.environ.get("YOMIFLOW_CONFIG")
    if args.config is None and env_config and not Path(env_config).is_file():
        # Not an error: a fresh setup points it where the app will write its settings later.
        _say_warning(f"YOMIFLOW_CONFIG={env_config} chưa có; dùng cài đặt mặc định")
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
        # For this run, over the levels saved per step; reading ahead keeps its own.
        effort = settings.effort
        kept = StepEffort(prescan_map=effort.prescan_map, prescan_reduce=effort.prescan_reduce)
        settings = settings.model_copy(update={"thinking": args.thinking, "effort": kept})
    if args.dry_run:
        settings = settings.all_on("echo")
    if args.all_models or args.model or args.dry_run:
        settings = settings.pin_models()
    settings.check_models()
    return settings


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_streams()
    parser = build_parser()
    raw = _volume_first(list(sys.argv[1:] if argv is None else argv))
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
                _OUT.fail("UsageError", "tham số không hợp lệ (xem stderr)")
            _OUT.emit(_final(None, parsed))
            return parsed
        if args.command is None:
            parser.print_help()
            _OUT.fail("UsageError", "chưa có lệnh nào")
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
        _OUT.fail("Error", "xem stderr")
    _OUT.emit(_final(args.command, code))
    return code


def _dispatch(args: argparse.Namespace) -> int:
    _console_logging(verbose=args.verbose)
    install_log_redaction()
    try:
        settings = settings_from(args)
    except ConfigError as exc:
        print(f"lỗi cấu hình: {exc}", file=sys.stderr)
        _OUT.fail("ConfigError", str(exc))
        return ExitCode.USAGE
    try:
        settings.ensure_dirs()
    except OSError as exc:  # e.g. --data-dir names a file: one line, not a traceback
        message = f"không dùng được thư mục dữ liệu {settings.data_dir}: {exc.strerror or exc}"
        _say_error(message)
        _OUT.fail("DataDirError", message)
        return ExitCode.USAGE
    add_file_log(settings)
    if (
        _paid(args)
        and not (args.yes or args.budget is not None)
        and not _can_ask()
        and _will_spend(args, settings)
    ):
        # A script or agent must say how much it may spend; a person at a terminal is asked
        # (_confirm_spend).
        message = (
            f"`{args.command}` tốn tiền hoặc hạn mức gói mà không có terminal để hỏi: "
            "thêm --budget USD (mức trần cho mỗi tập) hoặc --yes (dùng ngân sách đã cấu hình)"
        )
        _say_error(message)
        _OUT.fail("ConfirmationRequired", message)
        return ExitCode.USAGE
    from yomiflow.usecases.services import init_secret_store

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
        with disk_full_named():
            # `run` asks by itself, once the book is imported and there is something to estimate.
            if args.command != "run" and not _confirm_spend(args, settings):
                return _not_confirmed()
            if args.command in _LONG_COMMANDS or (_paid(args) and args.command != "probe"):
                with keep_awake(f"yomiflow {args.command}"):
                    return handler(args, settings)
            return handler(args, settings)
    except (LLMError, EpubError, FormatError, StoreError, SecretStoreError) as exc:
        # Typed errors carry no secrets (keys are named, never shown) and no traceback is useful.
        # The class name is for agents (--json "type"), not for the person reading the line.
        message = str(exc)
        if isinstance(exc, NotFoundError):
            message = f"không tìm thấy {message}"  # the error names only what was missing
        if isinstance(exc, AlreadyImportedError):
            message += (
                f"; `yomiflow reimport {exc.volume_id}` để tách đoạn lại, --force để nhập thêm "
                "một bản"
            )
        _say_error(message, newline=True)
        _OUT.fail(type(exc).__name__, message)
        return exit_code_for(exc)
    except (ValueError, OSError) as exc:
        # A rejected value (pydantic, ConfigError) or an unreadable path: one line for a person,
        # the traceback only with -v. Values are the caller's to fix → USAGE.
        if args.verbose:
            raise
        message = _one_line(exc)
        _say_error(message, newline=True)
        _OUT.fail(type(exc).__name__, message)
        return exit_code_for(exc)
    except KeyboardInterrupt:
        print("\nđã dừng; tiến độ đã được lưu, chạy lại đúng lệnh này để làm tiếp", file=sys.stderr)
        _OUT.fail("Interrupted", "đã dừng; tiến độ đã được lưu")
        return ExitCode.INTERRUPTED


_COMMANDS = {
    "status": _status,
    "inspect": _inspect,
    "reimport": _reimport,
    "estimate": _estimate,
    "bible-import": _bible_import,
    "bible-suggest": _bible_suggest,
    "backup": _backup,
    "queue": _queue,
    "approve": _approve,
    "address-style": _address_style,
    "translator-notes": _translator_notes,
    "bible-retranslate": _bible_retranslate,
    "rules": _rules,
    "notebook": _notebook,
    "style": _style,
    "reference": _reference,
    "probe": _probe,
    "remove": _remove,
    "restore": _restore,
    "fix-pronouns": _fix_pronouns,
    "retranslate-lines": _retranslate_lines,
    "replace": _replace,
    "refine": _refine,
    "review": _review,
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
    "serve": _serve,
    "share": _share,
}
