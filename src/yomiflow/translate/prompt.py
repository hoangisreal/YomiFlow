"""Phase 2 prompt: 3 cache tiers with a byte-stable prefix.

Tier 1 (system, whole volume): style guide, output format, characters, glossary.
Tier 2 (first user turn, per chapter part): address edges in force + the full source text.
Tier 3 (per scene): "translate paragraphs [a] [b] …", appended after the previous scenes' turns.
Rendering is deterministic so identical inputs give identical bytes (and provider cache hits).
"""

from __future__ import annotations

from collections.abc import Sequence

from yomiflow.bible.model import (
    Bible,
    Character,
    Edge,
    render_characters,
    render_edges,
    render_glossary,
)

# p2-v6 adds the translator's-notes section (ADR-0019); p2-v7 adds style examples from a
# reference translation (ADR-0017). Neither is sent unless opted in, so a plain series still
# gets the exact p2-v5 bytes and keeps that version in its cache keys.
PROMPT_VERSION = "p2-v7"
NOTES_PROMPT_VERSION = "p2-v6"
EXAMPLES_PROMPT_VERSION = "p2-v7-ex"
PLAIN_PROMPT_VERSION = "p2-v5"
REFINE_PROMPT_VERSION = "ref-v5"
ACK = "Đã đọc."
TRANSLATE_HEADER = "TASK: translate"
REQUEST_PREFIX = "Dịch các đoạn:"
REPAIR_PREFIX = "Viết lại các đoạn:"

STYLE_GUIDE = """Bạn là dịch giả light novel Anh → Việt có nghề. Bản tiếng Anh thường dịch từ tiếng Nhật; hãy
viết như một bản dịch tiếng Việt xuất bản tốt, không phải "văn convert" hay "văn AI".

## Văn phong
- Dịch ý, viết lại thành câu tiếng Việt tự nhiên; không bám trật tự từ tiếng Anh. Không thêm, bớt hay đảo ngược ý (chú ý cấu trúc giả định “I'd do…”, phủ định “doubt”, vai người nói/người nghe trong thoại).
- Thành ngữ và chơi chữ tiếng Anh: LUÔN chuyển sang cách diễn đạt tự nhiên tương đương của tiếng Việt, TUYỆT ĐỐI không dịch nghĩa đen kiểu “văn dịch” (ví dụ “God forbid” ≠ “Chúa cấm”, “eleventh hour” ≠ “giờ thứ mười một”, “goose is cooked” ≠ “con vịt chín”, “you lost me” ≠ “làm anh lạc lối”, “Excuse me?” trong thoại = “Hả?”/“Gì cơ?”, “I'll take it” = “Chốt luôn”, “All work and no play makes Jack…” = “học mà không chơi đánh rơi tuổi trẻ”). Nếu câu chơi chữ không giữ được nghĩa kép thì thoát ý cho trọn mạch, không để câu vô nghĩa.
- Giữ giọng từng nhân vật (cộc lốc, lễ phép, ngây ngô, khoa trương…) và nhịp hài của nguyên tác.
- Lược chủ ngữ/đại từ khi tiếng Việt cho phép; tránh lặp “anh ta”, “cô ấy”, “cô nàng”, “nó” liên tục. Không lặp “cô nàng” trong các câu liền nhau; ưu tiên dùng tên nhân vật hoặc lược chủ ngữ, và đổi sang “cô ấy” khi không khí nghiêm túc, buồn hoặc lắng đọng (không dùng “cô nàng” ở đoạn xúc động).
- Tránh: “một cách + tính từ”, “được/bị” thừa, “của” thừa, “việc” mở đầu câu, chuỗi “đã đang sẽ”,
  lạm dụng từ Hán-Việt khi có từ thuần Việt, các cụm sáo rỗng (“không khỏi”, “khẽ”, “bất giác” dày đặc).
- Thán từ, tượng thanh: chuyển sang tiếng Việt tự nhiên (Hả?, Ơ, Ừm, Chậc, Bụp…).
- Kính ngữ tiếng Nhật (-san, -sama, -chan, senpai…) giữ như bản tiếng Anh trừ khi bảng thuật ngữ quy định khác.
- Xưng hô: theo đúng bảng xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B). Lời kể dùng cách gọi
  ngôi thứ ba trong bảng nhân vật (anh ấy, cô ấy, cậu ta…). Với cặp chưa có trong bảng (nhất là bạn bè,
  bạn học cùng lứa): KHÔNG tự dùng anh/em cho nam–nữ chưa yêu nhau hay không chênh bậc; mặc định dùng
  xưng hô ngang hàng không phân biệt giới tính (tôi/cậu, tớ/cậu, mình/cậu). Chỉ lệch khi ngữ cảnh buộc
  phải lệch và phải ghi chú lệch. Lời đóng vai, diễn lại cảnh, trích lời phim/truyện hay nhại người khác
  dùng xưng hô của VAI đó (vd. cảnh cầu hôn: anh/em), ghi `|p=…` — không ép theo bảng của người nói thật.
- Dấu câu & thẻ drop-cap: thống nhất ngoặc kép cong “…” xuyên suốt (không đổi sang ngoặc thẳng "..."), đóng mở đủ cặp; dùng “…” cho dấu lửng. Khi đầu đoạn có thẻ tách chữ kiểu `<t1>“I</t1><t2>’M…</t2>`, chèn dấu cách tiếng Việt giữa hai thẻ (`<t1>“Tôi</t1> <t2>tự hào…</t2>`) để không dính chữ."""

