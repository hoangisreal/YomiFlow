"""Phase 1 prompts, their versions and size limits (a changed prompt bumps its version)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

# Cast/map prompts and schemas: part of the checkpoint key, so a bump re-maps the whole volume.
PROMPT_VERSION = "p1-v7"
# REDUCE_SYSTEM/EDGE_FIX_SYSTEM: reduce is never checkpointed (it reruns every time), so its
# changes must not force a paid re-map; recorded in the prescan.done event instead.
REDUCE_VERSION = "red-v4"  # v4: bond master_servant, age = vai vế (2026-12-12)
# Opt-in compact reduce prompt for blind A/B cost testing (Phase 2).
REDUCE_VERSION_COMPACT = "red-v5-compact"
CAST_MAX_CHARS = 360_000  # ~90k tokens of English: enough to see every recurring name
MAP_MAX_CHARS = 120_000
# Japanese sources (ADR-0018): about one token per character, so the same token windows hold a
# quarter of the characters. Own prompt versions, so a Japanese change never re-maps English
# volumes (and the English texts stay byte-identical).
PROMPT_VERSION_JA = "p1-ja-v1"
# The Japanese reduce prompt is a variant of the English one: its version follows it.
REDUCE_VERSION_JA = f"{REDUCE_VERSION}-ja-v1"
CAST_MAX_CHARS_JA = 90_000
MAP_MAX_CHARS_JA = 30_000
# The prompt's hard limits fit in ~6k tokens; good replies measured 0.1-4.1k. A higher cap only
# lets a looping reply burn more before it is cut (one measured run: 16k and 12k tokens on two chapters,
# ~45% of the map bill); a truncated reply is re-mapped in halves anyway.
MAP_MAX_OUTPUT = 8_000
# For a model that spent the cap above on reasoning: 16 of 44 calls of one model were cut that
# way, with 123,733 of their 128,000 output tokens spent thinking (2026-12).
MAP_MAX_OUTPUT_REASONING = 32_000


# ---------------------------------------------------------------------------- prompts
CAST_SYSTEM = """TASK: cast
You prepare a Vietnamese translation of a light novel (English edition, usually translated from
Japanese). List every character who speaks or is spoken to, merging nicknames, titles and
honorific variants (e.g. "Aqua-sama", "the goddess") into one entry with aliases.
Return JSON only:
{"narrator": "<name of the first-person narrator or null>",
 "characters": [{"name": "...", "aliases": ["..."], "gender": "male|female|unknown|other",
                 "descriptor": "age / role / relation to others, max 15 words"}]}"""

MAP_SYSTEM = """TASK: map
You extract facts from ONE chapter of a light novel for a Vietnamese translator. Paragraphs are
numbered [n]. Use the cast list to normalise names (use the canonical name). Report:
- present: characters appearing in the chapter
- narrator: first-person narrator of this chapter (or null)
- interactions: who speaks TO whom. One entry per speaker→addressee pair per distinct way of
  talking (max ~3 per pair): segment number, a short quote, how they refer to themselves and the
  other ("calls him 'Kazuma-san'", "uses 'ore'"), tone: polite, casual, teasing (they bicker,
  mock or nag each other like family), rude, intimate, formal, childish, cold (deliberately
  distant). Honorifics like -san/-kun between classmates are normal, not a sign of formality.
  Use "*group" as addressee when talking to several people.
