import io
import os
import re
import json
from datetime import datetime, timezone, timedelta
import requests
import ddddocr
from PIL import Image, ImageOps, ImageStat
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://doantn.iuh.edu.vn/login.html"
CHECK_URL = "https://doantn.iuh.edu.vn/doanvien.html"
SESSION_FILE = "session.json"
PAUSED_FILE = "PAUSED.txt"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

MAX_SUBMIT_ATTEMPTS = 3  # Chỉ cho phép bấm Đăng nhập tối đa 3 lần/lượt
MAX_OCR_TRIES = 12       # Được phép đổi & đọc ảnh Captcha tối đa 12 lần
VN_TZ = timezone(timedelta(hours=7))
EMERGENCY_STOP_PHRASES = (
    "bị khóa",
    "bi khoa",
    "tạm khóa",
    "tam khoa",
    "đã khóa",
    "da khoa",
    "khóa tài khoản",
    "khoa tai khoan",
    "tài khoản khóa",
    "tai khoan khoa",
    "sai mật khẩu",
    "sai mat khau",
    "mật khẩu không đúng",
    "mat khau khong dung",
    "mật khẩu không chính xác",
    "mat khau khong chinh xac",
    "mật khẩu sai",
    "mat khau sai",
    "account locked",
    "account is locked",
)
EMERGENCY_LOCK_RE = re.compile(r"\block(?:ed)?\b", re.IGNORECASE)

ALERT_WEBHOOK_URL = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
MSSV = os.environ.get("IUH_MSSV", "").strip()
PASSWORD = os.environ.get("IUH_PASSWORD", "").strip()


def create_pause_flag(reason: str):
    """Tạo file PAUSED.txt làm cầu dao tự ngắt cho các lượt chạy sau."""
    now = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S (UTC+7)")
    with open(PAUSED_FILE, "w", encoding="utf-8") as f:
        f.write(f"Paused at: {now}\nReason: {reason}\n")
    print(f"[PAUSED] Đã tạo file {PAUSED_FILE} để ngắt bot an toàn.")


def send_discord_alert(title, description, is_emergency=False, image_bytes=None):
    """Gửi cảnh báo về kênh Discord riêng (kèm ảnh captcha chụp được nếu có)."""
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
        if image_bytes:
            res = requests.post(
                ALERT_WEBHOOK_URL,
                data={"payload_json": json.dumps(payload)},
                files={"file": ("captcha_debug.png", image_bytes, "image/png")},
                timeout=15,
            )
        else:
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
            headers={"User-Agent": USER_AGENT},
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


def _prep_image_for_ocr(pil_img):
    """Phóng to 2 lần và thêm viền trắng giúp AI đọc nét chữ rõ hơn."""
    resample = getattr(Image, "Resampling", Image).NEAREST
    w, h = pil_img.size
    resized = pil_img.resize((w * 2, h * 2), resample)
    bordered = ImageOps.expand(resized, border=10, fill=255)
    buf = io.BytesIO()
    bordered.save(buf, format="PNG")
    return buf.getvalue()


