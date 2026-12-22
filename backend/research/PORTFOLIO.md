# So sánh danh mục 12 cặp, giới hạn 5 vị thế

Mốc 30 ngày từ 15:00 ngày 22/11 đến trước 15:00 ngày 22/12/2026 theo giờ Việt Nam. Khớp toàn bộ 21 lệnh của chiến lược mới trong trades_30d.csv về mã, hướng, giờ mở, giờ đóng và PnL. Mỗi lệnh 100 USDT danh nghĩa, phí 0,05% và trượt giá 0,02% mỗi chiều, funding theo giá đóng nến 5m chứa thời điểm thanh toán như app. Dùng nến tín hiệu 1H đã đóng, EMA 4H và hai nến cuối 5m. Khi TP và stop cùng nến, ưu tiên stop cũ, áp dụng stop mới từ nến sau. Tất toán cuối mỗi kỳ. Drawdown chỉ tính trên lệnh đóng. Đây là mô phỏng, chưa xét độ trễ thực, sổ lệnh, thanh lý, làm tròn khối lượng. Không thay cấu hình bot.

## Kết quả chính

| Quy tắc | 30 ngày thắng / PnL USDT | 2021–2026 thắng / PnL USDT |
|---|---:|---:|
| current | 33,33% / 6,10 | 56,73% / 1.106,54 |
| rank | 38,10% / 10,68 | 56,76% / 1.090,73 |
| corr | 33,33% / 16,11 | 56,54% / 1.069,77 |
| btc | 29,17% / −16,45 | 56,10% / 852,03 |
| lock | 33,33% / 6,32 | 56,74% / 1.130,62 |
| rank+corr+btc+lock | 43,75% / 8,67 | 55,73% / 800,04 |
| momentum+lock | 38,10% / 11,18 | 56,91% / 1.143,98 |

Nên giữ mặc định và so sánh paper song song corr và momentum+lock. Corr giảm drawdown 30 ngày từ 26,38 xuống 12,98 USDT và khi bỏ giao dịch tốt nhất còn +2,53 USDT. Momentum+lock còn −2,41 khi bỏ giao dịch tốt nhất. Trên 2025–21/12/2026, corr đạt 54,30% và +287,65 USDT, momentum+lock đạt 55,14% và +250,56 USDT, current đạt 53,76% và +266,23 USDT. Chưa có phương án tăng đồng thời cả hai chỉ số một cách nhất quán qua mọi kỳ.

## Định nghĩa và kiểm tra

- current dùng buffer 0,15 ATR, hai nến 5m xác nhận, chốt 25% ở 1R. Nếu nhiều tín hiệu cùng giờ, mô phỏng mặc định ưu tiên theo alphabet, app chạy đồng thời có thể khớp theo thứ tự khác. Lệnh bị từ chối không chiếm chỗ cho tín hiệu sau.
- rank ưu tiên khoảng vượt kênh theo hướng lệnh chia ATR20. momentum ưu tiên mức thay đổi giá 24 giờ theo hướng lệnh chia ATR20. Cả hai chỉ xếp thứ tự tín hiệu cùng giờ.
- corr chặn tín hiệu nếu đã có ít nhất hai vị thế tương quan từ 0,80 với vị thế dự kiến. Dùng Pearson trên 168 lợi suất log theo giờ vừa đóng, đổi dấu khi ngược hướng. corr1 chặn từ một vị thế. Đây là so sánh từng cặp với lệnh mới.
- btc yêu cầu EMA50, EMA200 và giá đóng BTC 4H xếp cùng hướng lệnh. btc_soft chỉ chặn khi ngược hướng. lock dời stop lên +0,10R sau TP1 tính theo hướng lệnh, lock25 dùng +0,25R. R là khoảng cách từ entry đến stop ban đầu, trước phí.
- Thử 16 tổ hợp của 4 quy tắc chính gồm current, 4 biến thể riêng và 2 tổ hợp bổ sung sau khi xem kết quả. Không có tập kiểm định độc lập. history ghép 03/2021–12/2022, 2023–2024 và 2025–21/12/2026. Không cộng thêm 30 ngày vì có chồng lấn. Kết quả dài hạn khác nhẹ vòng trước do dùng giá đóng 5m cho funding thay vì 1H.
- reverse đảo thứ tự mã khi hòa, stress nâng trượt giá lên 0,05% mỗi chiều. Với 500 hoán vị cùng áp cho từng phương án trong 30 ngày, corr tăng PnL 500/500 và tăng cả hai 261/500. Momentum+lock tăng PnL 500/500 và tăng cả hai 242/500. Các lần chạy dùng cùng diễn biến giá, không ước tính xác suất thắng tương lai.

## Tệp

portfolio_12.csv so sánh 12 cặp trong danh mục 30 ngày. Ô winrate trống là không có giao dịch. portfolio_results.csv gồm toàn bộ trường hợp. portfolio_coins.csv tách theo cặp, portfolio_ledger.csv ghi lệnh 30 ngày, portfolio_priority.csv ghi 500 hoán vị. Muốn tái hiện, dùng cache vòng trước và chạy từ backend/research với Docker Compose của app.

~~~powershell
Get-Content -Raw export_portfolio.py | docker compose exec -T backend python manage.py shell
docker compose cp backend:/tmp/portfolio30.json.gz "$env:TEMP/portfolio30.json.gz"
python portfolio_audit.py
~~~
