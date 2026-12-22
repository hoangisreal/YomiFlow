# Cài YomiFlow

Tải ở mục **Releases** của repo. Mỗi bản có tên `YomiFlow_v<phiên bản>_<hệ điều hành>_<chip>`:

| Máy của bạn | Tải tệp |
|---|---|
| Windows (đa số máy) | `…_Windows_x64_Setup.exe` (bộ cài) hoặc `…_Windows_x64_Portable.zip` (không cài) |
| Windows chip ARM (Surface Pro X, Copilot+ PC Snapdragon) | `…_Windows_arm64_Setup.exe` / `…_Portable.zip` |
| Mac chip Apple (M1 trở lên) | `…_macOS_arm64.dmg` |
| Mac chip Intel | `…_macOS_x64.dmg` |
| Linux (Ubuntu, Fedora, Arch…) | `…_Linux_x64.AppImage`, hoặc `…_Linux_x64.deb` cho Ubuntu/Debian |
| Linux ARM (Raspberry Pi 5…) | `…_Linux_arm64.AppImage` / `.deb` |

Không biết máy chip gì? Windows: **Cài đặt → Hệ thống → Giới thiệu → Loại hệ thống** ("x64" hay "ARM").
Mac: menu  → **Giới thiệu về máy Mac** → dòng **Chip** ("Apple M…" là arm64, "Intel" là x64).

## Vì sao hệ điều hành cảnh báo

YomiFlow chưa được **ký số** (chứng chỉ ký số tốn phí hằng năm; dự án sẽ xin ký miễn phí cho mã nguồn mở khi
đủ điều kiện). Hệ điều hành vì vậy không biết ai làm ra tệp và hỏi lại bạn **một lần**. Muốn chắc tệp đúng là
của dự án, so mã SHA-256 (cuối trang).

## Windows

