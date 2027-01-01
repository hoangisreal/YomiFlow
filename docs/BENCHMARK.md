# Benchmark chi phí – hiệu năng

## Core v2 · nhánh thử nghiệm, 01/01/2027

Chọn `translate --core-v2` cho một lượt CLI hoặc bật trong **Cài đặt → Kết nối
và model → Model cho từng bước và tùy chỉnh khác**. Bản Desktop của nhánh này
đóng gói mô-đun Rust. V1 vẫn là mặc định. Tắt tùy chọn để quay lại v1.
Dùng hai bản sao độc lập khi so sánh: lệnh dịch tiếp vẫn giữ các dòng đã lưu,
kể cả từ v1. Cache của cửa sổ v2 thì tách riêng. Không cần thay lược đồ SQLite.

Trên Linux, từ gốc worktree có môi trường Python 3.14 và các crate đã lưu:

```bash
CARGO_NET_OFFLINE=true uv run --offline python desktop/sidecar/build.py --native-only
export PYTHONPATH="$PWD/bench/context/target/python"
uv run --offline yomiflow --data-dir /tmp/yf-copy --dry-run translate 1 --core-v2
uv run --offline python bench/context_bench.py --data-dir bench/out/pilot --engine windows
```

Dòng dry-run cần bản sao đã nhập tập 1. `--offline` của uv
chỉ áp dụng cho gói phần mềm, không thay thế `--dry-run`. Lệnh benchmark chỉ dùng
MockProvider, đọc bản sao 5 tập ở chế độ chỉ đọc, chạy mỗi nhánh trên một DB tạm
với sổ tay đã đóng băng của từng tập và hai worker. Không gọi API.

| Đo toàn bộ lượt dịch | v1 | v2 |
|---|---:|---:|
| Cảnh / đoạn đã ghi | 243 / 10.519 | 243 / 10.519 |
| Đoạn lỗi | 0 | 0 |
| Ký tự đầu vào, cộng cả lịch sử và lượt phụ | 24.267.592 | 7.542.161 |
| Lượt dịch chính | 247 | 293 |
| Tổng lượt gọi mock | 468 | 545 |

Giảm 68,9% ký tự nhưng tăng 16,5% lượt gọi. V2 tách cửa sổ khi đổi quan hệ;
echo không tạo mã người nói nên cũng kích hoạt lượt xin ghi chú. Đây không phải
số token tính phí hay tỷ lệ retry của model thật. AGY có cách nối phiên riêng;
không ngoại suy mức giảm ký tự này sang lượt dịch thật.

Kiểm tra riêng cache local trên DB tạm: sau lượt echo đầu, thêm một thuật ngữ
đã xác nhận nhưng không có trong sách rồi xóa dòng máy dịch trên bản sao, giữ
cache. V1 dùng lại 0/10.519 đoạn (468 lượt mock); v2 dùng lại 10.519/10.519
đoạn (0 lượt mock). Đây là tình huống thay đổi không liên quan, không phải tỷ
lệ hit chung. Test thay đổi xưng hô trong cảnh kiểm tra chiều ngược lại: chỉ
cửa sổ bị ảnh hưởng phải dịch lại.

AGY nối các lượt thành công trong cùng chương khi lịch sử còn vừa ngân sách;
đổi tuyến, chia lại vì cắt câu hoặc sửa lỗi thì không giả lập câu trả lời cũ.
Mỗi cửa sổ chỉ dùng nguồn hiện tại và gợi nhớ từ nguồn đứng trước, không lấy
câu trả lời của chương đang chạy song song. Ưu tiên luật đã duyệt. Với quan hệ
đề xuất, dùng mốc muộn nhất giữa hiệu lực, tập nguồn và lần đầu khớp nguyên văn
một dòng bằng chứng. Nếu không định vị được bằng chứng thì chỉ có mốc và tập;
không suy ra chính xác lúc tiết lộ bí mật từ lời diễn giải. Tên chính, POV và
quy ước biên tập chưa có thời điểm riêng. Không xem đây là chứng minh đã loại
mọi tiết lộ sớm.

### Đối chứng Core v2 trên một tập thật

Ngày 01/01/2027, Linux x64, `378effc`, tập 1 của bộ bên dưới, Anh → Việt.
So hai đường dịch trong cùng bản build, không phải hai bộ cài. Chạy v1 rồi v2
trên hai bản sao cùng nguồn và sổ tay, `--start-over keep`, không có dòng khóa tay.
Chỉ dùng `agy:gemini-helium-low`, không fallback; chưa sửa xưng hô hay biên tập.
Mỗi bên dịch đủ 18 chương, 60 cảnh, xuất 2.368/2.368 đoạn, EPUBCheck đạt.

| Một lượt mỗi bên | v1 | Core v2 |
|---|---:|---:|
| Gọi dịch / retry | 72 / 0 | 82 / 0 |
| Token vào / ra | 2.160.158 / 157.718 | 1.874.700 / 161.033 |
| Token vào trúng cache AGY | 1.375.955 (63,7%) | 1.066.689 (56,9%) |
| Token vào không trúng cache | 784.203 | 808.011 |
| Tổng thời gian gọi model | 714,0 s | 749,1 s |
| Trung vị / p95 mỗi lượt gọi | 9,33 / 19,30 s | 8,98 / 15,44 s |
| QA xưng hô / thoại chấm được | 24 / 1.306 | 14 / 1.254 |
| Không cảnh báo xưng hô theo từng ¼ (%) | 99,0 · 97,1 · 99,0 · 97,7 | 99,7 · 98,8 · 98,7 · 98,5 |
| Giữ thuật ngữ theo từng ¼ (%) | 100 · 100 · 100 · 96 | 100 · 100 · 100 · 100 |

