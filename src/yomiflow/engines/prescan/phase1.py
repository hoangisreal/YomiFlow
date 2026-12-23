"""Phase 1: cast list → per-chapter map (English facts + quotes) → reduce into a bible.

Map results are checkpointed per chapter, so a killed run resumes without paying twice.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import AliasChoices, BaseModel, BeforeValidator, Field

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    GROUP,
    Anchor,
    Bible,
    Character,
    Edge,
    Gender,
    GlossaryEntry,
    ScenePov,
    apply_style,
    assign_codes,
    established_edges,
    merge_bibles,
    slugify,
)
from yomiflow.content.bible.terms import is_address_term
from yomiflow.content.bible.xungho import (
    AGE_LABELS,
    BOND_LABELS,
    AddressStyle,
    Relation,
    Resolved,
    Rule,
    lenient_relation,
    load_rules,
    resolve,
)
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
    TruncatedError,
)
from yomiflow.infra.llm.jsonout import BadJSONError, ask_json
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, transaction
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import strip_ruby

logger = logging.getLogger(__name__)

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


# ---------------------------------------------------------------------------- schemas
# Models sometimes answer ``null`` for a field they could not fill. One such value must not
# reject a whole (paid) reply: nulls become empty values, and empty edges are dropped later.
def _none_to(empty: object) -> BeforeValidator:
    return BeforeValidator(lambda v: empty if v is None else v)


Str = Annotated[str, _none_to("")]
Int = Annotated[int, _none_to(0)]
StrList = Annotated[
    list[str], BeforeValidator(lambda v: [] if v is None else [v] if isinstance(v, str) else v)
]


class CastMember(BaseModel):
    name: Str
    aliases: StrList = Field(default_factory=list)
    gender: Str = "unknown"
    descriptor: Str = ""


class CastList(BaseModel):
    characters: list[CastMember] = Field(default_factory=list)
    narrator: str | None = None


# Field aliases: models often rename keys ("from"/"to") even with a template; accept the
# common spellings instead of failing a paid call on a key name.
class Interaction(BaseModel):
    speaker: Str = Field(validation_alias=AliasChoices("speaker", "from", "source", "src"))
    addressee: Str = Field(
        validation_alias=AliasChoices("addressee", "to", "target", "dst", "listener")
    )
    segment: Int = 0
    quote: Str = ""
    address: Str = ""  # how the speaker refers to self/addressee in English (names, honorifics)
    tone: Str = ""  # polite / casual / rude / intimate / formal / childish


class RelationChange(BaseModel):
    a: Str = Field(validation_alias=AliasChoices("a", "from", "character_a", "src", "speaker"))
    b: Str = Field(validation_alias=AliasChoices("b", "to", "character_b", "dst", "addressee"))
    segment: Int = 0
    event: Str = ""


class Term(BaseModel):
    term: Str
    category: Str = "term"
    context: Str = ""


class Fact(BaseModel):
    character: Str = Field(validation_alias=AliasChoices("character", "name", "who"))
    fact: Str = Field(validation_alias=AliasChoices("fact", "text", "detail"))


class ChapterFacts(BaseModel):
    present: StrList = Field(default_factory=list)
    narrator: str | None = None
    interactions: list[Interaction] = Field(default_factory=list)
    changes: list[RelationChange] = Field(default_factory=list)
    terms: list[Term] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)


class ReducedCharacter(BaseModel):
    name: Str
    name_vi: Str = ""
    aliases: StrList = Field(default_factory=list)
    gender: Str = "unknown"
    descriptor: Str = ""
    narrator_self: str | None = None
    ref_in_narration: str | None = None


def _loose_str(v: object) -> str:
    """A list → its first item, anything else → text: an odd value must not reject the reply."""
    if isinstance(v, list):
        v = v[0] if v else ""
    return "" if v is None else str(v)


LooseStr = Annotated[str, BeforeValidator(_loose_str)]


def _loose_relation(v: object) -> object:
    """A bare string is taken as the bond; any other non-object means "no facts"."""
    if isinstance(v, str):
        return {"bond": v}
    return v if isinstance(v, dict) else None


class ReducedRelation(BaseModel):
    """Facts about A→B as the model wrote them; checked leniently by :func:`lenient_relation`."""

    bond: LooseStr = ""
    age: LooseStr = ""
    tone: LooseStr = ""

    def relation(self) -> Relation:
        return lenient_relation(self.bond, self.age, self.tone)


class ReducedEdge(BaseModel):
    src: Str
    dst: Str
    # Only a fallback since red-v3: the rule table decides when the relation matches a rule.
    self_term: Str = ""
    other_term: Str = ""
    relation: Annotated[ReducedRelation | None, BeforeValidator(_loose_relation)] = None
    call_name: Str = Field(
        default="", validation_alias=AliasChoices("call_name", "name_call", "address_name")
    )
    chapter: int | None = None
    segment: int | None = None
    trigger: Str = ""
    evidence: StrList = Field(default_factory=list)
    # Set by the code, never asked of the model: why this edge needs a person (honorific_facts).
    doubt: Str = ""


class ReducedGlossary(BaseModel):
    source: Str
    target: Str
    category: Str = "term"


class EdgeFixes(BaseModel):
    edges: list[ReducedEdge] = Field(default_factory=list)


class Reduced(BaseModel):
    characters: list[ReducedCharacter] = Field(default_factory=list)
    edges: list[ReducedEdge] = Field(default_factory=list)
    glossary: list[ReducedGlossary] = Field(default_factory=list)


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


# ---------------------------------------------------------------------------- helpers
def _check_reduced(reduced: Reduced, cast: CastList) -> None:
    """Refuse a reduce without characters for a book that has some.

    Every field has a default, so ``{}``, ``{"error": …}`` or the notebook wrapped in another key
    pass the schema as an empty notebook, and the whole volume would be translated with it. A
    book whose cast list is empty too may really have no named characters."""
    if any(c.name.strip() for c in reduced.characters):
        return
    if any(c.name.strip() for c in cast.characters):
        raise ValueError(
            'the top-level key "characters" is missing or empty, but the cast list names '
            'characters; "characters", "edges" and "glossary" must be top-level keys'
        )


# A cast this small may be only an unnamed narrator or a passer-by, whom reduce rightly drops.
TINY_CAST = 2


def _no_characters_on_purpose(reduced: Reduced, cast: CastList) -> bool:
    """An explicit empty list (not a missing key) for a tiny cast, and no edges naming anyone."""
    named = sum(1 for c in cast.characters if c.name.strip())
    explicit = "characters" in reduced.model_fields_set and not reduced.characters
    return explicit and not reduced.edges and named <= TINY_CAST


def _edge_ok(edge: ReducedEdge) -> bool:
    return is_address_term(edge.self_term) and is_address_term(edge.other_term)


# Period/fantasy style: the rule table only covers modern settings so far, so a model
# suggesting these keeps its pair (ADR-0004, red-v3) and the pair goes to review.
_ARCHAIC = frozenset(
    {"ta", "ngươi", "huynh", "đệ", "tỷ", "muội", "trẫm", "khanh", "ngài", "bổn", "nương", "lão"}
)


def _genders(reduced: Reduced) -> dict[str, str]:
    """Lower-cased name or alias → gender, to resolve rules before the bible exists."""
    out: dict[str, str] = {}
    for c in reduced.characters:
        gender = c.gender.strip().lower() or "unknown"
        for n in [c.name, *c.aliases]:
            out.setdefault(n.strip().lower(), gender)
    return out


def _by_rule(
    edge: ReducedEdge, genders: dict[str, str], rules: Sequence[Rule], style: str = "modern"
) -> Resolved | None:
    """The rule-table pair for this edge, or None (no facts, no rule, or archaic style)."""
    if edge.relation is None:
        return None
    words = f"{edge.self_term} {edge.other_term}".lower().split()
    if any(w in _ARCHAIC for w in words):
        return None
    return resolve(
        edge.relation.relation(),
        a_gender=genders.get(edge.src.strip().lower(), "unknown"),
        b_gender=genders.get(edge.dst.strip().lower(), "unknown"),
        rules=rules,
        style=style,
    )


def inherit_pair_facts(reduced: Reduced) -> Reduced:
    """An edge without facts or words (an anchored change of call name: the prompt asks for a
    relation only "if it changes too") takes them from the pair's first edge that has them."""

    def pair(e: ReducedEdge) -> tuple[str, str]:
        return (e.src.strip().lower(), e.dst.strip().lower())

    base: dict[tuple[str, str], ReducedEdge] = {}
    for e in sorted(reduced.edges, key=lambda e: (e.chapter or 0, e.segment or 0)):
        if e.relation is not None or (e.self_term and e.other_term):
            base.setdefault(pair(e), e)
    edges = []
    for e in reduced.edges:
        src = base.get(pair(e))
        if src is not None and src is not e and e.relation is None and not e.self_term:
            e = e.model_copy(
                update={
                    "relation": src.relation,
                    "self_term": src.self_term,
                    "other_term": src.other_term,
                }
            )
        edges.append(e)
    return reduced.model_copy(update={"edges": edges})