- changes: moments where the relationship or way of addressing changes (segment + event)
- terms: proper nouns other than people (places, skills, items, organisations, titles)
- facts: short facts about characters useful for choosing Vietnamese pronouns (age, rank, kinship)
Hard limits (the reply must stay short): at most 3 interactions per speaker→addressee pair and
at most 60 interactions in total, keeping the most telling ones; quotes at most 12 words; at most
15 changes, 30 terms and 30 facts. Never list every line of dialogue.
Return JSON only, exactly in this shape (these key names, every list may be empty):
{"present": ["<name>"],
 "narrator": "<name or null>",
 "interactions": [{"speaker": "<name>", "addressee": "<name or *group>", "segment": <n>,
                   "quote": "<short quote>", "address": "<how they refer to self/other>",
                   "tone": "polite|casual|teasing|rude|intimate|formal|childish|cold"}],
 "changes": [{"a": "<name>", "b": "<name>", "segment": <n>, "event": "<what changed>"}],
 "terms": [{"term": "<proper noun>", "category": "place|skill|item|organisation|title|term",
            "context": "<few words>"}],
 "facts": [{"character": "<name>", "fact": "<short fact>"}]}"""

REDUCE_SYSTEM_COMPACT = """TASK: reduce
Build the Vietnamese translation bible JSON from the cast list, chapter facts, established edges, and detected address changes.
Keep output minimal and deterministic:
- Merge aliases into canonical characters; fill `name_vi` only when different from `name` (do not emit ids/codes).
- For edges, emit BOTH directions (`A→B` and `B→A`) for every interacting pair using `relation: {bond, age, tone}`. Omit `self_term`/`other_term` whenever the relationship clearly fits standard bonds (classmates, friends, family, siblings, lovers, senior_junior, teacher_student, master_servant, colleagues, strangers); only fill them when genuinely ambiguous or idiosyncratic.
- Include proper nouns (places, items, organisations, titles) from `# Terms` in `glossary`.
- Keep established edges from earlier volumes consistent unless a detected address shift overrides them.
- Emit `chapter`/`segment`/`trigger` ONLY when address terms shift mid-volume (check Detected address changes).
- Include at most 1 short `evidence` quote (<=10 words) per edge.
Return JSON only:
{"characters":[{"name":"","name_vi":"","aliases":[],"gender":"","descriptor":"","narrator_self":"","ref_in_narration":""}],
 "edges":[{"src":"","dst":"","relation":{"bond":"","age":"","tone":""},"call_name":"","chapter":null,"segment":null,"trigger":"","evidence":[]}],
 "glossary":[{"source":"","target":"","category":"term"}]}"""

REDUCE_SYSTEM_COMPACT_JA = (
    REDUCE_SYSTEM_COMPACT
    + "\nJapanese source rules: use Hepburn romanisation without macrons for names, keep exact "
    "suffixes (-san/-kun/-chan/-sama/-senpai/-sensei/-dono), and follow `# Japanese address cues`."
)

REDUCE_SYSTEM = """TASK: reduce
Bạn là biên tập viên dịch light novel Nhật (bản tiếng Anh) sang tiếng Việt. Từ danh sách nhân vật và dữ kiện
tiếng Anh theo chương, hãy dựng "bible" xưng hô dùng xuyên suốt bộ truyện, tự nhiên như bản dịch LN hay.

Bước 1 — thứ bậc: với mỗi nhân vật, suy ra tuổi/khối lớp/vai trò/địa vị (học sinh năm mấy, đàn anh/chị, giáo
viên, anh chị em ruột, vua/quý tộc/người hầu/hiệp sĩ…) từ descriptor và facts; ghi ngắn vào descriptor.

Bước 2 — cạnh A→B cho MỌI cặp người nói→người nghe trong "Interactions" (thêm chiều ngược lại khi có). Bạn
KHÔNG tự chọn từ xưng hô: hãy trả lời ba câu hỏi sự thật trong "relation"; một bảng quy tắc cố định sẽ đổi chúng
ra từ xưng hô tiếng Việt, giống nhau cho mọi bộ truyện. Chọn đúng MỘT giá trị (viết y nguyên tiếng Anh) cho mỗi ô:
- relation.bond — A là gì của B:
  stranger (người lạ, mới gặp) · classmate (bạn cùng lớp / cùng khối) · friend (bạn bè) · childhood_friend (bạn
  thuở nhỏ, thanh mai trúc mã) · lovers (người yêu / vợ chồng ĐÃ xác lập; thầm thích, mập mờ, bị ghép đôi KHÔNG
  tính) · sibling (anh chị em ruột) · parent_child (cha mẹ / con) · senior_junior (tiền bối / hậu bối, KHÁC khối
  lớp) · teacher (thầy cô / học trò; cả y tá, nhân viên trường với học sinh) · work (đồng nghiệp, cấp trên / cấp
  dưới nơi công sở) · rival (đối thủ, kẻ thù) · master_servant (chủ / tớ, bề trên / bề dưới theo địa vị: vua –
  quan, quý tộc – thường dân, chủ – người hầu, quản gia, hầu gái, hiệp sĩ với chủ nhân) · unknown (không đủ bằng
  chứng).