V2 giảm 13,2% token vào nhưng tăng 3,0% token không trúng cache và 4,9% tổng
thời gian gọi. Đây là quota thuê bao, không suy ra USD tiết kiệm. Một lần chạy
tuần tự không đo được lợi ích song song hay loại trừ biến động máy chủ. Cả hai
không phải thử lại nên chưa đo được mức giảm retry.

Theo `bench/consistency.py`, trong 1.527 câu thoại có 221 → 272 câu không đủ
dữ liệu chấm và 0 → 1 ngoại lệ có chủ ý. Trên **1.238 câu chấm được ở cả hai**
(ghép theo ID đoạn và số thứ tự thoại), 6 bị cảnh báo ở cả hai, 12 chỉ ở v1,
8 chỉ ở v2: 18 → 14, không phải giảm 10 lỗi đã xác nhận. Model tự ghi người
nói/nghe; không có cảnh báo không đồng nghĩa dịch đúng. QA còn báo một câu
lặp nguồn ở mỗi bản và 1 → 2 cảnh báo độ dài.

**Chấm mù trước hiệu chỉnh.** `bench/blind_pack.py`, seed 7, 40 đoạn trích
rải đều (790 dòng, 18.197 từ nguồn) và 6 mẫu kiểm soát không tính điểm.
Mỗi đoạn được chấm riêng hai lần, đảo X/Y, chỉ có nguồn và hai bản dịch,
không kèm sổ tay. Cùng Helium Low dịch và chấm, không phải hai giám khảo
độc lập. Hai lượt phát hiện 28/29 và 27/29 lỗi cài sẵn; không loại trích dẫn nào.

| Chỉ số | v1 | Core v2 |
|---|---:|---:|
| Điểm lỗi/1.000 từ (thấp hơn tốt hơn) | 3,86 | 4,53 |
| Theo thứ tự trình bày 1 / 2 | 3,78 / 3,95 | 4,66 / 4,39 |
| Được chọn ở cả hai thứ tự | 21 | 18 |
| Lượt đánh dấu xưng hô / văn phong | 29 / 49 | 20 / 30 |
| Lượt đánh dấu thuật ngữ / sai nghĩa / bỏ sót | 4 / 22 / 9 | 30 / 27 / 14 |

Một đoạn đổi lựa chọn khi đảo thứ tự. Số lần đánh dấu cộng cả hai lượt,
không phải số lỗi độc lập. Riêng v2, 22/30 đánh dấu thuật ngữ trích cùng
một tên nhân vật, không phải mục trong bảng thuật ngữ. Không coi đây là
22 lỗi khác nhau hoặc kết luận về cách viết đúng khi không có sổ tay.

Chênh lệch v2 − v1 **+0,67** điểm lỗi/1.000 từ, khoảng bootstrap 95% lấy
mẫu lại theo đoạn **[−1,41; +2,83]**. Chưa chứng minh v2 tốt hơn hoặc tương
đương về chất lượng. Không dùng số liệu cache local, mức giảm cảnh báo hay
tốc độ truy xuất riêng để thay cho kết quả này. **Giữ v1 mặc định, chưa phát
hành 0.8.0.**

## Thử nghiệm Rust: truy xuất ngữ cảnh và dịch đối chứng

Ngày 01/01/2027 (UTC+7), *Yumemiru Danshi wa Genjitsushugisha*, tập 1–5, Anh → Việt.
Python 0.7.0 (`a6d13fb`), mã thử nghiệm `e207fe0`, Linux x64, CPython 3.14.10, Rust 1.101.0
(`--release`, PyO3 0.28.3). Mã thử nghiệm chỉ chạy trong [benchmark](../bench/context_bench.py),
**không nằm trong bộ cài 0.7.0**.

### Ngoại tuyến: cả 10.519 đoạn, 243 cảnh

Dùng bản sao SQLite và ảnh chụp sổ tay lúc dịch **từng tập**, không lấy sổ tay cuối tập 5
cho các tập trước. A là hàm Python tìm người có mặt, chọn các cạnh xưng hô theo mốc và
lấy nhân vật phụ, thuật ngữ theo cảnh. B thay phần tra cứu bằng Rust, giữ khâu chuẩn hóa
và trình bày bằng Python. **243/243 cảnh trùng** tập mã nhân vật, danh sách cạnh có thứ tự
và chuỗi ngữ cảnh phụ. Đây không phải kiểm chứng tương đương toàn bộ quy trình dịch.

