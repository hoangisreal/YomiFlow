"""Style-note presets: genre templates to fill a series' ``style_notes`` (editor's notes).

Applying a preset only writes the notes (the reviewer edits them further); the system prompt
and its version do not change (ADR-0014). Built-ins are
short and only cover voice and register: pronouns come from the address table and the
general rules from the style guide, which presets must not contradict. The user's own presets
are text files in ``<data>/style_presets/``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path

from yomiflow.content.bible.termsets import valid_name
from yomiflow.shared.errors import coded

DIR_NAME = "style_presets"
MAX_CHARS = 4000  # the notes go into every request's system prompt: keep them short


class PresetError(ValueError):
    """Bad preset name or text; the message is shown to the user."""


@dataclass(frozen=True)
class Preset:
    name: str
    label: str
    text: str
    builtin: bool


BUILTIN: tuple[Preset, ...] = (
    Preset(
        "hoc-duong",
        "Học đường, đời thường",
        "Thể loại học đường/đời thường hiện đại. Thoại học sinh trẻ trung, khẩu ngữ vừa phải "
        "(“ừ”, “thôi mà”, “gì chứ”), câu ngắn; tránh từ Hán Việt trang trọng trong thoại. Lời kể "
        "của người kể giữ giọng tự trào, hơi lười biếng nếu bản gốc như vậy. Đồ ăn, địa danh, "
        "lễ hội Nhật giữ tên gốc, không tự thêm chú thích.",
        True,
    ),
    Preset(
        "ky-ao",
        "Kỳ ảo, dị giới",
        "Thể loại kỳ ảo/dị giới. Tên chiêu thức, kỹ năng, chức nghiệp dịch nhất quán theo sổ tay; "
        "lời kể miêu tả trận đánh nhịp nhanh, động từ mạnh. Quý tộc, vương thất nói trang trọng "
        "hơn dân thường; ma vương, kẻ phản diện có thể dùng giọng kẻ cả. Bảng trạng thái, thông "
        "báo hệ thống giữ khuôn dạng của bản gốc.",
        True,
    ),
    Preset(
        "lang-man",
        "Lãng mạn, tình cảm",
        "Thể loại lãng mạn. Ưu tiên cảm xúc tinh tế: lời kể nội tâm mềm, giàu hình ảnh nhưng "
        "không sến; các câu ngập ngừng giữ dấu lửng và nhịp ngắt của bản gốc. Không làm lời tỏ "
        "tình, trêu chọc trở nên thô hay quá lố.",
        True,
    ),
    Preset(
        "hanh-dong",
        "Hành động, quân sự",
        "Thể loại hành động/quân sự. Câu ngắn, dứt khoát; mệnh lệnh, báo cáo trong đơn vị dùng "
        "giọng gọn và quân phong. Thuật ngữ vũ khí, cấp bậc theo sổ tay, giữ nhất quán. Cảnh căng "
        "thẳng không chêm từ đệm.",
        True,
    ),
    Preset(
        "trinh-tham",
        "Trinh thám, bí ẩn",
        "Thể loại trinh thám/bí ẩn. Dịch sát chi tiết manh mối (giờ giấc, đồ vật, lời khai): không "
        "lược, không diễn giải thêm, không để lộ điều bản gốc còn giấu. Lời suy luận rõ ràng, "
        "mạch lạc; câu hỏi gài bẫy giữ hai nghĩa nếu được.",
        True,
    ),
)


def preset_dir(data_dir: Path) -> Path:
    return data_dir / DIR_NAME


def _path(data_dir: Path, name: str) -> Path:
    name = name.strip()
    if not valid_name(name):
        raise coded(
            PresetError(f"tên mẫu không hợp lệ: {name!r} (chữ, số, cách, - _ .)"),
            "preset_bad_name",
            name=name,
        )
    return preset_dir(data_dir) / f"{name}.txt"


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n")).strip()
    if not text:
        raise coded(PresetError("ghi chú văn phong trống"), "preset_empty")
    if len(text) > MAX_CHARS:
        raise coded(
            PresetError(f"ghi chú quá dài ({len(text)} > {MAX_CHARS} ký tự)"),
            "preset_too_long",
            chars=len(text),
            max=MAX_CHARS,
        )
    return text


def list_presets(data_dir: Path) -> list[Preset]:
    """Built-ins first, then the user's (a user preset may not reuse a built-in name)."""
    out = list(BUILTIN)
    taken = {p.name for p in BUILTIN}
    folder = preset_dir(data_dir)
    if folder.is_dir():
        for path in sorted(folder.glob("*.txt")):
            if path.stem in taken:
                continue
            try:
                text = path.read_text(encoding="utf-8")[: MAX_CHARS + 1]
                out.append(Preset(path.stem, path.stem, _clean(text), False))
            except OSError, UnicodeDecodeError, PresetError:
                continue  # a broken file is not offered; the user sees it is missing
    return out


def get_preset(data_dir: Path, name: str) -> Preset | None:
    return next((p for p in list_presets(data_dir) if p.name == name), None)


def save_preset(data_dir: Path, name: str, text: str) -> Preset:
    if any(p.name == name.strip() for p in BUILTIN):
        raise coded(
            PresetError(f"{name!r} là mẫu có sẵn; chọn tên khác"), "preset_builtin", name=name
        )
    path = _path(data_dir, name)
    clean = _clean(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".txt.tmp")
    tmp.write_text(clean + "\n", encoding="utf-8")
    tmp.replace(path)
    return Preset(path.stem, path.stem, clean, False)


def delete_preset(data_dir: Path, name: str) -> bool:
    """Remove a user preset; False when there is none of that name (built-ins stay)."""
    path = _path(data_dir, name)
    if not path.is_file():
        return False
    path.unlink()
    return True