**Bộ cài (`_Setup.exe`)** — cài cho riêng tài khoản của bạn, không cần quyền quản trị, có mục trong Start và gỡ
được ở *Cài đặt → Ứng dụng*. Tự cài được bản mới khi bản phát hành bật tự cập nhật (xem [Cập nhật](#cập-nhật)).
1. Mở tệp. Nếu hiện khung xanh **"Windows đã bảo vệ PC của bạn"** (SmartScreen): bấm **Thông tin thêm** → **Vẫn
   chạy** (tiếng Anh: *More info* → *Run anyway*).
2. Làm theo bộ cài, mở YomiFlow từ Start.

**Bản portable (`_Portable.zip`)** — giải nén ra một thư mục (ví dụ `Documents\YomiFlow`), chạy `YomiFlow.exe`.
Không cài gì vào máy; dữ liệu (sách, bản dịch) vẫn nằm ở thư mục dữ liệu chung nên đổi qua bộ cài không mất gì.
Bản này **không tự cập nhật**: khi có bản mới, tải zip mới và giải nén đè.

Cần WebView2 (Windows 10/11 đã có sẵn). Phần mềm diệt virus đôi khi báo nhầm tệp chưa ký: nếu vậy, so mã SHA-256
rồi thêm ngoại lệ, và báo cho dự án để gửi tệp tới hãng diệt virus.

## macOS

1. Mở tệp `.dmg`, kéo **YomiFlow** vào thư mục **Applications**.
2. Mở YomiFlow. Lần đầu macOS báo *"Không thể mở vì Apple không thể kiểm tra…"*: bấm **Xong** (đừng bấm Chuyển
   vào Thùng rác).
3. Vào **Cài đặt hệ thống → Quyền riêng tư & Bảo mật**, kéo xuống mục Bảo mật, thấy dòng về YomiFlow → bấm
   **Vẫn mở** (*Open Anyway*), nhập mật khẩu máy, rồi bấm **Mở** ở hộp thoại tiếp theo.

Từ macOS 15 cách cũ "Control-bấm → Mở" không còn tác dụng; chỉ cách trên. Không cần (và không nên) chạy lệnh
`xattr`/`sudo` trong Terminal.

Vì sao phải làm vậy: app được ký ad-hoc nhưng chưa ký bằng Apple Developer ID và chưa được Apple công chứng
(notarize), nên macOS hỏi một lần. Nếu macOS báo *"YomiFlow bị hỏng và không thể mở"* thì tệp tải về bị lỗi: tải
lại, so mã SHA-256 với `SHA256SUMS.txt`, và báo cho dự án nếu vẫn bị.

## Linux

**AppImage** — chạy được trên hầu hết bản phân phối; tự cài được bản mới khi bản phát hành bật tự cập nhật:
```bash
chmod +x YomiFlow_v*_Linux_x64.AppImage
./YomiFlow_v*_Linux_x64.AppImage
```
Nếu báo thiếu FUSE: Ubuntu 24.04 trở lên `sudo apt install libfuse2t64`, bản cũ hơn `sudo apt install libfuse2`.

**.deb** (Ubuntu/Debian): `sudo apt install ./YomiFlow_v*_Linux_x64.deb`, rồi mở YomiFlow từ menu ứng dụng. Bản
.deb không tự cài bản mới: app báo có bản mới, bạn tải tệp `.deb` mới và cài đè bằng đúng lệnh trên.

Khóa API được lưu trong kho khóa của máy (GNOME Keyring/KWallet); nếu máy không có, YomiFlow đề nghị kho mã hóa
bằng mật khẩu chủ.

## Cập nhật

Vào **Cài đặt → Cập nhật** → **Kiểm tra bản mới**. Tự động kiểm tra nền mỗi 24 giờ **mặc định tắt** để máy dùng
model cục bộ không phát sinh kết nối mạng ngoài ý muốn; bạn có thể bật trong cùng mục này. Khi kiểm tra (thủ
công hoặc định kỳ sau khi bật), app chỉ tải `latest.json` từ GitHub Releases qua HTTPS (không gửi sách, khóa hay
telemetry). Tùy bản phát hành bạn tải, app trả lời một trong hai cách:

- **Có bản mới, kèm nút "Tải và cài, rồi mở lại"** (bản phát hành bật tự cập nhật; chỉ bộ cài Windows, ứng dụng
  macOS và AppImage): bấm nút, app tải bản mới, kiểm chữ ký (tệp sai chữ ký bị từ chối), cài rồi mở lại. Không có
  gì tự tải hay tự cài khi bạn chưa bấm.
- **"Bản này chưa bật tự cập nhật"**, hoặc có bản mới mà không có nút cài (bản portable, bản .deb): bấm link trang
  phát hành (app mở link bằng trình duyệt của máy; nếu không mở được thì chép link để bạn dán), tải tệp cùng loại với
  tệp bạn đang dùng rồi cài đè: Windows chạy `_Setup.exe` mới (hoặc giải nén zip portable đè thư mục cũ); macOS kéo YomiFlow mới
  vào Applications, chọn **Thay thế**; AppImage thay tệp cũ bằng tệp mới; .deb `sudo apt install ./YomiFlow_v*.deb`.

Cách nào cũng giữ nguyên sách, bản dịch, cài đặt và key. App khởi động lại sẽ dừng việc đang dịch; bấm dịch tiếp,
các đoạn đã xong được giữ nguyên, không trả tiền lại.

## Kiểm tra tệp tải về (tùy chọn)

Mỗi bản phát hành có `SHA256SUMS.txt`. So với mã của tệp bạn tải:
- Windows (PowerShell): `Get-FileHash .\YomiFlow_v…_Setup.exe`
- macOS: `shasum -a 256 YomiFlow_v….dmg`
- Linux: `sha256sum YomiFlow_v….AppImage`

Hai mã phải trùng nhau từng ký tự.

## Gỡ cài đặt

Windows: *Cài đặt → Ứng dụng → YomiFlow → Gỡ cài đặt* (bản portable: xóa thư mục). macOS: kéo YomiFlow từ
Applications vào Thùng rác. Linux: xóa tệp AppImage, hoặc `sudo apt remove yomi-flow` (tên gói là `yomi-flow`).

Gỡ app **không** xóa những thứ sau; muốn xóa hẳn thì xóa từng thứ:
1. **Key và token** (API key, đăng nhập ChatGPT) trong kho khóa của máy, dưới tên dịch vụ `YomiFlow`. Cách gọn
   nhất là xóa chúng *trước khi gỡ*: **Cài đặt** → từng kết nối → **Xóa khóa** / **Đăng xuất** (ChatGPT). Đã gỡ rồi thì xóa
   bằng công cụ của hệ điều hành: Windows *Trình quản lý thông tin xác thực → Thông tin xác thực Windows*, các mục
   có chữ `YomiFlow`; macOS ứng dụng *Truy cập Chuỗi khóa* (Keychain Access), tìm `YomiFlow`; Linux
   `secret-tool clear service YomiFlow` (hoặc Seahorse / KWallet Manager).
2. **Cài đặt và kho key mã hóa** (`config.toml`, `app-settings.json`, thư mục `secrets/`): Linux
   `~/.config/yomiflow`; Windows và macOS nằm chung thư mục dữ liệu bên dưới (máy từng dùng bản cũ có thể còn
   `~/.config/yomiflow`, xóa luôn).
3. **Dữ liệu** (sách, bản dịch, sổ tay, nhật ký): Windows `%LOCALAPPDATA%\YomiFlow`, macOS
   `~/Library/Application Support/YomiFlow`, Linux `~/.local/share/YomiFlow`.
4. **Dữ liệu của khung hiển thị** (ngôn ngữ, giao diện, cỡ chữ, các tập mở gần đây), đặt theo mã ứng dụng
   `io.github.hoangisreal.yomiflow`: Windows `%LOCALAPPDATA%\io.github.hoangisreal.yomiflow`; macOS
   `~/Library/WebKit/io.github.hoangisreal.yomiflow` và `~/Library/Caches/io.github.hoangisreal.yomiflow`; Linux
   `~/.local/share/io.github.hoangisreal.yomiflow` và `~/.cache/io.github.hoangisreal.yomiflow`.
