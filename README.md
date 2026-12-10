# Bot Theo Dõi Hoạt Động Điểm Rèn Luyện IUH -> Discord

Công cụ Node.js tự động kiểm tra danh sách hoạt động từ trang Đoàn Thanh niên IUH (`https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu`), lưu lịch sử vào `seen_posts.json` để tránh gửi trùng, và gửi thông báo dạng Discord Embed kèm `@everyone` qua Discord Webhook (đã ẩn số lượng người tham gia `(x/y)` ở tiêu đề hoạt động).

## Điểm tối ưu cho Public Repository
- **Không lưu cookie phiên vào Git**: `session.json` nằm trong `.gitignore`, được mã hóa AES-256 trước khi lưu vào GitHub Actions Cache và chỉ ghi cache khi cookie thay đổi.
- **Lịch sử bền vững**: `seen_posts.json` (chỉ chứa tên & mã hoạt động công khai) chỉ được commit khi có bài mới hoặc thay đổi trạng thái cảnh báo.
- **Tách riêng kênh cảnh báo cookie**: Cảnh báo hết hạn cookie chỉ gửi tới `ALERT_WEBHOOK_URL` (kênh admin riêng), không bao giờ gửi nhầm vào kênh thông báo ĐRL chính (`DISCORD_WEBHOOK_URL`).
- **Chạy nhanh ~5–8 giây**: Luồng GitHub Actions kiểm tra cookie trước bằng Node.js (không cần `npm install`), chỉ cài Python/Playwright và chạy `auto_login.py` khi cookie thực sự hết hạn.

## Cài đặt & Chạy trên máy cá nhân
1. Cài đặt **Node.js 18+** (khuyến nghị Node.js 20 LTS).
2. Sao chép `.env.example` thành `.env` và điền các biến:
   - `DISCORD_WEBHOOK_URL`: Webhook kênh nhận thông báo hoạt động ĐRL
   - `ALERT_WEBHOOK_URL`: Webhook kênh riêng nhận cảnh báo hết hạn cookie
   - `IUH_COOKIE`: Chuỗi `PHPSESSID=...` sau khi đăng nhập trên trình duyệt
3. Chạy thử với dữ liệu mẫu (không gửi Discord nếu thêm `--dry-run`):
   ```bash
   node index.js --test --dry-run
   node index.js --test
   ```
4. Chạy quét trực tiếp từ trang IUH:
   ```bash
   node index.js
   ```

## Cấu hình GitHub Actions (Public repo — chạy mỗi 5 phút không giới hạn phút)
1. Đẩy thư mục dự án lên GitHub repository ở chế độ **Public**.
   > Lưu ý: Nếu repo trước đó từng commit `session.json` hoặc `.env`, hãy xóa lịch sử commit cũ hoặc tạo repo mới sạch trước khi chuyển sang Public, đồng thời đăng nhập lại để làm mới cookie/mật khẩu.
2. Vào **Settings -> Secrets and variables -> Actions -> New repository secret**, thêm các secret:
   - `DISCORD_WEBHOOK_URL` *(bắt buộc)*: URL Webhook kênh thông báo hoạt động ĐRL
   - `ALERT_WEBHOOK_URL` *(khuyến nghị)*: URL Webhook kênh riêng nhận cảnh báo khi cookie hết hạn
   - `IUH_COOKIE` *(khuyến nghị)*: Chuỗi `PHPSESSID=...` cập nhật thủ công khi cần
   - `IUH_MSSV`, `IUH_PASSWORD` *(tùy chọn)*: Dùng cho `auto_login.py` dự phòng khi cookie hết hạn
   - `SESSION_CACHE_KEY` *(tùy chọn)*: Khóa riêng để mã hóa `session.json` trong Cache (mặc định dùng `IUH_PASSWORD` hoặc `DISCORD_WEBHOOK_URL`)
3. Vào **Settings -> Actions -> General -> Workflow permissions**, chọn **Read and write permissions** để bot có quyền commit `seen_posts.json` khi có bài mới.
4. Workflow `.github/workflows/bot.yml` sẽ tự chạy mỗi 5 phút (`*/5 * * * *`) và hỗ trợ chạy tay qua nút **Run workflow**.
