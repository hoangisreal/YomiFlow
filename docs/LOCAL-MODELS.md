# Chạy model trên máy (Ollama, LM Studio)

Model chạy ngay trên máy bạn: không tốn tiền, không cần mạng, văn bản sách không rời khỏi máy. Đổi lại, nó chậm hơn
nhiều so với API đám mây, và chất lượng tùy model (model nhỏ dịch kém hơn rõ rệt). Trang này nói máy cần bao nhiêu
RAM, cách đặt **context** cho đủ (lỗi hay gặp nhất), và các thiết lập YomiFlow dùng cho model trên máy.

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

```toml
[models]
translate = "ollama:qwen3-14b-32k"      # hoặc "lmstudio:<tên model trong LM Studio>"

[providers.ollama]
# max_parallel = 1    # số yêu cầu gửi cùng lúc; mặc định 1 cho máy cục bộ (2 yêu cầu chỉ làm nhau chậm đi
#                     # và có thể làm máy hết bộ nhớ). Có GPU mạnh và OLLAMA_NUM_PARALLEL ≥ 2 thì tăng lên 2.
# timeout_s = 1800    # giây chờ một yêu cầu; mặc định 900 cho máy cục bộ, tăng lên nếu máy chậm
```

- `concurrency` (mục `[run]`) vẫn là số chương chạy song song, nhưng mọi yêu cầu tới cùng một máy cục bộ xếp
  hàng theo `max_parallel`.
- Ollama/LM Studio phải đang chạy. Nếu chưa, app báo "Ollama chưa chạy": mở chương trình, chờ nó khởi động xong rồi
  bấm **Kiểm tra lại**; dòng lệnh dừng ngay và báo như vậy thay vì thử lại.
- Trước khi dịch cả tập, dùng **Thử model** (Cài đặt) hoặc "Dịch thử chương đầu" để xem model có trả đúng định dạng
  và nhanh chậm thế nào.