FORMAT_RULES = """## Định dạng trả lời (bắt buộc)
- Mỗi đoạn được yêu cầu đúng MỘT dòng: `[n] bản dịch`. Không gộp, không tách, không bỏ đoạn, không
  thêm lời bình hay tiêu đề.
- Thẻ `<tN>…</tN>` và `<tN/>` là định dạng gốc (nghiêng, đậm, chú thích, xuống dòng…): giữ đủ từng thẻ,
  đúng số, đúng lồng nhau; được dời vị trí cho hợp câu tiếng Việt. Không tự tạo thẻ mới.
- Với mỗi lời nói/ý nghĩ được liệt kê, thêm ghi chú cuối dòng: `⟦n#k|người nói>người nghe⟧` dùng mã
  nhân vật; người nghe có thể là `*group` (nhiều người) hoặc `self` (tự nghĩ/độc thoại); `?` nếu không rõ.
  Chỉ khi cố ý dùng xưng hô khác bảng thì thêm `|p=tự xưng/gọi`, ví dụ `⟦12#2|kz>aq|p=tao/mày⟧`.
Ví dụ:
[12] “Này, <t1>đợi đã</t1>!” Tôi gọi với theo. “Cậu định đi đâu?” ⟦12#1|kz>aq⟧ ⟦12#2|kz>aq⟧
[13] Không ai trả lời."""


# Notes per chapter the engine keeps (ADR-0019); the prompt asks for fewer, the code enforces.
TRANSLATOR_NOTES_PER_CHAPTER = 5
TRANSLATOR_NOTE_MAX_WORDS = 40

TRANSLATOR_NOTES_RULES = f"""## Chú thích của người dịch (tùy chọn)
- Được thêm chú thích ngắn cho người đọc ở cuối dòng của đoạn cần chú thích, sau các ghi chú lời
  nói, đúng dạng `⟦n#tn|nội dung⟧` (n là số của chính đoạn đó). Mỗi đoạn tối đa một chú thích.
- Chỉ chú thích điều người đọc Việt không tự hiểu được: chơi chữ không giữ được khi dịch, món ăn,
  kính ngữ, phong tục, tham chiếu văn hóa Nhật. Không chú thích điều đã rõ trong câu hay đã chú
  thích trước đó.
- Rất ít: thường không có, nhiều nhất {TRANSLATOR_NOTES_PER_CHAPTER} chú thích cả chương.
  Viết bằng tiếng Việt, không quá {TRANSLATOR_NOTE_MAX_WORDS} từ, trên một dòng, không dùng
  dấu ⟦ ⟧ bên trong.
Ví dụ:
[14] Cô ấy đưa tôi một hộp onigiri. ⟦14#tn|Onigiri: cơm nắm kiểu Nhật, thường bọc rong biển.⟧"""


def prompt_version(bible: Bible) -> str:
    """Version of the system prompt this bible gets: every combination of opt-in sections gets
    its own cache key, while a plain series keeps the p2-v5 bytes and version unchanged."""
    if bible.translator_notes and bible.style_examples:
        return PROMPT_VERSION
    if bible.style_examples:
        return EXAMPLES_PROMPT_VERSION
    if bible.translator_notes:
        return NOTES_PROMPT_VERSION
    return PLAIN_PROMPT_VERSION


def system_prompt(bible: Bible) -> str:
    parts = [
        TRANSLATE_HEADER,
        STYLE_GUIDE,
        FORMAT_RULES,
        *([TRANSLATOR_NOTES_RULES] if bible.translator_notes else []),
        "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)",
        render_characters(bible),
        "## Thuật ngữ",
        render_glossary(bible),
    ]
    if bible.style_notes.strip():
        parts += ["## Ghi chú của biên tập", bible.style_notes.strip()]
    if bible.style_examples:
        # Only when the series has some: without them the prompt is byte-identical to p2-v5,
        # so the user's earlier translations and caches of other series are unaffected.
        parts += [STYLE_EXAMPLES_HEADING, render_style_examples(bible)]
    return "\n\n".join(parts)


