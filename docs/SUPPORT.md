# Mức hỗ trợ: cái gì đã được chạy thật

YomiFlow do một người bảo trì, còn máy, nhà cung cấp AI và định dạng sách thì nhiều. Trang này nói rõ phần nào đã có
bằng chứng chạy thật, phần nào chưa.

| | Nghĩa là |
|---|---|
| **Chính thức** | có test tự động cho đúng phần đó **và** có một lần chạy thật được ghi lại trên dòng phiên bản 0.x hiện tại. Mã nguồn liên quan đổi thì phải chạy lại, nếu không dòng đó trở về Thử nghiệm |
| **Thử nghiệm** | dùng được theo thiết kế, nhưng chưa có lần chạy thật nào được ghi lại, hoặc lần đó đã cũ. **Không có nghĩa là hỏng** |

Bản cài được dựng thành công, test với dữ liệu giả, hay một API "tương thích OpenAI" đều chưa đủ để gọi là chính thức.

**Hiện tại chỉ dòng Antigravity là Chính thức**: trước khi có trang này, các lần chạy thật không được ghi kèm phiên bản
và máy.
Bạn chạy được (hay không được) trên máy của mình? [Báo lại](https://github.com/hoangisreal/YomiFlow/issues/new/choose)
giúp nhé.

## Bản cài

CI dựng cả sáu bản, mở app một lần trên đúng hệ máy đó, kiểm app nói chuyện được với tiến trình nền và tắt sạch. CI
không kiểm việc cài, cập nhật từ bản cũ hay gỡ.

| Bản cài | Mức | Lần chạy thật | Kiểm tự động | Mã nguồn liên quan | Giới hạn đã biết |
|---|---|---|---|---|---|
| Windows x64: Setup, Portable | Thử nghiệm | chưa ghi | `.github/workflows/desktop.yml` `desktop/scripts/smoke.py` | `desktop/src-tauri` `desktop/sidecar` `.github/workflows/desktop.yml` | chưa ký số |
| Windows ARM: Setup, Portable | Thử nghiệm | chưa ghi | `.github/workflows/desktop.yml` `desktop/scripts/smoke.py` | `desktop/src-tauri` `desktop/sidecar` `.github/workflows/desktop.yml` | chưa ký số |
| macOS, chip Apple: dmg | Thử nghiệm | chưa ghi | `.github/workflows/desktop.yml` `desktop/scripts/smoke.py` | `desktop/src-tauri` `desktop/sidecar` `.github/workflows/desktop.yml` | chưa ký số |
| macOS, chip Intel: dmg | Thử nghiệm | chưa ghi | `.github/workflows/desktop.yml` `desktop/scripts/smoke.py` | `desktop/src-tauri` `desktop/sidecar` `.github/workflows/desktop.yml` | chưa ký số |
| Linux x64: AppImage, deb | Thử nghiệm | 2027-01-01 · v0.7.0 · `a6d13fb` · Xvfb không GPU: sidecar đóng gói đạt kiểm tra ở cả hai bản; **không** xác nhận được giao diện. AppImage giải nén dừng trong WebKitGTK (cả 0.6.2); với deb, WebKitWebProcess dừng trước khi báo sẵn sàng | `.github/workflows/desktop.yml` `desktop/scripts/smoke.py` | `desktop/src-tauri` `desktop/sidecar` `.github/workflows/desktop.yml` | hộp chọn tệp không chọn được thư mục; `.deb` không tự cập nhật |
| Linux ARM: AppImage, deb | Thử nghiệm | chưa ghi | `.github/workflows/desktop.yml` `desktop/scripts/smoke.py` | `desktop/src-tauri` `desktop/sidecar` `.github/workflows/desktop.yml` | như Linux x64 |

## Nhà cung cấp AI

Test tự động ở đây dùng máy chủ giả, không gọi nhà cung cấp thật. Bảng giá và tên model cũng có thể đổi bất cứ lúc nào.

| Cách kết nối | Mức | Lần chạy thật | Kiểm tự động | Mã nguồn liên quan | Giới hạn đã biết |
|---|---|---|---|---|---|
| DeepSeek (API) | Thử nghiệm | chưa ghi; có [số đo](BENCHMARK.md) từ trước v0.1.0 | `tests/infra/llm/test_llm.py` `tests/infra/llm/test_offpeak.py` | `src/yomiflow/infra/llm/openai_compat.py` `src/yomiflow/infra/llm/runtime.py` | |
| Gemini (API) | Thử nghiệm | chưa ghi | `tests/infra/llm/test_llm.py` | `src/yomiflow/infra/llm/gemini.py` `src/yomiflow/infra/llm/runtime.py` | |
| Anthropic (API) | Thử nghiệm | chưa ghi | `tests/infra/llm/test_anthropic_native.py` | `src/yomiflow/infra/llm/anthropic.py` `src/yomiflow/infra/llm/runtime.py` | |
| OpenAI và các API tương thích khác | Thử nghiệm | chưa ghi | `tests/infra/llm/test_llm.py` `tests/infra/llm/test_provider_catalog.py` | `src/yomiflow/infra/llm/openai_compat.py` `src/yomiflow/infra/llm/profiles.py` `src/yomiflow/infra/llm/runtime.py` | mỗi nơi "tương thích" một kiểu; model lạ có thể chưa có giá |
| Ollama, LM Studio (trên máy) | Thử nghiệm | chưa ghi | `tests/infra/llm/test_local_server.py` `tests/infra/llm/test_local_limits.py` | `src/yomiflow/infra/llm/openai_compat.py` `src/yomiflow/infra/llm/connections.py` `src/yomiflow/infra/llm/runtime.py` | chất lượng tùy model; phải đặt context đủ lớn, xem [LOCAL-MODELS](LOCAL-MODELS.md); model "cloud" của Ollama không chạy trên máy bạn |
| ChatGPT qua `codex` (gói) | Thử nghiệm | chưa ghi | `tests/infra/llm/test_codex_server.py` `tests/infra/llm/test_llm_cli.py` | `src/yomiflow/infra/llm/codex_server.py` `src/yomiflow/infra/llm/cli.py` `src/yomiflow/infra/llm/runtime.py` | không biết gói còn bao nhiêu; công cụ của hãng đổi là có thể hỏng |
| Antigravity qua `agy` (gói) | Chính thức | 2027-01-01 · v0.7.0 · `a6d13fb` · Linux x64, `agy` 1.6.7, Gemini Helium Low qua ACP: [dịch cảnh và chấm mù](BENCHMARK.md) trên bản sao bằng mã nguồn, không dùng model dự phòng. Không kiểm lại toàn bộ quy trình trong bản cài. | `tests/infra/llm/test_llm_acp.py` | `src/yomiflow/infra/llm/acp.py` `src/yomiflow/infra/llm/cli.py` `src/yomiflow/infra/llm/runtime.py` | như trên |
| Claude qua `claude` (gói) | Thử nghiệm | chưa ghi | `tests/infra/llm/test_llm_cli.py` | `src/yomiflow/infra/llm/claude_code.py` `src/yomiflow/infra/llm/cli.py` `src/yomiflow/infra/llm/runtime.py` | tắt sẵn; hãng chưa cho phép app khác dùng gói cá nhân |

## Định dạng sách

| Đường đi | Mức | Lần chạy thật | Kiểm tự động | Mã nguồn liên quan | Giới hạn đã biết |
|---|---|---|---|---|---|
| EPUB 3 tiếng Anh → EPUB tiếng Việt | Thử nghiệm | chưa ghi | `tests/content/epub` `tests/usecases/test_export_outcome.py` | `src/yomiflow/content/epub` `src/yomiflow/content/segment` `src/yomiflow/usecases/library/export.py` | |
| EPUB 2 tiếng Anh → EPUB tiếng Việt | Thử nghiệm | chưa ghi | `tests/content/epub/test_epub_cover.py` `tests/content/epub/test_translator_notes.py` | `src/yomiflow/content/epub` `src/yomiflow/content/segment` `src/yomiflow/usecases/library/export.py` | bản xuất vẫn là EPUB 2: app sửa trên sách gốc, không đổi phiên bản |
| EPUB tiếng Nhật → EPUB tiếng Việt | Thử nghiệm | chưa ghi | `tests/content/segment/test_japanese_source.py` | `src/yomiflow/content/epub` `src/yomiflow/content/segment` `src/yomiflow/engines/translate/prompt.py` `src/yomiflow/usecases/library/export.py` | |
| TXT | Thử nghiệm | chưa ghi | `tests/content/formats/test_formats.py` | `src/yomiflow/content/formats` `src/yomiflow/content/epub` `src/yomiflow/usecases/library/export.py` | app tự dựng vỏ EPUB 3 đơn giản, không có tranh hay bìa |
| MOBI, AZW3, FB2, DOCX, ODT, RTF | Thử nghiệm | chưa ghi | `tests/content/formats/test_formats.py` `tests/content/formats/test_calibre_errors.py` | `src/yomiflow/content/formats` `src/yomiflow/content/epub` `src/yomiflow/usecases/library/export.py` | cần [Calibre](https://calibre-ebook.com) trên máy; kết quả tùy Calibre |
| Gửi sang máy đọc (OPDS) | Thử nghiệm | chưa ghi | `tests/interfaces/web/test_opds.py` | `src/yomiflow/interfaces/web/opds.py` | chỉ trong mạng nội bộ |

## Ghi một lần chạy thật

1. Dùng bản đã phát hành hoặc bản dựng từ một commit rõ ràng, với sách mẫu trong app, sách tự viết hoặc sách thuộc
   phạm vi công cộng.
   - Bản cài: cài, mở, thêm sách, sửa tay một dòng, xuất EPUB, đóng rồi mở lại; và cập nhật từ bản trước.
   - Nhà cung cấp: dịch ít nhất một chương bằng model thật tới khi ra EPUB. Có tốn tiền hoặc hạn mức.
   - Định dạng: nhập một sách thật của định dạng đó, xuất ra và mở bằng một app đọc sách.
2. Ghi vào cột *Lần chạy thật* theo mẫu ``2027-01-31 · v0.5.0 · `1a2b3c4` · Windows 11 24H2 · cài → nhập → xuất → mở
   lại: được``. Với nhà cung cấp thì thêm tên model. Không ghi tên sách có bản quyền, khóa API hay nhật ký thô.
3. Đổi *Mức* thành `Chính thức`, rồi chạy `uv run python scripts/support_status.py`.

Lệnh đó so commit đã ghi với hiện tại và nêu những dòng cần chạy lại vì mã nguồn liên quan đã đổi. Sửa câu chữ, tài
liệu, số phiên bản hay một nhà cung cấp khác thì không ảnh hưởng. Lệnh không thấy được hãng tự đổi API hay hệ điều hành ra bản mới:
nghe báo là hỏng thì hạ dòng đó về Thử nghiệm.

---

**Summary (English):** a line is *Chính thức* (official) only with automated tests **and** a recorded run for real on
the current 0.x line; when the code it depends on changes, that run has to be repeated. Everything else is *Thử
nghiệm* (experimental): meant to work, not proven, not known to be broken. So far only the Antigravity (`agy`) line
has a recorded run. CI builds and starts all six installers but does not test installing, updating or removing
them.
