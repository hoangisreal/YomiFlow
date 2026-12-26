"""Phase 2 prompt: 3 cache tiers with a byte-stable prefix.

Tier 1 (system, whole volume): style guide, output format, characters, glossary.
Tier 2 (first user turn, per chapter part): address edges in force + the full source text.
Tier 3 (per scene): "translate paragraphs [a] [b] …", appended after the previous scenes' turns.
Rendering is deterministic so identical inputs give identical bytes (and provider cache hits).
"""

from __future__ import annotations

from collections.abc import Sequence

from yomiflow.content.bible.model import (
    Bible,
    Character,
    Edge,
    NounBank,
    render_character_list,
    render_characters,
    render_edges,
    render_glossary,
    render_glossary_list,
)
from yomiflow.engines.lines import TRANSLATOR_NOTE_MAX_WORDS

# p2-v6 adds the translator's-notes section (ADR-0019); p2-v7 adds style examples from a
# reference translation (ADR-0017). Neither is sent unless opted in, so a plain series still
# gets the exact p2-v5 bytes and keeps that version in its cache keys.
PROMPT_VERSION = "p2-v7"
NOTES_PROMPT_VERSION = "p2-v6"
EXAMPLES_PROMPT_VERSION = "p2-v7-ex"
PLAIN_PROMPT_VERSION = "p2-v5"
# Opt-in compact utterance-tag format for blind A/B cost testing (Phase 2).
COMPACT_SUFFIX = "-compact"
COMPACT_TAGS_PROMPT_VERSION = f"{PROMPT_VERSION}{COMPACT_SUFFIX}"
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


# Japanese originals (ADR-0018). The English texts above stay byte-identical, so English volumes
# keep their cache and checkpoints; Japanese ones have their own version constants (see
# ``version_for``), bumped whenever a Japanese text below changes.
STYLE_GUIDE_JA = """Bạn là dịch giả light novel Nhật → Việt có nghề, dịch thẳng từ nguyên bản tiếng Nhật; hãy viết
như một bản dịch tiếng Việt xuất bản tốt, không phải "văn convert" hay "văn AI".

## Văn phong
- Dịch ý, viết lại thành câu tiếng Việt tự nhiên; không bám trật tự từ tiếng Nhật (động từ cuối câu, chuỗi bổ
  ngữ dài trước danh từ). Câu Nhật hay lược chủ ngữ: suy ra ai làm gì từ ngữ cảnh và kính ngữ, đừng đoán bừa; không
  thêm, bớt hay đảo ngược ý (chú ý phủ định cuối câu “〜ない”, “〜わけじゃない”, câu hỏi tu từ “〜じゃないか”).
- Thành ngữ, chơi chữ, câu cửa miệng tiếng Nhật: chuyển sang cách nói tự nhiên tương đương của tiếng Việt, không dịch
  nghĩa đen (“いただきます” = “Mời cả nhà ăn cơm”/“Em xin phép ăn ạ” tùy cảnh, “お疲れ様” = “Vất vả rồi”,
  “よろしくお願いします” tùy cảnh = “Mong được giúp đỡ”/“Nhờ cậu nhé”). Chơi chữ không giữ được thì thoát ý cho trọn mạch.
- Giữ giọng từng nhân vật (cộc lốc, lễ phép, ngây ngô, khoa trương, giọng địa phương, giọng cổ…) và nhịp hài của nguyên tác.
- Lược chủ ngữ/đại từ khi tiếng Việt cho phép; tránh lặp “anh ta”, “cô ấy”, “cô nàng”, “nó” liên tục.
- Tránh: “một cách + tính từ”, “được/bị” thừa, “của” thừa, chuỗi “đã đang sẽ”, lạm dụng từ Hán-Việt khi có từ
  thuần Việt, các cụm sáo rỗng (“không khỏi”, “khẽ”, “bất giác” dày đặc).
- Thán từ, tượng thanh, tượng hình (ドキドキ, ニヤニヤ, シーン…): chuyển sang tiếng Việt tự nhiên (thình thịch, cười
  nhăn nhở, im phăng phắc…), không phiên âm.
- Dấu câu: 「…」 và 『…』 thành ngoặc kép cong “…” (『…』 lồng trong 「…」 thành ‘…’; tên sách, tên tác phẩm thành
  “…” hoặc in nghiêng theo thẻ); “……” thành “…”; “！？” thành “?!”; dấu cách giữa các từ như tiếng Việt thường.
  Một đoạn chỉ gồm （…） là ý nghĩ: viết như lời nghĩ, giữ ngoặc đơn “(…)”.
- KHÔNG để sót chữ Nhật (kana, kanji) trong bản dịch.

## Tên, kính ngữ, thuật ngữ
- Tên người Nhật: viết bằng phiên âm La-tinh Hepburn như bản tiếng Anh vẫn làm, bỏ dấu trường âm (佐藤 → Sato,
  龍司 → Ryuji, 大野 → Ono), theo thứ tự trong nguyên tác (họ trước tên); nếu bảng nhân vật đã có tên (cột tên,
  bí danh gồm cả chữ Nhật) thì dùng ĐÚNG tên đó. Tên katakana phương Tây/kỳ ảo: viết lại dạng La-tinh tự nhiên
  (リン → Rin, アレックス → Alex). Không phiên âm Hán-Việt tên Nhật trừ khi bảng thuật ngữ quy định.
- Kính ngữ gắn sau tên giữ dạng La-tinh có gạch nối như bản tiếng Anh: さん -san, くん -kun, ちゃん -chan, 様 -sama,
  先輩 -senpai, 先生 -sensei, 殿 -dono (佐藤先輩 → Sato-senpai); gọi trống không thì để tên trống không.
  Chức danh đứng một mình dịch nghĩa (お嬢様 → tiểu thư, 陛下 → bệ hạ) trừ khi bảng thuật ngữ quy định khác.
- Furigana: `｜gốc《cách đọc》` là chữ gốc kèm cách đọc in nhỏ phía trên. Dùng cách đọc để phiên âm tên và hiểu
  nghĩa (cách đọc khác hẳn chữ gốc là chơi chữ của tác giả: dịch theo nghĩa hợp cảnh, thường theo cách đọc);
  KHÔNG chép ｜, 《》 hay cách đọc vào bản dịch.
- Thuật ngữ kỳ ảo (kỹ năng, phép, tổ chức) theo bảng thuật ngữ; chưa có thì dịch nghĩa nếu tự nhiên, katakana
  mượn tiếng Anh thì dùng từ tiếng Anh gốc khi đó là tên riêng (ファイアボール → Fireball hoặc Cầu Lửa, thống nhất).

## Xưng hô
- Đại từ tự xưng tiếng Nhật là dấu hiệu mạnh về giọng: 俺 (nam, suồng sã), 僕 (nam, nhẹ nhàng), 私 (trung tính, lịch
  sự), あたし (nữ, thân mật), わたくし (rất trang trọng), 拙者/わし/余 (giọng cổ, già, bề trên)… nhưng từ xưng hô tiếng Việt
  theo đúng bảng xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B). Lời kể dùng cách gọi ngôi thứ ba trong bảng
  nhân vật. Với cặp chưa có trong bảng: KHÔNG tự dùng anh/em cho nam–nữ chưa yêu nhau hay không chênh bậc; mặc định
  xưng hô ngang hàng (tôi/cậu, tớ/cậu, mình/cậu); chỉ lệch khi ngữ cảnh buộc phải lệch và phải ghi chú lệch. Lời đóng
  vai, nhại người khác dùng xưng hô của VAI đó, ghi `|p=…`.
- Thẻ drop-cap tách chữ: chèn dấu cách tiếng Việt giữa hai thẻ khi cần để không dính chữ."""

