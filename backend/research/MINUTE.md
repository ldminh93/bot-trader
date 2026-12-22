# Vòng 3 — Kiểm tra breakout bằng nến 1m và 5m

Ứng viên cân bằng để chạy paper là **hold10_take25**. Giữ khung tín hiệu 1H, xu hướng 4H và kênh đỉnh đáy của 96 giờ trước nến tín hiệu. LONG cần nến 1H đóng cao hơn đỉnh ít nhất 0,15 ATR20 và hai nến 5m cuối giờ đều đóng trên đỉnh đó. SHORT đối xứng. Nếu nến tín hiệu là 14:00–15:00 UTC thì dùng giá đóng của nến 14:50 và 14:55, khớp đầu 15:00. Không chờ thêm 10 phút. Chốt 25% ở 1R, dời stop về giá vào. Các quy tắc khác như base.

## So sánh trên nến 1m

| Biến thể | Lệnh | Thắng | PnL USDT | PF | Drawdown lệnh đóng | PnL bỏ 5 lệnh tốt nhất |
|---|---:|---:|---:|---:|---:|---:|
| base hiện tại | 1.525 | 54,62% | 902,40 | 1,405 | 204,00 | 482,57 |
| base15 vòng trước | 1.398 | 56,37% | 1.060,75 | 1,540 | 102,94 | 640,92 |
| hold10 chốt 30% | 1.359 | 57,03% | 1.064,40 | 1,567 | 94,03 | 657,29 |
| hold10_take25 | 1.359 | 56,73% | 1.106,26 | 1,589 | 100,12 | 672,12 |
| hold10_take20 | 1.359 | 56,29% | 1.148,12 | 1,610 | 106,20 | 686,96 |
| take20 chỉ thêm 0,15 ATR và chốt 20% | 1.398 | 55,51% | 1.157,03 | 1,588 | 115,29 | 681,34 |

| Kỳ UTC | base thắng / PnL | base15 thắng / PnL | hold10_take25 thắng / PnL |
|---|---:|---:|---:|
| 03/2021–12/2022 | 57,17% / 172,62 | 58,26% / 253,85 | 58,33% / 224,02 |
| 2023–2024 | 55,34% / 559,26 | 57,74% / 576,16 | 58,23% / 616,01 |
| 2025–21/12/2026 | 51,68% / 170,51 | 53,31% / 230,73 | 53,76% / 266,23 |

- base15 từ replay 1H đạt 1.078,30 USDT và 56,54%. Khi kiểm tra thứ tự chạm mức bằng 1m, giảm 17,55 USDT và 0,17 điểm phần trăm. Phần lớn lợi thế so với base vẫn còn.
- Chờ 1 phút mới vào cho 936,72 USDT. Chờ 5 phút cho 773,53. Đợi giá hồi 0,15 ATR tối đa 15 phút cho 704,83. Chỉ chờ hồi giá có thể bỏ lỡ các lệnh đi thẳng theo xu hướng. Các thử nghiệm này giữ chốt 30% và bộ lọc 0,15 ATR.
- Tăng trượt giá từ 2 lên 5 điểm cơ bản mỗi chiều cho 995,88 so với 790,67 USDT của base. Buộc stop mới khớp ngay trong nến 1m chứa TP1 khi cả hai mức đều trong biên độ cho 1.106,02 so với 899,79. Đảo thứ tự chọn cặp cho 1.059,15 so với 830,57.
- Lấy mẫu lại theo quý ghép cặp 10.000 lần, khoảng phân vị 95% của hold10_take25 trừ base là +4,23 đến +401,81 USDT và +0,53 đến +3,66 điểm phần trăm. So với base15, khoảng là −44,22 đến +129,02 USDT và −0,29 đến +1,03 điểm phần trăm. Mức cải thiện thêm so với vòng trước chưa chắc chắn. Chỉ có 24 quý gồm hai quý không đủ ngày, đã chọn phương án trên cùng dữ liệu và chưa điều chỉnh cho việc thử nhiều cấu hình.
- Riêng năm 2024 PnL ứng viên thấp hơn base 1,42 USDT. Năm 2025 bỏ 5 lệnh lãi nhất thì âm 32,78 USDT. Năm 2026 winrate chỉ 50%. Nên chạy paper song song base và base15, ghi nhận giá khớp, độ trễ và chi phí thực tế, giữ cố định tham số cho dữ liệu mới.

## Dữ liệu và mô hình

Nguồn Binance USD-M Futures, kho data.binance.vision và fapi/v1/klines. 12 cặp, 36.668.160 nến 1m và 7.333.632 nến 5m. Kiểm tra dấu thời gian liên tục, tải bù các khoảng thiếu. Giữ dữ liệu 1H gốc để tính tín hiệu, thoát kênh và ước lượng funding như vòng 2. Trong 611.136 giờ theo cặp, có 53 giờ lệch OHLC giữa kho 1m và 1H. Sau khi lấy lại 1m qua REST còn 31 giờ lệch. Dùng biên độ thực của nến nhỏ để xét TP/SL. Các nến 5m trong minute_total.csv gộp từ nến 1m theo UTC. native_five.csv kiểm tra riêng cả tín hiệu xác nhận và khớp lệnh bằng dữ liệu 5m trực tiếp.

Mỗi kỳ bắt đầu trống và tất toán cuối kỳ. Ghép các lệnh đóng theo thời gian để đo drawdown, chưa đo lỗ thả nổi. Danh nghĩa 100 USDT/lệnh, tối đa 5 lệnh, không lãi kép. Taker 0,05% và trượt giá 0,02% mỗi chiều. Funding theo giá đóng giờ chứa kỳ thanh toán, fund_open thay bằng giá mở giờ. Tín hiệu đồng thời xếp theo tên cặp. Ưu tiên stop cũ nếu cùng nến chạm cả TP và stop, stop mới có hiệu lực nến sau trong mô hình mặc định. Chưa mô phỏng tick, sổ lệnh, làm tròn khối lượng, thanh lý hoặc giới hạn giao dịch của từng cặp. Nến nhỏ dùng cùng thời gian thị trường nên không tạo ra tập kiểm định độc lập.

## Đối chiếu 5m độc lập

Kho nến 5m trực tiếp có 258 nến khác OHLC gộp từ 1m (1, 222 và 35 nến theo ba kỳ). Với hold10_take25, cả hai khung đều có 1.359 lệnh, winrate 56,73% và drawdown lệnh đóng 100,12 USDT. PnL dùng 5m trực tiếp đạt 1.106,24 USDT, gộp 5m từ 1m đạt 1.106,25 và dùng 1m đạt 1.106,26. Base trên 5m trực tiếp đạt 902,38 USDT và base15 đạt 1.060,73 USDT. Sai lệch nhỏ với cấu hình này không đảm bảo tương tự với các chiến lược có stop hẹp hơn.

## Chạy lại từ backend/research

Cần Python 3.11+, numpy và requests, dữ liệu vòng 1 và 2. Cache OHLC nằm ở thư mục tạm breakout-minute. Cột minutes là khung khớp, không phải khung tín hiệu. normal là mặc định, stress tăng trượt giá, same là giả định bất lợi sau TP1, reverse đảo thứ tự symbol, year phân năm theo lúc đóng. Script kiểm tra toàn bộ lệnh base 60 phút so với replay vòng trước.

~~~powershell
python fetch_minute.py
python fetch_december.py
python fetch_five.py
python minute_audit.py
python minute_intervals.py
python native_five.py
~~~
