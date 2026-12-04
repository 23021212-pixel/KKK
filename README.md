# Máy Vẽ CNC Plotter 3 Trục X-Y-Z

Đồ án chế tạo máy vẽ CNC mini 3 trục (vùng làm việc `65 × 60 mm`), chuyển đổi trực tiếp ảnh số (`.png`, `.jpg`) thành đường chạy dao G-code làm mượt và điều khiển thời gian thực qua cổng Serial.

## Phần cứng & Công nghệ sử dụng
* **Phần cứng:** Arduino UNO, 3 động cơ bước `28BYJ-48` kèm mạch công suất `ULN2003`, truyền động bánh răng – thanh răng.
* **Firmware (C++):** Nội suy đường thẳng tăng/giảm tốc hình thang, bù khe hở đảo chiều (`0.25 mm` trục X, `0.20 mm` trục Y) và hạ bút 2 giai đoạn chống rung.
* **Phần mềm điều khiển (Python):** Tách biên ảnh, làm mượt nét Ramer–Douglas–Peucker, truyền lệnh Serial (`115200 baud`) và giao diện giám sát trực quan.

## Cách chạy nhanh
1. Nạp tệp `.ino` trong thư mục `arrduino/` vào bo mạch **Arduino UNO** (cổng `COM7`).
2. Kích hoạt môi trường ảo, chuyển đổi ảnh và gửi lệnh vẽ:
   ```powershell
   .\.venv-1\Scripts\Activate.ps1
   python main.py convert uet_vnu.png --output ban_ve_uet.json --profile my_machine.json --resolution 320 --threshold 128
   python main.py send ban_ve_uet.json --port COM7 --baud 115200 --zero-here

Nhóm sinh viên thực hiện: Nguyễn Trọng Tuấn Anh
                          Trần Tuấn Đạt
                          Lý Văn Hải  