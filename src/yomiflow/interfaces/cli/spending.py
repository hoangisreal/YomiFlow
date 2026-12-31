"""Which commands cost money, and asking a person before the first paid call (ADR-0012)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import NamedTuple

from yomiflow.infra.llm.profiles import PLAN_KINDS
from yomiflow.interfaces.cli.output import _OUT, ExitCode, about_usd, cap_usd
from yomiflow.usecases.config import ModelChoice, Settings, effort_for

# Commands that call a model: a terminal asks first, a script needs --budget or --yes (ADR-0012).
PAID_COMMANDS = frozenset(
    {
        "prescan",
        "translate",
        "retranslate-scene",
        "retranslate-lines",
        "bible-retranslate",
        "bible-suggest",
        "probe",
        "fix-pronouns",
        "refine",
        "review",
        "run",
        "queue",
    }
)
# Commands whose lines may go to a spare model when the translate model refuses or fails.
_WITH_SPARES = frozenset({"translate", "retranslate-scene", "run", "queue"})
# Commands that can run for hours: the computer must not sleep under them.
_LONG_COMMANDS = PAID_COMMANDS - {"probe"}


def _paid(args: argparse.Namespace) -> bool:
    """Whether this invocation calls a model: a paid command, or a paid subcommand."""
    if args.command == "reference":
        return getattr(args, "reference_cmd", None) == "learn"
    return args.command in PAID_COMMANDS


def _spends(
    settings: Settings,
    command: str,
    refine_mode: str | None = None,
    *,
    override_model: bool = False,
    ready_only: bool = False,
    reread: bool = False,
) -> bool:
    """True when a model this command uses, or may turn to, costs money or plan quota.

    ``ready_only`` leaves out a spare model that cannot start here. Off by default: the gate for
    scripts asks before the secret store is open, when nobody knows who has a key.
    ``reread``: translating starts over with reading ahead."""
    from yomiflow.usecases.estimate import in_ollama_cloud, is_local, without_price
    from yomiflow.usecases.services import spare_models

    whole = [settings.translate, *spare_models(settings, ready_only=ready_only)]
    route = [
        settings.translate,
        *settings.translate_chain,
        *([settings.fallback] if settings.fallback else []),
    ]
    prescan = [settings.prescan_map, settings.prescan_reduce]
    eff_mode = refine_mode or settings.refine_mode
    choices = {
        "prescan": prescan,
        "bible-suggest": [settings.prescan_reduce],
        "reference": [settings.prescan_map],  # `reference learn` reads with the map model
        # editor and both use review/prescan_reduce, or the translate model when --model is given
        "refine": [settings.translate]
        + (
            [settings.review or settings.prescan_reduce]
            if eff_mode != "session" and not override_model
            else []
        ),
        "review": [settings.translate]
        if override_model
        else [settings.review or settings.prescan_reduce],
        "translate": whole + (prescan if reread else []),
        "retranslate-scene": whole,
        "run": whole + prescan,
        "queue": whole + prescan,
    }.get(command, route)
    for choice in choices:
        profile = settings.providers.get(choice.provider)
        if profile is None or profile.kind in PLAN_KINDS:
            return True
        if profile.kind == "echo":
            continue
        if profile.requires_key or in_ollama_cloud(choice.model):
            return True
        # A server elsewhere that takes no key: one with a price costs money, the reader's own
        # other computer does not.
        if not is_local(settings, choice) and not without_price(settings, [choice]):
            return True
    return False


def _will_spend(args: argparse.Namespace, settings: Settings, *, ready_only: bool = False) -> bool:
    if args.command == "bible-suggest" and args.request is None:
        return False  # the answer already paid for
    if args.command == "probe":  # it tries one model, which may not be the configured one
        spec = args.probe_model or args.model
        choice = ModelChoice.parse(spec) if spec else settings.translate
        settings = settings.all_on(choice.provider, choice.model)
    return _spends(
        settings,
        args.command,
        getattr(args, "mode", None),
        override_model=bool(args.model),
        ready_only=ready_only,
        reread=getattr(args, "start_over", None) == "reread",
    )


class _Price(NamedTuple):
    usd: float | None  # the money alone; None: a model without a known price
    reasoning: bool = False  # some of it is reasoning
    quota: Sequence[str] = ()  # models on a subscription, which are not in ``usd``


def _spend_estimate(args: argparse.Namespace, settings: Settings) -> _Price | None:
    """What this command may cost; None: there is no estimate for it."""
    from yomiflow.usecases import services
    from yomiflow.usecases.estimate import (
        money_left,
        on_quota,
        phase1_cost,
        reading_ahead,
        reasons,
    )

    if args.command == "queue":
        volumes = services.estimate_series(settings, args.series).volumes
        money = [usd for v in volumes for usd in money_left(settings, v)]
        known = [usd for usd in money if usd is not None]
        return _Price(
            sum(known) if len(known) == len(money) else None,
            any(v.reasoning for v in volumes),
            sorted({m for v in volumes for m in v.quota}),
        )
    if args.command == "bible-suggest":
        seen = services.proposal_view(settings, args.volume_id)
        level = effort_for(settings, "prescan_reduce")
        reasoning = reasons(settings, [(settings.prescan_reduce, "prescan_reduce", level)])
        return _Price(seen.usd, reasoning, [seen.model] if seen.quota else [])
    if args.command not in {"run", "prescan", "translate"}:
        return None
    again = getattr(args, "start_over", None)
    e = services.estimate(settings, args.volume_id, start_over=again)
    if args.command == "prescan":  # asked for by name, it runs again even when done before
        return _Price(
            phase1_cost(settings, e.source_tokens, plan_usd=0.0),
            reasons(settings, reading_ahead(settings)),
            on_quota(settings, (settings.prescan_map, settings.prescan_reduce)),
        )
    p1, p2 = money_left(settings, e)
    if args.command == "translate" and again != "reread":
        # The estimate's own flag may stand for reading ahead, which is not in this price.
        level = effort_for(settings, "translate")
        rough = reasons(settings, [(settings.translate, "translate", level)])
        quota = on_quota(settings, [settings.translate])
        return _Price(p2, rough and e.untranslated_tokens > 0, quota)
    return _Price(None if p1 is None or p2 is None else p1 + p2, e.reasoning, e.quota)


def _can_ask() -> bool:
    """A person can read a question and answer it. With stdout and stderr both sent elsewhere the
    question would land in a file or a pipe, and the command would wait for ever unseen."""
    return sys.stdin.isatty() and (sys.stderr.isatty() or sys.stdout.isatty())


def _confirm_spend(args: argparse.Namespace, settings: Settings) -> bool:
    """Ask a person at a terminal once, before the first paid call (ADR-0012).

    Off a terminal ``_dispatch`` has already refused or been given --budget/--yes. The question
    goes to stderr, so stdout stays clean for a pipe; to stdout when only that is the screen.
    """
    if args.yes or args.budget is not None or args.json or not _paid(args):
        return True
    if not _can_ask():
        return True
    if not _will_spend(args, settings, ready_only=True):
        return True
    from yomiflow.usecases.services import PROBE_BUDGET_USD, spare_models

    parts: list[str] = []
    price = _spend_estimate(args, settings)
    if price is not None:
        if price.usd is None:
            parts.append("chưa ước tính được: có model chưa có giá, mức trần không chặn được")
        elif price.usd or not price.quota:
            parts.append(f"ước tính {about_usd(price.usd)} (để tham khảo, không phải báo giá)")
        if price.quota:
            parts.append(
                f"phần của {', '.join(price.quota)} dùng hạn mức gói, không nằm trong ước tính và "
                "mức trần không chặn được"
            )
        if price.reasoning and price.usd is not None:
            parts.append(
                "đã gồm phần suy luận, chỉ là phỏng chừng: có model suy luận nhiều gấp mấy lần "
                "model khác"
            )
    spares = spare_models(settings) if args.command in _WITH_SPARES else []
    if spares:
        names = ", ".join(map(str, spares))
        parts.append(
            f"câu model dịch từ chối hoặc làm lỗi có thể gửi sang {names} kèm phần chương quanh "
            "đó, chưa ước tính; mức trần không dừng được model chưa rõ giá"
        )
    if args.command == "probe":
        parts.append(f"một lần gọi, mức trần {PROBE_BUDGET_USD:.2f} USD")
    elif settings.budget_usd is None:
        parts.append("không đặt mức trần")
    else:
        parts.append(f"mức trần {cap_usd(settings.budget_usd)} mỗi tập, tính cả phần đã tiêu")
    if getattr(args, "series_budget", None) is not None:
        parts.append(f"mức trần cả bộ {cap_usd(args.series_budget)}")
    screen = sys.stderr if sys.stderr.isatty() else sys.stdout
    print(
        f"`{args.command}` tốn tiền hoặc hạn mức gói: {'; '.join(parts)}\ntiếp tục? [y/N] ",
        end="",
        file=screen,
        flush=True,
    )
    answer = sys.stdin.readline()
    if not answer:  # Ctrl-D leaves the cursor on the question's line
        print(file=screen)
    return answer.strip().lower() in {"y", "yes", "có"}


def _not_confirmed(message: str = "đã hủy, chưa gọi model nào") -> int:
    print(message, file=sys.stderr)
    _OUT.fail("ConfirmationRequired", message)
    return ExitCode.USAGE
