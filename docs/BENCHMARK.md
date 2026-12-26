# Benchmark chi phí – hiệu năng

Số đo mới nhất: bản 0.6.0, ngày 2026-12-26. Số đo cũ hơn nằm ở [cuối trang](#số-đo-cũ--2026-12-10). Token, tiền và thời
gian lấy từ `llm_call` và `job` thật trong SQLite, không ước tính.

## Bản 0.6.0: một tập light novel qua Codex CLI, agy và OpenRouter

Một light novel học đường có bản quyền, tập 1, tiếng Anh: 70,6k token nguồn, 2.704 đoạn. Chạy chế độ **Dịch tự động**, mọi
bước dùng chung một model, effort `low`, prompt `p2-v7`, không có model dự phòng.

| | `gpt-6.1-terra` (Codex CLI) | `gemini-helium-low` (agy) | `qwen/qwen4-max` (OpenRouter) |
|---|---:|---:|---:|
| **Điểm bản dịch thô, chương 3 (thang 10)** | **8,6** | 8,5 | 6,8 |
| Đọc trước cả tập | ~10 credit | | $0,83 |
| Dịch 2.704 đoạn | ~36 credit | | $1,95 |
| Rà lại và tổng duyệt AI | ~9 credit, chưa xong | | $1,39 |
| **Tổng** | **~56 credit, chưa xong** | **~5% hạn mức tuần nhóm Gemini** | **$4,17** |
| Từ lúc bắt đầu tới khi có đủ bản dịch thô | ~21 phút | ~17 phút | ~30 phút |
| Tới khi có EPUB | chưa xong | 24,5 phút | ~41 phút |
| Yêu cầu cùng lúc | 4 | 1 | 4 |
| Token vào / ra | 3,94M / 186k | 7,37M / 268k | 5,42M / 535k |
| Cache hit | 70% | 54% | 76% |

- **Phía Codex chưa chạy hết:** workspace hết credit khi đang rà lại, sau khi đã dịch đủ 2.704 đoạn. Vì vậy chất lượng được
  so ở **bản dịch thô**, trước bước rà lại, là phần cả ba bên đều có đủ.
- **Phía agy chạy một mạch,** không lượt gọi nào lỗi. `agy usage` đi từ 9% xuống 4% hạn mức tuần và từ 91% xuống 65% hạn mức
  5 giờ. Đây là phần trăm của gói đã dùng để đo; gói khác sẽ ra số khác. EPUB xuất ra không có lỗi `epubcheck`.
- **Phía Qwen chạy hai lần:** lần đầu dừng ở chương 3 vì một lỗi của app khi model trả lời rỗng (đã sửa ở #176), lần sau chạy
  tiếp từ chỗ dừng. Chi phí và thời gian là tổng hai lần. EPUB xuất ra không có lỗi `epubcheck`.
- Bản thô của Qwen có 8 đoạn sót chữ Hán, 3 đoạn ở chương 3; các bước rà lại của app đã dọn hết. Điểm ở trên **chưa** tính
  phần dọn này.
- Credit là số quy đổi từ token theo [bảng giá Codex](https://learn.chatgpt.com/docs/pricing) (25 / 1,25 / 125 credit cho
  1M token vào / vào từ cache / ra), không phải số Codex báo.

### Điểm từng giám khảo

| | Nghĩa | Xưng hô | Văn phong | Kỹ thuật | Trung bình | Lỗi nặng / nhẹ |
|---|---:|---:|---:|---:|---:|---:|
| Terra, giám khảo 1 | 8,60 | 8,35 | 8,45 | 8,90 | 8,57 | 3 / 44 |
| Terra, giám khảo 2 | 8,60 | 8,45 | 8,40 | 8,95 | 8,60 | 1 / 40 |
| Helium, giám khảo 1 | 8,45 | 8,45 | 8,10 | 8,50 | 8,38 | 3 / 51 |
| Helium, giám khảo 2 | 8,45 | 8,85 | 8,35 | 8,55 | 8,55 | 2 / 48 |
| Qwen, giám khảo 1 | 7,90 | 6,60 | 7,35 | 6,05 | 6,97 | 8 / 61 |
| Qwen, giám khảo 2 | 7,65 | 5,80 | 7,05 | 5,65 | 6,54 | 20 / 77 |

Mỗi giám khảo còn xếp hạng ba bản dịch của 60 đoạn rút ngẫu nhiên từ cả tập. Số phiếu gộp của hai giám khảo:

| So từng cặp | Phiếu |
|---|---:|
| Terra – Helium | **69** – 47 (4 hòa) |
| Terra – Qwen | **83** – 36 (1 hòa) |
| Helium – Qwen | **82** – 38 |

- **Terra:** mượt và sạch nhất, nhưng đôi khi làm phẳng giọng mỉa của người kể hoặc giải thích luôn câu đùa.
- **Helium:** giữ giọng kể hài và xưng hô đều nhất, nhưng còn vài chỗ dịch sát chữ và hiểu sai nhỏ.
- **Qwen:** có vài câu đùa hay nhất, nhưng hay dịch sát chữ, sót chữ Hán, và cho một nhân vật rụt rè nói năng quá suồng sã với
  người mới gặp.

Trước khi có bản của agy, hai giám khảo khác đã chấm mù riêng Terra và Qwen: 8,5 và 6,5 điểm, phiếu 81 – 36 (3 hòa).

### Vòng chọn model

Trước khi đo cả tập, tám model dịch ba truyện ngắn tự viết trong `bench/stories/` (hai tiếng Anh, một tiếng Nhật; 274 đoạn)
với cùng một sổ tay cho sẵn, effort `low`. Chỉ đo bước dịch.

| Model | Qua | Điểm (thang 10) | Lỗi nặng / nhẹ | Chi phí |
|---|---|---:|---:|---:|
| `gpt-6.2-sol` | Codex CLI | 9,2 | 0 / 22 | ~6,4 credit |
| **`gpt-6.1-terra`** | Codex CLI | 9,0 | 0 / 28 | ~3,0 credit |
| `moonshotai/kimi-k3.1-pro` | OpenRouter | 8,8 (chỉ hai truyện) | 0 / 27 | $0,366 |
| **`qwen/qwen4-max`** | OpenRouter | 8,7 | 4 / 30 | $0,152 |
| `gpt-6-luna` | Codex CLI | 8,3 | 8 / 44 | ~0,3 credit |
| `deepseek/deepseek-v4.1-flash-1214` | OpenRouter | 8,0 | 10 / 59 | $0,009 |
| `z-ai/glm-5.4` | OpenRouter | 6,0 | 29 / 77 | $0,075 |
| `z-ai/glm-5.3` | OpenRouter | 5,9 | 30 / 75 | $0,035 |

Lỗi là tổng của hai giám khảo. Mỗi bên lấy model điểm cao nhất; model rẻ hơn mà kém không quá 0,3 điểm thì được chọn thay.
Kimi bị loại vì chi phí ngoại suy cho cả tập (khoảng 15 USD) vượt ngân sách đo.

### Thử thêm qua agy (gói Antigravity)

Cùng ba truyện, cùng sổ tay, effort `low`, chạy một luồng qua `agy` 1.6.4. Hai giám khảo mới chấm mù bốn model của agy lẫn với
ba bản dịch ở vòng trên để làm mốc. Vì là lượt chấm khác nên điểm mốc lệch 0,1–0,5 so với bảng trên; chỉ nên so các dòng
trong cùng một bảng.

| Model | Qua | Điểm (thang 10) | Lỗi nặng / nhẹ | Thời gian | Hạn mức tuần đã dùng |
|---|---|---:|---:|---:|---:|
| `gemini-4-neon-low` | agy | 9,00 | 0 / 36 | 255 giây | ~2% nhóm Gemini |
| `gpt-6.1-terra` (mốc) | Codex CLI | 8,80 | 0 / 40 | | |
| **`gemini-helium-low`** | agy | 8,75 | 3 / 39 | 126 giây | ~3% nhóm Gemini |
| `gemini-4-hydrogen-low` | agy | 8,68 | 4 / 45 | 119 giây | ~1% nhóm Gemini |
| `qwen/qwen4-max` (mốc) | OpenRouter | 8,56 | 9 / 30 | | |
| `claude-sonnet-5-5-low` | agy | 8,22 | 10 / 48 | 134 giây | ~11% nhóm Claude/GPT |
| `deepseek/deepseek-v4.1-flash-1214` (mốc) | OpenRouter | 7,50 | 21 / 59 | | |

- Theo quy tắc ở trên, Gemini Helium được chọn: kém Neon 0,25 điểm, [giá API](https://aistudio.google.com/docs/pricing) bằng
  một nửa.
- `agy usage` chỉ báo phần trăm tròn, nên chênh lệch 1–2% giữa ba model Gemini nằm trong sai số.

### Cách chấm và giới hạn

- Giám khảo là hai phiên Claude (Opus) độc lập, không biết tên model; thứ tự các bản được đảo giữa hai giám khảo và ở từng
  đoạn. Ở lượt chấm ba bản, mỗi giám khảo được chia thành hai phiên, mỗi phiên nửa chương. Điểm là trung bình của bốn tiêu
  chí. Số lỗi do giám khảo tự đếm, chỉ nên xem là gần đúng.
- Terra và Helium chỉ cách nhau 0,1 điểm, nên chưa đủ để nói bản nào hay hơn nếu chỉ nhìn điểm; phiếu từng đoạn nghiêng về
  Terra.
- **Chỉ một cuốn sách,** một thể loại, một lần chạy cho mỗi model. Không có giám khảo người.
- Điểm vòng chọn model và điểm cả tập không so được với nhau: vòng đầu dùng truyện ngắn và sổ tay cho sẵn, còn ở lượt cả tập
  mỗi model tự lập sổ tay của nó.
- OpenRouter tự chọn nhà cung cấp phía sau, nên tốc độ và chất lượng có thể khác ở lần chạy khác.
- `codex-cli` được đặt `max_parallel = 4`; app đặt sẵn là 2, khi đó có thể chậm hơn.

# Số đo cũ — 2026-12-10

Đo trên mã nguồn trước bản phát hành đầu tiên; prompt và model đã đổi từ đó, chỉ giữ để tham khảo.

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
