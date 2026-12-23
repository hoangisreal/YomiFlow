"""Sidecar for the README screenshots: a small library of invented books, translated offline.

Like ``e2e_server.py`` (same port, token and origin) but the library looks lived in: two series,
a character notebook with address pairs, one translated volume with two QA findings. The text
is written for this script (no copyrighted book anywhere); the "model" is the offline echo
provider with a lookup table, so nothing is paid and no key is needed. The model id is not
``echo``, so the app shows a normal translation rather than a dry run.

Run: ``uv run python desktop/scripts/readme_demo_server.py [--port 8765]``
Used by ``desktop/app/e2e/readme-shots.spec.ts`` (``README_SHOTS=<dir> pnpm e2e readme-shots``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))  # the fixture builder

from support.epub_builder import Chapter, build_epub  # noqa: E402

import yomiflow.engines.translate.dryrun as dryrun  # noqa: E402
from yomiflow.interfaces.cli import main as cli  # noqa: E402
from yomiflow.interfaces.sidecar import create_app  # noqa: E402
from yomiflow.usecases.config import Settings  # noqa: E402

TOKEN = "e2e-" + "t" * 28  # matches VITE_API_TOKEN in playwright.config.ts; test-only
ORIGIN = "http://localhost:5173"
MODEL = "echo:readme-demo"  # echo provider, but not the dry-run model id
SERIES = "The Lantern Keeper's Apprentice"

# (English source, Vietnamese "translation"). A missing translation stays English on purpose:
# QA reports it, and the line Sena speaks uses the wrong pronoun, so the inbox has findings.
LINES: list[tuple[str, str]] = [
    ("Chapter 1: The Lamp That Would Not Light", "Chương 1: Ngọn đèn không chịu sáng"),
    (
        "The last lantern on Willow Street refused to light, and that was how my "
        "apprenticeship began.",
        "Ngọn đèn lồng cuối cùng trên phố Liễu nhất quyết không chịu sáng, và quãng đời học "
        "việc của tôi bắt đầu từ đó.",
    ),
    (
        "“Haruto, you are staring at it as if it owes you money,” Sena said from the top of "
        "the ladder.",
        "“Haruto, cậu nhìn nó như thể nó nợ cậu tiền vậy,” Sena nói vọng xuống từ đầu thang.",
    ),
    (
        "“It does,” I said. “Three nights of overtime, to be exact.”",
        "“Nợ thật mà,” tôi đáp. “Chính xác là ba đêm làm thêm giờ.”",
    ),
    (
        "She climbed down and pressed a match into my palm. “Your turn. I'll hold the "
        "ladder, you collect your debt.”",
        "Cô ấy leo xuống, dúi que diêm vào lòng bàn tay tôi. “Đến lượt cậu. Tớ giữ thang, cậu "
        "đi đòi nợ đi.”",
    ),
    (
        "The flame touched the wick, shivered, and died without a sound.",
        "Ngọn lửa chạm vào bấc, run lên một chút rồi tắt lịm, không một tiếng động.",
    ),
    (
        "Ms. Tsukishiro was waiting for us at the Lantern Hall, a cup of tea cooling in her hands.",
        "Cô Tsukishiro đã đợi chúng tôi ở Lầu Đèn Lồng, tách trà trên tay cô nguội dần.",
    ),
    (
        "“Let me guess,” she said. “Willow Street again?”",
        "“Để cô đoán nhé,” cô nói. “Lại là phố Liễu phải không?”",
    ),
    (
        "“Yes, Ms. Tsukishiro. The wick is new, the oil is fresh, but it will not burn.”",
        "“Vâng, thưa cô. Bấc mới, dầu cũng mới, nhưng nó không chịu cháy ạ.”",
    ),
    (
        "“Then the lamp is not broken, Haruto. It is listening for something.”",
        "“Vậy thì đèn không hỏng đâu, Haruto. Nó đang chờ nghe một điều gì đó.”",
    ),
    (
        "She opened a drawer and laid an old notebook on the table. The cover was stamped "
        "with Ember Script.",
        "Cô mở ngăn kéo, đặt lên bàn một cuốn sổ cũ. Bìa sổ in dấu Hỏa Tự.",
    ),
    ("Chapter 2: A Map Drawn in Chalk", "Chương 2: Tấm bản đồ vẽ bằng phấn"),
    (
        "Rin was sitting on the doorstep when we got home, drawing on the stones with a "
        "piece of chalk.",
        "Khi chúng tôi về đến nhà, Rin đang ngồi trên bậc cửa, cầm mẩu phấn vẽ lên mấy phiến đá.",
    ),
    (
        "“Big sis, look! I drew every lantern in town.”",
        "“Chị ơi, nhìn này! Em vẽ hết mọi ngọn đèn trong thị trấn rồi.”",
    ),
    (
        "Sena knelt beside him. “You missed one, Rin. The one on Willow Street.”",
        "Sena quỳ xuống cạnh thằng bé. “Em sót một cái rồi, Rin. Cái ở phố Liễu ấy.”",
    ),
    (
        "“I didn't miss it,” he said. “That one is asleep, so I didn't draw it.”",
        "“Em không sót đâu,” thằng bé nói. “Cái đó đang ngủ, nên em không vẽ.”",
    ),
    (
        "Sena looked at me. “Haruto, did you hear that?”",
        "Sena nhìn tôi. “Anh Haruto, anh có nghe thấy không?”",  # wrong pair: Sena says cậu
    ),
    ("“I heard,” I said. “Lamps don't sleep.”", ""),  # left in English: QA flags it
    (
        "But somewhere behind us, on Willow Street, a single lantern began to glow.",
        "Nhưng ở đâu đó phía sau chúng tôi, trên phố Liễu, một ngọn đèn lồng lặng lẽ bừng sáng.",
    ),
]
VI = {en: vi for en, vi in LINES if vi}


def _p(text: str) -> str:
    return f"<p>{text}</p>"


def _volume_one() -> list[Chapter]:
    en = [en for en, _ in LINES]
    one = (
        f"<h1>{en[0]}</h1>\n"
        + "\n".join(_p(t) for t in en[1:6])
        + '\n<hr class="section-break"/>\n'
        + "\n".join(_p(t) for t in en[6:11])
    )
    two = f"<h1>{en[11]}</h1>\n" + "\n".join(_p(t) for t in en[12:])
    return [
        Chapter("c1.xhtml", en[0], one),
        Chapter("c2.xhtml", en[11], two),
    ]


def _short_book(title: str, lines: list[str]) -> list[Chapter]:
    return [Chapter("c1.xhtml", title, f"<h1>{title}</h1>\n" + "\n".join(_p(t) for t in lines))]


_SOURCE_LINE = re.compile(r"^\[(\d+)\] (.*)$", re.MULTILINE)


def demo_reply(request: object) -> str:
    """The echo reply, with each source line swapped for its Vietnamese from the table."""
    reply = ECHO(request)  # type: ignore[arg-type]
    if not _SOURCE_LINE.search(reply):
        return reply  # Phase 1 tasks: the empty answers; the notebook is imported below
    return _SOURCE_LINE.sub(lambda m: f"[{m[1]}] {VI.get(m[2].strip(), m[2])}", reply)


ECHO = dryrun.echo_reply
dryrun.echo_reply = demo_reply  # services.runners reads it per run


def _bible() -> dict[str, object]:
    def ch(cid: str, name: str, gender: str, desc: str, **kw: object) -> dict[str, object]:
        return {
            "id": cid,
            "name": name,
            "name_vi": name,  # romanised names stay as they are in Vietnamese editions
            "gender": gender,
            "descriptor": desc,
            "status": "confirmed",
            **kw,
        }

    def edge(
        src: str, dst: str, me: str, you: str, bond: str, age: str, tone: str
    ) -> dict[str, object]:
        # terms_from "user": a pair the reviewer typed, so the notebook shows it as decided
        # rather than "needs review" (services.address_rows).
        return {
            "src": src,
            "dst": dst,
            "self_term": me,
            "other_term": you,
            "status": "confirmed",
            "relation": {"bond": bond, "age": age, "tone": tone},
            "terms_from": "user",
        }

    def term(src: str, dst: str, cat: str = "term") -> dict[str, object]:
        return {"source": src, "target": dst, "category": cat, "status": "confirmed"}

    return {
        "series": SERIES,
        "style_notes": "Giọng kể nhẹ nhàng, hơi hài hước. Giữ hậu tố tên Nhật khi nhân vật dùng.",
        "characters": [
            ch(
                "haruto",
                "Haruto Aoi",
                "male",
                "người kể chuyện, thợ thắp đèn học việc",
                narrator_self="tôi",
                aliases=["Haruto"],
            ),
            ch(
                "sena",
                "Sena Kurose",
                "female",
                "bạn cùng học việc với Haruto",
                ref_in_narration="cô ấy",
                aliases=["Sena"],
            ),
            ch(
                "tsukishiro",
                "Ayame Tsukishiro",
                "female",
                "người thầy ở Lầu Đèn Lồng",
                ref_in_narration="cô",
                aliases=["Tsukishiro"],
            ),
            ch(
                "rin",
                "Rin Kurose",
                "male",
                "em trai Sena, tám tuổi",
                ref_in_narration="thằng bé",
                aliases=["Rin"],
            ),
        ],
        "edges": [
            edge("haruto", "sena", "tớ", "cậu", "friend", "same", "teasing"),
            edge("sena", "haruto", "tớ", "cậu", "friend", "same", "teasing"),
            edge("haruto", "tsukishiro", "em", "cô", "teacher", "younger", "polite"),
            edge("tsukishiro", "haruto", "cô", "em", "teacher", "older", "warm"),
            edge("sena", "rin", "chị", "em", "sibling", "older", "warm"),
            edge("rin", "sena", "em", "chị", "sibling", "younger", "warm"),
        ],
        "glossary": [
            term("Lantern Hall", "Lầu Đèn Lồng", "place"),
            term("Willow Street", "phố Liễu", "place"),
            term("Ember Script", "Hỏa Tự"),
            term("lamplighter", "thợ thắp đèn"),
        ],
    }


def _run(*args: str) -> None:
    code = cli(["--all-models", MODEL, "--yes", *args])
    if code:
        raise SystemExit(f"yomiflow {' '.join(args)} exited {code}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, help="data folder (default: a new temp folder)")
    args = parser.parse_args()
    data = args.data or Path(tempfile.mkdtemp(prefix="yomiflow-readme-"))
    os.environ["XDG_CONFIG_HOME"] = str(data / "config")  # never the user's own config
    os.environ.pop("YOMIFLOW_CONFIG", None)
    os.environ["YOMIFLOW_DATA_DIR"] = str(data)

    books = data / "src"
    v1 = build_epub(books / "lantern-1.epub", _volume_one(), title=f"{SERIES} 1")
    v2 = build_epub(
        books / "lantern-2.epub",
        _short_book("Chapter 1: The Night Market", ["The night market opened at dusk."]),
        title=f"{SERIES} 2",
    )
    snow = build_epub(
        books / "snowfall-1.epub",
        _short_book("Chapter 1: North of Everything", ["The map ended where the snow began."]),
        title="Snowfall at the Edge of the Map 1",
    )
    _run("import", str(v1), "--series", SERIES)
    _run("import", str(v2), "--series", SERIES)
    _run("import", str(snow), "--series", "Snowfall at the Edge of the Map")
    _run("prescan", "1")
    bible = data / "bible.json"
    exported = data / "exported.json"
    _run("bible", "1", "-o", str(exported))
    merged = json.loads(exported.read_text(encoding="utf-8")) | _bible()
    bible.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    _run("bible-import", "1", str(bible))
    _run("approve", "1")
    _run("translate", "1")
    _run("qa", "1")

    settings = Settings(data_dir=data).all_on("echo", "readme-demo")
    app = create_app(TOKEN, origins=[ORIGIN], settings=settings)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