@dataclass(frozen=True, slots=True)
class _Cue:
    """An honorific that ends a call name and says the caller is on the lower side (vai dưới)."""

    pattern: re.Pattern[str]
    only: frozenset[str] | None  # bonds the cue applies to; None = all but ``skip``
    skip: frozenset[str] = frozenset()
    bond_from: frozenset[str] = frozenset()  # bonds that contradict the cue …
    bond_to: str = ""  # … and become this one


def _end(words: str, ja: str = "") -> re.Pattern[str]:
    # The honorific ends the call name: "Mori-senpai", "Senpai"; "Senpaiko" is a name.
    # Japanese script has no separator: "佐藤先輩" (a call name the model left unromanised).
    if ja:
        return re.compile(rf"(?:(?:^|[\s-])(?:{words})|(?:{ja}))$", re.IGNORECASE)
    return re.compile(rf"(?:^|[\s-])(?:{words})$", re.IGNORECASE)


# First match wins, so the family words (onii-sama ends in -sama) come before the titles.
# Bare "-sama" is no cue at all: shop staff say it to customers (ADR-0004).
_CUES = (
    _Cue(
        _end(r"senpai|sempai", "先輩|せんぱい|センパイ"),
        None,
        skip=frozenset({"sibling", "parent_child", "teacher"}),
        bond_from=frozenset({"classmate"}),
        bond_to="senior_junior",
    ),
    # People also call an older neighbour onee-san: the age moves, the bond stays.
    _Cue(
        _end(
            r"o?nii(?:-?(?:chan|san|sama|tan))?|o?nee(?:-?(?:chan|san|sama|tan))?"
            r"|aniki|aneki|aniue|aneue|big (?:brother|bro|sister|sis)",
            "お?[兄姉](?:ちゃん|さん|様|さま|貴|上)|お?(?:にい|ねえ|にぃ|ねぇ)(?:ちゃん|さん|さま)",
        ),
        None,
        skip=frozenset({"parent_child", "teacher", "lovers", "master_servant"}),
    ),
    # A title only overrides a vague bond; friends calling each other "milady" in jest stay.
    _Cue(
        _end(
            r"my lord|milord|milady|my lady|your (?:highness|majesty|grace|excellency)"
            r"|young (?:master|lady|mistress)|ojou-?sama|bocchama|botchan|goshujin-?sama"
            r"|hime-?sama|ou-?sama|denka|heika",
            "お嬢(?:様|さま)|ご主人(?:様|さま)|旦那様|若様|坊ちゃま|坊っちゃん|姫様|王様|殿下|陛下",
        ),
        frozenset({"unknown", "stranger", "work", "master_servant"}),
        bond_from=frozenset({"unknown", "stranger", "work"}),
        bond_to="master_servant",
    ),
    # Doctors and authors are "sensei" too: the age moves, the bond stays.
    _Cue(_end(r"sensei", "先生"), None, skip=frozenset({"sibling", "parent_child", "lovers"})),
)


def _cue_for(call_name: str) -> _Cue | None:
    name = call_name.strip()
    return next((c for c in _CUES if c.pattern.search(name)), None) if name else None