REFINE_GUIDE_JA = """Bạn là biên tập viên cao cấp hiệu đính bản dịch light novel Nhật → Việt trước khi xuất bản.
Với mỗi đoạn, bạn nhận dòng `JA n: …` (nguyên văn tiếng Nhật; `｜gốc《cách đọc》` là furigana) rồi dòng `[n] …` (bản nháp tiếng Việt). Hãy rà kỹ từng đoạn theo thứ tự ưu tiên:
1. **Sai nghĩa / đảo vai / thiếu ý:** chủ ngữ bị lược trong câu Nhật gán nhầm người, phủ định cuối câu bị bỏ, đảo người nói–người nghe, hiểu nhầm trò đùa/chơi chữ, chữ Nhật (kana, kanji) hay furigana còn sót.
2. **Xưng hô & ngôi kể:** bảng xưng hô đang hiệu lực LUÔN thắng mọi quy ước chung và thói quen của bản nháp; kiểm tra từng lời thoại đúng bảng (A→B) và đúng người nghe — trừ lời đóng vai hay nhại người khác (giữ xưng hô của vai); không nhảy em/con hoặc tôi/tớ thất thường; tên và kính ngữ theo bảng nhân vật (La-tinh, -san/-kun/-senpai…).
3. **Diệt văn dịch:** viết lại các câu bám trật tự tiếng Nhật hay dịch nghĩa đen câu cửa miệng cho mượt như tiếng Việt tự nhiên, giữ đúng nhịp hài và giọng nhân vật.
4. **Kỹ thuật:** sửa dính chữ quanh thẻ, đóng mở đủ ngoặc kép cong “…” (không còn 「」『』), sửa lỗi chính tả/dấu câu.

## Định dạng trả lời (CHỈ TRẢ ĐOẠN CẦN SỬA)
- CHỈ liệt kê những đoạn `[n]` thật sự có lỗi hoặc dịch còn gượng; đoạn nào đã tự nhiên và đúng nghĩa thì BỎ QUA. Nếu cả cảnh đã ổn, chỉ trả `OK`.
- Mỗi đoạn cần sửa đúng MỘT dòng: `[n] bản đã sửa` (giữ nguyên đầy đủ thẻ `<tN>…</tN>`, `<tN/>` và ghi chú `⟦n#k|sp>to⟧` cuối dòng nếu bản nháp có). Không thêm giải thích hay nhận xét.
- Lỗi thấy rõ nhưng không chắc sửa đúng: KHÔNG đoán, trả dòng `? [n] lý do` (một câu ngắn) để người duyệt xem. Một đoạn hoặc sửa, hoặc báo, không cả hai."""