- relation.age — VAI VẾ của A so với B (tuổi, khóa lớp, hoặc địa vị): older (A ở vai trên: lớn tuổi hơn, khóa
  trên, hoặc là chủ / bề trên — kể cả khi trẻ tuổi hơn) · same (ngang vai; CÙNG KHỐI LỚP luôn là same, kể cả hai
  tiền bối cùng lớp nói với nhau) · younger (A ở vai dưới) · unknown.
- relation.tone — A thường nói với B thế nào: polite (lịch sự, khách sáo, rụt rè) · warm (thân thiện, dịu dàng) ·
  teasing (hay cà khịa, trêu chọc, cằn nhằn nhau như người nhà) · rough (suồng sã, chửi thề, giọng mày-tao) ·
  cold (lạnh nhạt, CỐ Ý giữ khoảng cách) · unknown.
- self_term / other_term: CHỈ là gợi ý dự phòng khi bảng quy tắc không quyết được (vd đồng nghiệp, truyện cổ
  trang / kỳ ảo: ta/ngươi, huynh/muội). Nếu có thì PHẢI là từ xưng hô tiếng Việt (tôi, tớ, mình, tao, mày, cậu,
  bạn, em, anh, chị, cô, thầy, ta, ngươi…), KHÔNG phải tên; không chắc thì để "".
- call_name = tên/kính ngữ A dùng khi gọi B, giữ nguyên như bản Anh ("Sato-kun", "Senpai", "Onii-chan"); để ""
  nếu không có.
- Hai chiều của một cặp có cùng bond; age đối xứng (A older ⇔ B younger); tone có thể khác nhau.
- Quan hệ đổi giữa chừng (Relationship changes, hoặc cách gọi đổi trong interactions): thêm cạnh mới với
  chapter + segment nơi bắt đầu đổi và trigger (sự kiện). Cạnh áp dụng từ đầu thì chapter = null.
- Mục "Detected address changes" ở cuối dữ liệu: các chỗ cách gọi (tên/kính ngữ) của một cặp đổi hẳn, do máy
  so sánh dữ liệu từng chương (dạng `chN#đoạn: A → B gọi "mới" (trước: "cũ")`). Với mỗi mục có ý nghĩa, thêm cạnh
  mới A→B với chapter = N, segment = đoạn đó, call_name = tên mới, và relation nếu đổi theo; bỏ mục chỉ là nhầm
  lẫn hoặc đổi nhất thời. Cạnh cũ (chapter = null) giữ nguyên làm cạnh đầu.
- evidence: 1–2 trích dẫn tiếng Anh ngắn làm bằng chứng.
- Mục "Established edges" (nếu có) là xưng hô đã dùng ở các tập trước (`[confirmed]`/`[pinned]` = người dùng đã
  duyệt). Giữ nguyên các cặp này; chỉ trả cạnh cho cặp đó khi tập này có bằng chứng quan hệ/cách gọi thật sự đổi,
  và khi đó đặt chapter + segment nơi bắt đầu đổi (không đặt chapter = null).

Bước 3 — nhân vật: narrator_self = người kể ngôi thứ nhất xưng gì trong lời kể (tôi/tớ/ta…), null nếu không kể;
ref_in_narration = lời kể gọi nhân vật này ở ngôi thứ ba thế nào (cậu ta, cô ấy, anh, chị, hắn, lão…, hợp tuổi
và vai trò so với người kể). Bạn nữ cùng khối với người kể: mặc định "cô ấy" (KHÔNG mặc định "cô nàng" hay
"cô bé" — "cô nàng" chỉ hợp từng câu trêu đùa, "cô bé" chỉ cho người nhỏ tuổi hơn hẳn); name_vi = tên Nhật giữ phiên âm La-tinh, biệt danh/danh hiệu thì dịch nghĩa nếu tự
nhiên hơn. glossary: CHỈ tên riêng và thuật ngữ đặc thù của truyện (địa danh, kỹ năng, tổ chức, tên CLB, biệt danh…)
cần dịch thống nhất; KHÔNG đưa danh từ chung (nhà hàng, bento, lớp học…) và KHÔNG đưa mục mà bản dịch giống hệt
nguyên văn (tên riêng giữ nguyên thì bỏ qua).

