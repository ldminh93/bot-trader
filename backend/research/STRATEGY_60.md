# Audit mục tiêu winrate trên 60% và tăng PnL

## Đọc kết quả

Bot hiện tại là 96_standard. 12 cặp trong portfolio_audit.py cùng chia sẻ tối đa 5 vị thế. Khi nhiều tín hiệu cùng giờ, xếp theo mã, mỗi mã chỉ mở một vị thế. Chạy độc lập 03/2021–12/2022, 2023–2024, 2025–21/12/2026 và 30 ngày từ 15:00 22/11 tới 15:00 22/12/2026 giờ Việt Nam. History ghép ba kỳ dài, không cộng thêm 30 ngày. Đóng vị thế còn lại cuối kỳ. Taker 0,05% và trượt giá 0,02% mỗi chiều, funding theo giá đóng nến thực thi chứa kỳ thanh toán, drawdown dựa trên PnL đã đóng. Không mô phỏng thanh lý, tick, độ trễ hoặc làm tròn khối lượng. Đã đối chiếu 21 lệnh mốc 30 ngày với lần chạy trước.

| Cấu hình | 30 ngày thắng / PnL | Lịch sử thắng / PnL | Drawdown lịch sử |
|---|---:|---:|---:|
| Hiện tại | 33,33% / 6,10 | 56,73% / 1.106,54 | 99,90 |
| 48_wide65 | 84,00% / 47,64 | 66,81% / 1.142,36 | 165,02 |
| 72_wide65 | 77,27% / 45,89 | 66,10% / 1.157,06 | 177,75 |
| 72_wide75 | 61,90% / 34,57 | 62,72% / 1.293,50 | 177,25 |
| 72_wide75 giảm quy mô và stop ×1,10 | 61,90% / 33,23 | 60,91% / 1.119,93 | 155,11 |

## Quy tắc

Giữ bias EMA 4H, ATR 0,85, lọc giờ, buffer 0,15 ATR, hai nến 5m cuối giờ xác nhận và thoát khi nến 1H đóng phá kênh đối diện 72 giờ. Thay kênh vào bằng 48 hoặc 72 giờ. Gọi D là khoảng cách từ giá khớp vào tới stop chuẩn của bot, đặt cách giá đóng tín hiệu 2,5 ATR20. Các bản wide giữ nguyên 100 USDT danh nghĩa và mở rộng khoảng cách stop lên 1,2D, tăng rủi ro trước phí 20%. Khi giá đi đúng hướng 0,65D hoặc 0,75D, giữ toàn bộ vị thế và dời stop một lần tới entry cộng 0,30% cho LONG hoặc trừ 0,30% cho SHORT. Nếu mốc kích hoạt quá gần thì yêu cầu tối thiểu 0,35% từ entry. Không chốt từng phần. Stop mới có hiệu lực nến sau. Nếu cả stop cũ và mốc kích hoạt nằm trong một nến, ưu tiên stop cũ.

## Kiểm chứng

- 72_wide75 cho PnL lịch sử cao nhất trong các cấu hình đạt mục tiêu ở cả hai kỳ trong vòng sàng lọc và mở rộng. Trên 1m đạt 62,72% và 1.293,43 USDT. Tăng trượt giá lên 0,05% mỗi chiều còn 61,20% và 1.268,44. Với 50 thứ tự ưu tiên mã, 46/50 đạt đồng thời hai mục tiêu trên lịch sử, 20/50 trên 30 ngày. Kỳ 03/2021–12/2022 chỉ đạt 58,25% và 141,63 so với 224,33 USDT của bot. 710/1.001 lệnh thắng toàn lịch sử lãi dưới 0,20 USDT.
- Khi giữ khoảng cách 1,2D nhưng giảm vị thế về 83,33 USDT, PnL lịch sử chỉ còn 1.077,92. Để so rủi ro trước phí, thử hệ số từ 1,05 tới 1,25 với danh nghĩa bằng 100 chia hệ số. Bản 1,10 dùng khoảng 90,91 USDT và mốc 0,75D. Dù đạt mục tiêu theo thứ tự mặc định, chỉ 2/50 thứ tự đạt cả hai mục tiêu dài hạn và khi tăng trượt giá còn 59,49% winrate. Rủi ro mỗi giao dịch tương đương không đảm bảo drawdown bằng nhau.
- 48_wide65 có 21/25 lệnh thắng trong tháng, trong đó 14 lệnh lãi dưới 0,20 USDT. 30 ngày gần nhất chồng lấn lịch sử. Có nhiều tham số được thử và chọn sau khi xem kết quả. Các kiểm tra độ nhạy không thay thế được dữ liệu ngoài mẫu. Chưa nên đổi mặc định. Chỉ nên đối chứng paper trên tín hiệu mới.

## Tái lập

Dùng cache như PORTFOLIO.md và MINUTE.md. Chạy từ backend/research. strategy_screen.py thử 174 dòng cấu hình, strategy_extended.py thử thêm 108 dòng có một số trùng. strategy_risk.py chuẩn hóa danh nghĩa theo khoảng cách stop. strategy_checks.py tạo strategy_checks.csv và strategy_trades.csv cho các phương án cùng danh nghĩa. Thêm --matched để tạo matched_checks.csv và matched_trades.csv cho hệ số 1,10 có giảm quy mô. Cột same giả định chạm stop mới ngay nến kích hoạt nếu có thể. Cột risk trong strategy_checks.csv dùng 83,33 USDT cho wide. Dữ liệu chi tiết theo cặp tại strategy_summary.csv cho các phương án cùng danh nghĩa.