# Label of a source line shown beside its translation (previous part, refine).
SOURCE_LABEL = {"en": "EN", "ja": "JA"}


def _ja(lang: str) -> bool:
    return lang == "ja"


# Notes per chapter the engine keeps (ADR-0019); the prompt asks for fewer, the code enforces.
TRANSLATOR_NOTES_PER_CHAPTER = 5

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


COMPACT_FORMAT_RULES = """## Định dạng trả lời (bắt buộc)
- Mỗi đoạn đúng MỘT dòng: `[n] bản dịch`. Không gộp/tách/bỏ đoạn, không thêm lời bình.
- Giữ đủ thẻ `<tN>…</tN>` và `<tN/>`, đúng số và lồng nhau; không tự tạo thẻ mới.
- Ghi chú lời nói `⟦n#k|người nói>người nghe⟧` (dùng mã nhân vật, `*group`, `self`, `?`): CHỈ cần
  ghi khi bắt đầu hội thoại mới, đổi cặp nói/nghe, có ≥3 nhân vật trong cảnh, hoặc lệch bảng
  (`|p=tự xưng/gọi`). Có thể bỏ qua khi 2 nhân vật đang đối thoại luân phiên không đổi."""


def prompt_version(bible: Bible, *, compact_tags: bool = False) -> str:
    """Version of the system prompt this bible gets: every combination of opt-in sections gets
    its own cache key, while a plain series keeps the p2-v5 bytes and version unchanged."""
    if bible.translator_notes and bible.style_examples:
        base = PROMPT_VERSION
    elif bible.style_examples:
        base = EXAMPLES_PROMPT_VERSION
    elif bible.translator_notes:
        base = NOTES_PROMPT_VERSION
    else:
        base = PLAIN_PROMPT_VERSION
    return f"{base}{COMPACT_SUFFIX}" if compact_tags else base


def system_prompt(
    bible: Bible,
    lang: str = "en",
    *,
    noun_bank: NounBank | None = None,
    compact_tags: bool = False,
) -> str:
    chars_block = (
        render_character_list(noun_bank.core_characters)
        if noun_bank is not None
        else render_characters(bible)
    )
    glossary_block = (
        render_glossary_list(noun_bank.core_glossary)
        if noun_bank is not None
        else render_glossary(bible)
    )
    parts = [
        TRANSLATE_HEADER,
        STYLE_GUIDE_JA if _ja(lang) else STYLE_GUIDE,
        COMPACT_FORMAT_RULES if compact_tags else FORMAT_RULES,
        *([TRANSLATOR_NOTES_RULES] if bible.translator_notes else []),
        "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)",
        chars_block,
        "## Thuật ngữ",
        glossary_block,
    ]
    if bible.style_notes.strip():
        parts += ["## Ghi chú của biên tập", bible.style_notes.strip()]
    if bible.style_examples:
        # Only when the series has some: without them the prompt is byte-identical to p2-v5,
        # so the user's earlier translations and caches of other series are unaffected.
        parts += [STYLE_EXAMPLES_HEADING, render_style_examples(bible, lang)]
    return "\n\n".join(parts)


STYLE_EXAMPLES_HEADING = "## Văn mẫu của bộ truyện"