C dùng B rồi thêm tối đa một đoạn nguồn ở mỗi phạm vi: cảnh trước trong chương, chương
trước trong tập, tập ngay trước, các tập xa hơn. Chỉ lập chỉ mục sau khi tra cảnh hiện tại.
Đoạn dài 30–320 ký tự, trùng ít nhất hai từ dài từ năm ký tự; ưu tiên từ ít gặp, hòa thì
lấy đoạn mới hơn. Không dùng câu dịch cũ. 695 đoạn gợi nhớ (157, 232, 178, 128 theo bốn
phạm vi) đều đứng trước cảnh đích. Đúng thứ tự không đảm bảo đúng sự kiện: sổ tay chung
đã đọc trước cả tập, và hai từ trùng có thể không liên quan.

| Tập | Cảnh | B trùng A | C có gợi nhớ | Phần tư 1 | 2 | 3 | 4 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 60 | 60 | 58 | 13 | 15 | 15 | 15 |
| 2 | 52 | 52 | 51 | 12 | 13 | 13 | 13 |
| 3 | 51 | 51 | 50 | 12 | 13 | 13 | 12 |
| 4 | 38 | 38 | 37 | 9 | 9 | 10 | 9 |
| 5 | 42 | 42 | 41 | 10 | 10 | 11 | 10 |
| **Bộ** | **243** | **243** | **237** | **56** | **60** | **62** | **59** |

Bốn cột cuối đếm cảnh có gợi nhớ theo thứ tự cảnh trong từng tập. Đo mỗi cấu hình ở
tiến trình riêng, làm nóng một lượt rồi đo 20 lượt trên dữ liệu đã nạp. Thời gian tính bằng
ms, **trung vị / p95**; tra cứu tính trên 4.860 lượt/cấu hình. CPU là thời gian CPU của
tiến trình, RAM là RSS đỉnh gồm cả Python, dữ liệu và thư viện. Không tính SQLite, chờ
model, QA hay xuất sách. Có tác vụ khác chạy trên máy, không suy rộng sang thiết bị khác.

| Cấu hình | Cả bộ | CPU | Lập chỉ mục cả bộ¹ | Tra mỗi cảnh | RAM (MiB) |
|---|---:|---:|---:|---:|---:|
| A · Python | 5.637 / 10.185 | 5.626 / 10.146 | 1,05 / 1,76 | 19,61 / 73,50 | 93,9 |
| B · Rust tương đương | 179 / 180 | 179 / 179 | 2,31 / 2,41 | 0,55 / 1,76 | 94,5 |
| C · Rust có gợi nhớ | 293 / 296 | 292 / 296 | 24,51 / 24,67 | 0,89 / 2,53 | 101,0 |

¹ Gồm chia sổ tay thành phần cố định và phần theo cảnh; C gồm cả cập nhật chỉ mục sau mỗi
cảnh. Ở loạt đo trước khi dựng lại thư viện, trung vị A/B/C là 6.212/265/446 ms. Thứ tự
không đổi, nhưng mức chênh thay đổi theo tải máy. Tệp mở rộng Linux x64 là 754.488 byte,
**không** phải mức tăng dung lượng bộ cài.
Bộ cài đã phát hành, theo thứ tự x64 / arm64 (MiB): Windows Setup 35,1 / 33,2;
Linux AppImage 123,5 / 119,7; macOS DMG 43,7 / 44,4. Không có bộ cài B hoặc C để
so sánh kích thước sau khi đóng gói.

### Pilot: 30 cặp cảnh, không dịch lại năm tập

Mỗi tập chia sáu khoảng liên tiếp, lấy cảnh gần giữa mỗi khoảng (8–60 đoạn, 800–6.400 ký tự).
30 cảnh, 815 đoạn; cả 30 đều có gợi nhớ. Mỗi cảnh là một phiên mới, chỉ đưa nguồn của
cảnh đó, bật sổ tay động. Dùng cùng hàm dựng lời nhắc 0.7.0 cho hai bên, C chỉ thêm bằng
chứng nguồn. Không mô phỏng hội thoại cả chương, sửa QA hay biên tập. B trùng A nên không
tốn thêm một lượt dịch B. Chỉ dùng `agy:gemini-helium-low` (agy 1.6.7, ACP) để dịch và chấm,
không dự phòng. Lượt lịch sử có model khác bên dưới **không phải đối chứng**; sổ tay chung
vẫn chịu ảnh hưởng của lần đọc trước có trợ giúp ở tập 2.

Trộn thứ tự gọi và nhãn X/Y (seed 701); chấm hai lần, lần hai đảo vị trí. Giám khảo thấy
cùng bằng chứng về người kể, cặp xưng hô, từ ngữ và đoạn nguồn trước đó. Chấm người nói,
người nghe và quan hệ đúng lúc; nhất quán tên, giọng và sự kiện; lộ thông tin tương lai,
thừa thiếu nghĩa và sai sắc thái. Dùng [quy tắc tính điểm](../bench/README.md), bỏ trích dẫn
không khớp, lấy trung bình hai lần rồi tính điểm lỗi trên 1.000 từ nguồn (thấp hơn tốt hơn).
Hai lượt cùng họ model với bên dịch không độc lập và có thể cùng bỏ sót lỗi; không phải
đánh giá của người đọc hay phép đo riêng khả năng nhớ chính xác từng sự kiện.

Mỗi ô: **số cặp · điểm A / điểm C**. Tính theo tổng số từ của các cảnh, không lấy trung bình các phần tư.

