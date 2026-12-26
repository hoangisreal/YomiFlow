<a name="readme-top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
  <img src="docs/images/banner-light.png" alt="YomiFlow: light novel tiếng Anh thành EPUB tiếng Việt, xưng hô nhất quán" width="90%">
</picture>

<br>

[![Windows · macOS · Linux](https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-x64%20%2B%20ARM-5B544A)](docs/INSTALL.md)
[![Giấy phép AGPL-3.0](https://img.shields.io/badge/gi%E1%BA%A5y%20ph%C3%A9p-AGPL--3.0-22201C)](LICENSE)

**Tiếng Việt** · [English](README.en.md)

[Tải về](#tải-về) •
[Bắt đầu](#bắt-đầu-trong-3-bước) •
[Tính năng](#tính-năng) •
[Dòng lệnh](#dòng-lệnh-cli) •
[Hỏi đáp](#hỏi-đáp) •
[Báo lỗi](https://github.com/hoangisreal/YomiFlow/issues)

</div>

<br>

YomiFlow là app desktop chạy **trên máy bạn**, dịch light novel EPUB tiếng Anh hoặc tiếng Nhật sang EPUB tiếng
Việt bằng mô hình AI bạn chọn. Trước khi dịch, app đọc cả tập để lập **sổ tay nhân vật và cách xưng hô** (`tôi/cậu`,
`tớ/cậu`, `anh/em`, `em/chị`…), nên ai gọi ai thế nào vẫn giữ đúng từ chương đầu đến tập cuối. Bản xuất giữ nguyên CSS,
tranh minh họa, mục lục và chú thích của sách gốc (có tùy chọn xuất **song ngữ** và **chú thích người dịch**), đọc được
ngay trên KOReader, Moon+ Reader, Foliate hay Apple Books.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screen-volume-dark.png">
  <img src="docs/images/screen-volume.png" alt="Trang một tập: bìa sách bên trái; tiến trình, bước tiếp theo và mục lục bên phải" width="92%">
</picture>
</div>

<br>

Không tài khoản, không máy chủ YomiFlow, không thu thập số liệu sử dụng. App ước tính giá trước mỗi bước tốn tiền và
tự dừng ở trần ngân sách bạn đặt; model chưa rõ giá hay chạy bằng gói thuê bao thì app nói trước là trần không chặn
được. Muốn không tốn đồng nào thì chạy model ngay trên máy bằng Ollama hoặc LM Studio.

> [!IMPORTANT]
> Chỉ dịch sách bạn sở hữu hợp pháp, để đọc riêng. Đừng phân phối bản dịch của sách còn bản quyền.

## Tính năng

<table>
<tr>
<td width="50%" valign="top">

### Giữ nguyên vỏ sách
Sửa thẳng trên XHTML gốc: CSS, tranh, mục lục, chú thích còn nguyên. Mô hình chỉ thấy văn bản có thẻ giữ chỗ, và bộ
kiểm tra chặn mọi lỗi thẻ trước khi ghi vào sách. Font thiếu dấu tiếng Việt được gỡ, dấu ngoặc và dấu câu được
chuẩn hóa, cấu trúc EPUB được kiểm định trước khi xuất.

</td>
<td width="50%" valign="top">

### Xưng hô nhất quán cả bộ
Pha 1 đọc trước cả tập, dựng sổ tay nhân vật, thuật ngữ và cách xưng hô có hướng `A → B` theo từng mốc truyện, có
trích dẫn câu gốc để chống bịa. Chế độ Tự động tự duyệt sổ tay; muốn cầm lái thì chọn Từng bước rồi duyệt hoặc khóa
từng dòng. Tập sau kế thừa sổ tay của tập trước.

</td>
</tr>
<tr>
<td valign="top">

### Biết giá trước khi trả
Ước tính chi phí và thời gian trước mỗi bước có phí, dừng ở trần ngân sách theo tập hoặc cả bộ. Trần tính theo bảng
giá app biết; hóa đơn của nhà cung cấp mới là số cuối cùng. Lời dặn được giữ ổn định để tận dụng bộ nhớ đệm của nhà
cung cấp. Dừng giữa chừng rồi chạy tiếp không mất đoạn đã dịch.

</td>
<td valign="top">

### Bản sửa tay không bị ghi đè
Biên tập song ngữ với ba lớp Nguồn, Nháp, Bản chốt. Đoạn bạn sửa tay bị khóa ở cả app lẫn cơ sở dữ liệu: không lượt
dịch lại hay sửa tự động nào ghi đè được.

</td>
</tr>
<tr>
<td valign="top">

### Soát lỗi tự động
Bắt đại từ sai cách xưng hô, sót tiếng Anh, ngoặc lệch, thẻ thiếu, thuật ngữ trôi. Mỗi lỗi mở được ngay trong ngữ
cảnh, bỏ qua được nếu là báo nhầm, và dịch lại được cả nhóm lỗi cùng loại một lần.

</td>
<td valign="top">

### Chọn mô hình tùy ý
DeepSeek, Gemini, OpenAI, Anthropic, OpenRouter và hơn 20 nhà cung cấp API khác; model trên máy (Ollama, LM
Studio); hoặc gói subscription qua công cụ chính chủ (`codex`, `agy`), không tốn tiền API. Có **So sánh 2–6 model**
chấm mù ngay chương đầu và chỉnh **mức suy luận (effort)** riêng cho từng bước trong Cài đặt.

</td>
</tr>
</table>

## Ảnh chụp

<table>
<tr>
<td width="50%"><img src="docs/images/screen-library.png" alt="Thư viện: các tập xếp trên kệ theo bộ truyện"></td>
<td width="50%"><img src="docs/images/screen-notebook.png" alt="Sổ tay bộ truyện: nhân vật, thuật ngữ và cách xưng hô A → B"></td>
</tr>
<tr>
<td align="center"><b>Thư viện</b>: kệ sách theo bộ, kéo-thả EPUB để thêm</td>
<td align="center"><b>Sổ tay bộ truyện</b>: nhân vật, thuật ngữ, xưng hô</td>
</tr>
<tr>
<td><img src="docs/images/screen-parallel.png" alt="Đọc song song bản gốc tiếng Anh và bản dịch tiếng Việt"></td>
<td><img src="docs/images/screen-inbox.png" alt="Hộp thư soát lỗi: các vấn đề nhóm theo loại"></td>
</tr>
<tr>
<td align="center"><b>Song song</b>: đọc và sửa cạnh bản gốc</td>
<td align="center"><b>Soát lỗi</b>: lỗi nhóm theo loại, sửa trong ngữ cảnh</td>
</tr>
</table>

<details>
<summary>Thêm ảnh: Cài đặt, giao diện tối</summary>
<br>
<img src="docs/images/screen-settings.png" alt="Cài đặt: kết nối nhà cung cấp AI và nơi lưu khóa" width="49%">
<img src="docs/images/screen-library-dark.png" alt="Thư viện ở giao diện tối" width="49%">
</details>

<sub>Ảnh chụp từ app thật với một thư viện sách mẫu: tên truyện, nhân vật và câu văn trong ảnh được viết riêng để
minh họa, không lấy từ sách có bản quyền. Cách chụp lại: [`docs/images/README.md`](docs/images/README.md).</sub>

## Tải về

Tải bộ cài ở trang [**Releases**](https://github.com/hoangisreal/YomiFlow/releases/latest). Không cần cài Python
hay dùng dòng lệnh.

| Máy của bạn | Tệp cần tải |
|---|---|
| **Windows** (đa số máy) | `…_Windows_x64_Setup.exe`, hoặc `…_Windows_x64_Portable.zip` (không cần cài) |
| **Windows ARM** (Surface Pro X, Copilot+ PC Snapdragon) | `…_Windows_arm64_Setup.exe` / `…_Portable.zip` |
| **Mac chip Apple** (M1 trở lên) | `…_macOS_arm64.dmg` |
| **Mac chip Intel** | `…_macOS_x64.dmg` |
| **Linux** | `…_Linux_x64.AppImage`, hoặc `…_Linux_x64.deb` cho Ubuntu/Debian |
| **Linux ARM** (Raspberry Pi 5…) | `…_Linux_arm64.AppImage` / `.deb` |

> [!NOTE]
> Bộ cài chưa được ký số, nên lần mở đầu hệ điều hành sẽ hỏi lại một lần. Mỗi bản phát hành có `SHA256SUMS.txt`
> để bạn đối chiếu tệp tải về. Bản cài nào đã được cài thử trên máy thật: [`docs/SUPPORT.md`](docs/SUPPORT.md).

<details>
<summary><b>Windows</b>: "Windows đã bảo vệ PC của bạn"</summary>
<br>

Bấm **Thông tin thêm** → **Vẫn chạy** (*More info* → *Run anyway*). Bộ cài chỉ cài cho tài khoản của bạn, không
cần quyền quản trị. App cần WebView2, đã có sẵn trên Windows 10 và 11.
</details>

<details>
<summary><b>macOS</b>: "Không thể mở vì Apple không thể kiểm tra…"</summary>
<br>

Kéo YomiFlow vào **Applications** rồi mở. Khi macOS báo lỗi, bấm **Xong**, vào **Cài đặt hệ thống → Quyền riêng tư
& Bảo mật**, kéo xuống mục Bảo mật, bấm **Vẫn mở**, nhập mật khẩu máy rồi bấm **Mở**. Không cần chạy lệnh `xattr` hay `sudo`.
</details>

<details>
<summary><b>Linux</b>: chạy AppImage hoặc cài .deb</summary>
<br>

```bash
chmod +x YomiFlow_v*_Linux_x64.AppImage
./YomiFlow_v*_Linux_x64.AppImage
```
Báo thiếu FUSE: `sudo apt install libfuse2t64` (Ubuntu 24.04 trở lên) hoặc `libfuse2` (bản cũ hơn). Bản `.deb`:
`sudo apt install ./YomiFlow_v*_Linux_x64.deb`.
</details>

Cập nhật, kiểm tra mã SHA-256 và gỡ cài đặt sạch: [`docs/INSTALL.md`](docs/INSTALL.md).

## Bắt đầu trong 3 bước

Chỉ muốn xem app trước? Mở YomiFlow rồi bấm **Xem sách mẫu**: một truyện ngắn tiếng Anh có sẵn, chưa dịch, không cần
khóa hay tài khoản nào.

1. **Mở YomiFlow → Cài đặt**, chọn nơi lưu khóa: kho khóa của máy, kho mã hóa bằng mật khẩu, hoặc chỉ trong phiên.
2. **Kết nối một nhà cung cấp AI.** Gợi ý cho người mới: **DeepSeek**, rẻ và đủ tốt cho bản đọc. Tạo khóa ở
   [platform.deepseek.com/api_keys](https://platform.deepseek.com/api_keys), dán vào Cài đặt rồi bấm *Dùng nhà cung
   cấp này cho mọi bước*.
3. **Kéo một tập EPUB vào Tủ sách, mở tập đó và bấm Dịch tự động.** App báo giá trước, bạn xác nhận một lần rồi theo
   dõi tiến độ. Chế độ này làm tới khi ra tệp EPUB; muốn xem nhân vật và xưng hô trước khi dịch thì chọn **Từng bước**.

> [!TIP]
> Chưa chắc về chất lượng? Bấm **Dịch thử chương đầu**: app đọc trước tên và xưng hô của cả tập, chỉ dịch chương đầu
> để bạn xem. Khi dịch cả tập sau đó, chương này được giữ lại.

**Chi phí tham khảo:** một tập light novel (50–100 nghìn token tiếng Anh) tốn khoảng **0,2–0,7 USD** theo bảng giá
DeepSeek tháng 12/2026, rẻ một nửa vào giờ thấp điểm của DeepSeek. Con số cho đúng cuốn sách của bạn hiện trong app
trước khi bạn xác nhận.

## Nhà cung cấp hỗ trợ

| Nhóm | Nhà cung cấp | Trả bằng |
|---|---|---|
| **API chính chủ** | DeepSeek, Gemini, OpenAI, Anthropic, xAI, Mistral, Moonshot, Z.ai, MiniMax, StepFun, Groq, Cerebras | Tiền theo token |
| **Cổng tương thích OpenAI** | OpenRouter, Together AI, SiliconFlow, Fireworks AI, NVIDIA NIM, Nebius, DeepInfra, Baseten, Tencent, OpenCode Go, B.AI và mọi endpoint bạn tự khai báo | Tiền theo token |
| **Trên máy bạn** | Ollama, LM Studio | Không tốn tiền, không cần mạng ([máy cần gì](docs/LOCAL-MODELS.md)) |
| **Gói subscription** | ChatGPT qua `codex`, Antigravity qua `agy` (ACP), Claude qua `claude` (thử nghiệm, tắt sẵn) | Hạn mức của gói |

Gói subscription chạy đúng công cụ chính chủ bạn đã đăng nhập sẵn; YomiFlow không đọc hay sao chép token của chúng.

Có trong bảng nghĩa là app biết cách kết nối, chưa phải là đã được chạy thật trên bản mới nhất. Phần nào có bằng chứng
chạy thật, phần nào còn thử nghiệm: [`docs/SUPPORT.md`](docs/SUPPORT.md).

## Cách hoạt động

```mermaid
flowchart LR
    A["EPUB tiếng Anh"] --> B["Nhập và tách cảnh<br/>(giữ DOM gốc)"]
    B --> C["Pha 1: đọc trước<br/>nhân vật · thuật ngữ · xưng hô A→B"]
    C --> D{"Duyệt sổ tay<br/>(app tự duyệt, hoặc bạn)"}
    D --> E["Pha 2: dịch từng cảnh<br/>có điểm lưu"]
    E --> F["Soát lỗi tự động<br/>và biên tập song ngữ"]
    F --> G["EPUB tiếng Việt"]
```

App desktop là vỏ Tauri 2 + React nói chuyện với một tiến trình Python chạy cục bộ. Chi tiết:
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) và các quyết định thiết kế trong [`docs/adr/`](docs/adr/README.md).

## Số đo tham khảo

Chương 3, tập 1 của một light novel học đường có bản quyền (666 đoạn). Hai giám khảo chấm mù trên thang 0–10 theo
bốn tiêu chí: Nghĩa, Xưng hô, Văn phong, Kỹ thuật. Đo ngày 2026-12-08, trước bản v0.1.0; nhiều phần
của app đã đổi từ đó, nên đây không phải là số của bản hiện tại. Cách đo: [`docs/BENCHMARK.md`](docs/BENCHMARK.md).

| Cấu hình (`p2-v5`) | Chi phí | Thời gian | Điểm chấm mù |
|---|---:|---:|---:|
| `agy:gemini-4-neon-medium` (gói subscription, đường CLI cũ trước ACP, chưa refine) | $0, khoảng 6% hạn mức tuần mỗi chương | ~28 phút | **8,75 / 10** |
| `deepseek:deepseek-flash` + `refine session` | $0,08 một chương, khoảng $0,20 cả tập | ~4,5 phút | **5,80 / 10** |

## Dòng lệnh (CLI)

Cho người muốn chạy bằng script, để agent khác điều khiển, hoặc phát triển. Cần **Python ≥ 3.14** và
[`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
uv run yomiflow providers                          # model của từng bước và nguồn khóa đang dùng
uv run yomiflow secrets setup                      # chọn nơi giữ khóa
uv run yomiflow run sach.epub --series "Tên bộ"    # nhập → Pha 1 → dịch → xuất; chạy lại để tiếp tục
```

Lệnh có phí luôn hỏi trước khi tiêu tiền; `--dry-run` chạy thử miễn phí. Từng lệnh, cả bộ truyện, sao lưu và
`config.toml`: [`docs/CLI.md`](docs/CLI.md) (tiếng Anh). Cho script và agent điều khiển YomiFlow:
[`docs/agents/SKILL.md`](docs/agents/SKILL.md).

## Bảo mật và quyền riêng tư

- **Chữ trong sách chỉ rời máy khi bạn cho chạy một bước dùng AI**, và chỉ tới các nhà cung cấp bạn chọn, kể cả model
  dự phòng (có khóa Gemini thì cảnh bị từ chối được gửi sang đó, trừ khi bạn tắt). Chạy hoàn toàn bằng model trên máy,
  không có model dự phòng, thì không có chữ nào ra ngoài. Tự động kiểm tra cập nhật mỗi 24
  giờ **mặc định tắt** (nếu bạn bấm kiểm tra hoặc bật trong Cài đặt trên bản có updater, app chỉ tải `latest.json` từ
  GitHub Releases qua HTTPS). App không gửi số liệu sử dụng hay báo lỗi tự động.
- **Khóa API** nằm trong kho khóa của hệ điều hành, kho mã hóa bằng mật khẩu chủ (Argon2id + AES-256-GCM) hoặc chỉ
  trong phiên. Khóa không nằm trong tệp cấu hình, tham số dòng lệnh hay nhật ký; giao diện chỉ hiện 4 ký tự cuối.
- **API cục bộ** chỉ nghe trên `127.0.0.1`, cần token ngẫu nhiên mỗi lần chạy, chặn Host lạ và yêu cầu khác nguồn.

Chi tiết: [`PRIVACY.md`](PRIVACY.md). Báo lỗ hổng bảo mật kín đáo theo [`SECURITY.md`](SECURITY.md).

## Hỏi đáp

<details>
<summary>Nhập được định dạng nào?</summary>
<br>

EPUB và TXT (tự nhận bảng mã và chương). MOBI, AZW3, DOCX, FB2 nhập được nếu máy có
[Calibre](https://calibre-ebook.com).
</details>

<details>
<summary>Đang dịch mà tắt máy thì sao?</summary>
<br>

App lưu sau mỗi cảnh. Mở lại và bấm dịch tiếp: các đoạn đã xong được giữ nguyên, không trả tiền lại.
</details>

<details>
<summary>Model chạy trên máy có đủ tốt không?</summary>
<br>

Dùng được, nhưng chậm hơn API nhiều và chất lượng tùy cỡ model: 12–14B là mức tối thiểu nên dùng cho light novel.
Nhớ đặt context ít nhất 32.768 token. Xem [`docs/LOCAL-MODELS.md`](docs/LOCAL-MODELS.md).
</details>

<details>
<summary>Sửa tay một đoạn rồi dịch lại cả tập, đoạn đó có mất không?</summary>
<br>

Không. Đoạn sửa tay bị khóa; mọi lượt dịch lại, sửa xưng hô hay biên tập tự động đều bỏ qua nó.
</details>

<details>
<summary>Gỡ app có xóa sách và khóa API không?</summary>
<br>

Không. Muốn xóa hẳn, làm theo mục "Gỡ cài đặt" trong [`docs/INSTALL.md`](docs/INSTALL.md#gỡ-cài-đặt).
</details>

## Đóng góp

Mọi đóng góp đều được chào đón: báo lỗi, góp ý chất lượng bản dịch (không kèm văn bản có bản quyền), sửa lỗi, tài
liệu. Cài môi trường, chạy app từ mã nguồn và các bước kiểm tra trước khi gửi PR: [`CONTRIBUTING.md`](CONTRIBUTING.md).
Tài liệu cho người phát triển: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/adr/`](docs/adr/README.md) ·
[`CHANGELOG.md`](CHANGELOG.md).

## Lời cảm ơn

YomiFlow đứng trên vai [Tauri](https://tauri.app), [React](https://react.dev),
[FastAPI](https://fastapi.tiangolo.com), [uv](https://docs.astral.sh/uv/) và nhiều thư viện mã nguồn mở khác. Chữ
trong app dùng font [Literata](https://github.com/googlefonts/literata) và
[Be Vietnam Pro](https://github.com/bettergui/BeVietnamPro) (SIL OFL 1.1).

## Giấy phép

YomiFlow phát hành theo [AGPL-3.0-or-later](LICENSE). Bộ cài kèm các thành phần theo giấy phép riêng (trong đó có
thư viện LGPL); danh sách ở [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), mã nguồn các thư viện LGPL đính kèm
mỗi bản phát hành.

<p align="right"><a href="#readme-top">Lên đầu trang ↑</a></p>