def render_style_examples(bible: Bible, lang: str = "en") -> str:
    """The user's chosen passages of an earlier Vietnamese translation (ADR-0017).

    Labelled as voice and address to imitate, never text to reuse: the passages come from
    another book of the series, so copying a sentence would be wrong anyway.
    """
    src = SOURCE_LABEL.get(lang, "EN")
    lines = [
        "Trích bản dịch tiếng Việt các tập trước mà người đọc đã quen. Bắt chước giọng văn, nhịp "
        "câu, cách xưng hô và cách gọi tên; KHÔNG chép lại câu nào."
    ]
    for n, ex in enumerate(bible.style_examples, start=1):
        lines.append(
            f"Mẫu {n}\n{src}: {' '.join(ex.source.split())}\nVI: {' '.join(ex.target.split())}"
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
    lang: str = "en",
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
            + (
                "Lời kể ngôi thứ nhất (“俺/僕/私”) là của nhân vật này, trừ khi một cảnh cho thấy "
                "rõ người kể khác (đổi góc nhìn)."
                if _ja(lang)
                else "Lời kể ngôi thứ nhất (“I”) là của nhân vật này, trừ khi một cảnh cho thấy rõ "
                "người kể khác (đổi góc nhìn)."
            ),
        ]
    elif narrators:
        out += ["## Người kể ngôi thứ nhất", "\n".join(f"- {n}" for n in narrators)]
    if previous:
        label = SOURCE_LABEL.get(lang, "EN")
        tail = "\n".join(f"{label} {n}: {src}\nVI {n}: {vi}" for n, src, vi in previous)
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
    scene_no: int,
    ordinals: Sequence[int],
    utterances: Sequence[str],
    pairs: str = "",
    dynamic_context: str = "",
) -> str:
    """Tier 3. ``pairs`` repeats the pronoun pairs of this scene's characters: the full table
    sits tens of thousands of tokens back by the later scenes, and models drift from it."""
    lines = [f"Cảnh {scene_no}. {REQUEST_PREFIX} " + " ".join(f"[{n}]" for n in ordinals)]
    if utterances:
        lines.append("Ghi chú lời nói cho: " + " ".join(utterances))
    if pairs:
        lines.append("Xưng hô trong cảnh này (A→B: A tự xưng / A gọi B):\n" + pairs)
    if dynamic_context:
        lines.append(dynamic_context)
    return "\n".join(lines)


PRONOUN_FIX_PREFIX = "Sửa xưng hô các đoạn:"
PRONOUN_FIX_STANDALONE_VERSION = "pf-s-v1"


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


def pronoun_fix_system_prompt(bible: Bible, lang: str = "en") -> str:
    """Compact system prompt dedicated to standalone pronoun fixes (no refine/OK directives)."""
    src_label = "Nhật → Việt" if _ja(lang) else "Anh → Việt"
    return "\n\n".join(
        [
            f"TASK: pronoun_fix\nBạn sửa xưng hô cho các đoạn light novel {src_label} đã dịch.\n"
            "- Chỉ đổi đại từ/cách xưng hô cho đúng bảng xưng hô đang hiệu lực; giữ nguyên ý, "
            "giọng nhân vật và đủ thẻ `<tN>`.\n"
            "- Trả đúng tất cả các đoạn CẦN SỬA theo định dạng `[n] bản dịch` kèm ghi chú `⟦…⟧` "
            "nếu có. KHÔNG bỏ qua đoạn nào, KHÔNG trả `OK`, KHÔNG trả `? [n]`, KHÔNG giải thích.",
            "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)",
            render_characters(bible),
        ]
    )


def pronoun_fix_standalone_request(
    *,
    bible: Bible,
    edges: list[Edge],
    context_items: Sequence[tuple[int, str, str, str, list[str]]],
    utterances: Sequence[str] = (),
    lang: str = "en",
) -> str:
    """Standalone ±2-line window request for pronoun fixes without replaying the whole chapter."""
    label = SOURCE_LABEL.get(lang, "EN")
    targets = sorted(o for o, _, _, _, issues in context_items if issues)
    out = [
        f"{PRONOUN_FIX_PREFIX} " + " ".join(f"[{n}]" for n in targets),
        "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)\n" + render_edges(bible, edges),
    ]
    if utterances:
        out.append("Ghi chú lời nói cho: " + " ".join(utterances))
    lines: list[str] = []
    for ordinal, src, draft, notes, issues in context_items:
        tail = f" {notes}" if notes else ""
        if issues:
            lines.append(
                f"[CẦN SỬA #{ordinal}]\n{label} {ordinal}: {src}\n"
                f"[{ordinal}] {draft}{tail}\n" + "\n".join(f"- [{ordinal}]: {m}" for m in issues)
            )
        else:
            lines.append(f"[Ngữ cảnh #{ordinal}] {label}: {src} | VI: {draft}")
    out.append("\n\n".join(lines))
    out.append(
        "Chỉ đổi đại từ/cách xưng hô cho đúng bảng xưng hô đang hiệu lực; giữ nguyên ý, giọng và "
        "thẻ <tN>. Chỉ trả đúng các dòng CẦN SỬA, định dạng `[n] bản dịch` kèm ghi chú lời nói."
    )
    return "\n\n".join(out)


