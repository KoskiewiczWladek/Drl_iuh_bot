import os
import re
import json
import requests
import ddddocr
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://doantn.iuh.edu.vn/login.html"
CHECK_URL = "https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu"
SESSION_FILE = "session.json"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

MSSV = os.environ.get("IUH_MSSV", "").strip()
PASSWORD = os.environ.get("IUH_PASSWORD", "").strip()
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

# CHẾ ĐỘ AN TOÀN:
MAX_SUBMIT_ATTEMPTS = 3  # Chỉ cho phép BẤM ĐĂNG NHẬP tối đa 3 lần/lượt
MAX_OCR_TRIES = 6        # Được phép chụp & đọc lại ảnh Captcha tối đa 6 lần (khi chưa bấm gửi)


def send_discord_alert(message: str):
    """Gửi tin nhắn cảnh báo về Discord nếu bạn có cài DISCORD_WEBHOOK_URL."""
    if not DISCORD_WEBHOOK:
        print(f"[ALERT - chưa có webhook] {message}")
        return
    try:
        requests.post(
            DISCORD_WEBHOOK,
            json={"content": f"⚠️ **[Auto Login DRL]** {message}"},
            timeout=10,
        )
    except Exception as e:
        print(f"[WARN] Không gửi được cảnh báo Discord: {e}")


def is_session_valid(phpsessid: str) -> bool:
    """Kiểm tra nhanh cookie PHPSESSID hiện tại còn dùng được không."""
    if not phpsessid:
        return False
    try:
        res = requests.get(
            CHECK_URL,
            cookies={"PHPSESSID": phpsessid},
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        html_lower = res.text.lower()
        has_table = "tbldoanvien" in html_lower
        has_login_redirect = "login.html" in res.url.lower() or "url=login.html" in html_lower
        return res.status_code == 200 and has_table and not has_login_redirect
    except Exception:
        return False


def save_cookie_from_browser(context) -> str:
    """Lấy PHPSESSID trực tiếp từ trình duyệt và lưu vào session.json."""
    cookies = context.cookies()
    new_sessid = next((c["value"] for c in cookies if c["name"] == "PHPSESSID"), "")
    if new_sessid:
        print("[SUCCESS] Đã vào trang doanvien.html! Đã lưu PHPSESSID mới.")
        with open(SESSION_FILE, "w", encoding="utf-8") as f:
            json.dump({"PHPSESSID": new_sessid}, f, indent=2)
        return new_sessid
    return ""


def capture_captcha_text(page, ocr) -> str:
    """Chờ ảnh #captcha tải xong dữ liệu thật sự, chụp đúng ô captcha rồi đọc chữ."""
    captcha_img = page.locator("#captcha")
    captcha_img.wait_for(state="visible", timeout=10000)
    captcha_img.scroll_into_view_if_needed()

    # Đảm bảo ảnh đã tải xong hoàn toàn (không bị khung trắng/lỗi ảnh)
    page.wait_for_function(
        "() => { const img = document.querySelector('#captcha'); return img && img.complete && img.naturalWidth > 0; }",
        timeout=10000,
    )
    page.wait_for_timeout(1000)

    # Chụp riêng đúng khung ảnh #captcha
    img_bytes = captcha_img.screenshot(type="png")
    raw_text = ocr.classification(img_bytes)
    captcha_text = re.sub(r"[^a-zA-Z0-9]", "", raw_text)
    print(f"[OCR] Đọc được mã xác nhận: '{captcha_text}' (gốc: '{raw_text}')")
    return captcha_text


def login_and_get_session() -> str:
    if not MSSV or not PASSWORD:
        msg = "Thiếu biến môi trường IUH_MSSV hoặc IUH_PASSWORD!"
        send_discord_alert(msg)
        raise ValueError(msg)

    ocr = ddddocr.DdddOcr(show_ad=False)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=USER_AGENT)
        page = context.new_page()

        submit_count = 0

        try:
            for try_num in range(1, MAX_OCR_TRIES + 1):
                if submit_count >= MAX_SUBMIT_ATTEMPTS:
                    print(f"[STOP] Đã bấm đăng nhập sai {submit_count} lần. Dừng để bảo vệ tài khoản.")
                    break

                print(f"[TRY {try_num}/{MAX_OCR_TRIES}] Đang tải trang & đọc Captcha (đã gửi: {submit_count}/{MAX_SUBMIT_ATTEMPTS})...")
                page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)

                if "doanvien.html" in page.url.lower():
                    sessid = save_cookie_from_browser(context)
                    if sessid:
                        return sessid

                # Chụp đúng ô #captcha và đọc chữ
                try:
                    captcha_text = capture_captcha_text(page, ocr)
                except Exception as e:
                    print(f"[DEBUG] Không chụp được #captcha: {e}")
                    continue

                # Đọc không đủ 5 ký tự -> Bỏ qua, lấy ảnh khác (không tính vào lượt bấm Đăng nhập)
                if len(captcha_text) != 5:
                    print(f"[SKIP] Mã '{captcha_text}' không đủ 5 ký tự. Lấy ảnh mới (không tốn lượt gửi).")
                    continue

                # Điền MSSV, mật khẩu và mã captcha
                text_inputs = page.locator("input[type='text']:visible, input:not([type]):visible").all()
                pass_input = page.locator("input[type='password']:visible").first

                if len(text_inputs) >= 2 and pass_input.count() > 0:
                    text_inputs[0].fill(MSSV)
                    pass_input.fill(PASSWORD)
                    text_inputs[1].fill(captcha_text)
                else:
                    print("[ERROR] Không tìm thấy đủ các ô nhập liệu!")
                    continue

                submit_count += 1
                submit_btn = page.locator(
                    "button:has-text('Đăng nhập'), input[type='submit'], button[type='submit']"
                ).first
                submit_btn.click()

                # Chờ 4 giây để web phản hồi nhẹ nhàng, tránh bị tính là spam
                page.wait_for_timeout(4000)

                # Tin tưởng trực tiếp vào địa chỉ web (URL) trên trình duyệt
                if "doanvien.html" in page.url.lower():
                    sessid = save_cookie_from_browser(context)
                    if sessid:
                        return sessid
                else:
                    alert_text = page.locator(".alert, .error, .text-danger, #msg").all_inner_texts()
                    msg_text = " ".join(alert_text).strip()
                    if msg_text:
                        print(f"[SERVER MSG] {msg_text}")
                        # Gặp thông báo khóa hoặc sai mật khẩu -> Dừng khẩn cấp ngay
                        msg_lower = msg_text.lower()
                        if any(kw in msg_lower for kw in ["khóa", "khoa", "lock", "sai mật khẩu"]):
                            send_discord_alert(f"Web trường báo lỗi: '{msg_text}'. Bot đã dừng khẩn cấp!")
                            raise RuntimeError(f"Dừng khẩn cấp: {msg_text}")
        finally:
            browser.close()

    fail_msg = f"Đăng nhập thất bại sau {submit_count} lần bấm gửi. Bạn hãy tắt tạm cron-job hoặc kiểm tra lại nhé!"
    send_discord_alert(fail_msg)
    raise RuntimeError(fail_msg)


if __name__ == "__main__":
    current_sessid = ""
    if os.path.exists(SESSION_FILE):
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            current_sessid = json.load(f).get("PHPSESSID", "")

    if is_session_valid(current_sessid):
        print("[OK] PHPSESSID hiện tại vẫn còn hoạt động tốt.")
    else:
        print("[EXPIRED] PHPSESSID đã hết hạn, tiến hành đăng nhập lại...")
        login_and_get_session()