| Tập | Phần tư 1 | 2 | 3 | 4 | Cả tập |
|---|---:|---:|---:|---:|---:|
| 1 | 2 · 7,73 / 0,45 | 1 · 1,59 / 0,0 | 1 · 1,72 / 1,72 | 2 · 0,46 / 9,23 | 6 · 3,12 / 3,09 |
| 2 | 1 · 0,67 / 5,36 | 2 · 1,16 / 3,49 | 2 · 2,11 / 4,21 | 1 · 0,84 / 1,26 | 6 · 1,2 / 3,35 |
| 3 | 2 · 7,93 / 3,38 | 1 · 2,14 / 0,0 | 2 · 1,59 / 1,99 | 1 · 0,0 / 7,36 | 6 · 3,84 / 2,97 |
| 4 | 2 · 3,03 / 3,41 | 1 · 1,4 / 6,98 | 2 · 3,72 / 0,33 | 1 · 2,8 / 2,4 | 6 · 3,11 / 2,34 |
| 5 | 1 · 2,0 / 0,0 | 2 · 0,55 / 38,27 | 2 · 3,25 / 0,52 | 1 · 1,0 / 2,99 | 6 · 2,16 / 8,43 |
| **Bộ** | 8 · 4,9 / 2,52 | 7 · 1,35 / 9,39 | 9 · 2,72 / 1,43 | 6 · 0,9 / 4,82 | 30 · 2,69 / 4,11 |

**30/30 cặp được chấm đủ, 20.862 từ nguồn.** A có 56,15 điểm lỗi, C có 85,65. Chênh lệch
C − A tính trước khi làm tròn là **+1,41 điểm/1.000 từ**, khoảng tin cậy 95% **[−1,08; +4,58]**
(bootstrap 10.000 lần, lấy lại cả cặp cảnh). Khoảng này chứa 0: chưa chứng minh được bên nào
tốt hơn, **cũng chưa thể nói C không làm chất lượng giảm**. Hai lượt chấm cùng thích A ở
14 cảnh, C ở 10, không đồng thuận ở 6. Không có lỗi bị loại vì trích sai. Chỉ một hoặc hai
cảnh mỗi ô nhỏ, không dùng bảng để suy ra xu hướng trong cả tập.

- Đếm cả hai lượt, cùng lỗi có thể xuất hiện hai lần. A/C lần lượt có 31/37 nhãn xưng hô,
  13/12 sai nghĩa, 4/6 thiếu hoặc thêm ý, 3/1 thuật ngữ, 25/26 văn phong, 3/4 ngôn ngữ,
  13/3 dấu câu và 0/1 chưa dịch.
- Điểm C tăng mạnh ở phần tư thứ hai tập 5. Trong một cảnh, cả hai lượt đều đánh dấu bốn
  lỗi xưng hô nặng ở C. Ở cảnh khác chỉ một lượt báo một dòng chưa dịch (25 điểm theo
  quy tắc dù giám khảo ghi mức nhẹ). Chưa có người xác nhận các nhãn này.
- Dữ liệu không tách riêng lỗi nhớ sự kiện, tính cách, tiết lộ trước, hay từng vai nói/nghe.
  Không kết luận nhớ đúng chỉ từ số đoạn tìm được hoặc số lỗi xưng hô.

| Lượt | Số gọi | Token vào / ra | Token trúng cache | Tổng chờ (giây) | Trung vị / p95 (giây) |
|---|---:|---:|---:|---:|---:|
| Dịch A | 34 | 805.152 / 79.913 | 94.974 | 355,27 | 10,38 / 15,03 |
| Dịch C | 34 | 837.452 / 80.592 | 88.958 | 424,40 | 10,92 / 21,55 |
| Chấm hai thứ tự | 60 | 1.276.841 / 159.567 | 0 | 578,65 | 9,00 / 13,93 |
| **Tất cả** | **128** | **2.919.445 / 320.072** | **183.932** | **1.358,31** | **9,92 / 16,24** |

Độ trễ ACP gồm cả agent, không phải thời gian suy luận thuần. Không có retry ở tầng
truyền tải. Có **tám lượt dịch không qua kiểm tra** mã đoạn hoặc thẻ, bốn mỗi bên, đã gọi
lại đúng cảnh và cùng model. Bảy lượt thuộc tập 1; khi tiếp tục đã chuyển thư mục tạm
ra ngoài cây dự án. Không quy chênh lệch token hay thời gian gọi lại cho Rust. Chỉ tính
30 câu trả lời được nhận mỗi bên, đầu vào A/C là 642.828/648.889 token.

Ngân sách chung 1 USD. Sổ chi phí ghi **0 USD** vì dùng gói thuê bao, không phải miễn phí.
Không có số hạn mức trước lúc bắt đầu. Giữa lượt đo, `agy usage` báo nhóm Gemini còn
khoảng 30% tuần, 87% ngắn hạn; sau khi xong còn 28% và 76%. Đây là số dư tài khoản ở
hai thời điểm, **không** phải mức tiêu hao của toàn pilot.

### C2: lọc theo nhân vật, chỉ kiểm tra ngoại tuyến

Ở C, trong 695 đoạn gợi nhớ có 178 đoạn nhắc ít nhất một nhân vật ngoài cảnh,
trong đó 115 đoạn chỉ nhắc người ngoài cảnh. 250 đoạn khác không nhận ra tên nào.
Một cảnh ở tập 5 bị cả hai lượt chấm báo bốn lỗi xưng hô nặng đã nhận một đoạn
chỉ nhắc hai người ngoài cảnh. Chưa biết đó có phải nguyên nhân hay không.