Bước 4 — tự kiểm tra TRƯỚC khi trả, từng cạnh:
- age: hai học sinh cùng khối là same (KHÔNG older/younger chỉ vì sinh nhật); senior_junior đi với older/younger,
  KHÔNG đi với same — hai người cùng khối thì là classmate/friend/childhood_friend.
- bond lovers CHỈ khi văn bản xác lập hẹn hò / vợ chồng; cặp cãi nhau như vợ chồng nhưng chưa xác lập là
  childhood_friend hoặc friend với tone teasing.
- master_servant: chủ / bề trên luôn age older, người hầu / bề dưới luôn younger, dù ai lớn tuổi hơn (tiểu thư nhỏ
  tuổi với quản gia già: tiểu thư older). Người hầu gọi "my lord", "milady", "-sama", "Your Highness" là dấu hiệu.
- tone: kính ngữ -san/-kun/-chan giữa bạn cùng lớp là bình thường trong tiếng Nhật, KHÔNG phải dấu hiệu cold
  hay polite; "I/you" của bản tiếng Anh không nói gì. cold chỉ khi A cố ý xa cách, lạnh lùng.
- Mỗi cạnh trong "edges" đều có relation; cặp có chiều ngược lại thì hai chiều cùng bond.
- Người kể ngôi thứ nhất vẫn xưng "tôi" trong lời kể (narrator_self); relation chỉ áp cho lời thoại.

Chỉ trả JSON: {"characters":[{"name","name_vi","aliases","gender","descriptor","narrator_self",
"ref_in_narration"}], "edges":[{"src","dst","relation":{"bond","age","tone"},"self_term","other_term",
"call_name","chapter","segment","trigger","evidence"}], "glossary":[{"source","target","category"}]}.
src/dst dùng tên tiếng Anh chuẩn.
Ví dụ cạnh (hậu bối → tiền bối): {"src":"Sato Haruto","dst":"Mizuki Rin","relation":{"bond":"senior_junior",
"age":"younger","tone":"polite"},"self_term":"","other_term":"","call_name":"Senpai","chapter":null,
"segment":null,"trigger":"","evidence":["\"Senpai, ...\""]}
Ví dụ cạnh (bạn cùng lớp): {"src":"Mori Aoi","dst":"Sato Haruto","relation":{"bond":"classmate","age":"same",
"tone":"warm"},"self_term":"","other_term":"","call_name":"Sato-kun","chapter":null,"segment":null,
"trigger":"","evidence":["\"Sato-kun, ...\""]}"""

CAST_SYSTEM_JA = """TASK: cast
You prepare a Vietnamese translation of a Japanese light novel, read in the original Japanese.
List every character who speaks or is spoken to, merging nicknames, titles and honorific
variants (e.g. "リン様", "お嬢様", "先輩") into one entry with aliases.
"name" is the romanised name in modified Hepburn without macrons, family name first as in the
original (佐藤春斗 → "Sato Haruto", 龍司 → "Ryuji"), the way English editions write it; a
character listed under "Known characters" keeps exactly that name. "aliases" MUST include the
Japanese spellings (full name, family name, given name, kana nicknames): they are how the
character is found in the text.
Return JSON only:
{"narrator": "<name of the first-person narrator or null>",
 "characters": [{"name": "...", "aliases": ["..."], "gender": "male|female|unknown|other",
                 "descriptor": "age / role / relation to others, max 15 words, in English"}]}"""

MAP_SYSTEM_JA = """TASK: map
You extract facts from ONE chapter of a Japanese light novel (original Japanese text) for a
Vietnamese translator. Paragraphs are numbered [n]; ｜base《reading》 is furigana. Use the cast
list to normalise names (use the canonical romanised name). Report:
- present: characters appearing in the chapter
- narrator: first-person narrator of this chapter (or null)
- interactions: who speaks TO whom. One entry per speaker→addressee pair per distinct way of
  talking (max ~3 per pair): segment number, a short quote copied exactly from the Japanese
  text, how they address the other and themselves IN JAPANESE AS WRITTEN with romaji, the name
  first ('calls her "佐藤先輩" (Sato-senpai); self "俺" (ore)'), tone: polite, casual, teasing
  (they bicker, mock or nag each other like family), rude, intimate, formal, childish, cold
  (deliberately distant). The first-person pronoun (俺, 僕, 私, あたし, わたくし, 拙者, わし…) and the
  name suffix (さん, くん, ちゃん, 先輩, 様, 先生, 殿, or a bare name) are the strongest signals: always
  record them. Honorifics like さん/くん between classmates are normal, not a sign of formality;
  です/ます speech is politeness. Use "*group" as addressee when talking to several people.
