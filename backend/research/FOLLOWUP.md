# Vòng 2 — Chất lượng tín hiệu breakout 1h

Nên thử paper **base15**. Giữ ATR tối thiểu 0,85 lần trung bình, chốt 30% ở 1R và giữ mọi điều kiện hiện tại. Chỉ thêm một điều kiện lúc nến tín hiệu đóng. LONG cần close ≥ đỉnh 96 nến trước + 0,15 × ATR20. SHORT cần close ≤ đáy 96 nến trước − 0,15 × ATR20. ATR20 dùng nến đã đóng, kênh không chứa nến tín hiệu. Vào ở đầu giờ sau. Không đổi cách quản lý các lệnh đã mở.

| Cấu hình | Lệnh | Thắng | PnL USDT | PF | DD đóng USDT | Bỏ 5 lệnh tốt nhất |
|---|---:|---:|---:|---:|---:|---:|
| base hiện tại | 1.517 | 54,65% | 902,09 | 1,407 | 196,20 | 482,26 |
| prev vòng 1 | 1.265 | 55,26% | 904,16 | 1,467 | 198,71 | 451,50 |
| base15 | 1.392 | 56,54% | 1.078,30 | 1,554 | 95,15 | 658,47 |
| take20_15 chốt 20% | 1.392 | 55,46% | 1.174,58 | 1,603 | 107,60 | 698,90 |

Số tổng tính từ từng lệnh trước khi làm tròn. Ba giai đoạn chạy độc lập và đóng hết cuối kỳ, ghép PnL theo thời gian để đo drawdown trên lệnh đóng. Không đo lỗ thả nổi. Mỗi lệnh có giá trị danh nghĩa 100 USDT. Các giả định phí, funding, tối đa 5 vị thế và chọn cặp như README. Đã đối chiếu lại các số vòng 1 cho base và prev. Lấy thêm 210.240 nến 1h từ 01/01/2021 để khởi động và chạy từ 01/03/2021. Giữ cả các kỳ funding SOL cách 2 hoặc 4 giờ.

| Kỳ | base thắng / PnL | base15 thắng / PnL | Số thứ tự cặp cải thiện cả hai |
|---|---:|---:|---:|
| 03/2021–12/2022 | 57,08% / 159,44 | 58,26% / 252,67 | 50/50 |
| 2023–2024 | 55,77% / 571,24 | 58,23% / 589,72 | 50/50 |
| 2025–21/12/2026 | 51,41% / 171,40 | 53,32% / 235,91 | 50/50 |

Kết quả không đồng đều theo năm. Năm 2024 giảm từ 417,01 xuống 403,35 và winrate 2026 chỉ 49,79%. Giai đoạn đầu bỏ 5 lệnh tốt nhất thì base15 lỗ 30,50. Giai đoạn gần nhất prev thắng 54,23% và lãi 234,56, nên base15 gần ngang PnL và thấp hơn về winrate so với prev. Phương án chốt 20% lãi cao hơn trên toàn mẫu nhưng chỉ 25/50 thứ tự cải thiện đồng thời hai chỉ số ở kỳ đầu.

## Độ nhạy và giới hạn

- Trượt giá 5 thay vì 2 điểm cơ bản mỗi chiều cho tổng PnL base 791,01 và base15 965,95. Nếu luôn giả định giá chạm stop mới sau TP1 ngay trong nến khi cả hai mức nằm trong biên độ, còn 528,24 và 692,25. Hai cách xử lý đường giá trong nến cho kết quả rất khác. Nên đối chiếu bằng tick hoặc nến nhỏ và chạy paper trước khi cân nhắc áp dụng.
- Khoảng phân vị 95% khi lấy mẫu lại 10.000 lần theo quý ghép cặp, dựa trên quý đóng lệnh, cho chênh lệch base15 so với base từ +15,28 đến +358,37 USDT và +0,63 đến +3,14 điểm phần trăm. Chỉ có 24 quý kể cả hai quý thiếu ngày. Chưa điều chỉnh việc thử nhiều phương án, tương quan giữa quý hoặc thiên lệch do dùng danh sách coin hiện tại. Đây là mô tả độ nhạy trong mẫu.
- Đã thử các điều kiện nến, BTC, độ rộng thị trường, thoát theo thời gian, trailing, dời stop trong screen.csv. Chọn 0,15 ATR trên 2023–2026 với prev trước khi xem 2021–2022. Khi thêm bộ lọc vào prev, kỳ đầu tăng PnL nhưng giảm winrate. Sau đó mới tách từng tham số trên cả ba kỳ trong ablation.csv và chọn base15. Do đó không còn tập kiểm định độc lập cho base15. Giữ cố định quy tắc nếu chạy đối chứng trên dữ liệu mới.

## Chạy lại

Từ backend/research, sau khi tải bộ dữ liệu vòng 1. early, train, test lần lượt là ba giai đoạn trong bảng. Trong intervals.txt thứ tự mỗi bộ là ngưỡng ATR, khoảng vượt kênh theo ATR, tỷ lệ chốt. Mỗi dòng so phương án thứ hai trừ phương án thứ nhất.

~~~powershell
python fetch_validation.py
python audit_followup.py screen | Set-Content -Encoding ascii screen.csv
python audit_followup.py old base prev strong15 strong strong_lock | Set-Content -Encoding ascii early.csv
python audit_followup.py recent base prev strong15 strong strong_lock | Set-Content -Encoding ascii recent.csv
python audit_followup.py old base15 take20_15 | Set-Content -Encoding ascii extra_old.csv
python audit_followup.py recent base15 take20_15 | Set-Content -Encoding ascii extra_recent.csv
python ablation.py | Set-Content -Encoding ascii intervals.txt
~~~