def honorific_facts(reduced: Reduced) -> Reduced:
    """A calls B by a cue honorific → B is on the upper side: A→B ``younger``, B→A ``older``.

    The book's own word beats the model's reading: two flash reduces of one volume gave a pair
    ``senior_junior`` once and ``friend/same`` (→ tớ/cậu) once although he calls her
    "…-senpai". Honorifics are evidence, not law (ADR-0004), so each cue has a
    scope, and an edge the cue changed carries ``doubt`` and goes to the top of review. A pair
    calling each other by cues carries no signal.
    """

    def pair(e: ReducedEdge) -> tuple[str, str]:
        return (e.src.strip().lower(), e.dst.strip().lower())

    lower: dict[tuple[str, str], tuple[_Cue, str]] = {}
    for e in reduced.edges:
        if (cue := _cue_for(e.call_name)) is not None:
            lower.setdefault(pair(e), (cue, e.call_name.strip()))
    lower = {(a, b): v for (a, b), v in lower.items() if (b, a) not in lower}
    if not lower:
        return reduced
    edges = []
    for e in reduced.edges:
        a, b = pair(e)
        hit = lower.get((a, b)) or lower.get((b, a))
        if hit is not None and e.relation is not None:
            cue, call = hit
            old = e.relation.relation()
            applies = old.bond in cue.only if cue.only is not None else old.bond not in cue.skip
            if applies:
                age = "younger" if (a, b) in lower else "older"
                bond = cue.bond_to if old.bond in cue.bond_from else old.bond
                if (bond, age) != (old.bond, old.age):
                    upper, under = (e.dst, e.src) if age == "younger" else (e.src, e.dst)
                    doubt = (
                        f"Kính ngữ “{call}”: {upper} ở vai trên {under}; model ghi "
                        f"“{BOND_LABELS[old.bond]} · {AGE_LABELS[old.age]}”"
                    )
                    rel = e.relation.model_copy(update={"bond": bond, "age": age})
                    e = e.model_copy(update={"relation": rel, "doubt": doubt})
        edges.append(e)
    return reduced.model_copy(update={"edges": edges})


def edge_facts(reduced: Reduced) -> Reduced:
    """Facts the code can fill or correct before the rule table reads them."""
    return honorific_facts(inherit_pair_facts(reduced))


def fix_edges(
    runner: LLMRunner,
    model: str,
    reduced: Reduced,
    rules: Sequence[Rule] | None = None,
    style: str = "modern",
) -> Reduced:
    """One targeted repair call for edges whose terms are names, not Vietnamese pronouns.

    The first paid run put "Aoyama-san"/"Senpai" in other_term for most edges, which left the
    translator without a pronoun and made QA flag correct lines. Fixing only the bad edges is a
    small call; anything still wrong is dropped later in :func:`reduced_to_bible`. Edges the
    rule table decides are skipped: their terms are replaced anyway. Since red-v3 the model
    may leave the terms empty; a pair no rule covers (a colleague, an unknown gender) is
    repaired here too instead of vanishing from the bible.
    """
    rules = load_rules() if rules is None else rules
    reduced = edge_facts(reduced)
    genders = _genders(reduced)
    bad = [
        i
        for i, e in enumerate(reduced.edges)
        if not (e.self_term and e.other_term and _edge_ok(e))
        and _by_rule(e, genders, rules, style) is None
    ]
    if not bad:
        return reduced
    logger.warning(
        "%d quan hệ xưng hô thiếu từ tiếng Việt và không quy tắc nào quyết định; đang nhờ model sửa",
        len(bad),
    )
    cast = "\n".join(f"- {c.name} ({c.gender}): {c.descriptor}" for c in reduced.characters)
    payload = json.dumps(
        [reduced.edges[i].model_dump(exclude={"evidence"}) for i in bad], ensure_ascii=False
    )
    try:
        fixes = ask_json(
            runner,
            model=model,
            system=EDGE_FIX_SYSTEM,
            user=f"# Nhân vật\n{cast}\n\n# Cạnh cần sửa\n{payload}",
            schema=EdgeFixes,
            purpose="prescan.fix_edges",
            max_output_tokens=8_000,
        )
    except LLMError as exc:
        logger.warning("sửa quan hệ xưng hô thất bại (%s); các quan hệ lỗi sẽ bị bỏ", exc)
        return reduced
    by_key = {(f.src, f.dst, f.chapter, f.segment): f for f in fixes.edges}
    edges = list(reduced.edges)
    for i in bad:
        old = edges[i]
        new = by_key.get((old.src, old.dst, old.chapter, old.segment))
        if new is not None and _edge_ok(new):
            edges[i] = old.model_copy(
                update={
                    "self_term": new.self_term,
                    "other_term": new.other_term,
                    "call_name": new.call_name
                    or old.call_name
                    or ("" if is_address_term(old.other_term) else old.other_term),
                }
            )
    return reduced.model_copy(update={"edges": edges})


def merge_facts(parts: list[ChapterFacts]) -> ChapterFacts:
    """Facts of a chapter mapped in pieces: lists concatenated, presence de-duplicated."""
    present = list(dict.fromkeys(n for p in parts for n in p.present))
    return ChapterFacts(
        present=present,
        narrator=next((p.narrator for p in parts if p.narrator), None),
        interactions=[i for p in parts for i in p.interactions],
        changes=[c for p in parts for c in p.changes],
        terms=[t for p in parts for t in p.terms],
        facts=[f for p in parts for f in p.facts],
    )


def _map_text(
    runner: LLMRunner,
    model: str,
    cast_text: str,
    heading: str,
    text: str,
    depth: int = 0,
    system: str = MAP_SYSTEM,
) -> ChapterFacts:
    """Map one chapter; if the reply is cut off, map each half and merge (up to 4 pieces).

    Dialogue-heavy chapters can make the model list far more facts than asked for; splitting
    keeps each reply under the output cap instead of failing the whole prescan.
    """
    try:
        return ask_json(
            runner,
            model=model,
            system=system,
            user=f"# Cast\n{cast_text}\n\n# {heading}\n{text}",
            schema=ChapterFacts,
            purpose="prescan.map",
            # The vendor default (~4k tokens) truncates long chapters' fact lists.
            max_output_tokens=MAP_MAX_OUTPUT,
        )
    except TruncatedError:
        lines = text.splitlines()
        if depth >= 2 or len(lines) < 2:
            raise
        logger.warning("%s: câu trả lời bị cắt ngang, đọc lại thành hai nửa", heading)
        mid = len(lines) // 2
        halves = ("\n".join(lines[:mid]), "\n".join(lines[mid:]))
        return merge_facts(
            [
                _map_text(
                    runner, model, cast_text, f"{heading} (part {n})", half, depth + 1, system
                )
                for n, half in enumerate(halves, start=1)
            ]
        )