def ocr_captcha_bytes(ocr, img_bytes):
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = img.size
    gray = img.convert("L")
    avg_brightness = ImageStat.Stat(gray).mean[0]
    print(f"[IMG] Kích thước ảnh chụp: {w}x{h} | Độ sáng TB: {avg_brightness:.1f}")

    # 1. Ưu tiên đọc ảnh gốc trước
    raw_orig = ocr.classification(img_bytes)
    text_orig = re.sub(r"[^a-zA-Z0-9]", "", raw_orig)
    print(f"[OCR gốc] '{text_orig}' (raw: '{raw_orig}')")
    if len(text_orig) == 5:
        return text_orig

    # 2. Thử tăng tương phản ảnh xám + phóng to 2 lần
    auto_gray = ImageOps.autocontrast(gray)
    raw_gray = ocr.classification(_prep_image_for_ocr(auto_gray))
    text_gray = re.sub(r"[^a-zA-Z0-9]", "", raw_gray)
    print(f"[OCR xám+2x] '{text_gray}' (raw: '{raw_gray}')")
    if len(text_gray) == 5:
        return text_gray

    # 3. Dự phòng: tách kênh màu xanh dương + phóng to 2 lần
    _, _, blue = img.split()
    for thresh in (135, 115):
        thresh_img = blue.point(lambda p, t=thresh: 255 if p > t else 0, mode="L")
        raw_thresh = ocr.classification(_prep_image_for_ocr(thresh_img))
        text_thresh = re.sub(r"[^a-zA-Z0-9]", "", raw_thresh)
        print(f"[OCR lọc={thresh}] '{text_thresh}' (raw: '{raw_thresh}')")
        if len(text_thresh) == 5:
            return text_thresh

    return ""


def wait_for_captcha_loaded(page):
    captcha_el = page.locator("#captcha")
    captcha_el.wait_for(state="visible", timeout=15000)
    captcha_el.scroll_into_view_if_needed()
    page.wait_for_function(
        "() => { const img = document.querySelector('#captcha'); return Boolean(img && img.complete && img.naturalWidth > 0); }",
        timeout=15000,
    )
    page.wait_for_timeout(1200)


def reload_captcha(page):
    old_src = None
    try:
        old_src = page.locator("#captcha").get_attribute("src")
    except Exception:
        pass

    refresh_btn = page.locator("#load_captcha_xacnhan")
    if refresh_btn.count() > 0:
        refresh_btn.click()
        if old_src:
            try:
                page.wait_for_function(
                    "(prev) => { const img = document.querySelector('#captcha'); return Boolean(img && img.getAttribute('src') !== prev); }",
                    arg=old_src,
                    timeout=5000,
                )
            except Exception:
                pass
        page.wait_for_timeout(1200)
    else:
        page.goto(LOGIN_URL, wait_until="networkidle", timeout=20000)


def _save_session(phpsessid):
    with open(SESSION_FILE, "w", encoding="utf-8") as f:
        json.dump({"PHPSESSID": phpsessid}, f, indent=2)


