# Test fixtures

- Chỉ chứa dữ liệu **tự sinh hoặc CC0**. Tuyệt đối không commit EPUB/chương truyện có bản quyền.
- EPUB mẫu nên được dựng bằng code trong test (builder tổng hợp) để mô phỏng: span soup kiểu Calibre,
  CSS class in nghiêng, footnote `epub:type="noteref"`, font subset thiếu dấu tiếng Việt, ruby.
- Sách thật (có bản quyền) chỉ nằm ở `data/` (đã gitignore), chỉ dùng cho benchmark cục bộ; không commit.