STYLE_EXAMPLES_HEADING = "## Văn mẫu của bộ truyện"


def render_style_examples(bible: Bible) -> str:
    """The user's chosen passages of an earlier Vietnamese translation (ADR-0017).

    Labelled as voice and address to imitate, never text to reuse: the passages come from
    another book of the series, so copying a sentence would be wrong anyway.
    """
    lines = [
        "Trích bản dịch tiếng Việt các tập trước mà người đọc đã quen. Bắt chước giọng văn, nhịp "
        "câu, cách xưng hô và cách gọi tên; KHÔNG chép lại câu nào."
    ]
    for n, ex in enumerate(bible.style_examples, start=1):
        lines.append(
            f"Mẫu {n}\nEN: {' '.join(ex.source.split())}\nVI: {' '.join(ex.target.split())}"
        )
    return "\n\n".join(lines)


def chapter_message(
    *,
    title: str,
    part: int,
    parts: int,
    source_lines: Sequence[tuple[int, str]],
    bible: Bible,
    edges: list[Edge],
    narrators: list[str],
    narrator: Character | None = None,
    scene_starts: frozenset[int] = frozenset(),
    previous: Sequence[tuple[int, str, str]] = (),
) -> str:
    """Tier 2: pronoun table, narrator, the part's source and, for part 2+, how part 1 ended.

    ``scene_starts`` are ordinals that open a scene after the first one (a time/place break the
    model should see); ``previous`` is (ordinal, source, translation) from the end of the
    previous part, so a new session keeps the voice and pronouns already used.
    """
    # One plain line: a title with line breaks or a leading "#" cannot open its own section.
    title = " ".join(title.split()).lstrip("#").strip()
    head = f"# {title}" + (f" (phần {part}/{parts})" if parts > 1 else "")
    out = [head, "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)", render_edges(bible, edges)]
    if narrator is not None:
        self_term = (
            f", xưng “{narrator.narrator_self}” trong lời kể" if narrator.narrator_self else ""
        )
        out += [
            "## Người kể",
            f"Người kể chương này: {narrator.code} ({narrator.name}){self_term}. "
            "Lời kể ngôi thứ nhất (“I”) là của nhân vật này, trừ khi một cảnh cho thấy rõ "
            "người kể khác (đổi góc nhìn).",
        ]
    elif narrators:
        out += ["## Người kể ngôi thứ nhất", "\n".join(f"- {n}" for n in narrators)]
    if previous:
        tail = "\n".join(f"EN {n}: {src}\nVI {n}: {vi}" for n, src, vi in previous)
        out += [
            "## Cuối phần trước (đã dịch; giữ giọng, xưng hô và cách gọi tên như vậy)",
            tail,
        ]
    body: list[str] = []
    for n, text in source_lines:
        if n in scene_starts:
            body.append("— Cảnh mới —")
        body.append(f"[{n}] {text}")
    out += ["## Nguyên văn (đánh số đoạn)", "\n".join(body)]
    out.append("Tôi sẽ yêu cầu dịch lần lượt từng cảnh. Chỉ dịch các đoạn được yêu cầu.")
    return "\n\n".join(out)


def scene_request(
    scene_no: int, ordinals: Sequence[int], utterances: Sequence[str], pairs: str = ""
) -> str:
    """Tier 3. ``pairs`` repeats the pronoun pairs of this scene's characters: the full table
    sits tens of thousands of tokens back by the later scenes, and models drift from it."""
    lines = [f"Cảnh {scene_no}. {REQUEST_PREFIX} " + " ".join(f"[{n}]" for n in ordinals)]
    if utterances:
        lines.append("Ghi chú lời nói cho: " + " ".join(utterances))
    if pairs:
        lines.append("Xưng hô trong cảnh này (A→B: A tự xưng / A gọi B):\n" + pairs)
    return "\n".join(lines)


PRONOUN_FIX_PREFIX = "Sửa xưng hô các đoạn:"


