"""Every finding QA can write has a form in the app, or the English UI shows Vietnamese.

Messages are stored in Vietnamese and dismissals are matched by them (``qa/``), so the app
rewords them for display: ``issueText`` in ``locales/vi.ts`` holds the stored wordings, the same
keys in ``en.ts`` what to show. A message changed on one side only fails here.
"""

import ast
import re

import pytest
from support.paths import REPO_ROOT

from yomiflow.content.segment.placeholder import PlaceholderError, skeleton_from_text, validate
from yomiflow.engines.qa.volume_checks import Pushback

pytestmark = pytest.mark.contract
QA = REPO_ROOT / "src" / "yomiflow" / "engines" / "qa"
APP = REPO_ROOT / "desktop" / "app" / "src"
# Values that are text with a form of their own; any other value is a word or a number.
VALUES = {"p.reason()": Pushback("a→b", 3, ("x",), "y", "z").reason()}


def _text(node: ast.expr) -> str:
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) for v in node.values)
    assert isinstance(node, ast.FormattedValue), ast.unparse(node)
    return VALUES.get(ast.unparse(node.value), "7")


def _forms(path: str, start: str, indent: str) -> list[str]:
    """The strings of one object literal in a TypeScript file."""
    source = (APP / path).read_text("utf-8")
    block = source[source.index(f"\n{start}\n") :].split(f"\n{indent}}}", 1)[0]
    return re.findall(r"^\s+\w+: '(.*)',$", block, re.M)


def _has_form(message: str, forms: list[str]) -> bool:
    return any(
        re.fullmatch(".+?".join(re.escape(p) for p in re.split(r"{{\w+}}", f)), message)
        for f in forms
    )


def test_every_qa_message_has_a_form() -> None:
    messages = [
        _text(n.args[3])
        for path in QA.glob("*.py")
        for n in ast.walk(ast.parse(path.read_text("utf-8")))
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "Issue"
    ]
    forms = _forms("locales/vi.ts", "  issueText: {", "  ")
    assert len(messages) >= 20
    assert [m for m in messages if not _has_form(m, forms)] == []


@pytest.mark.parametrize(
    "broken",
    [
        "Anh nói<t2/>.",
        "Anh <t1>nói</t1><t1>x</t1><t2/>.",
        "Anh <t1>nói<t2/>.",
        "Anh <t1/>nói<t2/>.",
        "Anh <t1>nói</t1><t2/><t9/>.",
        "Anh <t1>nói<t2/></t1>.",
        "Anh </t1>nói<t2/>.",
    ],
)
def test_every_tag_problem_has_a_form(broken: str) -> None:
    forms = _forms("lib/text/issueText.ts", "const TAG_PROBLEMS = {", "")
    with pytest.raises(PlaceholderError) as exc:
        validate(skeleton_from_text("He <t1>said</t1><t2/>."), broken)
    assert [p for p in exc.value.problems if not _has_form(p, forms)] == []