REDO_VERSION = "redo-v1"
REDO_PREFIX = "Dịch lại các đoạn:"


def redo_request(
    problems: dict[int, list[str]], utterances: Sequence[str] = (), lang: str = "en"
) -> str:
    """Ask to translate some lines of the previous answer again, with why each was rejected."""
    lines = [f"{REDO_PREFIX} " + " ".join(f"[{n}]" for n in sorted(problems))]
    if utterances:
        lines.append("Ghi chú lời nói cho: " + " ".join(utterances))
    for n, msgs in sorted(problems.items()):
        lines += [f"- [{n}]: {m}" for m in msgs]
    lines.append(
        "Bản trước của các dòng này chưa đạt. Dịch lại từ bản gốc "
        + ("tiếng Nhật" if _ja(lang) else "tiếng Anh")
        + ": sát nghĩa, văn tự nhiên, "
        "đúng bảng xưng hô và sổ tay, giữ đủ thẻ <tN>. Trả đúng các dòng đó, định dạng `[n] bản dịch` "
        "kèm ghi chú lời nói."
    )
    return "\n".join(lines)


REVIEW_VERSION = "rev-v5"
REVIEW_PREFIX = "Soát lại cảnh:"


def self_review_request(
    ordinals: Sequence[int],
    qa_hints: dict[int, list[str]],
    lang: str = "en",
    *,
    draft: str,
    pairs: str = "",
    passed: Sequence[str] = (),
    dynamic_context: str = "",
) -> str:
    """One scene's turn in the review conversation of a chapter part (``refine --mode session``).

    The source is in the conversation's first message; this carries the scene's pronoun pairs
    and its ``draft``, the terms the base rules leave out (``dynamic_context``), and earlier
    scenes the conversation does not show as they ended up (``passed``).
    """
    lines = [f"{REVIEW_PREFIX} " + " ".join(f"[{n}]" for n in ordinals)]
    if passed:
        lines += ["## Bản dịch các cảnh trước (đã duyệt, KHÔNG sửa)", *passed]
    if pairs:
        lines += ["## Xưng hô trong cảnh (A→B: A tự xưng / A gọi B)", pairs]
    if dynamic_context:
        lines.append(dynamic_context)
    lines += [
        "## Bản dịch của cảnh cần soát",
        draft,
        "## Việc cần làm",
        "Đọc lại bản dịch của cảnh này như biên tập viên, theo thứ tự ưu tiên: (1) sai/đảo nghĩa, "
        "thiếu ý, nhầm người nói–người nghe; (2) xưng hô lệch bảng xưng hô (bảng LUÔN thắng, trừ "
        "lời đóng vai/diễn lại cảnh/trích lời người khác: giữ xưng hô của vai, đừng sửa); "
        + (
            "(3) văn dịch, câu bám trật tự tiếng Nhật, câu cửa miệng dịch nghĩa đen, chữ Nhật còn "
            "sót; (4) ngoặc kép, dính chữ quanh thẻ."
            if _ja(lang)
            else "(3) văn dịch, thành ngữ Anh dịch nghĩa đen; (4) ngoặc kép, dính chữ quanh thẻ."
        ),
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
    lines.append(
        "Chỉ trả các dòng đó, đúng định dạng `[n] bản dịch`. Giữ đủ thẻ <tN> của đoạn gốc; đoạn "
        "gốc không có thẻ thì không thêm thẻ nào."
    )
    return "\n".join(lines)


def notes_request(missing: Sequence[str]) -> str:
    """The speaker notes alone, for lines just translated without them."""
    return (
        "Bản dịch trên thiếu ghi chú người nói. Chỉ trả ghi chú, không viết lại bản dịch, cho: "
        + " ".join(missing)
        + "\nMỗi ghi chú một dòng, đúng dạng `⟦n#k|người nói>người nghe⟧`, dùng mã nhân vật, "
        "`*group`, `self` hoặc `?` như đã nêu."
    )


def rescue_request(
    *,
    title: str,
    bible: Bible,
    edges: list[Edge],
    lines: Sequence[tuple[int, str, str | None]],
    problems: dict[int, str],
    utterances: Sequence[str] = (),
    lang: str = "en",
) -> str:
    """A few lines that failed in their chapter session, asked on their own under the same system
    prompt. ``lines``: (ordinal, source, translation or None) of them and their neighbours."""
    label = SOURCE_LABEL.get(lang, "EN")
    context = [
        f"{label} {n}: {source}" + (f"\n[{n}] {done}" if done else "") for n, source, done in lines
    ]
    out = [
        "# Vài đoạn còn thiếu của " + " ".join(title.split()).lstrip("#").strip(),
        "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)\n" + render_edges(bible, edges),
        "## Đoạn văn (kèm bản dịch các đoạn xung quanh để nối giọng)\n" + "\n".join(context),
        f"{REQUEST_PREFIX} " + " ".join(f"[{n}]" for n in sorted(problems)),
    ]
    if utterances:
        out.append("Ghi chú lời nói cho: " + " ".join(utterances))
    out.append("\n".join(f"- [{n}] lần trước: {why}" for n, why in sorted(problems.items())))
    tagged = [f"[{n}]" for n, source, _ in lines if n in problems and "<t" in source]
    out.append(
        "Chỉ trả các dòng đó, đúng định dạng `[n] bản dịch`. "
        + (
            f"Giữ đủ thẻ <tN> như nguyên văn ở {' '.join(tagged)}; đoạn khác không có thẻ nào."
            if tagged
            else "Các đoạn này không có thẻ nào, đừng thêm thẻ."
        )
    )
    return "\n\n".join(out)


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


def refine_system_prompt(bible: Bible, lang: str = "en") -> str:
    parts = [
        REFINE_HEADER,
        REFINE_GUIDE_JA if _ja(lang) else REFINE_GUIDE,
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
    lang: str = "en",
) -> str:
    """One scene to proofread: ``items`` are (ordinal, source_text, draft_text, notes)."""
    label = SOURCE_LABEL.get(lang, "EN")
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
        body.append(f"{label} {ordinal}: {src}\n[{ordinal}] {draft}{tail}")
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


# Revisions of autonomous AI review prompts (ADR-0023).
RESOLVE_VERSION = "res-v2"
CONSISTENCY_VERSION = "cons-v1"
AUDIT_VERSION = "aud-v1"
READ_VERSION = "read-v1"


def resolve_system_prompt(bible: Bible, lang: str = "en") -> str:
    src_label = "Nhật → Việt" if _ja(lang) else "Anh → Việt"
    guide = (
        f"Bạn là biên tập viên trưởng xử lý các cảnh báo QA của bản dịch light novel {src_label}.\n"
        "Mỗi đoạn lỗi được cung cấp kèm ngữ cảnh xung quanh, bảng xưng hô đang hiệu lực và lý do "
        "cảnh báo. Với MỖI đoạn mục tiêu `[n]`, hãy chọn ĐÚNG MỘT hành động:\n"
        '- `"fix"`: sửa thật sự khi lỗi rõ ràng (sai nghĩa, sót chữ gốc, xưng hô lệch bảng, sai '
        "thuật ngữ, ngoặc kép/dính chữ). Trả `text` là bản đã sửa (GIỮ ĐỦ thẻ `<tN>…</tN>`, `<tN/>`; "
        "không thêm tiền tố `[n]` vào `text`). Mã `⟦…⟧` cuối bản nháp chỉ cho biết ai nói với ai: "
        "KHÔNG chép vào `text`.\n"
        '- `"dismiss"`: cảnh báo là báo nhầm (false positive: nhân vật đang đóng vai/trích lời '
        "người khác, cụm từ thông thường, tên riêng giữ nguyên có chủ ý…). Để `text` là `null`.\n"
        '- `"escalate"`: thật sự mơ hồ, thiếu ngữ cảnh hoặc chơi chữ khó mà bạn không chắc sửa '
        "đúng — không đoán bừa. Để `text` là `null`.\n"
        "Quy tắc vàng: KHÔNG sửa đoạn đã đúng nghĩa và tự nhiên (không over-edit). Luôn ghi "
        "`reason` ngắn gọn bằng tiếng Việt.\n"
        'Chỉ trả JSON hợp lệ dạng: `{"decisions": [{"ordinal": 12, "action": "fix|dismiss|escalate", '
        '"text": "..." | null, "reason": "..."}]}`.'
    )
    parts = [
        guide,
        "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)",
        render_characters(bible),
        "## Thuật ngữ",
        render_glossary(bible),
    ]
    if bible.style_notes.strip():
        parts += ["## Ghi chú của biên tập", bible.style_notes.strip()]
    return "\n\n".join(parts)


def resolve_batch_request(
    *,
    title: str,
    scene_no: int,
    bible: Bible,
    edges: list[Edge],
    narrator: Character | None,
    context_items: Sequence[tuple[int, str, str, str, list[str]]],
    lang: str = "en",
) -> str:
    """``context_items``: (ordinal, source, draft, notes, issues). Empty ``issues`` = context."""
    label = SOURCE_LABEL.get(lang, "EN")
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
    lines: list[str] = []
    targets: list[int] = []
    for ordinal, src, draft, notes, issues in context_items:
        tail = f" {notes}" if notes else ""
        if issues:
            targets.append(ordinal)
            joined = "; ".join(issues)
            lines.append(
                f"[CẦN XỬ LÝ #{ordinal}]\n{label} {ordinal}: {src}\n"
                f"[{ordinal}] {draft}{tail}\nCảnh báo: {joined}"
            )
        else:
            lines.append(f"[Ngữ cảnh #{ordinal}] {label}: {src} | VI: {draft}")
    out += ["## Các đoạn liên quan", "\n\n".join(lines)]
    out.append(
        "Chỉ trả JSON `decisions` cho các đoạn CẦN XỬ LÝ: "
        + ", ".join(str(o) for o in targets)
        + "."
    )
    return "\n\n".join(out)


def consistency_system_prompt(bible: Bible, lang: str = "en") -> str:
    src_label = "Nhật → Việt" if _ja(lang) else "Anh → Việt"
    return "\n\n".join(
        [
            f"Bạn là tổng biên tập rà soát nhất quán toàn tập light novel {src_label}.\n"
            "Dựa trên các cảnh báo cấp toàn tập (lệch thuật ngữ, đảo xưng hô giữa các chương, "
            "cạnh sổ tay nghi sai), hãy đưa ra nhận xét và khuyến nghị cụ thể, ngắn gọn bằng "
            "tiếng Việt.\n"
            'Chỉ trả JSON: `{"findings": [{"code": "...", "summary": "...", '
            '"recommendation": "...", "severity": "info|warn|error"}]}`.',
            "## Nhân vật",
            render_characters(bible),
            "## Thuật ngữ",
            render_glossary(bible),
        ]
    )


def consistency_request(items: Sequence[tuple[str, str, list[str]]]) -> str:
    """``items``: (code, message, sample_lines)."""
    blocks = []
    for code, message, samples in items:
        s_text = "\n".join(f"  - {s}" for s in samples[:5]) if samples else "  (không có mẫu)"
        blocks.append(f"- [{code}] {message}\n{s_text}")
    return "## Cảnh báo cấp toàn tập\n" + "\n\n".join(blocks)


def audit_system_prompt(bible: Bible, lang: str = "en") -> str:
    src_label = "Nhật → Việt" if _ja(lang) else "Anh → Việt"
    return "\n\n".join(
        [
            f"Bạn là giám khảo đánh giá chất lượng bản dịch light novel {src_label} theo khung "
            "MAS-LitEval.\n"
            "Chấm 3 tiêu chí (số nguyên 0–100) cho chương được cung cấp dựa trên mẫu nguyên văn "
            "và bản dịch:\n"
            "1. `terminology_score`: nhất quán tên riêng, thuật ngữ, không sót chữ gốc.\n"
            "2. `consistency_score`: nhất quán ngôi kể, xưng hô đúng bảng quan hệ.\n"
            "3. `style_score`: tiếng Việt tự nhiên, giữ đúng giọng nhân vật, không văn dịch.\n"
            "Trả nhận xét tổng kết ngắn gọn (1–2 câu tiếng Việt) và tối đa 3 lưu ý cụ thể.\n"
            'Chỉ trả JSON: `{"terminology_score": 88, "consistency_score": 90, '
            '"style_score": 85, "note": "...", "highlights": ["..."]}`.',
            "## Nhân vật",
            render_characters(bible),
            "## Thuật ngữ",
            render_glossary(bible),
        ]
    )


def audit_chapter_request(
    *,
    chapter_title: str,
    bible: Bible,
    edges: list[Edge],
    samples: Sequence[tuple[int, str, str]],
    open_issues: int,
    lang: str = "en",
) -> str:
    label = SOURCE_LABEL.get(lang, "EN")
    body = "\n\n".join(f"[{o}]\n{label}: {src}\nVI: {vi}" for o, src, vi in samples)
    return "\n\n".join(
        [
            f"# Chương: {chapter_title}",
            f"Số cảnh báo QA đang mở trong chương: {open_issues}.",
            "## Xưng hô hiệu lực",
            render_edges(bible, edges),
            "## Mẫu trích đoạn đại diện",
            body,
        ]
    )


def read_system_prompt(bible: Bible, lang: str = "en") -> str:
    src_label = "Nhật → Việt" if _ja(lang) else "Anh → Việt"
    guide = (
        f"Bạn là người soát bản dịch light novel {src_label}. Đọc từng dòng, đối chiếu bản dịch "
        "với nguyên văn và CHỈ liệt kê những dòng SAI. Không chấm điểm, không khen, không viết "
        "lại dòng đã ổn.\n"
        "Loại lỗi (`kind`):\n"
        "- `meaning`: bản dịch nói khác nguyên văn: ngược nghĩa, sai người làm, sai số lượng, "
        "sai thời gian, thêm hoặc bỏ mất ý.\n"
        "- `address`: xưng hô trái bảng đang hiệu lực, hoặc ngôi kể sai.\n"
        "- `term`: tên riêng hoặc thuật ngữ khác sổ tay.\n"
        "- `style`: câu tiếng Việt lủng củng, dịch từng chữ, người Việt không nói vậy.\n"
        "Mức độ (`severity`):\n"
        "- `major`: người đọc hiểu sai chuyện, sai quan hệ giữa hai nhân vật, hoặc câu vô nghĩa.\n"
        "- `minor`: vẫn hiểu đúng nhưng cần sửa.\n"
        "KHÔNG phải lỗi: dịch thoát mà giữ đúng ý; đảo trật tự câu; bỏ chủ ngữ hoặc thêm từ đệm "
        "cho tự nhiên; gọi nhân vật bằng tên thay cho đại từ; chọn từ khác ý thích của bạn. "
        "Phân vân thì bỏ qua: báo nhầm làm người đọc mất công hơn là sót một lỗi nhẹ.\n"
        "Mỗi lỗi ghi: `line` (số dòng), `quote` (chép NGUYÊN VĂN vài từ sai trong bản dịch của "
        "chính dòng đó), `fix` (cả dòng sau khi sửa, giữ đủ thẻ `<tN>`), `why` (lý do ngắn bằng "
        "tiếng Việt). Mã `⟦…⟧` cuối dòng chỉ cho biết ai nói với ai: không chép lại.\n"
        'Chỉ trả JSON: `{"errors": [{"line": 12, "kind": "meaning", "severity": "major", '
        '"quote": "...", "fix": "...", "why": "..."}]}`. Không có lỗi: `{"errors": []}`.'
    )
    parts = [
        guide,
        "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)",
        render_characters(bible),
        "## Thuật ngữ",
        render_glossary(bible),
    ]
    if bible.style_notes.strip():
        parts += ["## Ghi chú của biên tập", bible.style_notes.strip()]
    return "\n\n".join(parts)


def read_request(
    *,
    title: str,
    bible: Bible,
    edges: list[Edge],
    narrator: Character | None,
    lead: Sequence[tuple[int, str, str]],
    lines: Sequence[tuple[int, str, str, str]],
    lang: str = "en",
) -> str:
    """``lead``: (ordinal, source, translation), only shown; ``lines`` add who speaks to whom."""
    label = SOURCE_LABEL.get(lang, "EN")
    out = [
        f"# Chương: {title}",
        "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)",
        render_edges(bible, edges),
    ]
    if narrator is not None:
        self_term = f", xưng “{narrator.narrator_self}”" if narrator.narrator_self else ""
        out += ["## Người kể", f"{narrator.code} ({narrator.name}){self_term}."]
    if lead:
        before = "\n".join(f"[{o}] {label}: {src} | VI: {vi}" for o, src, vi in lead)
        out += ["## Ngay trước đó (chỉ để hiểu, không soát)", before]
    body = "\n\n".join(
        f"[{o}]\n{label}: {src}\nVI: {vi}{f' {notes}' if notes else ''}"
        for o, src, vi, notes in lines
    )
    out += [f"## Các dòng cần soát ({lines[0][0]}–{lines[-1][0]})", body]
    return "\n\n".join(out)


# Revisions of the Japanese texts (ADR-0018), bumped when a Japanese text changes, so that
# never re-runs English volumes. The Japanese version also carries the English one: header,
# format rules and request wording are shared, and a bump of the English version for a change
# there must reach Japanese volumes too. Keys are the English constants.
JA_VERSIONS = {
    PLAIN_PROMPT_VERSION: "ja-v1",
    NOTES_PROMPT_VERSION: "ja-v1",
    EXAMPLES_PROMPT_VERSION: "ja-v1",
    PROMPT_VERSION: "ja-v1",
    f"{PLAIN_PROMPT_VERSION}{COMPACT_SUFFIX}": "ja-v1",
    f"{NOTES_PROMPT_VERSION}{COMPACT_SUFFIX}": "ja-v1",
    f"{EXAMPLES_PROMPT_VERSION}{COMPACT_SUFFIX}": "ja-v1",
    f"{PROMPT_VERSION}{COMPACT_SUFFIX}": "ja-v1",
    REFINE_PROMPT_VERSION: "ja-v1",
    REVIEW_VERSION: "ja-v1",
    REDO_VERSION: "ja-v1",
    RESOLVE_VERSION: "ja-v1",
    CONSISTENCY_VERSION: "ja-v1",
    AUDIT_VERSION: "ja-v1",
    READ_VERSION: "ja-v1",
}


def version_for(version: str, lang: str) -> str:
    """The prompt version in force for a volume's source language ("p2-v5-ja-v1" for ja)."""
    return f"{version}-{JA_VERSIONS[version]}" if _ja(lang) else version