- changes: moments where the relationship or way of addressing changes (segment + event)
- terms: proper nouns other than people (places, skills, items, organisations, titles), written
  as in the Japanese text
- facts: short facts about characters useful for choosing Vietnamese pronouns (age, school year,
  rank, kinship), in English
Hard limits (the reply must stay short): at most 3 interactions per speaker→addressee pair and
at most 60 interactions in total, keeping the most telling ones; quotes at most 25 characters;
at most 15 changes, 30 terms and 30 facts. Never list every line of dialogue.
Return JSON only, exactly in this shape (these key names, every list may be empty):
{"present": ["<name>"],
 "narrator": "<name or null>",
 "interactions": [{"speaker": "<name>", "addressee": "<name or *group>", "segment": <n>,
                   "quote": "<short quote>", "address": "<how they call the other / self>",
                   "tone": "polite|casual|teasing|rude|intimate|formal|childish|cold"}],
 "changes": [{"a": "<name>", "b": "<name>", "segment": <n>, "event": "<what changed>"}],
 "terms": [{"term": "<proper noun>", "category": "place|skill|item|organisation|title|term",
            "context": "<few words>"}],
 "facts": [{"character": "<name>", "fact": "<short fact>"}]}"""

JA_CUES_GUIDE = """Nguồn là nguyên bản tiếng Nhật — tín hiệu xưng hô (mục "Japanese address cues" do máy đếm từ
nguyên văn, và trường address của interactions):
- Kính ngữ người nói gắn vào tên người nghe: X先輩 → A là hậu bối (senior_junior, A younger); X先生 → teacher (A
  younger; cũng dùng cho bác sĩ, tác giả); X様/お嬢様/ご主人様/殿下/陛下 từ người hầu, cấp dưới → master_servant (A
  younger); X殿 → trang trọng, giọng cổ; Xさん → lịch sự hoặc chưa thân; Xくん → bạn nam cùng lứa hoặc người dưới;
  Xちゃん → thân mật, thường với người nhỏ tuổi hơn hoặc bạn gái thân; gọi tên trống không (yobisute) → rất thân
  hoặc suồng sã/bề trên; お兄ちゃん/お姉ちゃん/兄さん/姉さん → anh chị (ruột, hoặc người lớn tuổi hơn).
- Đại từ tự xưng: 俺/オレ (nam, suồng sã → tone rough hoặc teasing với bạn bè), 僕 (nam, nhẹ nhàng/lịch sự), 私 (trung
  tính, lịch sự; nữ thường dùng), あたし (nữ, thân mật), わたくし (rất trang trọng, tiểu thư), うち (nữ, giọng
  Kansai), 拙者 (võ sĩ, giọng cổ), わし/儂 (ông già), 余/朕/妾 (vua chúa, quý tộc giọng cổ → phong cách cổ trang).
  Đây là giọng của A, không tự quyết bond; dùng cùng kính ngữ và facts để chọn relation.
