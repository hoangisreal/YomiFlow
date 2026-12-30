<a name="readme-top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
  <img src="docs/images/banner-light.png" alt="YomiFlow: light novel tiếng Anh, tiếng Nhật thành EPUB tiếng Việt, xưng hô theo sổ tay" width="90%">
</picture>

<br>

[![Bản phát hành mới nhất](https://img.shields.io/github/v/release/hoangisreal/YomiFlow?label=b%E1%BA%A3n%20m%E1%BB%9Bi%20nh%E1%BA%A5t&color=2E5E4E)](https://github.com/hoangisreal/YomiFlow/releases/latest)
[![Windows · macOS · Linux](https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-x64%20%2B%20ARM-5B544A)](docs/INSTALL.md)
[![Giấy phép AGPL-3.0](https://img.shields.io/badge/gi%E1%BA%A5y%20ph%C3%A9p-AGPL--3.0-22201C)](LICENSE)

**Tiếng Việt** · [English](README.en.md)

[Tính năng](#tính-năng) •
[Tải về](#tải-về) •
[Bắt đầu](#bắt-đầu) •
[Chọn AI và chi phí](#chọn-ai-và-chi-phí) •
[Hỏi đáp](#hỏi-đáp) •
[Tài liệu](#tài-liệu)

</div>

<br>

YomiFlow là app desktop dịch light novel **tiếng Anh hoặc tiếng Nhật** sang **EPUB tiếng Việt** bằng mô hình AI bạn chọn.
Trước khi dịch, app đọc cả tập để lập sổ tay nhân vật và cách xưng hô (`tôi/cậu`, `tớ/cậu`, `anh/em`, `em/chị`…), rồi
dịch theo sổ tay đó; các tập sau của bộ truyện dùng tiếp. Sách xuất ra giữ tranh minh họa, mục lục, chú thích và kiểu
trình bày của sách gốc.

App chạy trên máy bạn, có giao diện tiếng Việt và tiếng Anh, không cần tài khoản YomiFlow và không thu thập số liệu sử
dụng.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screen-volume-dark.png">
  <img src="docs/images/screen-volume.png" alt="Trang một tập: bìa sách bên trái; các bước đã xong, nút lấy EPUB và chỗ nên xem lại bên phải" width="92%">
</picture>
</div>

<br>

> [!IMPORTANT]
> Chỉ dịch sách bạn sở hữu hợp pháp, để đọc riêng. Đừng phân phối bản dịch của sách còn bản quyền.

## Tính năng

- **Một sổ tay cho cả bộ truyện.** Nhân vật, thuật ngữ và cách xưng hô của từng cặp `A → B`, đổi được theo diễn biến
  truyện. Bạn sửa và khóa được từng dòng.
- **Tự động hoặc từng bước.** Bấm một lần để app làm tới khi có tệp EPUB, hoặc tự duyệt sổ tay rồi mới dịch. Dịch được
  từng tập hay cả bộ. Dừng giữa chừng rồi chạy tiếp thì không phải trả tiền lại cho đoạn đã dịch.
- **Giữ bố cục sách.** App dịch trên một bản sao của sách chứ không dựng lại từ văn bản. Nếu phông của phần
  chữ chính thiếu dấu tiếng Việt, app gỡ nó để máy đọc dùng phông khác. Sách Nhật chữ dọc được chuyển sang chữ ngang.
- **Soát lỗi.** App tìm chỗ xưng hô lệch sổ tay, câu còn sót tiếng gốc, ngoặc lệch và thuật ngữ không khớp. Tổng duyệt AI
  chấm điểm vài đoạn mẫu, hoặc đọc cả tập, nêu câu nó cho là sai kèm câu đề nghị để bạn bấm **Áp dụng**.
- **Bản sửa tay được khóa.** Dịch lại hay sửa tự động đều bỏ qua đoạn bạn đã sửa.
- **Chọn model riêng** cho bước đọc trước, dịch và tổng duyệt, kèm mức suy luận. Chưa biết chọn gì thì so sánh 2–6 model
  trên cùng một chương: bạn chọn bản hay hơn trước, rồi app mới cho biết bản nào của model nào.
- **Xuất theo ý bạn:** bản thường hoặc song ngữ, có chú thích của người dịch, đổi phông chữ, gửi sang máy đọc sách qua
  Wi-Fi (OPDS).
- **Tủ sách:** kéo thả để xếp tập và gộp bộ, nhập cả thư mục, đặt lại một tập về lúc mới nhập.

<table>
<tr>
<td width="50%"><img src="docs/images/screen-library.png" alt="Tủ sách: các tập xếp trên kệ theo bộ truyện"></td>
<td width="50%"><img src="docs/images/screen-notebook.png" alt="Sổ tay bộ truyện: nhân vật và cách xưng hô A → B"></td>
</tr>
<tr>
<td align="center"><b>Tủ sách</b></td>
<td align="center"><b>Sổ tay bộ truyện</b></td>
</tr>
<tr>
<td><img src="docs/images/screen-parallel.png" alt="Bản gốc tiếng Anh và bản dịch tiếng Việt đặt song song"></td>
<td><img src="docs/images/screen-inbox.png" alt="Soát lỗi: các lỗi nhóm theo loại"></td>
</tr>
<tr>
<td align="center"><b>Đọc và sửa song song</b></td>
<td align="center"><b>Soát lỗi</b></td>
</tr>
</table>

<sub>Ảnh chụp từ app thật; truyện, nhân vật và câu văn trong ảnh được viết riêng để minh họa.</sub>

### Giới hạn nên biết

- Bản dịch vẫn là máy dịch: xưng hô và nghĩa có thể sai, chất lượng tùy model. Nên dịch thử một chương trước.
- Câu mà model không dịch được sẽ giữ nguyên văn (hoặc bản dịch cũ nếu bạn đang dịch lại), và app báo lại cho bạn.
- Không nhận PDF, KFX và sách có khóa bản quyền (DRM). Chỉ dịch sang tiếng Việt.

## Tải về

Tải ở trang [**Releases**](https://github.com/hoangisreal/YomiFlow/releases/latest). Không cần cài Python hay dùng dòng
lệnh.

| Máy của bạn | Tệp cần tải |
|---|---|
| **Windows** (đa số máy) | `…_Windows_x64_Setup.exe`, hoặc `…_Windows_x64_Portable.zip` (không cần cài) |
| **Windows ARM** (Copilot+ PC Snapdragon, Surface Pro X) | `…_Windows_arm64_Setup.exe` / `…_Portable.zip` |
| **Mac chip Apple** (M1 trở lên) | `…_macOS_arm64.dmg` |
| **Mac chip Intel** | `…_macOS_x64.dmg` |
| **Linux** | `…_Linux_x64.AppImage`, hoặc `…_Linux_x64.deb` cho Ubuntu/Debian |
| **Linux ARM** (Raspberry Pi 5…) | `…_Linux_arm64.AppImage` / `.deb` |

Bộ cài chưa được ký số nên Windows và macOS sẽ cảnh báo ở lần mở đầu. Cách mở trên từng hệ điều hành, kiểm tra tệp tải
về, cập nhật và gỡ cài đặt: [`docs/INSTALL.md`](docs/INSTALL.md).

> [!NOTE]
> Cả sáu bản đều được dựng và mở thử tự động, nhưng chưa bản nào có lần cài thử trên máy thật được ghi lại. Phần nào đã
> chạy thật, phần nào còn thử nghiệm: [`docs/SUPPORT.md`](docs/SUPPORT.md).

## Bắt đầu

Muốn xem app trước? Bấm **Xem sách mẫu**: một truyện ngắn tiếng Anh có sẵn, chưa dịch, không cần khóa hay tài khoản.

1. **Kết nối AI.** Vào **Cài đặt**, bấm **Thêm khóa** ở dòng nhà cung cấp bạn dùng, dán khóa vào rồi bấm **Lưu khóa**.
   App đặt sẵn DeepSeek ([lấy khóa](https://platform.deepseek.com/api_keys)); với hãng khác thì bấm thêm **Dùng nhà cung
   cấp này cho mọi bước**, hoặc chọn từng model ở **Model cho từng bước và tùy chỉnh khác**. Khóa được cất trong kho khóa
   của hệ điều hành; bấm **Đổi kho** nếu muốn cất nơi khác.
2. **Thêm sách.** Kéo tệp vào **Tủ sách**, xem lại tên bộ và số tập trong bảng hiện ra, rồi bấm **Nhập 1 sách**.
3. **Dịch thử** (không bắt buộc). Mở tập đó và bấm **Dịch thử chương đầu trước**. App gửi chữ của cả tập cho AI để lập sổ
   tay, rồi chỉ dịch một chương. Với API trả phí, cả hai phần đều tính tiền; khi dịch cả tập, chúng được dùng lại. Nếu app
   dừng để bạn xem cách xưng hô thì vào sổ tay bấm **Duyệt sổ tay**, rồi về trang tập bấm **Duyệt xong? Tiếp tục dịch thử
   chương đầu**.
4. **Dịch cả tập,** theo một trong hai cách (nếu đã dịch thử thì nút bắt đầu tên là **Dịch tiếp**):
   - **Tự động** → **Dịch tự động:** app hiện chi phí ước tính nếu biết giá, bạn xác nhận một lần rồi chờ.
   - **Từng bước:** đánh dấu **Xem nhân vật trước khi dịch** rồi bấm **Dịch tập này**. App đọc trước xong thì dừng. Sửa sổ
     tay, bấm **Duyệt sổ tay**, rồi về trang tập bấm nút dịch lần nữa.
5. **Lấy sách.** Bấm **Xuất hoặc tải EPUB**. Nếu chưa xuất, hoặc đã sửa bản dịch hay đổi cách trình bày từ lần xuất trước, thì bấm
   **Xuất EPUB**. Sau đó bấm **Tải bản đã xuất**.

## Chọn AI và chi phí

| Cách dùng | Có thể chọn | Trả bằng |
|---|---|---|
| **Khóa API** | DeepSeek, Gemini, OpenAI, Anthropic, xAI, Mistral, Moonshot, Z.ai, MiniMax… | Tiền theo token |
| **Cổng trung gian** | OpenRouter, Together AI, SiliconFlow, Fireworks AI… hoặc địa chỉ tương thích OpenAI bạn tự thêm | Tiền theo token |
| **Gói thuê bao** | ChatGPT qua `codex`, Antigravity qua `agy`; Claude qua `claude` (tắt sẵn, đọc cảnh báo trước khi bật) | Hạn mức của gói |
| **Model trên máy** | Ollama, LM Studio ([máy cần gì](docs/LOCAL-MODELS.md)) | Không tốn tiền |

Với gói thuê bao, YomiFlow chạy công cụ chính hãng bạn đã đăng nhập, không đọc hay sao chép token của nó.

**Một tập tốn bao nhiêu?** Với DeepSeek và cài đặt sẵn, app ước tính khoảng **0,3–0,8 USD** cho một tập 50–100 nghìn
token dịch tự động vào giờ thấp điểm. Giờ cao điểm của DeepSeek (8–11 giờ và 13–17 giờ, thứ Hai đến thứ Sáu, giờ Việt Nam)
giá gấp đôi. App báo ước tính cho đúng cuốn sách của bạn trước khi chạy.

**Trần chi tiêu** đặt sẵn là 5 USD mỗi tập, tính cả tiền đã tiêu cho tập đó. App dừng trước lượt gọi dự kiến vượt trần. Trần
không chặn được model chưa rõ giá và hạn mức gói thuê bao; ước tính cũng chưa gồm phần của model dự phòng. App nói trước
khi gặp các trường hợp này. Hóa đơn của nhà cung cấp mới là số cuối cùng.

### Số đo thật

Một light novel tiếng Anh, 70,6 nghìn token, chế độ Tự động, bản 0.6.0. Hai giám khảo AI chấm mù bản dịch thô của một
chương, trước bước app tự rà lại:

| Model | Điểm (thang 10) | Chi phí ghi nhận | Có đủ bản dịch thô sau |
|---|---:|---:|---:|
| GPT-6.1 Terra qua Codex CLI (gói ChatGPT) | **8,6** | ~56 credit, chưa xong¹ | ~21 phút |
| Gemini Helium qua `agy` (gói Antigravity) | 8,5 | ~5% hạn mức tuần² | ~17 phút |
| Qwen4 Max qua OpenRouter (khóa API) | 6,8 | 4,17 USD | ~30 phút |

<sub>¹ Quy đổi từ token, không phải số Codex báo. Gói hết credit khi app đang rà lại nên chưa rõ tổng cho cả tập. Codex được
chạy bốn yêu cầu cùng lúc; app đặt sẵn là hai, khi đó có thể chậm hơn.<br>
² Hạn mức nhóm Gemini của gói đã dùng để đo; gói khác sẽ ra số khác.</sub>

Đây chỉ là một cuốn sách. Cách đo và điểm của chín model khác trên truyện ngắn, có cả DeepSeek:
[`docs/BENCHMARK.md`](docs/BENCHMARK.md).

## Quyền riêng tư

- Khi chạy một bước dùng AI, app gửi chữ của sách tới các nhà cung cấp đặt trong Cài đặt. Đoạn mà model dịch làm hỏng có thể
  tới model tổng duyệt; cảnh bị từ chối dịch có thể tới Gemini nếu máy có khóa Gemini (tắt được trong Cài đặt). Model dự
  phòng bạn tự thêm có thể nhận cả phần còn lại của tập khi model chính hết hạn mức.
- Muốn chữ của sách không rời máy thì chọn model chạy trên máy cho **mọi bước**, bỏ hết model dự phòng và không bật gửi sách
  qua Wi-Fi. Riêng model Ollama có chữ `cloud` trong tên chạy trên máy chủ của hãng.
- Khóa API nằm trong kho khóa của hệ điều hành, trong kho riêng có mật khẩu, hoặc chỉ trong phiên đang mở. Khóa không nằm
  trong tệp cấu hình hay nhật ký.
- Tự động kiểm tra bản mới tắt sẵn.

Đầy đủ: [`PRIVACY.md`](PRIVACY.md). Báo lỗ hổng bảo mật: [`SECURITY.md`](SECURITY.md).

## Hỏi đáp

<details>
<summary>Nhập được định dạng nào?</summary>
<br>

EPUB và TXT. Có [Calibre](https://calibre-ebook.com) trên máy thì nhập được thêm MOBI, AZW3, FB2, DOCX, ODT và RTF.
</details>

<details>
<summary>Đang dịch mà tắt máy thì sao?</summary>
<br>

App lưu sau mỗi cảnh. Mở lại và chạy tiếp: đoạn đã xong được giữ, chỉ vài cảnh đang dịch dở phải làm lại.
</details>

<details>
<summary>Dịch lại cả tập có mất đoạn tôi đã sửa tay không?</summary>
<br>

Không, trừ khi bạn bấm **Bỏ giữ nguyên** ở đoạn đó, hoặc **Đặt lại** tập và chọn xóa cả bản sửa tay (app sao lưu trước khi
xóa).
</details>

<details>
<summary>Gỡ app có xóa sách và khóa API không?</summary>
<br>

Không. Muốn xóa hẳn thì làm theo mục [Gỡ cài đặt](docs/INSTALL.md#gỡ-cài-đặt).
</details>

## Tài liệu

| Bạn muốn | Đọc |
|---|---|
| Cài, cập nhật, gỡ app | [`docs/INSTALL.md`](docs/INSTALL.md) |
| Chạy model trên máy | [`docs/LOCAL-MODELS.md`](docs/LOCAL-MODELS.md) |
| Biết phần nào đã chạy thật | [`docs/SUPPORT.md`](docs/SUPPORT.md) |
| Xem số đo và cách đo | [`docs/BENCHMARK.md`](docs/BENCHMARK.md) |
| Dùng dòng lệnh, viết script | [`docs/CLI.md`](docs/CLI.md), [`docs/agents/SKILL.md`](docs/agents/SKILL.md) (tiếng Anh) |
| Hiểu cách app hoạt động | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/adr/`](docs/adr/README.md) (tiếng Anh) |
| Xem thay đổi từng bản | [`CHANGELOG.md`](CHANGELOG.md) (tiếng Anh) |
| Góp sức | [`CONTRIBUTING.md`](CONTRIBUTING.md) (tiếng Anh) |

Gặp lỗi hay bản dịch chưa ổn? [Mở một issue](https://github.com/hoangisreal/YomiFlow/issues/new/choose), đừng kèm chữ của
sách có bản quyền.

## Giấy phép

YomiFlow phát hành theo [AGPL-3.0-or-later](LICENSE). Bộ cài kèm các thành phần có giấy phép riêng, liệt kê ở
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md); mã nguồn các thư viện LGPL đính kèm mỗi bản phát hành.

Cảm ơn [Tauri](https://tauri.app), [React](https://react.dev), [FastAPI](https://fastapi.tiangolo.com),
[uv](https://docs.astral.sh/uv/), hai phông [Literata](https://github.com/googlefonts/literata) và
[Be Vietnam Pro](https://github.com/bettergui/BeVietnamPro), cùng nhiều dự án mã nguồn mở khác.

<p align="right"><a href="#readme-top">Lên đầu trang ↑</a></p>
