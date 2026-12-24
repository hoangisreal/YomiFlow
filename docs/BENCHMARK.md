# Benchmark chi phí – hiệu năng

Đo 2026-12-10 trên mã nguồn trước bản phát hành đầu tiên. Mọi số là `llm_call` thật trong SQLite, không ước tính.

## Ngữ liệu (chạy lại được)
- **Pride and Prejudice** (Project Gutenberg #1342, phạm vi công cộng), EPUB `ebooks/1342.epub3.images`.
  Pha 1 trên cả sách (182.6k token nguồn); Pha 2 trên chương 1 của YomiFlow (= front matter + Chapter I–X):
  **540 đoạn, ~28.6k token nguồn**.
- Một light novel học đường có bản quyền, tập 1 (riêng tư): chỉ công bố số liệu, xem bảng dưới.

## Cấu hình đo được
Chỉ `deepseek:deepseek-flash` (giờ cao điểm, chưa giảm giá thấp điểm). Chưa đo — không suy đoán: ChatGPT qua Codex,
Claude API, Gemini API, agy (hết quota lúc đo), model local.

## Kết quả — Pride and Prejudice
| Bước | Lượt gọi | Token vào / ra | Cache hit | Chi phí | Thời gian model |
|---|---:|---:|---:|---:|---:|
| Pha 1 cả sách (map/cast/reduce/fix) | 13 | 328.7k / 61.2k | 13% | $0.080 | ~2.7 phút |
| Pha 2 dịch chương 1 (540 đoạn) | 14 | 413.4k / 62.5k | 79% | $0.051 | ~5.5 phút |
| `fix-pronouns` + `refine session` (chương 1) | 7 | ~249k / ~20k | — | $0.033–0.036 | ~1 phút |

0 đoạn lỗi; xuất EPUB áp 540/540 đoạn, validator 0 cảnh báo; epubcheck chỉ báo 2 lỗi có sẵn trong EPUB gốc
của Gutenberg (`aria-label` trong `toc.xhtml`).

Suy ra (flash, dịch + sửa xưng hô + refine): **~$0.003 / 1.000 token nguồn**, ~$0.15 / 1.000 đoạn; một light
novel ~180k token ≈ **$0.6–0.7** gồm cả Pha 1.

## Chất lượng — so mù A/B
30 đoạn khác nhau rút ngẫu nhiên, X/Y đảo từng mục, 2 giám khảo độc lập (subagent), khóa tách riêng
(`bench/blind_pack.py`).

| So sánh | QA `pronoun` (ch. 1) | Giám khảo 1 | Giám khảo 2 |
|---|---:|---:|---:|
| A chỉ dịch vs B + fix-pronouns + refine (quy tắc cũ) | 148 → 32 | A 15 – B 15 | A 25 – B 4 (1 hòa) |
| A chỉ dịch vs C + fix-pronouns + refine (quy tắc người lạ mới) | 148 → 27 | **A 27 – C 3** | **A 27 – C 3** |
| A chỉ dịch vs D: `address-style classic`, Pha 1 + dịch + fix-pronouns + refine | 148 → 18 | A 9 – **D 15** (6 hòa) | A 13 – D 14 (3 hòa) |

Bài học: số cảnh báo QA giảm không chứng minh bản dịch tốt hơn. Bảng xưng hô mặc định là quy ước light novel hiện
đại (vợ chồng, quý ông thân thiện → `anh/em`); với tiểu thuyết cổ điển flash tự chọn `ông/bà–tôi`, `tôi/ngài/cô`
đúng hơn, và `fix-pronouns`/`refine` kéo bản dịch về bảng làm nó tệ đi (B, C). Văn phong `classic` (D: 98 cạnh,
40 theo quy tắc, 58 giữ cặp model gợi ý; $0.147 cả Pha 1 lẫn sửa) đảo ngược kết quả: bản sửa nhỉnh hơn bản chỉ
dịch (tổng 29–22, 9 hòa). Lỗi còn lại giám khảo nêu: cặp gợi ý `anh/em` cho Elizabeth → Darcy và ông Bennet →
con gái. **Khuyến nghị: tiểu thuyết cổ điển chọn văn phong `classic` rồi chạy đủ dòng lệnh**, rà các cạnh `llm`.

## Light novel học đường, tập 1 (bản quyền — chỉ số liệu)
Nhập mới 2026-12-10, mọi bước `deepseek-flash`; chương 3 = 666 đoạn.

| Bước | Lượt gọi | Cache hit | Chi phí |
|---|---:|---:|---:|
| Pha 1 cả tập (70.6k token nguồn; 18 nhân vật, 59 cạnh) | 17 | 49% | $0.043 |
| Dịch chương 3 (0 đoạn lỗi) | 17 | 90% | $0.036 |
| `fix-pronouns` + `refine session` chương 3 | 25 | 90% | $0.023 |

| So mù chương 3, 30 đoạn khác nhau | QA `pronoun` | Giám khảo 1 | Giám khảo 2 |
|---|---:|---:|---:|
| A chỉ dịch vs B + fix-pronouns + refine | 88 → 7 | **B 14** – A 5 (11 hòa) | **B 23** – A 6 (1 hòa) |

Trước đó (2026-12-08, `p2-v5`, thang 10): agy 8.75 vs flash + refine 5.80; trọn tập flash dịch + sửa $0.517.

## Kết luận
- **Light novel (thể loại bảng xưng hô được hiệu chỉnh): chạy đủ `translate → fix-pronouns → refine`** — thắng rõ.
- **Tiểu thuyết cổ điển: `address-style <vid> classic` trước Pha 1, rồi chạy đủ** — bảng hiện đại kéo bản dịch tệ
  đi (27–3), văn phong `classic` thắng lại bản chỉ dịch (29–22).
- Chi phí flash: ~$0.1 cho một chương ~650 đoạn gồm cả sửa; một tập light novel ~$0.5–0.7 gồm Pha 1.

## Chạy lại
```bash
uv run yomiflow --data-dir /tmp/m8 import pg1342.epub --series "Pride and Prejudice"
uv run yomiflow --data-dir /tmp/m8 --all-models deepseek:deepseek-flash --budget 1 prescan 1
uv run yomiflow --data-dir /tmp/m8 approve 1
uv run yomiflow --data-dir /tmp/m8 --all-models deepseek:deepseek-flash --budget 1 translate 1 --chapters 1
cp -r /tmp/m8 /tmp/m8-b   # rồi fix-pronouns 1 và refine 1 --chapters 1 --mode session trên bản sao
uv run python bench/blind_pack.py pack --a /tmp/m8:1 --b /tmp/m8-b:1 --chapter 1 -o /tmp/blind
```
