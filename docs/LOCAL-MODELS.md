# Chạy model trên máy (Ollama, LM Studio)

Model chạy ngay trên máy bạn: không tốn tiền, không cần mạng, văn bản sách không rời khỏi máy. Đổi lại, nó chậm hơn
nhiều so với API đám mây, và chất lượng tùy model (model nhỏ dịch kém hơn rõ rệt). Trang này nói máy cần bao nhiêu
RAM, cách đặt **context** cho đủ (lỗi hay gặp nhất), và các thiết lập YomiFlow dùng cho model trên máy.

Trang này nói về model tải về máy. Các [model "cloud" của Ollama](https://docs.ollama.com/cloud) (tên có `cloud`) cũng
gọi qua Ollama trên máy bạn nhưng chạy ở máy chủ của Ollama: văn bản sách được gửi tới đó.

## Máy cần bao nhiêu RAM

Số liệu gần đúng cho bản nén phổ biến (Q4_K_M), chưa tính phần context ở mục sau. Có GPU đủ VRAM thì nhanh hơn
nhiều; không có thì chạy bằng CPU và RAM, mỗi cảnh có thể mất vài phút.

| Cỡ model | RAM / VRAM cho model | Ghi chú |
|---|---|---|
| 7–8B | ~5–6 GB | chạy được trên máy 16 GB RAM; dịch được nhưng hay sai xưng hô |
| 12–14B | ~9–10 GB | mức tối thiểu nên dùng cho light novel |
| 27–32B | ~18–22 GB | chất lượng khá; cần GPU 24 GB hoặc máy 32 GB RAM trở lên |

Context 32.768 token cần thêm khoảng 2–6 GB nữa, tùy model (bộ nhớ KV cache).

## Context: đặt ít nhất 32.768 token

Mỗi lần gọi, YomiFlow gửi lời dặn, sổ tay nhân vật và các lượt trước của chương. Phần gửi đi tới khoảng 11.000
token (`session_token_cap`), phần trả lời tới 16.000 token (`max_output_tokens`): bản dịch tiếng Việt dài hơn
nguồn khoảng 2,4 lần tính theo token. Context mặc định của Ollama chỉ vài nghìn token. Khi prompt dài hơn context,
**Ollama tự cắt đầu prompt mà không báo**: model mất lời dặn, trả sai định dạng, và YomiFlow phải sửa lại hoặc
đánh dấu đoạn lỗi.

- **Ollama:** đặt biến môi trường `OLLAMA_CONTEXT_LENGTH=32768` trước khi chạy Ollama, hoặc tạo một bản model có
  sẵn context lớn:
  ```bash
  printf 'FROM qwen3:14b\nPARAMETER num_ctx 32768\n' > Modelfile
  ollama create qwen3-14b-32k -f Modelfile
  ```
  rồi dùng model `ollama:qwen3-14b-32k`.
- **LM Studio:** khi tải model, đặt **Context Length** = 32768 (mục cấu hình của model).
- Máy không đủ RAM cho 32k: giảm cả hai phía trong `config.toml`, ví dụ `session_token_cap = 6000` và
  `max_output_tokens = 8000` trong mục `[run]`, rồi đặt context ≥ 16.384. Cảnh dài sẽ được chia nhỏ hơn.

## Thiết lập trong YomiFlow

Đặt model trên máy cho **mọi bước**, không chỉ bước dịch: bước nào bỏ trống sẽ dùng model mặc định trên đám mây
(DeepSeek, Gemini), nghĩa là tốn tiền và gửi văn bản ra ngoài.

```toml
[models]                                       # hoặc "lmstudio:<tên model trong LM Studio>"
translate = "ollama:qwen3-14b-32k"             # dịch, soát xưng hô, biên tập lại
prescan_map = "ollama:qwen3-14b-32k"           # đọc trước từng chương
prescan_reduce = "ollama:qwen3-14b-32k"        # gộp sổ tay
review = "ollama:qwen3-14b-32k"                # tổng duyệt AI; bỏ dòng này thì dùng model gộp sổ tay
fallback = "none"                              # không chuyển cảnh bị từ chối sang model đám mây

[providers.ollama]
# max_parallel = 1    # số yêu cầu gửi cùng lúc; mặc định 1 cho máy cục bộ (2 yêu cầu chỉ làm nhau chậm đi
#                     # và có thể làm máy hết bộ nhớ). Có GPU mạnh và OLLAMA_NUM_PARALLEL ≥ 2 thì tăng lên 2.
# timeout_s = 1800    # giây chờ một yêu cầu; mặc định 900 cho máy cục bộ, tăng lên nếu máy chậm
```

- Trong app, chọn cùng các bước đó ở **Cài đặt → Model cho từng bước và tùy chỉnh khác**, tắt "Dùng model khác khi một cảnh bị bộ
  lọc nội dung từ chối" và để trống danh sách "Chuyển việc dịch sang model này khi hết hạn mức…". Lựa chọn trong app
  được ưu tiên hơn `config.toml`. Kiểm tra bằng `yomiflow providers` (lệnh này chưa in model tổng duyệt).
- `concurrency` (mục `[run]`) vẫn là số chương chạy song song, nhưng mọi yêu cầu tới cùng một máy cục bộ xếp
  hàng theo `max_parallel`.
- Ollama/LM Studio phải đang chạy. Nếu chưa, app báo "Ollama chưa chạy": mở chương trình, chờ nó khởi động xong rồi
  bấm **Kiểm tra lại**; dòng lệnh dừng ngay và báo như vậy thay vì thử lại.
- Trước khi dịch cả tập, dùng **Thử model** (Cài đặt) hoặc "Dịch thử chương đầu" để xem model có trả đúng định dạng
  và nhanh chậm thế nào.
