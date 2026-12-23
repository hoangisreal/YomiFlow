"""docs/LOCAL-MODELS.md promises a free run whose text stays on the machine: its config must."""

import re
import tomllib

import pytest
from support.paths import REPO_ROOT

from yomiflow.usecases.config import STAGES, Settings

pytestmark = pytest.mark.contract
_TOML = re.compile(r"^```toml\n(.*?)^```", re.MULTILINE | re.DOTALL)


def test_the_local_config_snippet_sends_no_step_to_the_cloud() -> None:
    page = (REPO_ROOT / "docs/LOCAL-MODELS.md").read_text(encoding="utf-8")
    snippets = _TOML.findall(page)
    assert snippets, "docs/LOCAL-MODELS.md: no ```toml snippet"
    for text in snippets:
        settings = Settings.from_config(tomllib.loads(text), source="docs/LOCAL-MODELS.md")
        chosen = {stage: getattr(settings, stage) for stage in STAGES}
        chosen |= {f"translate[{i}]": c for i, c in enumerate(settings.translate_chain, start=1)}
        remote = {
            stage: str(choice)
            for stage, choice in chosen.items()
            # None: no fallback at all; an unset review model is prescan_reduce, checked here too.
            if choice is not None and not settings.providers[choice.provider].is_local
        }
        assert not remote, f"steps that would leave this machine: {remote}"
