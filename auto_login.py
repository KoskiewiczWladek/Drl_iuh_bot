import io
import os
import re
import json
import requests
import ddddocr
from PIL import Image
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://doantn.iuh.edu.vn/login.html"
CHECK_URL = "https://doantn.iuh.edu.vn/doanvien.html"
SESSION_FILE = "session.json"
MAX_SUBMIT_ATTEMPTS = 3
MAX_OCR_TRIES = 6
EMERGENCY_STOP_KEYWORDS = ("khóa", "khoa", "lock", "sai mật khẩu")
ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "").strip()

MSSV = os.environ.get("IUH_MSSV", "").strip()
PASSWORD = os.environ.get("IUH_PASSWORD", "").strip()


def send_discord_alert(title, description, is_emergency=False):
    if not ALERT_WEBHOOK_URL:
        print("[WARN] ALERT_WEBHOOK_URL chưa được cấu hình, bỏ qua gửi cảnh báo Discord.")
        return

    color = 0xED4245 if is_emergency else 0xFAA61A
    payload = {
        "embeds": [
            {
                "title": title,
                "description": description,
                "color": color,
            }
        ]
    }
    try:
        res = requests.post(ALERT_WEBHOOK_URL, json=payload, timeout=15)
        if res.status_code >= 400:
            print(f"[WARN] Gửi cảnh báo Discord thất bại: HTTP {res.status_code}")
    except Exception as e:
        print(f"[WARN] Lỗi khi gửi cảnh báo Discord: {e}")


def is_session_valid(phpsessid):
    if not phpsessid:
        return False
    try:
        res = requests.get(
            CHECK_URL,
            cookies={"PHPSESSID": phpsessid},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15,
        )
        html_lower = res.text.lower()
        has_valid_marker = (
            "tbldoanvien" in html_lower
            or "đăng ký tham gia" in html_lower
            or "đăng xuất" in html_lower
        )
        has_login_redirect = (
            "login.html" in res.url.lower() or "url=login.html" in html_lower
        )
        return res.status_code == 200 and has_valid_marker and not has_login_redirect
    except Exception:
        return False


def ocr_captcha_bytes(ocr, img_bytes):
    raw_orig = ocr.classification(img_bytes)
    text_orig = re.sub(r"[^a-zA-Z0-9]", "", raw_orig)
    print(f"[OCR gốc] '{text_orig}' (raw: '{raw_orig}')")
    if len(text_orig) == 5:
        return text_orig

    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    _, _, blue = img.split()

    for thresh in (135, 115):
        thresh_img = blue.point(lambda p, t=thresh: 255 if p > t else 0, mode="L")
        buf = io.BytesIO()
        thresh_img.save(buf, format="PNG")
        raw_thresh = ocr.classification(buf.getvalue())
        text_thresh = re.sub(r"[^a-zA-Z0-9]", "", raw_thresh)
        print(f"[OCR lọc={thresh}] '{text_thresh}' (raw: '{raw_thresh}')")
        if len(text_thresh) == 5:
            return text_thresh

    return ""


def wait_for_captcha_loaded(page):
    page.locator("#captcha").wait_for(state="visible", timeout=15000)
    page.wait_for_function(
        "() => { const img = document.querySelector('#captcha'); return Boolean(img && img.complete && img.naturalWidth > 0); }",
        timeout=15000,
    )
    page.wait_for_timeout(1000)


def reload_captcha(page):
    old_src = None
    try:
        old_src = page.locator("#captcha").get_attribute("src")
    except Exception:
        pass

    page.locator("#load_captcha_xacnhan").click()

    if old_src:
        try:
            page.wait_for_function(
                "(prev) => { const img = document.querySelector('#captcha'); return Boolean(img && img.getAttribute('src') !== prev); }",
                arg=old_src,
                timeout=5000,
            )
            return
        except Exception:
            pass

    page.wait_for_timeout(500)