def chapter_scenes(conn: sqlite3.Connection, chapter_id: int) -> list[list[str]]:
    """The chapter's numbered lines, grouped by scene (consecutive segments of one scene)."""
    scenes: list[list[str]] = []
    last: int | None = None
    for seg in repo.list_segments(conn, chapter_id=chapter_id):
        if not scenes or seg.scene_id != last:
            scenes.append([])
            last = seg.scene_id
        scenes[-1].append(f"[{seg.ordinal}] {seg.plain_text}")
    return scenes


def _pack(items: Sequence[str], limit: int) -> list[list[str]]:
    """Greedy groups of ``items`` whose joined length stays within ``limit``.

    An item longer than ``limit`` gets a group of its own: it is never cut or dropped.
    """
    groups: list[list[str]] = []
    size = 0
    for item in items:
        n = len(item) + 1  # + the joining newline
        if not groups or size + n > limit:
            groups.append([])
            size = 0
        groups[-1].append(item)
        size += n
    return groups


def split_for_map(scenes: Sequence[Sequence[str]], limit: int = MAP_MAX_CHARS) -> list[str]:
    """Cut a chapter into map units of at most ``limit`` chars, keeping every line.

    Units hold whole scenes where possible; only a scene longer than ``limit`` is cut, between
    paragraphs. EPUBs that pack several chapters into one spine file can exceed the limit, and
    cutting them off would keep the later characters and their address out of the bible.
    """
    chunks = ["\n".join(g) for scene in scenes for g in _pack(scene, limit)]
    return ["\n".join(g) for g in _pack(chunks, limit)] or [""]


def _sample(texts: list[str], max_chars: int) -> str:
    """Take evenly balanced head/middle/tail slices when a volume exceeds ``max_chars``."""
    total = sum(len(t) for t in texts)
    if total <= max_chars:
        return "\n\n".join(texts)
    ratio = max_chars / total
    parts: list[str] = []
    for t in texts:
        budget = max(200, int(len(t) * ratio))
        if len(t) <= budget:
            parts.append(t)
        elif budget < 600:
            parts.append(t[:budget] + " […]")
        else:
            head = budget // 2
            tail = budget // 4
            mid = budget - head - tail
            mid_start = max(head, (len(t) - mid) // 2)
            parts.append(f"{t[:head]} […] {t[mid_start : mid_start + mid]} […] {t[-tail:]}")
    return "\n\n".join(parts)


MAX_SHIFT_HINTS = 40


_QUOTED = re.compile(
    r"[\'\u2018\u2019\"\u201c\u201d]([^\'\u2018\u2019\"\u201c\u201d]+)[\'\u2018\u2019\"\u201c\u201d]"
)


_NORM_QUOTE = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2014": "-",
        "\u2013": "-",
        "\u2026": "...",
    }
)
MIN_VERIFIED_QUOTE_CHARS = 16


def _norm_evidence(text: str) -> str:
    return " ".join(text.translate(_NORM_QUOTE).casefold().split())


def verify_chapter_facts(facts: ChapterFacts, text: str, *, ja: bool = False) -> ChapterFacts:
    """Drop map interactions whose quoted evidence does not exist in ``text`` (Trucheman pattern).

    Prevents hallucinated dialogue quotes from fast map models from poisoning the reduce step
    with invented address relationships. Short or omitted quotes are kept as-is.
    """
    if not facts.interactions or not text:
        return facts
    haystack = _norm_evidence(strip_ruby(text) if ja else text)
    strip_chars = "\"' .「」『』。" if ja else "\"' ."
    kept: list[Interaction] = []
    dropped = 0
    for it in facts.interactions:
        raw_q = strip_ruby(it.quote) if ja else it.quote
        q = _norm_evidence(raw_q).strip(strip_chars)
        if len(q) < MIN_VERIFIED_QUOTE_CHARS:
            kept.append(it)
            continue
        if "..." in q:
            pieces = [
                p.strip(strip_chars) for p in q.split("...") if len(p.strip(strip_chars)) >= 8
            ]
            found = bool(pieces) and all(p in haystack for p in pieces)
        else:
            found = q in haystack
        if found:
            kept.append(it)
        else:
            dropped += 1
    if not dropped:
        return facts
    logger.info("prescan: dropped %d interaction(s) with ungrounded quote", dropped)
    return facts.model_copy(update={"interactions": kept})


def called_name(address: str) -> str | None:
    """The name/term used, from a map ``address`` such as "calls him 'Sensei', dry".

    The field is prose with tone and self-pronoun remarks; only the first quoted form says what
    is called. A bare short value ("Tomo-san") is taken as is; anything else is unusable.
    """
    text = " ".join(address.split())
    if m := _QUOTED.search(text):
        return m.group(1).strip()
    return text if text and len(text.split()) <= 3 and "," not in text else None


def address_shifts(maps: dict[int, ChapterFacts]) -> list[str]:
    """Where a pair's way of addressing each other changes for good, as anchor hints.

    Per ordered pair, the chapter's most frequent called name is compared with the established
    one. A new name counts only if it is used again the next time the pair speaks (or it is the
    last time): one-off teasing must not move the anchor, and tone commentary is ignored.
    """
    per_pair: dict[tuple[str, str], list[tuple[int, int, str, str]]] = defaultdict(list)
    for ch_no, facts_ in sorted(maps.items()):
        by_pair: dict[tuple[str, str], list[tuple[Interaction, str]]] = defaultdict(list)
        for it in facts_.interactions:
            name = called_name(it.address)
            if it.speaker and it.addressee and name:
                by_pair[(it.speaker, it.addressee)].append((it, name))
        for pair, its in by_pair.items():
            counts = Counter(name.lower() for _it, name in its)
            top = counts.most_common(1)[0][0]
            first, shown = next((it, n) for it, n in its if n.lower() == top)
            per_pair[pair].append((ch_no, first.segment, top, shown))
    hints: list[str] = []
    for (src, dst), seq in sorted(per_pair.items()):
        # Compared with the established form, so returning after a one-off is not a change.
        cur_key, cur_shown = seq[0][2], seq[0][3]
        for i in range(1, len(seq)):
            ch_no, seg, key, shown = seq[i]
            lasting = i + 1 == len(seq) or seq[i + 1][2] == key
            if key != cur_key and lasting:
                hints.append(f'ch{ch_no}#{seg}: {src} → {dst} gọi "{shown}" (trước: "{cur_shown}")')
                cur_key, cur_shown = key, shown
    return hints[:MAX_SHIFT_HINTS]