C2 dùng tên và bí danh trong sổ tay đóng băng của tập đích. Trước khi chọn đoạn tốt
nhất cho từng phạm vi, yêu cầu nhận ra ít nhất một nhân vật và tất cả phải có mặt
trong cảnh đích (kể cả người kể đã biết). Không có đoạn phù hợp thì bỏ trống.
Đối chiếu lại bằng hàm Python trên toàn bộ năm tập: **661/661** đoạn đứng trước
cảnh đích, có tên và không nhắc người ngoài theo bộ nhận dạng này. Có gợi nhớ ở
**232/243** cảnh, gồm đủ **30/30** cảnh pilot. Đổi lại, có thể bỏ mất lời thoại
không nhắc tên và vẫn không biết chắc ai nói với ai.

Đo riêng bằng `--engine C2` trên cùng bản sao, 20 lượt: trung vị / p95 lần lượt
951 / 972 ms cả bộ, 3,27 / 8,96 ms mỗi cảnh. Tốn thêm thời gian so với C. Đây là
kiểm tra bộ lọc, **không chấm lại chất lượng dịch**. Không gọi model, không dùng
thêm quota, không thay đầu vào hoặc điểm của pilot C ở trên.

### Quyết định sau thử nghiệm

B tiết kiệm khoảng 5,46 giây truy xuất cho cả bộ theo trung vị, không phải tăng tốc dịch
toàn bộ theo cùng tỷ lệ. So với thời gian chờ model chỉ trong pilot, chưa có lý do chuyển
QA, lập lịch hay SQLite sang Rust. Giữ Python cho các phần đó, nghiên cứu, benchmark,
EPUB, CSS và phông chữ. Kiểm tra SQLite đạt, dữ liệu nguồn, bản dịch, sổ tay và lượt dịch
đã lưu trên bản sao không đổi. Đã rà soát mã độc lập; chưa kiểm chứng đóng gói phần mở rộng
trên sáu hệ đích hoặc chất lượng bằng người đọc. **Giữ B và C ở nhánh thử nghiệm.**