def pronoun_fix_request(problems: dict[int, list[str]], utterances: Sequence[str] = ()) -> str:
    """Ask to redo only some lines of the previous answer, one QA finding per line."""
    lines = [f"{PRONOUN_FIX_PREFIX} " + " ".join(f"[{n}]" for n in sorted(problems))]
    if utterances:
        lines.append("Ghi chú lời nói cho: " + " ".join(utterances))
    for n, msgs in sorted(problems.items()):
        lines += [f"- [{n}]: {m}" for m in msgs]
    lines.append(
        "Chỉ đổi đại từ/cách xưng hô cho đúng bảng xưng hô đang hiệu lực; giữ nguyên ý, giọng và "
        "thẻ <tN>. Trả đúng các dòng đó, định dạng `[n] bản dịch` kèm ghi chú lời nói."
    )
    return "\n".join(lines)


REDO_VERSION = "redo-v1"
REDO_PREFIX = "Dịch lại các đoạn:"


def redo_request(problems: dict[int, list[str]], utterances: Sequence[str] = ()) -> str:
    """Ask to translate some lines of the previous answer again, with why each was rejected."""
    lines = [f"{REDO_PREFIX} " + " ".join(f"[{n}]" for n in sorted(problems))]
    if utterances:
        lines.append("Ghi chú lời nói cho: " + " ".join(utterances))
    for n, msgs in sorted(problems.items()):
        lines += [f"- [{n}]: {m}" for m in msgs]
    lines.append(
        "Bản trước của các dòng này chưa đạt. Dịch lại từ bản gốc tiếng Anh: sát nghĩa, văn tự nhiên, "
        "đúng bảng xưng hô và sổ tay, giữ đủ thẻ <tN>. Trả đúng các dòng đó, định dạng `[n] bản dịch` "
        "kèm ghi chú lời nói."
    )
    return "\n".join(lines)


REVIEW_VERSION = "rev-v4"
REVIEW_PREFIX = "Soát lại cảnh vừa dịch:"


def self_review_request(ordinals: Sequence[int], qa_hints: dict[int, list[str]]) -> str:
    """Self-review turn appended to the cached translation session (``refine --mode session``).

    Asked right after the scene's own answer, so the model sees source, pronoun table and its
    draft without a single uncached token besides this short request.
    """
    lines = [
        f"{REVIEW_PREFIX} " + " ".join(f"[{n}]" for n in ordinals),
        "Đọc lại bản dịch của cảnh này như biên tập viên, theo thứ tự ưu tiên: (1) sai/đảo nghĩa, "
        "thiếu ý, nhầm người nói–người nghe; (2) xưng hô lệch bảng xưng hô (bảng LUÔN thắng, trừ "
        "lời đóng vai/diễn lại cảnh/trích lời người khác: giữ xưng hô của vai, đừng sửa); "
        "(3) văn dịch, thành ngữ Anh dịch nghĩa đen; (4) ngoặc kép, dính chữ quanh thẻ.",
        "CHỈ trả các dòng `[n] bản đã sửa` cho đoạn thật sự cần sửa (giữ đủ thẻ <tN> và ghi chú "
        "⟦…⟧ của dòng đó); đoạn đã ổn thì bỏ qua. Nếu cả cảnh ổn, chỉ trả `OK`.",
        "Lỗi thấy rõ nhưng không chắc sửa đúng (thiếu ngữ cảnh, không rõ ai nói với ai): KHÔNG đoán, "
        "trả dòng `? [n] lý do` (một câu ngắn) để người duyệt xem; một đoạn hoặc sửa, hoặc báo, "
        "không cả hai.",
    ]
    hints = [f"- [{o}]: {'; '.join(m)}" for o, m in sorted(qa_hints.items()) if m]
    if hints:
        lines += ["Gợi ý từ Auto QA (kiểm tra, bỏ qua nếu báo nhầm):", *hints]
    return "\n".join(lines)


def repair_request(problems: dict[int, str]) -> str:
    lines = [f"{REPAIR_PREFIX} " + " ".join(f"[{n}]" for n in sorted(problems))]
    lines += [f"- [{n}]: {msg}" for n, msg in sorted(problems.items())]
    lines.append("Chỉ trả các dòng đó, đúng định dạng `[n] bản dịch`, giữ đủ thẻ <tN>.")
    return "\n".join(lines)