def _save_session(phpsessid):
    with open(SESSION_FILE, "w", encoding="utf-8") as f:
        json.dump({"PHPSESSID": phpsessid}, f, indent=2)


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

        submit_attempts = 0
        ocr_tries = 0

        page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)

        while ocr_tries < MAX_OCR_TRIES and submit_attempts < MAX_SUBMIT_ATTEMPTS:
            ocr_tries += 1
            print(
                f"[LOGIN] Thử OCR lần {ocr_tries}/{MAX_OCR_TRIES} "
                f"(đã bấm đăng nhập {submit_attempts}/{MAX_SUBMIT_ATTEMPTS})..."
            )

            wait_for_captcha_loaded(page)
            img_bytes = page.locator("#captcha").screenshot()
            captcha_text = ocr_captcha_bytes(ocr, img_bytes)
            print(f"[OCR] Kết quả đọc Captcha: '{captcha_text}'")

            if len(captcha_text) != 5:
                print(
                    f"[WARN] Mã '{captcha_text}' không đủ 5 ký tự, tải lại Captcha và không bấm Đăng nhập..."
                )
                if ocr_tries < MAX_OCR_TRIES and submit_attempts < MAX_SUBMIT_ATTEMPTS:
                    reload_captcha(page)
                continue

            text_inputs = page.locator(
                "input[type='text']:visible, input:not([type]):visible"
            ).all()
            pass_input = page.locator("input[type='password']:visible").first

            if len(text_inputs) >= 2 and pass_input.count() > 0:
                text_inputs[0].fill(MSSV)
                pass_input.fill(PASSWORD)
                text_inputs[1].fill(captcha_text)
            else:
                print("[ERROR] Không tìm thấy đủ các ô nhập liệu trên trang!")
                if ocr_tries < MAX_OCR_TRIES and submit_attempts < MAX_SUBMIT_ATTEMPTS:
                    page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)
                continue

            submit_attempts += 1
            submit_btn = page.locator(
                "button:has-text('Đăng nhập'), input[type='submit'], button[type='submit']"
            ).first
            submit_btn.click()

            page.wait_for_timeout(4000)

            cookies = context.cookies()
            new_sessid = next(
                (c["value"] for c in cookies if c["name"] == "PHPSESSID"), ""
            )

            if "doanvien.html" in page.url.lower():
                print("[SUCCESS] Đăng nhập thành công! Đã chuyển tới doanvien.html.")
                _save_session(new_sessid)
                browser.close()
                return new_sessid

            alert_texts = page.locator(
                ".alert, .error, .text-danger, #msg"
            ).all_inner_texts()
            alert_msg = " ".join(t.strip() for t in alert_texts if t.strip()).strip()
            body_text = ""
            try:
                body_text = page.locator("body").inner_text().strip()
            except Exception:
                pass

            if alert_msg:
                print(f"[SERVER MSG] {alert_msg}")

            combined_lower = f"{alert_msg} {body_text}".lower()
            if any(kw in combined_lower for kw in EMERGENCY_STOP_KEYWORDS):
                detail = alert_msg or "Phát hiện từ khóa cảnh báo khóa tài khoản / sai mật khẩu."
                send_discord_alert(
                    "🚨 KHẨN CẤP: Dừng tự động đăng nhập IUH",
                    f"Phát hiện thông báo nguy hiểm khi đăng nhập: {detail}",
                    is_emergency=True,
                )
                browser.close()
                raise RuntimeError(f"Emergency stop triggered: {detail}")

            if new_sessid and is_session_valid(new_sessid):
                print("[SUCCESS] Đăng nhập thành công (xác thực qua CHECK_URL)!")
                _save_session(new_sessid)
                browser.close()
                return new_sessid

            if submit_attempts < MAX_SUBMIT_ATTEMPTS and ocr_tries < MAX_OCR_TRIES:
                if "login.html" not in page.url.lower():
                    page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)
                else:
                    reload_captcha(page)

        browser.close()

    send_discord_alert(
        "⚠️ IUH Auto Login Thất Bại",
        f"Không thể đăng nhập sau {ocr_tries} lần đọc Captcha và {submit_attempts} lần bấm Đăng nhập.",
        is_emergency=False,
    )
    raise RuntimeError(
        f"Thất bại sau {ocr_tries} lần đọc Captcha và {submit_attempts} lần bấm Đăng nhập!"
    )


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
