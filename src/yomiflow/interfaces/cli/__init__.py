"""Command line interface: ``yomiflow <command>`` (``yomiflow.interfaces.cli:main``).

``parser`` defines the commands, ``app`` runs one (settings, paid check, errors, exit codes) and
``output`` writes text or ``--json``. The handlers sit by area in the other modules; ``app``
maps each command to its handler.
"""

from __future__ import annotations

from yomiflow.interfaces.cli.app import main, settings_from
from yomiflow.interfaces.cli.output import ExitCode, exit_code_for
from yomiflow.interfaces.cli.parser import build_parser
from yomiflow.interfaces.cli.servers import LOOPBACK
from yomiflow.interfaces.cli.spending import PAID_COMMANDS

__all__ = [
    "LOOPBACK",
    "PAID_COMMANDS",
    "ExitCode",
    "build_parser",
    "exit_code_for",
    "main",
    "settings_from",
]