Lượt dịch toàn bộ: bản 0.7.0, ngày 2026-12-31. Số đo cũ hơn nằm ở [bản 0.6.0](#bản-060-một-tập-light-novel-qua-codex-cli-agy-và-openrouter)
và [cuối trang](#số-đo-cũ--2026-12-10). Token, tiền và thời gian lấy từ `llm_call` và `job` thật trong SQLite, không ước tính.

## Bản 0.7.0: năm tập liền của một bộ, có giữ được ngữ cảnh không

*Yumemiru Danshi wa Genjitsushugisha* tập 1–5, bản tiếng Anh, dịch liền trong một bộ bằng **Dịch tự động**, mọi bước dùng
`gemini-helium-low` qua `agy`. Cảnh bị Google từ chối thì chuyển sang `gpt-6.1-terra` effort `low` qua Codex CLI. Không ai sửa tay
sổ tay hay bản dịch.

| | Tập 1 | Tập 2 | Tập 3 | Tập 4 | Tập 5 | Cả năm tập |
|---|---:|---:|---:|---:|---:|---:|
| Đoạn đã dịch | 2.368/2.368 | 2.257/2.257 | 1.937/1.937 | 2.010/2.010 | 1.947/1.947 | **10.519/10.519** |
| Không bị báo lệch (trước khi sửa QA) | 99,8% | 99,9% | 100% | 100% | 100% | **99,9%** (5.437 câu) |
| Dòng dùng đúng thuật ngữ của sổ tay | 98,1% | 91,3% | 95,8% | 92,3% | 99,4% | **96,1%** (517 dòng) |
| Lượt gọi model | 177 | 170 | 150 | 137 | 131 | 765 |
| Token vào / ra | 4,96M / 265k | 4,35M / 253k | 4,62M / 216k | 3,89M / 247k | 4,01M / 220k | 21,8M / 1,20M |
| Thời gian | ~21 phút | ~20 phút¹ | ~18 phút | ~19 phút | ~17 phút | ~95 phút |
| Lỗi `epubcheck` của EPUB xuất ra | 0 | 0 | 0 | 0 | 0 | 0 |

¹ Không tính lúc chờ hạn mức Codex. Tập 2 không chạy một mạch, xem ngay dưới.

- **Tập 2 có trợ giúp:** bộ lọc của Google từ chối bước nhận diện nhân vật. Bước đó và 18 chương đọc trước lấy lại từ kết quả
  `deepseek-flash` đã có của chính tập này; phần gộp sổ tay và dịch vẫn do Helium làm. Google còn từ chối thêm 10 lượt lúc dịch
  và rà lại, nên Terra dịch 206 đoạn (9% của tập).
- **Không tính tập 2:** không bị báo lệch 99,9% (4.205 câu), thuật ngữ 97,5% (402 dòng).
- **Hạn mức:** cả năm tập đưa hạn mức tuần nhóm Gemini của gói dùng để đo từ 63% xuống 36%. Gói khác sẽ ra số khác.
- **Trong từng tập không thấy trôi:** chia mỗi tập làm bốn phần, tỷ lệ không bị báo lệch xưng hô ở phần nào cũng từ 99,4% trở lên.
- Đa số dòng lệch thuật ngữ là cách nói ngắn hơn hoặc câu bị cắt ngang; có một dòng tên sách còn để tiếng Anh.

### Sổ tay cũng có lúc sai

**99,9% không phải độ chính xác.** Trên bản sao năm tập, đo được 5.437/7.031 lời thoại (77,3%),
tách riêng 15 ngoại lệ có chủ ý và 1.579 câu không đủ dữ kiện để đo. Đã kiểm tra cả **3/3 cảnh báo cũ**:
hai lần “cô” trong danh từ ghép có gạch nối và một lần “ta” trong chuỗi âm giữ nguyên từ nguồn.
Cả ba đều báo nhầm về đại từ. Mẫu quá nhỏ để suy rộng; đây là tỷ lệ trong số cảnh báo, không phải
tỷ lệ báo nhầm trên mọi câu đúng. Sau khi thêm ca đối chứng và sửa, không còn cảnh báo nào trên
5.437 câu. Khi đếm nguyên từ ở đúng lời thoại, 2.779 câu không có từ nào trong cặp, 1.960 có một
phía và 698 có cả hai. Lược chủ ngữ không phải lỗi. Có cả hai từ cũng chưa chứng minh vai đúng.

Trước khi sửa, `bench/consistency.py --sample 20` chọn 418 câu (82, 89, 80, 87, 80 theo tập):
tất cả cảnh báo và tối đa 20 câu mỗi tập cho từng nhóm còn lại, kể cả ngoại lệ và câu chưa đo được.
Danh sách trộn chỉ gồm mã đoạn và số thứ tự lời thoại. Helium Low qua agy ACP chấm mù 418 câu trên bản sao,
20 lô tối đa 25 câu, với câu trước/sau, nguồn, bản dịch và cặp nếu biết; không thấy nhóm hay kết luận QA.
Đây là lượt chấm riêng nhưng cùng họ model đã dịch, không phải nhãn chuẩn của người đọc.

| Câu hỏi | Đồng ý | Không | Thiếu bằng chứng |
|---|---:|---:|---:|
| Đúng người nói và người nghe? | 300 | 4 | 114 |
| Cặp trong sổ tay hợp quan hệ? | 293 | 14 | 111 |
| Dùng đúng cặp và đúng vai? | 204 | 17 | 197 |
| Lời thoại tự nhiên? | 415 | 3 | 0 |

Đối chiếu 24 mẫu có ít nhất một nhãn “không”: trong 17 câu bị nghi dùng sai cặp, 15 là ngoại lệ
đã đánh dấu (kể cả khi bản dịch sửa quan hệ sai trong sổ tay). Một câu dùng đủ hai từ nhưng
quy định vai vế đáng ngờ: cần xem lại quan hệ, không phải bỏ sót từ sai. Câu còn lại lẫn lời kể
và tiếng kêu ngắn, không đủ căn cứ kết luận sai đại từ. Hai trong ba nhận xét về độ tự nhiên
liên quan đến cách gọi thân thuộc giữ nguyên tiếng Anh. Không lấy 204/221 làm độ chính xác:
mẫu lấy dư ngoại lệ, gần một nửa thiếu chứng cứ về cặp và chưa có nhãn chuẩn để đo tỷ lệ bỏ sót.

Sổ tay sai thì câu dịch sai theo mà vẫn có thể không bị báo. Soát
các cặp đổi xưng hô giữa các tập và các cảnh báo còn mở thì thấy hai chỗ sai, liên quan khoảng 80 câu thoại:

- **Tập 2 và 3:** một bé gái năm tuổi bị xếp vai chị của một nam sinh. Model đọc đúng nhưng quy tắc kính ngữ của app đổi ngược lại.
  Đã sửa ở [#262](https://github.com/hoangisreal/YomiFlow/pull/262), **sau** lượt đo này, nên số ở trên vẫn gồm lỗi đó.
- **Tập 4:** tiếng "Senpai" gọi một người bị model ghi cho người khác, nên một đoạn ngắn xưng "em/chị" với bạn cùng lớp. Chưa sửa.

App tự báo cả hai là "sổ tay có thể sai" ở trang Soát lỗi. Ở chế độ tự động không ai xem cảnh báo này, nên vẫn cần người liếc qua sổ tay.

### Ba hướng tối ưu: đo lại ngoại tuyến, chưa thay mặc định

Trên bản sao 5 tập, áp dụng tiêu chí chọn cảnh của bước rà phiên cho **bản dịch cuối** rồi đối chiếu
với các lượt `translate.review` thực tế của Helium Low. Đây không phải chạy lại từ bản nháp:
các lỗi đã sửa sẽ không còn trong đầu vào. Tổng thời gian gọi không phải thời gian trên đồng hồ.

| Cách chọn | Cảnh chọn / 243 | Token vào | Token ra | Tổng thời gian gọi đã ghi (giây) |
|---|---:|---:|---:|---:|
| `all` | 243 | 7.961.714 | 169.474 | 1.121,8 |
| `flagged` | 219 | 7.366.470 | 158.649 | 1.032,8 |
| `dialogue` | 235 | 7.807.090 | 168.025 | 1.090,5 |

- **Song song:** 760 lượt agy, 11 lượt có lỗi, không có lần thử thêm trong trường `attempts`.
  Từ thời điểm ghi và độ trễ, ước tính 5.613 giây có một lượt đang chạy và 188 giây có hai lượt.
  Hai khoảng không cùng khối lượng công việc; chưa so sánh được tốc độ hay hạn mức khi đặt 1 và 2.
- **Gộp tác vụ:** trong 61 lượt sửa xưng hô có 29 lượt cùng chương với ít nhất một lượt khác
  (12 nhóm). Trong 36 lượt xử lý QA có 22 lượt như vậy (2 nhóm). Cùng chương chưa chắc có thể
  gộp: còn phải khớp ngữ cảnh, thứ tự và điểm lưu. Chưa đo phần token phụ trội của agy.

### Đối chứng nhỏ với Helium Low qua agy ACP (31/12/2026)

Tám câu tạo riêng trong một chương, mỗi câu một cảnh: bốn câu thoại, bốn câu kể. Cài bốn
lỗi biết trước (đảo vai, thêm thời điểm, sai số, mất phủ định), ba cảnh có gợi ý QA. Dùng
bộ chọn cảnh thật, cùng lời nhắc rà ngắn, cùng đầu vào, không ghi đè bản dịch. Thời gian
đo trên đồng hồ, gồm khởi tạo agent; token lấy từ phản hồi, không suy từ số ký tự.

| Cách chạy | Lượt | Giây | Token vào | Token ra | Lỗi cài còn lại |
|---|---:|---:|---:|---:|---:|
| all, từng câu | 8 | 22,65 | 130.431 | 1.043 | 0/4 |
| flagged | 3 | 10,10 | 48.916 | 551 | 2/4 |
| dialogue | 5 | 14,04 | 81.509 | 736 | 1/4 |
| gộp 4 câu cùng chương | 2 | 7,89 | 32.708 | 525 | 0/4 |
| all, giới hạn ACP 2 | 8 | 11,68 | 130.410 | 1.126 | 0/4 |
| all, giới hạn ACP 1 (chạy lại) | 8 | 22,87 | 130.440 | 1.261 | 0/4 |

- Chấm mù hai lần đảo thứ tự cho cùng kết quả và khớp kiểm tra thủ công. Hai chính sách
  chọn lọc đều bỏ sót sai số; flagged còn bỏ sót mốc thời gian thêm vào. Không thay all.
- Chỉ tăng số luồng vẫn bị giới hạn một lượt (20,44 giây). Với giới hạn thật bằng 2, tổng
  độ trễ là 23,28 giây trong 11,68 giây thực; không có lỗi hay retry. Đầu ra trùng lượt
  tuần tự. Chưa đo được quota dài hạn hoặc mất ngữ cảnh giữa các cảnh liên tiếp.
- Gộp giảm khoảng 75% token vào, đủ 8 mã đúng thứ tự. Ba yêu cầu tối thiểu “Say OK.”
  có 16.200, 16.203 và 16.196 token vào, không hit cache. Đây là tổng chi phí đầu vào
  gồm cả chỉ dẫn và cấu hình agent trên máy thử, không phải hằng số overhead.
- Đây là thử nghiệm sàng lọc, không phải chạy lại pipeline cả bộ. Một cặp đo tốc độ và
  bốn lỗi không đủ kết luận tương đương (0/4 bỏ sót vẫn có cận trên Wilson 95% khoảng
  49% nếu coi các lỗi độc lập). Chưa kiểm tra phục hồi giữa lô trên truyện dài.
  Giữ nguyên cấu hình mặc định cho đến khi kiểm chứng trên toàn tập và chuỗi tập.

### Kiểm chứng tác vụ nhỏ trên bản sao 5 tập

Lấy toàn bộ 29 cảnh có lượt sửa xưng hô cùng chương với cảnh khác (10, 2, 4, 11, 2 theo tập).
Mỗi cảnh lấy câu đầu đủ thông tin: một ghi chú lời thoại, không ngoại lệ, có cặp, không khóa
tay, nguồn tối đa 240 ký tự. Dùng cùng nguồn, bản dịch cuối và cặp cho ba lượt rà; không cho
model xem kết quả lần trước. Lưu riêng từng phản hồi để không phải gọi lại những lô đã xong.

| Cách rà | Lượt | Giây | Token vào | Token ra | Retry | Mất/đảo mã |
|---|---:|---:|---:|---:|---:|---:|
| Từng câu, ACP 1 | 29 | 86,87 | 474.183 | 6.808 | 0 | 0 |
| Từng câu, ACP 2 | 29 | 50,42 | 474.258 | 7.276 | 0 | 0 |
| Cùng chương, ACP 1 | 12 | 49,51 | 197.012 | 5.227 | 0 | 0 |

Hai phương án sau mỗi phương án khác bản tuần tự ở 2 câu. Helium Low chấm mù hai lần
đảo thứ tự đều chấp nhận 29/29 ở cả ba cách. Gộp giảm 58,5% token vào; chạy song song
giảm 42,0% thời gian nhưng không giảm token vào. Không gặp lỗi quota hay phải thử lại.
Không coi hai lượt chấm cùng model là hai mẫu độc lập. Đây là câu đã biên tập, không đo
khả năng tìm lỗi ở bản nháp, giữ ngữ cảnh dài hay khôi phục một lô hỏng giữa chừng;
chưa có cơ sở áp dụng hàng loạt khi dịch lại cả bộ.

### Dịch trong bộ so với dịch riêng một tập

Tập 5 dịch riêng, không có bốn tập trước, so với tập 5 dịch trong bộ. Cùng model; bản dịch riêng chạy trên mã nguồn 0.7.0 cũ hơn
một chút. Chấm mù theo lỗi: thấp hơn là tốt hơn.

| | Dịch riêng | Trong bộ |
|---|---:|---:|
| **Điểm lỗi trên 1.000 từ nguồn** | 6,16 | **5,32** |
| Giám khảo 1 / 2 | 5,59 / 6,72 | 4,57 / 6,07 |
| Lỗi nặng / nhẹ | 7 / 93 | 6 / 92 |
| Nghĩa · bỏ sót · xưng hô · thuật ngữ | 33 · 1 · 9 · 6 | 23 · 2 · 8 · 4 |
| Văn phong · ngôn ngữ · dấu câu | 39 · 7 · 5 | 35 · 9 · 17 |
| Phiếu thích hơn (4 hòa) | 16 | 20 |
| Thuật ngữ dịch giống tập 1 / 2 / 3 / 4 | 4/7 · 4/11 · 4/8 · 2/5 | 10/10 · 15/15 · 10/10 · 7/7 |
| Cặp xưng hô giống tập 1 / 2 / 3 / 4 | 18/21 · 15/18 · 16/18 · 12/13 | 25/27 · 24/26 · 22/23 · 15/15 |

- Chênh lệch là −0,84 điểm, khoảng 95% từ −2,70 đến +0,87, **có chứa 0**: không thấy dịch trong bộ kém đi, nhưng chưa chứng minh
  được là câu văn hay hơn.
- Khác biệt rõ là **tên gọi**: dịch riêng thì hơn nửa số thuật ngữ chung không khớp các tập trước. Dịch trong bộ thì khớp hết, vì
  cả bộ dùng chung một sổ tay.
- Phần lớn lỗi dấu câu là khoảng trắng thừa do model viết ra; trình đọc EPUB gộp lại nên người đọc không thấy.

### So với bản 0.6.2

Tập 5 dịch riêng bằng 0.6.2 và bằng mã nguồn 0.7.0 trước khi thêm sổ tay dùng chung, chạy cùng lúc, chấm mù theo cùng cách nhưng là
lượt chấm khác, nên không so được với bảng trên.

| | 0.6.2 | 0.7.0 |
|---|---:|---:|
| Điểm lỗi trên 1.000 từ nguồn | 5,92 | 4,63 |
| Lỗi nặng / nhẹ | 7 / 109 | 3 / 95 |
| Thời gian · lượt gọi | 1.072 giây · 130 | 1.106 giây · 136 |

Chênh lệch −1,29, khoảng 95% từ −4,33 đến +1,17, cũng chứa 0: **không thấy kém đi, chưa chứng minh được là hay hơn**. Prompt dịch
của hai bản giống nhau.

Phần thấy nhanh hơn là ở app, đo bằng model giả luôn trả lời sau 0,4 giây, bốn lượt cùng lúc, sách sinh bằng code:

| | 0.6.2 | 0.7.0 |
|---|---:|---:|
| Tổng duyệt AI, 84 lượt gọi | 27,0 giây | 12,1 giây |
| Dừng ở 2/3 rồi chạy tiếp: tổng lượt gọi | 104 | 84 |
| Nhập sách 80 chương, 600 kiểu CSS | 12,5 giây | 1,1 giây |
| Xuất sách đó | 18,7 giây | 6,7 giây |

### Cách chấm và giới hạn của lượt đo 0.7.0

- `bench/consistency.py` đếm xưng hô và thuật ngữ trong bản dịch đã xong, không gọi model. Người nói của mỗi câu là do model dịch ghi.
  15 câu model ghi là cố ý đổi xưng hô thì không tính vào phần trăm.
- `bench/blind_pack.py` rút 20 đoạn trích rải đều tập 5: 400/1.947 dòng, 10.028 từ nguồn. Hai giám khảo, mỗi người chia hai
  phiên Claude Opus 5.6 mới, không biết bản nào là bản nào; thứ tự hai bản đảo ngẫu nhiên và ngược nhau giữa hai giám khảo.
- Giám khảo chỉ liệt kê lỗi kèm trích dẫn, script mới tính điểm: lỗi nặng 5, lỗi nhẹ 1. Số lỗi trong bảng là tổng của hai giám khảo.
  Không trích dẫn nào sai.
- Bốn đoạn khác được gài 19 lỗi để thử giám khảo: cả hai đều tìm ra 19/19. Bốn đoạn này không tính điểm.
- **Một bộ truyện, một model, mỗi bản dịch một lần,** không có giám khảo người. Hai lần dịch cùng một tập vốn đã khác nhau, nên một
  phần chênh lệch là ngẫu nhiên. Bản nguồn là bản dịch tiếng Anh, có chỗ tự nó đã khó hiểu.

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
