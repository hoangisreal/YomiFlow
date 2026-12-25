# Privacy / Quyền riêng tư

**Tóm tắt:** YomiFlow chạy trên máy bạn. Không telemetry, không tài khoản YomiFlow, không máy chủ YomiFlow.

## Dữ liệu nằm ở đâu
- Sách gốc, bản dịch, sổ tay nhân vật (bible), lịch sử bản dịch và nhật ký chi phí nằm trong thư mục dữ liệu trên
  máy bạn (SQLite + file EPUB): thư mục dữ liệu người dùng của hệ điều hành (`~/.local/share/YomiFlow`,
  `%LOCALAPPDATA%\YomiFlow`, `~/Library/Application Support/YomiFlow`), hoặc `YOMIFLOW_DATA_DIR` / `--data-dir`.
- Cài đặt và kho key mã hóa nằm ở thư mục config (Linux `~/.config/yomiflow`; Windows, macOS: chung thư mục dữ
  liệu); key và token lưu trong kho khóa của máy nằm dưới tên dịch vụ `YomiFlow`. Gỡ app (kể cả
  `sudo apt remove yomi-flow`) không xóa ba thứ này, cũng không xóa thư mục của khung hiển thị (ngôn ngữ, giao
  diện, các tập mở gần đây, ảnh bìa thu nhỏ); cách xóa hẳn từng thứ: mục "Gỡ cài đặt" của
  [`docs/INSTALL.md`](docs/INSTALL.md#gỡ-cài-đặt).
- Nhật ký chạy được ghi trong thư mục dữ liệu, đã che API key.

## Cái gì rời khỏi máy
- **Chỉ văn bản sách bạn yêu cầu dịch**, gửi tới **nhà cung cấp AI do bạn chọn** (DeepSeek, Gemini, OpenAI,
  Anthropic, OpenRouter… qua API của họ, hoặc agent chính chủ của gói subscription). Chính sách dữ liệu của nhà cung
  cấp đó áp dụng cho phần văn bản ấy; hãy đọc nó trước khi dùng. Model chạy cục bộ (Ollama, LM Studio) không gửi gì
  ra ngoài.
- Ứng dụng không gửi số liệu sử dụng, báo lỗi tự động hay định danh máy cho bất kỳ ai.
- **Kiểm tra cập nhật (tùy chọn):** mặc định tắt tự động kiểm tra nền. Khi bạn bấm kiểm tra thủ công hoặc bật
  tự kiểm tra mỗi 24 giờ trong **Cài đặt → Cập nhật** (trên bản phát hành bật updater), app tải tệp
  `latest.json` từ GitHub Releases qua HTTPS (chỉ có siêu dữ liệu HTTP/IP chuẩn, không gửi sách, khóa hay
  telemetry) và không bao giờ tự tải/cài khi bạn chưa bấm.

## API key
- Lưu trong kho khóa của hệ điều hành (Keychain / Credential Manager / Secret Service), hoặc file mã hóa bằng mật
  khẩu chủ (Argon2id + AES-256-GCM), hoặc chỉ trong phiên — tùy bạn chọn. Key không nằm trong file cấu hình, tham
  số dòng lệnh hay nhật ký, và giao diện không bao giờ hiển thị lại key đã lưu (chỉ 4 ký tự cuối).
- App desktop nói chuyện với tiến trình nền cục bộ qua `127.0.0.1` bằng token ngẫu nhiên mỗi lần chạy.
- "Gửi sách sang máy đọc (OPDS)" tắt sẵn. Khi bạn bật, các sách **đã xuất** (thư mục `out/`) được mở cho mạng nội
  bộ, chỉ đọc, ai có mã PIN mới tải được; không có gì khác (API, khóa, sách gốc, cơ sở dữ liệu) ra mạng. Chia sẻ dừng
  khi đóng app.

---

**Summary (English):** YomiFlow runs on your machine. No telemetry, no YomiFlow account, no YomiFlow server.
Your books, translations and logs stay in the local data directory; the web view's folder
keeps small copies of the covers. Uninstalling leaves that directory, the config
directory, the web view's folder and the keys in the OS keyring (service `YomiFlow`) in place; docs/INSTALL.md ("Gỡ cài đặt") says how
to remove each. Only the text you ask to translate is sent,
and only to the AI provider you picked; that provider's data policy applies to it. Update checks (manual, or
optional every 24h when enabled in Settings → Updates on updater-enabled builds) only fetch `latest.json` from
GitHub Releases over HTTPS—off by default, no book data or telemetry, never auto-installed. API keys live in the OS
keyring, a password-encrypted vault, or the session only. They are never written to config, argv or logs.
"Send books to your reader (OPDS)" is off by default; when you turn it on, only the exported books (`out/`) are
shared on the local network, read-only and behind a PIN, until you turn it off or close the app.
