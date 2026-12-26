# Benchmark

Đo trên bộ test vàng cục bộ: tỷ lệ nở token EN→VI, cache hit, chi phí, thời gian, lỗi placeholder,
và so mù văn phong (Best-Worst Scaling) giữa các model Pha 2.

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
