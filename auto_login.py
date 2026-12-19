import os
import re
import json
import time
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


def refresh_captcha_image(page):
    """Chỉ làm mới riêng ảnh #captcha thay vì tải lại cả trang web."""
    page.evaluate(
        """() => {
            const img = document.querySelector('#captcha');
            if (img) {
                img.src = 'captcha/captcha.php?t=' + Date.now();
            }
        }"""
    )
    page.wait_for_timeout(400)


def login_and_get_session():
    if not MSSV or not PASSWORD:
        raise ValueError("Thiếu biến môi trường IUH_MSSV hoặc IUH_PASSWORD!")

    # Bật beta=True để ưu tiên mô hình đọc chữ Latin/số rõ hơn trong ảnh nhiễu
    try:
        ocr = ddddocr.DdddOcr(show_ad=False, beta=True)
    except TypeError:
        ocr = ddddocr.DdddOcr(show_ad=False)

    # Ép AI chỉ trả về chữ cái tiếng Anh (a-z, A-Z) và số (0-9), không đoán chữ Trung Quốc
    if hasattr(ocr, "set_ranges"):
        try:
            ocr.set_ranges(6)
        except Exception:
            pass

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        # Chỉ tải trang đăng nhập 1 lần duy nhất
        print("[LOGIN] Đang mở trang đăng nhập...")
        page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)

        captcha_img = page.locator("#captcha")
        captcha_img.wait_for(state="visible", timeout=10000)

        for attempt in range(1, 21):  # Thử tối đa 20 ảnh Captcha (vì làm mới rất nhanh)
            print(f"[LOGIN] Đang thử đọc Captcha lần {attempt}/20...")

            if attempt > 1:
                refresh_captcha_image(page)
                captcha_img.wait_for(state="visible", timeout=10000)

            img_bytes = captcha_img.screenshot()
            try:
                raw_text = ocr.classification(img_bytes, probability=False)
            except TypeError:
                raw_text = ocr.classification(img_bytes)

            # Chỉ giữ lại chữ cái và số
            captcha_text = re.sub(r"[^a-zA-Z0-9]", "", raw_text)
            print(f"[OCR] Đọc được mã xác nhận: {captcha_text} (gốc: {raw_text})")

            # Mã IUH luôn có đúng 5 ký tự; thiếu/thừa thì đổi ảnh ngay
            if len(captcha_text) != 5:
                print(f"[WARN] Mã '{captcha_text}' không đủ 5 ký tự, đổi ảnh khác...")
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

            # Chờ chuyển trang hoặc xử lý AJAX trong 2.5 giây
            page.wait_for_timeout(2500)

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
                alert_text = page.locator(".alert, .error, .text-danger, #msg").all_inner_texts()
                if alert_text:
                    print(f"[SERVER MSG] {' '.join(alert_text).strip()}")
                # Nếu trang tự chuyển về login.html hoặc chưa có #captcha thì tải lại trang
                if page.locator("#captcha").count() == 0:
                    page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)
                    captcha_img = page.locator("#captcha")
                    captcha_img.wait_for(state="visible", timeout=10000)

        browser.close()
    raise RuntimeError("Thất bại sau 20 lần thử giải Captcha!")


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
