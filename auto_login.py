import os
import re
import json
from io import BytesIO
import requests
import ddddocr
from PIL import Image, ImageOps
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://doantn.iuh.edu.vn/login.html"
CHECK_URL = "https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu"
SESSION_FILE = "session.json"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

MSSV = os.environ.get("IUH_MSSV", "").strip()
PASSWORD = os.environ.get("IUH_PASSWORD", "").strip()
# Tự động nhận diện cả 2 tên biến Webhook phổ biến trong GitHub Secrets
DISCORD_WEBHOOK = (
    os.environ.get("DISCORD_WEBHOOK_URL")
    or os.environ.get("DISCORD_WEBHOOK")
    or ""
).strip()

# CHẾ ĐỘ AN TOÀN:
MAX_SUBMIT_ATTEMPTS = 3  # Chỉ cho phép BẤM ĐĂNG NHẬP tối đa 3 lần/lượt
MAX_OCR_TRIES = 6        # Được phép đổi & đọc ảnh Captcha tối đa 6 lần (chưa bấm gửi)


def send_discord_alert(message: str):
    """Gửi tin nhắn cảnh báo về Discord nếu có cài Webhook."""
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


def clean_captcha_image(img_bytes: bytes, threshold: int = 135) -> bytes:
    """Lọc bỏ nền xanh & nét nhiễu, giữ lại chữ đen trên nền trắng để AI dễ đọc."""
    img = Image.open(BytesIO(img_bytes)).convert("RGB")
    # Tách kênh màu xanh dương (Blue): nền xanh thành trắng, chữ đen giữ nguyên tối
    _, _, blue_channel = img.split()
    cleaned = blue_channel.point(lambda p: 255 if p > threshold else 0, mode="L")

    # Phóng to 2 lần và thêm viền trắng giúp AI nhận diện nét chữ rõ hơn
    resample = getattr(Image, "Resampling", Image).NEAREST
    w, h = cleaned.size
    cleaned = cleaned.resize((w * 2, h * 2), resample)
    cleaned = ImageOps.expand(cleaned, border=10, fill=255)

    out = BytesIO()
    cleaned.save(out, format="PNG")
    return out.getvalue()


def capture_captcha_text(page, ocr) -> str:
    """Chờ ảnh #captcha tải xong, lọc nhiễu ở nhiều mức rồi đọc chữ bằng ddddocr."""
    captcha_img = page.locator("#captcha")
    captcha_img.wait_for(state="visible", timeout=10000)
    captcha_img.scroll_into_view_if_needed()

    page.wait_for_function(
        "() => { const img = document.querySelector('#captcha'); return img && img.complete && img.naturalWidth > 0; }",
        timeout=10000,
    )
    page.wait_for_timeout(1000)

    img_bytes = captcha_img.screenshot(type="png")

    # Thử đọc với 3 mức lọc nhiễu (từ vừa -> đậm -> nhạt) trước khi dùng ảnh gốc
    for threshold in (135, 155, 115):
        cleaned_bytes = clean_captcha_image(img_bytes, threshold=threshold)
        raw_text = ocr.classification(cleaned_bytes)
        captcha_text = re.sub(r"[^a-zA-Z0-9]", "", raw_text)
        print(f"[OCR lọc={threshold}] Đọc được: '{captcha_text}' (gốc: '{raw_text}')")
        if len(captcha_text) == 5:
            return captcha_text

    # Nếu cả 3 mức lọc chưa ra đủ 5 ký tự, thử thêm 1 lần bằng ảnh gốc
    raw_text = ocr.classification(img_bytes)
    captcha_text = re.sub(r"[^a-zA-Z0-9]", "", raw_text)
    print(f"[OCR gốc] Đọc được: '{captcha_text}' (gốc: '{raw_text}')")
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
        need_reload = True

        try:
            for try_num in range(1, MAX_OCR_TRIES + 1):
                if submit_count >= MAX_SUBMIT_ATTEMPTS:
                    print(f"[STOP] Đã bấm đăng nhập sai {submit_count} lần. Dừng để bảo vệ tài khoản.")
                    break

                print(f"[TRY {try_num}/{MAX_OCR_TRIES}] Đang đọc Captcha (đã gửi: {submit_count}/{MAX_SUBMIT_ATTEMPTS})...")
                if need_reload:
                    page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)
                    need_reload = False
                else:
                    # Bấm nút "Đổi mã khác" ngay trên trang cho nhanh và nhẹ
                    refresh_btn = page.locator("#load_captcha_xacnhan")
                    if refresh_btn.count() > 0:
                        refresh_btn.click()
                        page.wait_for_timeout(1500)
                    else:
                        page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)

                if "doanvien.html" in page.url.lower():
                    sessid = save_cookie_from_browser(context)
                    if sessid:
                        return sessid

                try:
                    captcha_text = capture_captcha_text(page, ocr)
                except Exception as e:
                    print(f"[DEBUG] Không chụp được #captcha: {e}")
                    need_reload = True
                    continue

                if len(captcha_text) != 5:
                    print(f"[SKIP] Mã '{captcha_text}' không đủ 5 ký tự. Bấm đổi mã khác (không tốn lượt gửi).")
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
                    need_reload = True
                    continue

                submit_count += 1
                submit_btn = page.locator(
                    "button:has-text('Đăng nhập'), input[type='submit'], button[type='submit']"
                ).first
                submit_btn.click()

                page.wait_for_timeout(4000)

                if "doanvien.html" in page.url.lower():
                    sessid = save_cookie_from_browser(context)
                    if sessid:
                        return sessid
                else:
                    need_reload = True
                    alert_text = page.locator(".alert, .error, .text-danger, #msg").all_inner_texts()
                    msg_text = " ".join(alert_text).strip()
                    if msg_text:
                        print(f"[SERVER MSG] {msg_text}")
                        msg_lower = msg_text.lower()
                        if any(kw in msg_lower for kw in ["khóa", "khoa", "lock", "sai mật khẩu"]):
                            send_discord_alert(f"Web trường báo lỗi: '{msg_text}'. Bot đã dừng khẩn cấp!")
                            raise RuntimeError(f"Dừng khẩn cấp: {msg_text}")
        finally:
            browser.close()

    fail_msg = f"Đăng nhập thất bại sau {submit_count} lần bấm gửi. Bạn hãy kiểm tra lại nhé!"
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
