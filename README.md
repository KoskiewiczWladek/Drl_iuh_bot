# Bot Theo Dõi Hoạt Động Điểm Rèn Luyện IUH -> Discord

Công cụ Node.js tự động kiểm tra danh sách hoạt động từ trang Đoàn Thanh niên IUH (`https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu`), lưu lịch sử vào `seen_posts.json` để tránh gửi trùng, và bắn thông báo dạng Discord Embed kèm `@everyone` qua Discord Webhook.

## Lưu ý quan trọng về xác thực
Trang `doanvien.html@211@Tra-cuu` là HTML server-rendered yêu cầu **phiên đăng nhập (PHP Session Cookie)**; nếu chưa đăng nhập sẽ tự chuyển hướng về `login.html` (có CAPTCHA hình ảnh). Do đó cần cung cấp cookie phiên (`IUH_COOKIE`, ví dụ `PHPSESSID=...`) trong `.env` (chạy máy cá nhân) hoặc GitHub Secrets (chạy GitHub Actions).

## Cài đặt & Chạy trên máy cá nhân
1. Cài đặt **Node.js 18+** (khuyến nghị Node.js 20 LTS).
2. Điền `IUH_COOKIE` vào file `.env` (lấy giá trị `PHPSESSID=...` từ Chrome DevTools -> Application/Network sau khi đăng nhập).
3. Chạy thử với dữ liệu mẫu trích xuất từ trang thật (gửi 1 bài mới nhất về Discord):
   ```bash
   node index.js --test
   ```
4. Chạy quét trực tiếp từ trang IUH:
   ```bash
   node index.js
   ```

## Cấu hình GitHub Actions (chạy mỗi 5 phút)
1. Đẩy thư mục dự án lên GitHub repository (file `.env` đã nằm trong `.gitignore` nên sẽ không bị đẩy lên).
2. Vào **Settings -> Secrets and variables -> Actions -> New repository secret**, thêm 2 secret:
   - `DISCORD_WEBHOOK_URL`: URL Webhook Discord của bạn
   - `IUH_COOKIE`: Chuỗi cookie phiên đăng nhập (ví dụ `PHPSESSID=...`)
3. Workflow `.github/workflows/bot.yml` sẽ tự chạy mỗi 5 phút (và hỗ trợ chạy tay qua nút **Run workflow**), đồng thời tự commit + push lại `seen_posts.json` khi có thay đổi.