# Counted from the original text for Japanese sources (ADR-0018): first-person pronouns and
# name suffixes in each mapped interaction's paragraph. 余, 我 and うち are left out: as parts of
# everyday words (余計, 我慢, うちの) they would be counted as pronouns.
_JA_SELF = re.compile(
    r"俺|オレ|おれ|僕|ボク|ぼく|わたくし|私|わたし|あたし|アタシ|あたい|拙者|わし|儂|わらわ|妾|吾輩|わがはい|オイラ|おいら"
)
_JA_NAME_CHARS = "\u30a1-\u30fa\u30fc\u4e00-\u9fff\u3005"
_JA_BARE_CALL = re.compile(
    rf"(?<![{_JA_NAME_CHARS}])(?:先輩|せんぱい|センパイ|お兄ちゃん|お兄さん|お兄様|兄さん|兄貴|お姉ちゃん"
    r"|お姉さん|お姉様|姉さん|姉貴|お嬢様|ご主人様|旦那様|先生)"
)
_JA_SUFFIXED = re.compile(
    rf"(?<![{_JA_NAME_CHARS}])[{_JA_NAME_CHARS}]{{1,6}}"
    r"(?:さん|くん|君|ちゃん|先輩|せんぱい|様|さま|先生|殿|たん)"
)
_JA_DIALOGUE = re.compile(r"「([^」]*)」?")
MAX_JA_CUES_PER_PAIR = 4


def japanese_address_cues(
    maps: dict[int, ChapterFacts], lines: dict[tuple[int, int], str]
) -> list[str]:
    """Per speaker → addressee: the self pronouns and called forms found in the dialogue of
    the paragraphs the map cited for that pair (``lines``: (chapter, segment) → plain text).

    The map model names who speaks; the code counts the words, so a pair's "俺" or "先輩"
    reaches reduce even when the model's own address note left it out.
    """
    selfs: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    calls: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for ch_no, facts_ in maps.items():
        seen: set[tuple[str, str, int]] = set()
        for it in facts_.interactions:
            key = (it.speaker, it.addressee, it.segment)
            text = lines.get((ch_no, it.segment))
            if not it.speaker or not it.addressee or text is None or key in seen:
                continue
            seen.add(key)
            text = strip_ruby(text)
            speech = " ".join(_JA_DIALOGUE.findall(text)) or text
            pair = (it.speaker, it.addressee)
            selfs[pair].update(_JA_SELF.findall(speech))
            taken: list[tuple[int, int]] = []
            for m in _JA_BARE_CALL.finditer(speech):
                calls[pair][m.group(0)] += 1
                taken.append(m.span())
            for m in _JA_SUFFIXED.finditer(speech):
                if not any(a < m.end() and m.start() < b for a, b in taken):
                    calls[pair][m.group(0)] += 1
    out: list[str] = []
    for pair in sorted(set(selfs) | set(calls)):
        parts = []
        if selfs[pair]:
            top = selfs[pair].most_common(MAX_JA_CUES_PER_PAIR)
            parts.append("tự xưng " + ", ".join(f"{w}×{n}" for w, n in top))
        if calls[pair]:
            top = calls[pair].most_common(MAX_JA_CUES_PER_PAIR)
            parts.append("gọi " + ", ".join(f"{w}×{n}" for w, n in top))
        if parts:
            out.append(f"- {pair[0]} → {pair[1]}: {'; '.join(parts)}")
    return out


def _aggregate(
    cast: CastList,
    maps: dict[int, ChapterFacts],
    established: Sequence[str] = (),
    ja_cues: Sequence[str] = (),
) -> str:
    """Compact digest of all map results (plus earlier volumes' edges) for the reduce prompt."""
    pairs: dict[tuple[str, str], list[str]] = defaultdict(list)
    changes: list[str] = []
    terms: dict[str, str] = {}
    facts: dict[str, list[str]] = defaultdict(list)
    narrators: dict[int, str] = {}
    for ch_no, facts_ in sorted(maps.items()):
        if facts_.narrator:
            narrators[ch_no] = facts_.narrator
        for it in facts_.interactions:
            bucket = pairs[(it.speaker, it.addressee)]
            if len(bucket) < 5:
                bucket.append(
                    f'ch{ch_no}#{it.segment} [{it.tone}] {it.address} — "{it.quote[:120]}"'
                )
        changes += [f"ch{ch_no}#{c.segment}: {c.a}/{c.b}: {c.event}" for c in facts_.changes]
        for t in facts_.terms:
            terms.setdefault(t.term, f"{t.category}: {t.context[:80]}")
        for f in facts_.facts:
            if len(facts[f.character]) < 6 and f.fact not in facts[f.character]:
                facts[f.character].append(f.fact)
    out = ["# Cast"]
    out += [
        f"- {c.name} (aka {', '.join(c.aliases) or '-'}) {c.gender}: {c.descriptor}"
        for c in cast.characters
    ]
    out.append(f"# Narrator per chapter: {narrators or cast.narrator}")
    out.append("# Character facts")
    out += [f"- {who}: {'; '.join(fs)}" for who, fs in facts.items()]
    out.append("# Interactions (speaker → addressee)")
    for (sp, to), lines in sorted(pairs.items()):
        out.append(f"## {sp} → {to}")
        out += [f"  - {line}" for line in lines]
    out.append("# Relationship changes")
    out += [f"- {c}" for c in changes] or ["- none"]
    # Computed from the per-chapter address data above, not by a model: candidate anchors
    # (chapter#segment) for edges whose terms change mid-volume.
    out.append("# Detected address changes")
    out += [f"- {h}" for h in address_shifts(maps)] or ["- none"]
    out.append("# Terms")
    out += [f"- {t} ({info})" for t, info in terms.items()]
    if ja_cues:
        out.append("# Japanese address cues (counted by code from the original text)")
        out += list(ja_cues)
    if established:
        out.append("# Established edges (earlier volumes)")
        out += list(established)
    return "\n".join(out)


_GENDERS: dict[str, Gender] = {"male": "male", "female": "female", "other": "other"}
_GROUP_NAMES = frozenset({"*group", "group", "everyone", "all"})


