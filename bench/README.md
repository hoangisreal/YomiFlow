# Benchmark

Đo trên bộ test vàng cục bộ: token, cache, chi phí, thời gian, chất lượng do giám khảo mù chấm, và độ nhất quán.

## So hai bản dịch của cùng một cuốn

1. `blind_pack.py pack --a … --b …` rút đoạn trích rải đều cả tập và viết đề cho **hai giám khảo độc lập**. Hai bản mang
   tên X/Y, đổi ngẫu nhiên từng đoạn và đảo ngược giữa hai giám khảo.
2. Giám khảo **không cho điểm**. Họ chỉ liệt kê lỗi: loại, nặng hay nhẹ, và trích đúng nguyên văn. Trích sai thì lỗi bị loại.
3. `blind_pack.py score` tính điểm lỗi trên 1.000 từ nguồn, **càng thấp càng tốt**, theo trọng số MQM của
   [Freitag và cộng sự 2021](https://doi.org/10.1162/tacl_a_00437):

   | Lỗi | Điểm |
   |---|---:|
   | Nặng: người đọc hiểu sai câu, hoặc xưng hô làm sai quan hệ | 5 |
   | Nhẹ: gợn khi đọc, nghĩa vẫn đúng | 1 |
   | Nhẹ, chỉ là dấu câu | 0,1 |
   | Cả dòng chưa dịch hoặc không đọc được (cũng là mức trần của một dòng) | 25 |

4. Kết luận theo khoảng tin cậy 95% của hiệu số (rút lại các đoạn trích 10.000 lần): khoảng này chứa 0 thì **chưa** nói
   được bản nào hay hơn.
5. Vài đoạn trích có lỗi gài sẵn, không tính vào điểm: `planted_found` cho biết giám khảo bắt được bao nhiêu.

## Có mất ngữ cảnh không

`consistency.py` đếm trong bản dịch đã xong, không gọi model: xưng hô của từng cặp nhân vật và thuật ngữ có theo sổ tay
không, theo từng phần tư của tập và từng tập của bộ. Tỷ lệ tụt dần nghĩa là mất ngữ cảnh. Dòng mà
model ghi rõ là cố ý đổi xưng hô (nổi giận, đùa) được đếm riêng ở `on_purpose`. `--against` so sổ tay của hai
lượt dịch, ví dụ một tập dịch riêng và chính tập đó dịch sau các tập trước.

## Vào và ra

- Đầu vào: `data/golden/` (EPUB bạn sở hữu, đã gitignore).
- Đầu ra: `bench/out/` (đã gitignore, vì chứa văn bản truyện). Chỉ chép bảng số liệu tổng hợp
  (không có văn bản truyện) sang `docs/BENCHMARK.md` khi chốt model.

## Truyện tự viết (`stories/`)

Ba truyện ngắn viết riêng cho dự án (hai tiếng Anh, một tiếng Nhật), kèm sổ tay, bản dịch chuẩn và hai bộ lỗi
cài sẵn: sai nghĩa, sai xưng hô, sai thuật ngữ, văn dịch máy. Không có văn bản sách thật nên được phép công khai.

- `story_bench.py tokens`: chạy đọc trước, dịch, biên tập và tổng duyệt trên cả ba truyện, rồi đếm token suy luận
  của từng bước ở mỗi mức. Lệnh gọi model thật cần `--yes`; `--config echo:echo` chạy thử offline.
- `story_bench.py review`: đọc soát từng truyện ở bản sạch và ở hai bộ lỗi, rồi đếm lỗi tìm được và báo nhầm. Dòng
  sót và dòng báo nhầm nằm trong `out/stories/review/<model>/notes.txt`.
- Đầu ra: `out/stories/`.
