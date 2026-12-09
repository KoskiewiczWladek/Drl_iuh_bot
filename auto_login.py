import os
import re
import json
import requests
import ddddocr
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://doantn.iuh.edu.vn/login.html"
CHECK_URL = "https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu"
SESSION_FILE = "session.json"

MSSV = os.environ.get("IUH_MSSV", "").strip()
PASSWORD = os.environ.get("IUH_PASSWORD", "").strip()

def is_session_valid(phpsessid):
    if not phpsessid:
        return False
    try:
        res = requests.get(
            CHECK_URL,
            cookies={"PHPSESSID": phpsessid},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15
        )
        html_lower = res.text.lower()
        has_table = "tbldoanvien" in html_lower
        has_login_redirect = "login.html" in res.url.lower() or "url=login.html" in html_lower
        return res.status_code == 200 and has_table and not has_login_redirect
    except Exception:
        return False

def login_and_get_session():
    if not MSSV or not PASSWORD:
        raise ValueError("Thiếu biến môi trường IUH_MSSV hoặc IUH_PASSWORD!")

    ocr = ddddocr.DdddOcr(show_ad=False)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        page = context.new_page()
        
        for attempt in range(1, 16): # Thử tối đa 15 ảnh Captcha
            print(f"[LOGIN] Đang thử đăng nhập qua trình duyệt lần {attempt}/15...")
            page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)

            # Tìm thẻ ảnh Captcha (ảnh nằm cạnh ô nhập mã hoặc trong vùng form)
            captcha_img = page.locator("form img, .login-box img, img[src*='captcha'], img[src*='code'], img[src*='xacnhan']").first
            if captcha_img.count() == 0:
                # Lấy tất cả ảnh và tìm ảnh có chiều rộng khoảng 80-200px (kích thước chuẩn của captcha)
                imgs = page.locator("img").all()
                for img in imgs:
                    box = img.bounding_box()
                    if box and 60 <= box["width"] <= 220 and 20 <= box["height"] <= 80:
                        captcha_img = img
                        break

            img_bytes = captcha_img.screenshot()
            raw_text = ocr.classification(img_bytes)
            # Chỉ giữ lại chữ cái và số (loại bỏ dấu +, -, khoảng trắng do đường kẻ nhiễu)
            captcha_text = re.sub(r"[^a-zA-Z0-9]", "", raw_text)
            print(f"[OCR] Đọc được mã xác nhận: {captcha_text} (gốc: {raw_text})")

           # Mã IUH luôn có đúng 5 ký tự; nếu OCR đọc thiếu hoặc thừa thì tải lại ảnh khác ngay, không bấm Đăng nhập
            if len(captcha_text) != 5:
                print(f"[WARN] Mã '{captcha_text}' không đủ 5 ký tự, bỏ qua để lấy ảnh khác...")
                continue
            # Điền vào 3 ô input hiển thị trên trang: [0] MSSV, [1] Mật khẩu, [2] Mã xác nhận
            text_inputs = page.locator("input[type='text']:visible, input:not([type]):visible").all()
            pass_input = page.locator("input[type='password']:visible").first

            if len(text_inputs) >= 2 and pass_input.count() > 0:
                text_inputs[0].fill(MSSV)
                pass_input.fill(PASSWORD)
                text_inputs[1].fill(captcha_text)
            else:
                print("[ERROR] Không tìm thấy đủ các ô nhập liệu trên trang!")
                continue

            # Bấm nút Đăng nhập
            submit_btn = page.locator("button:has-text('Đăng nhập'), input[type='submit'], button[type='submit']").first
            submit_btn.click()

            # Chờ chuyển trang hoặc xử lý AJAX trong 3 giây
            page.wait_for_timeout(3000)

            # Lấy cookie PHPSESSID từ trình duyệt
            cookies = context.cookies()
            new_sessid = next((c["value"] for c in cookies if c["name"] == "PHPSESSID"), "")

            if is_session_valid(new_sessid):
                print("[SUCCESS] Đăng nhập thành công! Đã lấy được PHPSESSID mới.")
                with open(SESSION_FILE, "w", encoding="utf-8") as f:
                    json.dump({"PHPSESSID": new_sessid}, f, indent=2)
                browser.close()
                return new_sessid
            else:
                # In ra thông báo lỗi trên trang (nếu có) để dễ theo dõi
                alert_text = page.locator(".alert, .error, .text-danger, #msg").all_inner_texts()
                if alert_text:
                    print(f"[SERVER MSG] {' '.join(alert_text).strip()}")

        browser.close()
    raise RuntimeError("Thất bại sau 7 lần thử giải Captcha!")

if __name__ == "__main__":
    current_sessid = ""
    if os.path.exists(SESSION_FILE):
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            current_sessid = json.load(f).get("PHPSESSID", "")

    if is_session_valid(current_sessid):
        print("[OK] PHPSESSID hiện tại vẫn còn hoạt động tốt.")
    else:
        print("[EXPIRED] PHPSESSID đã hết hạn, tiến hành tự động đăng nhập lại...")
        login_and_get_session()
