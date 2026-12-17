# Benchmark

Đo trên bộ test vàng cục bộ: tỷ lệ nở token EN→VI, cache hit, chi phí, thời gian, lỗi placeholder,
và so mù văn phong (Best-Worst Scaling) giữa các model Pha 2.

- Đầu vào: `data/golden/` (EPUB bạn sở hữu, đã gitignore).
- Đầu ra: `bench/out/` (đã gitignore, vì chứa văn bản truyện). Chỉ chép bảng số liệu tổng hợp
  (không có văn bản truyện) sang `docs/BENCHMARK.md` khi chốt model.