def _has_emergency_keyword(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    if any(phrase in lowered for phrase in EMERGENCY_STOP_PHRASES):
        return True
    return bool(EMERGENCY_LOCK_RE.search(text))


def _detect_emergency_message(alert_msg: str, page) -> str:
    """Ưu tiên kiểm tra trong hộp thông báo lỗi; chỉ kiểm tra body khi không còn ô mật khẩu và nội dung ngắn (< 300 ký tự)."""
    if alert_msg and _has_emergency_keyword(alert_msg):
        return alert_msg

    try:
        has_password_input = page.locator("input[type='password']:visible").count() > 0
    except Exception:
        has_password_input = True

    if not has_password_input:
        try:
            body_text = page.locator("body").inner_text().strip()
        except Exception:
            body_text = ""
        if body_text and len(body_text) < 300 and _has_emergency_keyword(body_text):
            return body_text

    return ""


def login_and_get_session():
    if not MSSV or not PASSWORD:
        raise ValueError("Thiếu biến môi trường IUH_MSSV hoặc IUH_PASSWORD!")

    ocr = ddddocr.DdddOcr(show_ad=False)
    submit_attempts = 0
    ocr_tries = 0
    prev_img_bytes = None
    last_img_bytes = None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        try:
            page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)

            while ocr_tries < MAX_OCR_TRIES and submit_attempts < MAX_SUBMIT_ATTEMPTS:
                ocr_tries += 1
                print(
                    f"[LOGIN] Thử OCR lần {ocr_tries}/{MAX_OCR_TRIES} "
                    f"(đã bấm đăng nhập {submit_attempts}/{MAX_SUBMIT_ATTEMPTS})..."
                )

                wait_for_captcha_loaded(page)
                img_bytes = page.locator("#captcha").screenshot(type="png")

                # Nếu bấm đổi mã mà ảnh vẫn y hệt tấm cũ -> tải lại cả trang
                if prev_img_bytes is not None and img_bytes == prev_img_bytes:
                    print("[WARN] Ảnh Captcha chưa đổi mới, tải lại toàn bộ trang login...")
                    page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)
                    wait_for_captcha_loaded(page)
                    img_bytes = page.locator("#captcha").screenshot(type="png")

                prev_img_bytes = img_bytes
                last_img_bytes = img_bytes

                captcha_text = ocr_captcha_bytes(ocr, img_bytes)
                print(f"[OCR] Kết quả đọc Captcha: '{captcha_text}'")

                if len(captcha_text) != 5:
                    print("[WARN] Mã không đủ 5 ký tự, tải lại Captcha và không bấm Đăng nhập...")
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
                        page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)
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
                    return new_sessid

                alert_texts = page.locator(
                    ".alert, .error, .text-danger, #msg"
                ).all_inner_texts()
                alert_msg = " ".join(t.strip() for t in alert_texts if t.strip()).strip()

                if alert_msg:
                    print(f"[SERVER MSG] {alert_msg}")

                emergency_detail = _detect_emergency_message(alert_msg, page)
                if emergency_detail:
                    create_pause_flag(emergency_detail)
                    send_discord_alert(
                        "🚨 KHẨN CẤP: Đã ngắt tự động đăng nhập IUH",
                        (
                            f"Phát hiện thông báo nguy hiểm: {emergency_detail}\n"
                            "⛔ Bot đã tạo file `PAUSED.txt` để dừng hẳn.\n"
                            "👉 Hãy kiểm tra tài khoản, sau đó lên GitHub xóa file `PAUSED.txt` để bot chạy lại."
                        ),
                        is_emergency=True,
                        image_bytes=last_img_bytes,
                    )
                    raise RuntimeError(f"Emergency stop triggered: {emergency_detail}")

                alert_lower = alert_msg.lower()
                is_captcha_error = ("mã xác nhận" in alert_lower) or ("captcha" in alert_lower)
                if is_captcha_error:
                    print("[WARN] Web báo sai mã xác nhận/captcha, bỏ qua kiểm tra CHECK_URL...")
                elif new_sessid and is_session_valid(new_sessid):
                    print("[SUCCESS] Đăng nhập thành công (xác thực qua CHECK_URL)!")
                    _save_session(new_sessid)
                    return new_sessid

                if submit_attempts < MAX_SUBMIT_ATTEMPTS and ocr_tries < MAX_OCR_TRIES:
                    if "login.html" not in page.url.lower():
                        page.goto(LOGIN_URL, wait_until="networkidle", timeout=25000)
                    else:
                        reload_captcha(page)
        finally:
            browser.close()

    # Bật cầu dao PAUSED.txt nếu đã bấm gửi đủ 3 lần mà vẫn sai
    paused_created = False
    if submit_attempts >= MAX_SUBMIT_ATTEMPTS:
        create_pause_flag(f"Đăng nhập thất bại sau {submit_attempts} lần bấm gửi.")
        paused_created = True

    fail_desc = (
        f"Không thể đăng nhập sau {ocr_tries} lần đọc Captcha và {submit_attempts} lần bấm Đăng nhập.\n"
        "(Đính kèm ảnh Captcha cuối cùng bot chụp được để kiểm tra.)"
    )
    if paused_created:
        fail_desc += (
            "\n⛔ Bot đã tạo file `PAUSED.txt` để tạm ngắt an toàn. "
            "Hãy lên GitHub xóa file `PAUSED.txt` để bot chạy lại."
        )

    send_discord_alert(
        "⚠️ IUH Auto Login Thất Bại",
        fail_desc,
        is_emergency=False,
        image_bytes=last_img_bytes,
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