def pair_lines(bible: Bible, maps: dict[int, ChapterFacts]) -> dict[str, int]:
    """Map interactions per ``src>dst`` (character ids): how much a pair talks, so the review
    list can put the pairs a reader meets most first. Capped per chapter by the map prompt, so
    it ranks pairs rather than counting lines."""
    counts: Counter[str] = Counter()
    for facts_ in maps.values():
        for it in facts_.interactions:
            a = bible.character(it.speaker)
            if it.addressee.strip().lower() in _GROUP_NAMES:
                dst: str | None = GROUP
            else:
                b = bible.character(it.addressee)
                dst = b.id if b else None
            if a is not None and dst is not None and a.id != dst:
                counts[f"{a.id}>{dst}"] += 1
    return dict(sorted(counts.items()))


def reduced_to_bible(
    reduced: Reduced,
    *,
    series: str,
    volume: int,
    first_chapter: int = 1,
    rules: Sequence[Rule] | None = None,
    style: AddressStyle = "modern",
) -> Bible:
    """Bible from a reduce reply. An edge whose relation matches a rule gets the rule's terms
    (``terms_from = "rule:<id>"``, the model's own pair kept in ``suggested``); otherwise the
    model's suggestion (``"llm"``) if valid."""
    rules = load_rules() if rules is None else rules
    reduced = edge_facts(reduced)
    genders = _genders(reduced)
    bible = Bible(series=series, address_style=style)
    for rc in reduced.characters:
        bible.characters.append(
            Character(
                id=slugify(rc.name),
                name=rc.name,
                name_vi=rc.name_vi or rc.name,
                aliases=[a for a in rc.aliases if a and a != rc.name],
                gender=_GENDERS.get(rc.gender.lower(), "unknown"),
                descriptor=rc.descriptor,
                narrator_self=rc.narrator_self or None,
                ref_in_narration=rc.ref_in_narration or None,
            )
        )
    assign_codes(bible)

    def who(ref: str) -> str | None:
        if ref.strip().lower() in _GROUP_NAMES:
            return GROUP
        c = bible.by_name(ref)
        return c.id if c else None

    seen_edges: set[tuple[str, str, int | None, int | None]] = set()
    for re_ in reduced.edges:
        src, dst = who(re_.src), who(re_.dst)
        if src is None or dst is None or src == GROUP:
            logger.info("dropping edge with unknown character: %s → %s", re_.src, re_.dst)
            continue
        call_name = re_.call_name.strip()
        terms_from = "llm"
        suggested: tuple[str, str] | None = None
        if (ruled := _by_rule(re_, genders, rules, style)) is not None:
            # A name the model put where a pronoun belongs is still how A calls B.
            if not call_name and re_.other_term and not is_address_term(re_.other_term):
                call_name = re_.other_term.strip()
            if re_.self_term and re_.other_term and _edge_ok(re_):
                suggested = (re_.self_term.strip(), re_.other_term.strip())
            re_ = re_.model_copy(
                update={"self_term": ruled.self_term, "other_term": ruled.other_term}
            )
            terms_from = f"rule:{ruled.rule_id}"
        if not re_.self_term or not re_.other_term:
            logger.warning(
                "bỏ quan hệ xưng hô %s → %s: không có quy tắc và không có từ xưng hô",
                re_.src,
                re_.dst,
            )
            continue
        if not _edge_ok(re_):
            # A name where a pronoun belongs would make the translator and QA wrong for the
            # whole pair; no edge is better than a wrong one (the reviewer can add it).
            logger.warning(
                "bỏ quan hệ xưng hô %s → %s: %r / %r không phải từ xưng hô tiếng Việt",
                re_.src,
                re_.dst,
                re_.self_term,
                re_.other_term,
            )
            continue
        key = (src, dst, re_.chapter, re_.segment)
        if key in seen_edges:  # the model sometimes repeats a pair; keep its first answer
            continue
        seen_edges.add(key)
        anchor = None
        if re_.chapter is not None and (re_.chapter > first_chapter or (re_.segment or 1) > 1):
            anchor = Anchor(volume=volume, chapter=re_.chapter, segment=re_.segment or 1)
        elif volume > 1:
            anchor = Anchor(volume=volume, chapter=1, segment=1)
        bible.edges.append(
            Edge(
                src=src,
                dst=dst,
                self_term=re_.self_term.strip(),
                other_term=re_.other_term.strip(),
                call_name=call_name,
                anchor=anchor,
                trigger=re_.trigger,
                evidence=re_.evidence[:3],
                source_volume=volume,
                relation=re_.relation.relation() if re_.relation else None,
                terms_from=terms_from,
                # Kept even when equal to the rule's pair: another style may have no rule for it.
                suggested=suggested,
                doubt=re_.doubt,
            )
        )
    bible.glossary = [
        GlossaryEntry(source=g.source, target=g.target, category=g.category)
        for g in reduced.glossary
        # An entry mapping a term to itself tells the translator nothing (50 of 130 measured).
        if g.source and g.target and g.target.casefold() != g.source.casefold()
    ]
    return bible


# ---------------------------------------------------------------------------- run
Progress = Callable[[float, str], None]


def run_prescan(
    db_path: Path,
    volume_id: int,
    *,
    map_runner: LLMRunner,
    map_model: str,
    reduce_runner: LLMRunner,
    reduce_model: str,
    concurrency: int = 4,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    before_call: Callable[[str], None] | None = None,
    rules: Sequence[Rule] | None = None,
    checkpoint_reduce: bool = False,
    compact_reduce: bool = False,
) -> Bible:
    """``before_call(model)`` runs before each paid step (cast, every map, reduce): the
    off-peak gate waits there, and raises :class:`Cancelled` when the user stops.
    ``rules``: the address-term table (default: the shipped one).
    ``checkpoint_reduce``: reuse a stored reduce reply when the aggregated input, reduce
    version and model are unchanged (avoids paying for reduce twice on resume).
    ``compact_reduce``: opt-in compact reduce schema (``red-v5-compact``) for blind A/B."""
    conn = connect(db_path)
    try:
        return _run(
            conn,
            db_path,
            volume_id,
            map_runner,
            map_model,
            reduce_runner,
            reduce_model,
            concurrency,
            progress or (lambda _p, _m: None),
            cancel or threading.Event(),
            before_call or (lambda _model: None),
            load_rules() if rules is None else rules,
            checkpoint_reduce=checkpoint_reduce,
            compact_reduce=compact_reduce,
        )
    finally:
        conn.close()


