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
- Nhật ký chạy được ghi trong thư mục dữ liệu, đã che API key. Nhật ký có thể chứa tên sách và đường dẫn trên máy bạn,
  nên đừng đăng nguyên tệp lên nơi công khai.

## Cái gì rời khỏi máy
- **Chữ trong sách, khi bạn cho chạy một bước dùng AI** (đọc trước, dịch, dịch thử, so sánh model, sửa xưng hô, biên
  tập, tổng duyệt AI). Phần sách của bước đó, cùng phần sổ tay và bản dịch mà bước cần, được gửi tới **nhà cung cấp AI
  do bạn chọn** (DeepSeek, Gemini, OpenAI, Anthropic, OpenRouter… qua API của họ). Đọc trước gửi chữ của cả tập, kể cả
  khi bạn chỉ dịch thử một chương. Chính sách dữ liệu của nhà cung cấp đó áp dụng cho phần này; hãy đọc nó trước khi
  dùng.
- **Model dự phòng** nhận những đoạn mà model chính từ chối hoặc làm lỗi, kèm ngữ cảnh như model chính: sổ tay, phần
  chương chứa đoạn đó và các câu đã dịch trước. App đặt sẵn một model Gemini cho cảnh bị bộ lọc nội dung từ chối, và
  dùng nó khi bạn có lưu khóa Gemini. Nếu bạn thêm model vào danh sách "chuyển việc dịch", thì khi model đang dùng hết
  hạn mức hoặc lỗi tài khoản, cả phần còn lại của lượt dịch được gửi tới model kế tiếp. Model chính chạy trên máy bạn
  mà model dự phòng ở nơi khác thì các đoạn đó rời máy; app nêu tên các model ấy trước khi chạy. Bỏ cả hai ở **Cài đặt
  → Model cho từng bước**.
- **Model chạy trên máy** (Ollama, LM Studio) cho **mọi bước**, kể cả tổng duyệt AI, và không có model dự phòng ở nơi
  khác: không có chữ nào ra ngoài. Riêng
  các model "cloud" của Ollama (tên có `cloud`) chạy trên máy chủ của Ollama, nên chữ trong sách được gửi tới đó.
- **Gói subscription** (`codex`, `agy`, `claude`): chữ trong sách đi qua công cụ chính chủ của hãng. Công cụ đó có thể
  tự gửi thêm dữ liệu sử dụng theo chính sách của hãng; YomiFlow không điều khiển được việc này.
- **Bản dịch có sẵn mà bạn đưa vào để học:** app ghép nó với sách ngay trên máy. Khi bạn bấm học, các trích đoạn gồm
  cả bản gốc lẫn bản dịch ấy được gửi tới model đọc trước. Nếu giữ ví dụ văn phong (tối đa 5 cặp đoạn), mỗi lượt dịch
  về sau đều gửi kèm chúng.
- **Hỏi danh sách model, không kèm chữ nào của sách:** khi bạn lưu khóa, chọn model (trong Cài đặt, ở trang So sánh
  model) hoặc mở một tập dùng model chưa rõ giá, app hỏi nhà cung cấp có những model nào và giá bao nhiêu. Yêu cầu đó
  mang khóa API của bạn. "Thử model" trong Cài đặt thì gửi một câu mẫu viết sẵn trong app.
- Ứng dụng không gửi số liệu sử dụng, báo lỗi tự động hay định danh máy cho bất kỳ ai. Nút **Lưu nhật ký để báo lỗi**
  (mục Theo dõi) chỉ ghi một tệp vào thư mục Tải xuống: phiên bản, hệ máy, các bước, mã lỗi; không có khóa API, chữ của
  sách, tên sách hay tên nhân vật. Tệp chỉ rời máy khi bạn tự gửi.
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

**Summary (English):** YomiFlow runs on your machine. No telemetry, no YomiFlow account, no YomiFlow server. Your
books, translations and logs stay in the local data directory; the web view's folder keeps small copies of the covers.
Uninstalling leaves that directory, the config directory, the web view's folder and the keys in the OS keyring
(service `YomiFlow`) in place; docs/INSTALL.md ("Gỡ cài đặt") says how to remove each. Book text is sent only when you
start a step that uses AI, with the notebook and earlier lines that step needs, and only to the AI providers you
picked; their data policies apply. Reading ahead sends the whole volume. A spare model gets the lines the first one
refuses or fails on, with the notebook, the part of the chapter around them and the lines translated before, also when
the first one runs on your machine: a Gemini model is preset for refused scenes and used once you save a Gemini key,
and the models you list to switch to get the rest of the run when an account runs dry. Both can be removed in
Settings. Ollama's "cloud" models run on Ollama's servers, not on your machine. Learning from a translation you
already have sends excerpts of both texts, and style examples you keep go along with every later translate request.
Subscription tools (`codex`, `agy`, `claude`) are the vendor's own programs and may send usage data of their own.
Asking a provider which models it has and what they cost carries your API key and no book text. "Save a report of this
run" only writes a file, without keys, book text or names, for you to share or not. Update checks (manual, or optional
every 24h when enabled in Settings → Updates on updater-enabled builds) only fetch `latest.json` from GitHub Releases
over HTTPS—off by default, no book data or telemetry, never auto-installed. API keys live in the OS keyring, a
password-encrypted vault, or the session only. They are never written to config, argv or logs. "Send books to your
reader (OPDS)" is off by default; when you turn it on, only the exported books (`out/`) are shared on the local
network, read-only and behind a PIN, until you turn it off or close the app.