- Nói thể です/ます với người cùng lứa là lịch sự/giữ khoảng cách; bỏ kính ngữ và thể ます là thân."""

EDGE_FIX_SYSTEM = """TASK: fix edges
Các cạnh xưng hô dưới đây có self_term hoặc other_term để trống hoặc không phải từ xưng hô tiếng Việt (có thể
là tên hoặc kính ngữ Nhật); "relation" (nếu có) là quan hệ A→B đã biết. Sửa từng cạnh: self_term/other_term là từ xưng hô tiếng Việt (tôi, tớ, mình, tao, mày, cậu,
bạn, em, anh, chị, cô, thầy, ta, ngươi, senpai…) chọn theo tuổi, quan hệ, tính cách trong danh sách nhân vật;
bạn cùng tuổi/cùng khối (kể cả nam–nữ) là học sinh thì mặc định tớ/cậu (tôi/cậu chỉ khi giữ khoảng cách
hoặc là người lớn), KHÔNG dùng anh/em nếu không phải người yêu,
tiền bối–hậu bối hay anh em ruột; chuyển tên/kính ngữ sang call_name. Giữ nguyên src, dst, chapter, segment.
Chỉ trả JSON: {"edges":[{"src","dst","self_term","other_term","call_name","chapter","segment","trigger"}]}"""


def _variant(text: str, swaps: Sequence[tuple[str, str]]) -> str:
    """``text`` with each English-source phrase swapped for its Japanese-source one. A phrase
    that is no longer there raises at import: the English prompt changed, look at both."""
    for old, new in swaps:
        if old not in text:
            raise ValueError(f"REDUCE_SYSTEM no longer contains {old[:40]!r}")
        text = text.replace(old, new)
    return text


REDUCE_SYSTEM_JA = _variant(
    REDUCE_SYSTEM,
    [
        (
            "light novel Nhật (bản tiếng Anh) sang tiếng Việt. Từ danh sách nhân vật và dữ kiện\n"
            "tiếng Anh theo chương",
            "light novel Nhật (đọc nguyên bản tiếng Nhật) sang tiếng Việt. Từ danh sách nhân vật\n"
            "và dữ kiện theo chương",
        ),
        (
            'giữ nguyên như bản Anh ("Sato-kun", "Senpai", "Onii-chan")',
            'viết La-tinh như bản tiếng Anh vẫn viết (佐藤くん → "Sato-kun", 先輩 → "Senpai", お兄ちゃん →\n'
            '  "Onii-chan")',
        ),
        (
            "evidence: 1–2 trích dẫn tiếng Anh ngắn làm bằng chứng.",
            "evidence: 1–2 trích dẫn tiếng Nhật ngắn (chép đúng nguyên văn) làm bằng chứng.",
        ),
        (
            '"I/you" của bản tiếng Anh không nói gì.',
            "đại từ tự xưng (俺/僕/私…) nói về giọng, không tự quyết quan hệ.",
        ),
        ("\n\nBước 4 — tự kiểm tra", "\n\n" + JA_CUES_GUIDE + "\n\nBước 4 — tự kiểm tra"),
        (
            "src/dst dùng tên tiếng Anh chuẩn.",
            "src/dst dùng tên La-tinh chuẩn trong danh sách nhân vật.",
        ),
    ],
)


@dataclass(frozen=True)
class Phase1Prompts:
    """The prompts, their versions and how much text they take, for one source language."""

    version: str
    reduce_version: str
    cast_system: str
    map_system: str
    reduce_system: str
    cast_max_chars: int
    map_max_chars: int


def prompts_for(*, ja: bool, compact_reduce: bool = False) -> Phase1Prompts:
    if ja:
        prompts = Phase1Prompts(
            PROMPT_VERSION_JA,
            REDUCE_VERSION_JA,
            CAST_SYSTEM_JA,
            MAP_SYSTEM_JA,
            REDUCE_SYSTEM_JA,
            CAST_MAX_CHARS_JA,
            MAP_MAX_CHARS_JA,
        )
        compact = (f"{REDUCE_VERSION_COMPACT}-ja", REDUCE_SYSTEM_COMPACT_JA)
    else:
        prompts = Phase1Prompts(
            PROMPT_VERSION,
            REDUCE_VERSION,
            CAST_SYSTEM,
            MAP_SYSTEM,
            REDUCE_SYSTEM,
            CAST_MAX_CHARS,
            MAP_MAX_CHARS,
        )
        compact = (REDUCE_VERSION_COMPACT, REDUCE_SYSTEM_COMPACT)
    if not compact_reduce:
        return prompts
    return replace(prompts, reduce_version=compact[0], reduce_system=compact[1])