class Cancelled(Exception):
    """The user stopped the job; checkpoints written so far are kept."""


def _run(
    conn: sqlite3.Connection,
    db_path: Path,
    volume_id: int,
    map_runner: LLMRunner,
    map_model: str,
    reduce_runner: LLMRunner,
    reduce_model: str,
    concurrency: int,
    progress: Progress,
    cancel: threading.Event,
    before_call: Callable[[str], None],
    rules: Sequence[Rule],
    *,
    checkpoint_reduce: bool = False,
    compact_reduce: bool = False,
) -> Bible:
    volume = repo.get_volume(conn, volume_id)
    ja = volume.source_lang == "ja"
    chapters = repo.list_chapters(conn, volume_id)
    map_limit = MAP_MAX_CHARS_JA if ja else MAP_MAX_CHARS
    parts = {ch.id: split_for_map(chapter_scenes(conn, ch.id), map_limit) for ch in chapters}
    texts = {cid: "\n".join(p) for cid, p in parts.items()}
    prompt_version, reduce_version = (
        (PROMPT_VERSION_JA, REDUCE_VERSION_JA) if ja else (PROMPT_VERSION, REDUCE_VERSION)
    )
    if compact_reduce:
        reduce_version = f"{REDUCE_VERSION_COMPACT}-ja" if ja else REDUCE_VERSION_COMPACT
    cast_system, map_system = (CAST_SYSTEM_JA, MAP_SYSTEM_JA) if ja else (CAST_SYSTEM, MAP_SYSTEM)

    # Checkpoints carry the prompt version and model: results of an older prompt or another
    # model must not be reused silently. Untagged ones from before are simply ignored.
    tag = f"@{prompt_version}@{map_model}"
    cast_stage, map_stage = "cast" + tag, "map" + tag

    def stage_of(ch: repo.ChapterRow) -> str:
        # A chapter mapped in parts gets its own key: a checkpoint written before the split
        # existed covers only the chapter's first MAP_MAX_CHARS and must not be reused. Short
        # chapters keep the old key, so the fix does not re-map (and re-bill) every volume.
        n = len(parts[ch.id])
        return map_stage if n == 1 else f"{map_stage}@{n}parts"

    # These progress texts are translated by the app (desktop/app/src/lib/progress.ts).
    progress(0.02, "cast list")
    raw = repo.get_prescan(conn, volume_id=volume_id, stage=cast_stage)
    if raw is None:
        before_call(map_model)
        sample = _sample(
            [texts[ch.id] for ch in chapters], CAST_MAX_CHARS_JA if ja else CAST_MAX_CHARS
        )
        if ja:
            # Earlier volumes (often from the English edition) named the cast already: a
            # Japanese volume must reuse those names, or the notebook splits each person in two.
            known_cast = [
                f"- {c.name} (aka {', '.join(c.aliases) or '-'})"
                for c in load_bible(conn, volume.series_id).characters
            ]
            if known_cast:
                sample = "# Known characters\n" + "\n".join(known_cast) + "\n\n# Text\n" + sample
        cast = ask_json(
            map_runner,
            model=map_model,
            system=cast_system,
            user=sample,
            schema=CastList,
            purpose="prescan.cast",
        )
        repo.put_prescan(conn, volume_id=volume_id, stage=cast_stage, data=cast.model_dump_json())
    else:
        cast = CastList.model_validate_json(raw)
    cast_text = "\n".join(
        f"- {c.name} (aka {', '.join(c.aliases) or '-'}): {c.descriptor}" for c in cast.characters
    )

    maps: dict[int, ChapterFacts] = {}
    todo = []
    for ch in chapters:
        cached = repo.get_prescan(conn, volume_id=volume_id, stage=stage_of(ch), chapter_id=ch.id)
        if cached is not None:
            maps[ch.ordinal] = verify_chapter_facts(
                ChapterFacts.model_validate_json(cached), texts[ch.id], ja=ja
            )
        else:
            todo.append(ch)
    done = len(maps)
    lock = threading.Lock()

    failed: dict[int, str] = {}
    first_error: LLMError | None = None

    def map_one(ch: repo.ChapterRow) -> None:
        nonlocal done, first_error
        if cancel.is_set():
            return
        before_call(map_model)
        heading = f"Chapter {ch.ordinal}: {ch.title}"
        units = parts[ch.id]
        if len(units) > 1:
            logger.info(
                "chương %d dài %d ký tự: đọc trước thành %d phần",
                ch.ordinal,
                len(texts[ch.id]),
                len(units),
            )
        try:
            # Segment numbers stay chapter-wide, so the parts' facts merge like the halves of a
            # truncated reply and reduce still sees one chapter.
            if len(units) == 1:
                facts = _map_text(
                    map_runner, map_model, cast_text, heading, units[0], system=map_system
                )
            else:
                facts = merge_facts(
                    [
                        _map_text(
                            map_runner,
                            map_model,
                            cast_text,
                            f"{heading} (part {n}/{len(units)})",
                            unit,
                            system=map_system,
                        )
                        for n, unit in enumerate(units, start=1)
                    ]
                )
            facts = verify_chapter_facts(facts, texts[ch.id], ja=ja)
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise  # every other chapter would fail the same way
        except LLMError as exc:
            # One chapter must not block the bible: reduce works from the rest, and the
            # next run retries only this chapter (no checkpoint was written for it).
            logger.warning("đọc trước chương %d lỗi: %s", ch.ordinal, exc)
            with lock:
                # A lost connection wins: it is what the person can fix, and the reason
                # the other chapters failed too.
                if first_error is None or (
                    isinstance(exc, ConnectionLostError)
                    and not isinstance(first_error, ConnectionLostError)
                ):
                    first_error = exc
                # Stored in the event and shown by the app: a vendor reply may quote the key.
                failed[ch.ordinal] = redact(str(exc))[:300]
            return
        worker = connect(db_path)
        try:
            repo.put_prescan(
                worker,
                volume_id=volume_id,
                stage=stage_of(ch),
                chapter_id=ch.id,
                data=facts.model_dump_json(),
            )
        finally:
            worker.close()
        with lock:
            maps[ch.ordinal] = facts
            done += 1
            progress(0.05 + 0.75 * done / max(len(chapters), 1), f"map {done}/{len(chapters)}")

    # Warm the shared MAP_SYSTEM + # Cast prefix cache with one chapter before fanning out,
    # avoiding a cold-start miss storm across parallel workers.
    if len(todo) > 1 and concurrency > 1:
        map_one(todo[0])
        rest = todo[1:]
    else:
        rest = todo
    if rest and not cancel.is_set():
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            list(pool.map(map_one, rest))
    if cancel.is_set():
        raise Cancelled
    if failed:
        repo.add_event(
            conn,
            volume_id=volume_id,
            kind="prescan.map_failed",
            payload={"chapters": {str(k): v for k, v in sorted(failed.items())}},
        )
    if failed and not maps:
        # One chapter's own error (a lost connection first, else the first to fail): it keeps
        # its kind (and so the app's message, e.g. "no connection") instead of one English
        # line wrapping a class name.
        assert first_error is not None
        raise first_error
    progress(0.85, "reduce")
    ja_cues: list[str] = []
    if ja:
        lines = {
            (ch.ordinal, seg.ordinal): seg.plain_text
            for ch in chapters
            for seg in repo.list_segments(conn, chapter_id=ch.id)
        }
        ja_cues = japanese_address_cues(maps, lines)
    reduce_user = _aggregate(
        cast,
        maps,
        established_edges(load_bible(conn, volume.series_id), volume.ordinal),
        ja_cues,
    )
    dry = map_runner.provider.name == repo.DRY_RUN_MODEL
    reduce_stage: str | None = None
    cached_reduce: str | None = None
    if checkpoint_reduce and not dry:
        digest = hashlib.sha256(
            f"{reduce_version}\x1f{reduce_model}\x1f{reduce_user}".encode()
        ).hexdigest()[:16]
        reduce_stage = f"reduce@{reduce_version}@{reduce_model}@{digest}"
        cached_reduce = repo.get_prescan(conn, volume_id=volume_id, stage=reduce_stage)
    stored: Reduced | None = None
    if cached_reduce is not None:
        stored = Reduced.model_validate_json(cached_reduce)
        try:
            # The stored form spells out every key, so ``{}`` looks explicit too: only one with
            # terms in it was surely meant.
            if not (stored.glossary and _no_characters_on_purpose(stored, cast)):
                _check_reduced(stored, cast)
        except ValueError:  # stored before replies were checked: ask again
            logger.warning("bỏ sổ tay trống đã lưu của tập %d, hỏi lại model", volume_id)
            stored = None
    if stored is not None:
        reduced = stored
    else:
        before_call(reduce_model)
        reduce_sys = (
            (REDUCE_SYSTEM_COMPACT_JA if ja else REDUCE_SYSTEM_COMPACT)
            if compact_reduce
            else (REDUCE_SYSTEM_JA if ja else REDUCE_SYSTEM)
        )
        asked = 0

        def check(reply: Reduced) -> None:
            nonlocal asked
            asked += 1
            if asked > 1 and _no_characters_on_purpose(reply, cast):
                return  # told that the list was empty, the model says so again
            _check_reduced(reply, cast)

        try:
            reduced = ask_json(
                reduce_runner,
                model=reduce_model,
                system=reduce_sys,
                user=reduce_user,
                schema=Reduced,
                purpose="prescan.reduce",
                max_output_tokens=32_000,
                check=check,
            )
        except BadJSONError as exc:
            raise coded(
                BadJSONError(
                    f"{reduce_model} không trả về sổ tay dùng được (thiếu nhân vật hoặc sai "
                    "định dạng); chạy lại đọc trước, hoặc chọn model khác cho bước này"
                ),
                "notebook_unusable",
                model=reduce_model,
            ) from exc
        if reduce_stage is not None:
            repo.put_prescan(
                conn,
                volume_id=volume_id,
                stage=reduce_stage,
                data=reduced.model_dump_json(),
            )
    # The convention the user chose for this series decides which rules apply.
    style = load_bible(conn, volume.series_id).address_style
    reduced = fix_edges(reduce_runner, reduce_model, reduced, rules, style)
    fresh = reduced_to_bible(
        reduced, series=volume.series_name, volume=volume.ordinal, rules=rules, style=style
    )
    series_bible = load_bible(conn, volume.series_id)
    for ch_no, facts_ in sorted(maps.items()):
        if not facts_.narrator:
            continue
        # Reduce may leave a recurring narrator out of a later volume: the series bible's id is
        # valid after the merge too.
        narrator = fresh.character(facts_.narrator) or series_bible.character(facts_.narrator)
        if narrator is None:
            logger.warning("chương %d: người kể %r không khớp nhân vật nào", ch_no, facts_.narrator)
            continue
        fresh.pov.append(
            ScenePov(volume=volume.ordinal, chapter=ch_no, scene=0, character=narrator.id)
        )
    # A --dry-run reads nothing: merging its empty result would drop this volume's pairs
    # waiting for review, and a new Phase 1 event would withdraw "approved" (release audit).
    known = repo.phase1_done(conn, volume_id)
    if dry:
        merged = load_bible(conn, volume.series_id)
    else:
        # Load, merge and save in one write transaction: two Phase 1 runs of the same series
        # (two volumes, or CLI and web) would otherwise overwrite each other's bible.
        with transaction(conn):
            series_bible = load_bible(conn, volume.series_id)
            if series_bible.address_style != style:
                # The user switched style while the reduce call ran: derive for the one in force.
                apply_style(fresh, series_bible.address_style, rules)
            merged = merge_bibles(series_bible, fresh, volume=volume.ordinal, replace=not failed)
            save_bible(conn, volume.series_id, merged)
    if repo.get_volume(conn, volume_id).status == "imported":
        # Only a first prescan moves the volume on: a rerun (new notebook, a fixed chapter)
        # must not show a translated volume as merely prescanned.
        repo.set_volume_status(conn, volume_id, "prescanned")
    if dry and known:
        progress(1.0, "done")
        return merged
    repo.add_event(
        conn,
        volume_id=volume_id,
        kind="prescan.done",
        payload={
            "characters": len(merged.characters),
            "edges": len(merged.edges),
            "map_failed": sorted(failed),  # shown by CLI and the web job; rerun to retry
            "prompt_version": prompt_version,
            "reduce_version": reduce_version,
            # A --dry-run notebook is empty: a paid run must read ahead again (repo.prescan_done).
            "dry_run": dry,
            "pair_lines": pair_lines(merged, maps),
        },
    )
    progress(1.0, "done")
    return merged