REFINE_HEADER = "TASK: refine"
REFINE_GUIDE = """Bạn là biên tập viên cao cấp hiệu đính bản dịch light novel Anh → Việt trước khi xuất bản.
Với mỗi đoạn, bạn nhận dòng `EN n: …` (nguyên văn) rồi dòng `[n] …` (bản nháp tiếng Việt). Hãy rà kỹ từng đoạn theo thứ tự ưu tiên:
1. **Sai nghĩa / đảo vai / thiếu ý:** phát hiện dịch ngược nghĩa (“doubt”, “prey”, “kept away”, “I'd do…”, phủ định nhầm), đảo người nói–người nghe, hiểu nhầm trò đùa/chơi chữ, từ tiếng Anh còn sót.
2. **Xưng hô & ngôi kể:** bảng xưng hô đang hiệu lực LUÔN thắng mọi quy ước chung và thói quen của bản nháp; kiểm tra từng lời thoại đúng bảng xưng hô đang hiệu lực (A→B) và đúng người nghe — trừ lời đóng vai, diễn lại cảnh hay trích lời người khác (giữ xưng hô của vai, KHÔNG sửa theo bảng); bạn học cùng khối (kể cả nam–nữ) dùng tôi/cậu hoặc tớ/cậu, không trượt sang anh/em nếu không đóng vai/yêu nhau; không nhảy em/con hoặc tôi/tớ thất thường; giảm lặp “cô nàng” dày đặc (đổi sang tên, lược chủ ngữ, hoặc “cô ấy” khi cảnh buồn/nghiêm túc).
3. **Diệt văn dịch / calque thành ngữ Anh:** viết lại các cụm dịch nghĩa đen cho mượt như tiếng Việt tự nhiên, giữ đúng nhịp hài và giọng nhân vật.
4. **Kỹ thuật:** sửa dính chữ quanh thẻ drop-cap (`</t1><t2>` thiếu dấu cách), đóng mở đủ ngoặc kép cong “…” (không dùng ngoặc thẳng "..."), sửa lỗi chính tả/đảo chữ/dấu câu.

## Định dạng trả lời (CHỈ TRẢ ĐOẠN CẦN SỬA)
- CHỈ liệt kê những đoạn `[n]` thật sự có lỗi hoặc dịch còn gượng; đoạn nào đã tự nhiên và đúng nghĩa thì BỎ QUA (không lặp lại). Nếu cả cảnh đã ổn, chỉ trả `OK`.
- Mỗi đoạn cần sửa đúng MỘT dòng: `[n] bản đã sửa` (giữ nguyên đầy đủ thẻ `<tN>…</tN>`, `<tN/>` và ghi chú `⟦n#k|sp>to⟧` cuối dòng nếu bản nháp có). Không thêm giải thích hay nhận xét.
- Lỗi thấy rõ nhưng không chắc sửa đúng (thiếu ngữ cảnh, không rõ ai nói với ai, chơi chữ khó): KHÔNG đoán, trả dòng `? [n] lý do` (một câu ngắn) để người duyệt xem. Một đoạn hoặc sửa, hoặc báo, không cả hai."""


def refine_system_prompt(bible: Bible) -> str:
    parts = [
        REFINE_HEADER,
        REFINE_GUIDE,
        "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)",
        render_characters(bible),
        "## Thuật ngữ",
        render_glossary(bible),
    ]
    if bible.style_notes.strip():
        parts += ["## Ghi chú của biên tập", bible.style_notes.strip()]
    return "\n\n".join(parts)


def refine_scene_request(
    *,
    title: str,
    scene_no: int,
    bible: Bible,
    edges: list[Edge],
    narrator: Character | None,
    items: Sequence[tuple[int, str, str, str]],
    qa_hints: dict[int, list[str]] | None = None,
) -> str:
    """One scene to proofread: ``items`` are (ordinal, source_text, draft_text, notes)."""
    out = [
        f"# {title} — Cảnh {scene_no}",
        "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)",
        render_edges(bible, edges),
    ]
    if narrator is not None:
        self_term = (
            f", xưng “{narrator.narrator_self}” trong lời kể" if narrator.narrator_self else ""
        )
        out += [
            "## Người kể",
            f"Người kể chương này: {narrator.code} ({narrator.name}){self_term}.",
        ]
    body: list[str] = []
    for ordinal, src, draft, notes in items:
        tail = f" {notes}" if notes else ""
        # The draft line has exactly the reply shape `[n] …`; a `VI:` label here was echoed
        # back into the book in a blind review.
        body.append(f"EN {ordinal}: {src}\n[{ordinal}] {draft}{tail}")
    out += ["## Các đoạn cần rà soát", "\n\n".join(body)]
    if qa_hints:
        hints = [f"- [{o}]: {'; '.join(msgs)}" for o, msgs in sorted(qa_hints.items()) if msgs]
        if hints:
            out += ["## Gợi ý từ Auto QA (kiểm tra thêm, bỏ qua nếu là báo nhầm)", "\n".join(hints)]
    out.append(
        "Chỉ trả các dòng `[n] bản đã sửa` cho những đoạn cần chỉnh (và `? [n] lý do` cho lỗi "
        "không chắc sửa đúng), hoặc `OK` nếu cả cảnh đã ổn."
    )
    return "\n\n".join(out)
