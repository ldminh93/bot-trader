# Audit breakout_1h ngày 22/12/2026

Ưu tiên thử paper song song biến thể atr1_take20. Chỉ vào khi ATR20 ≥ trung bình 200 giá trị ATR20, chốt 20% tại 1R rồi dời stop về giá vào. Giữ bộ lọc giờ, xu hướng 4h, stop 2,5 ATR và kênh 96/72. Code chạy bot chưa thay đổi. Nếu triển khai, cần tag riêng vì spec_for_trade đọc quy tắc thoát theo tag của cả lệnh đang mở.

## Kết quả danh mục

| Giai đoạn UTC | Hiện tại (lệnh / thắng / USDT) | atr1_take20 (lệnh / thắng / USDT) |
|---|---:|---:|
| 2023 | 264 / 52,65% / 154,23 | 224 / 52,68% / 148,16 |
| 2024 | 247 / 59,11% / 417,01 | 207 / 62,32% / 417,60 |
| 2025 | 272 / 54,04% / 15,33 | 224 / 54,46% / 42,90 |
| 2026 đến hết 21/12 | 261 / 48,66% / 156,07 | 213 / 53,99% / 191,66 |

- 2023–2024, PnL giảm 5,48 USDT. 2025–2026, tăng 63,16 USDT và profit factor tăng từ 1,248 lên 1,421. Nếu bỏ 5 lệnh lãi nhất của từng phương án trong giai đoạn sau, còn 42,39 và 83,71 USDT. Riêng 2025 cả hai đều âm khi bỏ 5 lệnh tốt nhất năm.
- Tăng trượt giá từ 2 lên 5 điểm cơ bản mỗi chiều cho 2025–2026, PnL lần lượt 141,25 và 216,36 USDT. Với 50 thứ tự ưu tiên cặp cố định ngẫu nhiên, biến thể cải thiện đồng thời hai chỉ số 39/50 lần giai đoạn đầu và 49/50 lần giai đoạn sau. Đây là kiểm tra độ nhạy trên cùng dữ liệu, không phải xác suất thắng tương lai.
- Chỉ nâng ngưỡng ATR (atr1) cho 55,38% và 211,09 USDT ở giai đoạn sau, drawdown theo lệnh đóng 69,67 USDT. Giảm TP1 xuống 0,5R (tp05) cho 61,83% nhưng chỉ 125,09 USDT.
- Các biến thể kết hợp được chọn sau khi xem kết quả từng tham số ở cả hai giai đoạn. Dữ liệu sau 2024 không còn là tập kiểm định độc lập. Nên cố định tham số và so sánh trên tín hiệu mới với cùng thứ tự, chi phí và hạn mức trước khi đổi mặc định.

## Phương pháp và giới hạn

Nguồn công khai Binance USD-M /fapi/v1/klines và /fapi/v1/fundingRate. 12 cặp đang bật, 35.568 nến 1h mỗi cặp từ 01/12/2022 gồm khởi động và 4.353 kỳ funding mỗi cặp từ 01/01/2023. Kiểm tra chuỗi thời gian. Gộp giá đóng 4h theo UTC. Tháng đầu chưa đủ 201 nến 4h cho vài ngày đầu tháng 1/2023. Mỗi giai đoạn bắt đầu trống và đóng hết ở cuối kỳ. Năm tính theo lúc đóng.

Ký quỹ 10 USDT × 10, tối đa 5 vị thế, mỗi cặp một lệnh. Tín hiệu cùng giờ ưu tiên alphabet, giả định thoát kênh trước khi mở mới. Ngưỡng lỗ ngày 300 USDT không bị chạm. Khi bỏ giới hạn 5, đã đối chiếu từng thời điểm mở và PnL baseline với simulate_trend cho cả 12 cặp ở hai giai đoạn.

Phí taker 0,05% mỗi chiều, trượt giá mặc định 0,02% mỗi chiều, funding theo giá đóng nến giờ chứa kỳ thanh toán như engine. Khớp đầu giờ tiếp theo, ưu tiên stop nếu cùng nến chạm TP và stop. Stop mới sau TP có hiệu lực từ nến sau. Không mô phỏng tick, độ trễ, thanh lý hoặc làm tròn khối lượng. Drawdown chỉ đo từ PnL lệnh đã đóng. Bot paper xử lý theo giá cập nhật và lịch sử EMA hữu hạn nên kết quả có thể khác. Ba lệnh paper cũ đã mở trước cập nhật bộ lọc giờ và có quy mô khác, không gộp vào mô phỏng.

## Chạy lại từ thư mục này

Python 3.11+ và requests. Dữ liệu lưu trong thư mục tạm trend-cache. Dùng bản strategy ở commit 3fb4389 để tái hiện.

~~~powershell
python fetch_breakout.py
python audit_breakout.py | Set-Content -Encoding ascii breakout_results.csv
python check_priority.py | Set-Content -Encoding ascii priority.csv
~~~

CSV dùng train và test cho hai giai đoạn, by_close cho từng năm. default là mô phỏng chính, stress tăng trượt giá, reverse đảo ưu tiên, uncapped cho phép đủ 12 cặp. net, closed_dd và net_ex_top5 đều tính bằng USDT. Các thay đổi của từng biến thể nằm trong hàm main ở audit_breakout.py.
