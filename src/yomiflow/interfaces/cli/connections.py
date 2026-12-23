"""Commands for AI connections and keys: providers, probe, chatgpt, secrets."""

from __future__ import annotations

import argparse
import sys

from yomiflow.infra.llm.profiles import PLAN_KINDS
from yomiflow.interfaces.cli.common import _ask_secret
from yomiflow.interfaces.cli.output import _OUT, ExitCode, _result, _say_error, exit_code_for
from yomiflow.usecases.config import Settings


def _probe(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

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


def _providers(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.llm.keys import key_source
    from yomiflow.infra.llm.price_cache import cached_prices_for
    from yomiflow.infra.llm.pricing import price_for
    from yomiflow.infra.llm.profiles import vendor_of

    chain = [("  then", c) for c in settings.translate_chain]
    stages = [(s, getattr(settings, s)) for s in ("translate", "prescan_map", "prescan_reduce")]
    for stage, choice in [stages[0], *chain, *stages[1:], ("fallback", settings.fallback)]:
        if choice is None:
            print(f"{stage:<15} (none)")
            continue
        profile = settings.providers[choice.provider]
        fetched = cached_prices_for(settings.price_cache_file, choice.provider) or None
        priced = (
            price_for(
                choice.model,
                extra=profile.prices,
                vendor=vendor_of(profile),
                fetched=fetched,
            )
            is not None
        )
        note = "  (subscription plan quota)" if profile.kind in PLAN_KINDS else ""
        if not priced and not note:
            note = "  (no upfront price: billed per usage.cost / provider limit)"
        print(f"{stage:<15} {choice}{note}")
    print()
    for name, p in sorted(settings.providers.items()):
        if p.kind == "echo":
            continue
        if p.kind in {"cli", "acp"}:
            from yomiflow.infra.llm.cli import cli_available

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
    from yomiflow.infra.llm.connections import list_connections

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


def _chatgpt(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.llm.connections import chatgpt_connection
    from yomiflow.usecases import services

    if args.action == "login":
        if args.json:
            message = "`chatgpt login` cần trình duyệt: hãy chạy không kèm --json"
            _say_error(message)
            _OUT.fail("UsageError", message)
            return ExitCode.USAGE

        def show(url: str) -> None:
            print(f"Đăng nhập ChatGPT trong trình duyệt (nếu không tự mở, mở link này):\n{url}")
            services.chatgpt._open_browser(url)

        try:
            services.chatgpt_login(show)
            print("Đã đăng nhập ChatGPT.")
        except services.SecretActionError as exc:
            # No secret store to keep the tokens in: say how to choose one.
            message = f"{exc}; hãy chạy `yomiflow secrets setup` trước"
            _say_error(message, newline=True)
            _OUT.fail(type(exc).__name__, message)
            return ExitCode.AUTH
    elif args.action == "logout":
        try:
            services.chatgpt_sign_out()
        except services.SecretActionError as exc:
            _say_error(str(exc), newline=True)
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
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.backend import (
        VAULT_FILE,
        BackendChoiceNeeded,
        DeferredStore,
        load_state,
        setup,
    )
    from yomiflow.infra.secrets.store import SecretStoreError
    from yomiflow.usecases.services import MIN_NEW_PASSWORD_LEN, secrets_dir

    root = secrets_dir()
    if args.json and (args.action == "set" or (args.action == "setup" and args.backend == "vault")):
        # These read a password or a key from the user; --json promises no prompt.
        message = f"`secrets {args.action}` cần nhập dữ liệu: hãy chạy không kèm --json"
        _say_error(message)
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
                    _say_error("mật khẩu chủ không được để trống")
                    return 2
                if not exists and len(password) < MIN_NEW_PASSWORD_LEN:
                    _say_error(f"mật khẩu chủ mới cần ít nhất {MIN_NEW_PASSWORD_LEN} ký tự")
                    return 2
                if not exists and password != _ask_secret("Nhập lại mật khẩu chủ: "):
                    _say_error("mật khẩu nhập lại không khớp")
                    return 2
            store = setup(root, backend, password=password)
            keys.set_secret_store(store)
            print(f"backend: {store.backend}")
            if previous and previous != store.backend:
                print(f"lưu ý: khóa đã lưu trong {previous} không được chuyển sang; nhập lại")
            return 0
        if not args.name:
            _say_error(f"`secrets {args.action}` cần TÊN, ví dụ DEEPSEEK_API_KEY")
            return 2
        current = keys.secret_store()
        if current is None:
            chosen = load_state(root).choice
            why = (
                f"kho đã chọn ({chosen}) chưa mở được (xem cảnh báo ở trên)"
                if chosen
                else "chưa chọn kho bí mật; chạy `yomiflow secrets setup`"
            )
            _say_error(str(why))
            return 2
        if args.action == "set":
            if current.backend == "session":
                _say_error(
                    "kho `session` chỉ sống trong một tiến trình, lệnh này thoát là mất; "
                    "dùng keyring hoặc vault"
                )
                return 2
            if isinstance(current, DeferredStore):
                # Password first: in a pipe both lines come from the same stdin.
                current.open()
            value = _ask_secret(f"Giá trị cho {args.name}: ")
            if not value:
                _say_error("giá trị trống")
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
        _say_error(
            f"{err}. Chọn `yomiflow secrets setup --backend vault` (mật khẩu chủ) hoặc "
            "`--backend session` (chỉ trong phiên, mất khi thoát)"
        )
        return 2
    except SecretStoreError as err:
        _say_error(str(err))
        _OUT.fail(type(err).__name__, str(err))
        return exit_code_for(err)
    except KeyboardInterrupt:
        print("\nđã hủy", file=sys.stderr)  # not main()'s "progress is checkpointed"
        return 130
