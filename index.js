'use strict';

const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const TARGET_URL = 'https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu';
const ORIGIN_URL = 'https://doantn.iuh.edu.vn';
const SEEN_POSTS_PATH = path.join(__dirname, 'seen_posts.json');
const SESSION_PATH = path.join(__dirname, 'session.json');
const ENV_PATH = path.join(__dirname, '.env');
const SESSION_ALERT_COOLDOWN_MS = 6 * 60 * 60 * 1000; // 6 giờ mới nhắc lại nếu cookie hết hạn
const FETCH_TIMEOUT_MS = 15000;
const SESSION_EXPIRED_EXIT_CODE = 2;

/**
 * Mẫu HTML thực tế trích xuất từ #tab1 của trang doanvien.html@211@Tra-cuu
 * dùng cho chế độ --test để kiểm thử parser và gửi thử 1 bài mới nhất về Discord.
 */
const SAMPLE_HTML = `
<div id="tab1" class="tab_content" style="display: block;">
    <form method="post">
        <div class="table-wrap"><table class="table table-bordered table-striped dv-table tblDoanvien">
            <thead>
            <tr valign="middle" align="center" style="padding:5px;">
                <th width="40" class="text-center">TT</th>
                <th>Hoạt động(T/gia)<span style="color:blue; font-size:80%;">Click vào tên HĐ để xem thông tin</span></th>
                <th class="text-center">Học kỳ</th>
                <th class="text-center">Điểm tích luỹ</th>
                <th class="text-center">Kết thúc đăng ký</th>
                <th class="text-center">Đăng ký</th>
            </tr>
            </thead>
            <tbody>
            <tr>
                <td align="center">1</td><td><a data-toggle="modal" style="color: blue" data-target="#myModal_4343" href="#">Tuyên Truyền Ma túy học đường và ý thức trách nhiệm của sinh viên trong thời đại công nghệ số”. (250/250)</a></td><td align="center">1/2026 - 2027</td>
                <td align="center">2</td>
                <td align="center">04-12-2026</td><td align="center" class="textBlue">Đã đủ số lượng</td></tr>
            <tr>
                <td align="center">2</td><td><a data-toggle="modal" style="color: blue" data-target="#myModal_4345" href="#">test diem danh (1/1)</a></td><td align="center">1/2026 - 2027</td>
                <td align="center">0</td>
                <td align="center">02-12-2026</td><td align="center" class="textBlue">Đã đủ số lượng</td></tr>
            </tbody>
        </table></div>
    </form>
</div>
`;

/**
 * Đọc biến môi trường từ file .env cục bộ nếu tồn tại (không ghi đè env hệ thống/GitHub Secrets).
 */
function loadDotEnv() {
  if (!fs.existsSync(ENV_PATH)) return;
  const lines = fs.readFileSync(ENV_PATH, 'utf8').split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const eqIndex = line.indexOf('=');
    if (eqIndex <= 0) continue;
    const key = line.slice(0, eqIndex).trim();
    let value = line.slice(eqIndex + 1).trim();
    if (
      (value.startsWith('"') && value.endsWith('"')) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1);
    }
    if (process.env[key] === undefined || process.env[key] === '') {
      process.env[key] = value;
    }
  }
}

function decodeHtmlEntities(input) {
  const named = {
    '&amp;': '&',
    '&lt;': '<',
    '&gt;': '>',
    '&quot;': '"',
    '&#39;': "'",
    '&apos;': "'",
    '&nbsp;': ' ',
  };
  return input
    .replace(/&(amp|lt|gt|quot|apos|nbsp|#39);/gi, (m) => named[m.toLowerCase()] ?? m)
    .replace(/&#(\d+);/g, (_, dec) => String.fromCodePoint(Number.parseInt(dec, 10)))
    .replace(/&#x([0-9a-f]+);/gi, (_, hex) => String.fromCodePoint(Number.parseInt(hex, 16)));
}

function stripHtml(html) {
  return decodeHtmlEntities(html.replace(/<[^>]*>/g, ' '))
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Ẩn số lượng người đã tham gia dạng "(19/80)" ở cuối tên hoạt động.
 */
function stripParticipantCount(rawTitle) {
  return rawTitle.replace(/\s*\(\d+\s*\/\s*\d+\)\s*$/, '').trim();
}

function loadSeenState() {
  const defaultState = {
    last_checked: null,
    session_expired_notified_at: null,
    seen_ids: [],
    posts: {},
  };
  if (!fs.existsSync(SEEN_POSTS_PATH)) return defaultState;
  try {
    const parsed = JSON.parse(fs.readFileSync(SEEN_POSTS_PATH, 'utf8'));
    return {
      last_checked: parsed.last_checked ?? null,
      session_expired_notified_at: parsed.session_expired_notified_at ?? null,
      seen_ids: Array.isArray(parsed.seen_ids) ? parsed.seen_ids : [],
      posts: parsed.posts && typeof parsed.posts === 'object' ? parsed.posts : {},
    };
  } catch (err) {
    console.warn(`[WARN] Không thể đọc seen_posts.json, khởi tạo lại: ${err.message}`);
    return defaultState;
  }
}

function saveSeenState(state) {
  fs.writeFileSync(SEEN_POSTS_PATH, JSON.stringify(state, null, 2) + '\n', 'utf8');
}

function normalizeCookie(rawCookie) {
  if (!rawCookie) return '';
  let value = rawCookie.trim().replace(/^cookie:\s*/i, '');
  if (value && !value.includes('=')) {
    value = `PHPSESSID=${value}`;
  }
  return value;
}

/**
 * Đọc PHPSESSID từ file session.json (nếu có) và chuẩn hóa thành "PHPSESSID=<giá trị>".
 */
function loadSessionCookie(sessionPath = SESSION_PATH) {
  if (!fs.existsSync(sessionPath)) return '';
  try {
    const raw = fs.readFileSync(sessionPath, 'utf8').replace(/^\uFEFF/, '').trim();
    if (!raw) return '';

    const parsed = JSON.parse(raw);
    const rawSessionId =
      typeof parsed === 'string'
        ? parsed
        : parsed && typeof parsed === 'object'
          ? parsed.PHPSESSID ?? parsed.phpsessid ?? ''
          : '';

    if (typeof rawSessionId !== 'string') return '';
    const cleaned = rawSessionId
      .trim()
      .replace(/^cookie:\s*/i, '')
      .replace(/^phpsessid=/i, '')
      .split(';')[0]
      .trim();
    return cleaned ? `PHPSESSID=${cleaned}` : '';
  } catch (err) {
    console.warn(`[WARN] Không thể đọc session.json: ${err.message}`);
    return '';
  }
}

/**
 * Ưu tiên lấy cookie từ session.json; nếu chưa có hoặc trống thì fallback sang IUH_COOKIE.
 */
function resolveCookie(sessionPath = SESSION_PATH, env = process.env) {
  const sessionCookie = loadSessionCookie(sessionPath);
  if (sessionCookie) {
    return { cookie: sessionCookie, source: 'session.json' };
  }
  const envCookie = normalizeCookie(env.IUH_COOKIE);
  if (envCookie) {
    return { cookie: envCookie, source: 'IUH_COOKIE' };
  }
  return { cookie: '', source: null };
}

function removeStaleSessionFile(sessionPath = SESSION_PATH) {
  try {
    if (fs.existsSync(sessionPath)) {
      fs.unlinkSync(sessionPath);
      console.log('[INFO] Đã xóa session.json hết hạn để ưu tiên dùng IUH_COOKIE hợp lệ.');
    }
  } catch (err) {
    console.warn(`[WARN] Không thể xóa session.json cũ: ${err.message}`);
  }
}

function isLoginPage(finalUrl, html) {
  if (finalUrl && finalUrl.toLowerCase().includes('login.html')) {
    return true;
  }
  const hasTable = /tblDoanvien/i.test(html);
  const hasMetaLoginRedirect =
    /<meta[^>]*http-equiv\s*=\s*["']?refresh["']?[^>]*login\.html/i.test(html) ||
    /content\s*=\s*["'][^"']*url\s*=\s*login\.html/i.test(html);
  const hasLoginForm =
    /TRA CỨU ĐIỂM RÈN LUYỆN/i.test(html) ||
    /Nhập MSSV/i.test(html) ||
    /action="[^"]*login/i.test(html);
  return !hasTable && (hasMetaLoginRedirect || hasLoginForm);
}

/**
 * Trích xuất danh sách hoạt động từ #tab1 > table.tblDoanvien.
 * Cấu trúc cột đã xác minh trên trang:
 * 1: TT | 2: Hoạt động (<a> với data-target="#myModal_<id>") | 3: Học kỳ | 4: Điểm tích luỹ | 5: Kết thúc đăng ký | 6: Đăng ký
 */
function parseActivities(html) {
  const tab1TableMatch =
    html.match(/<div[^>]*id=["']tab1["'][\s\S]*?<table[^>]*\btblDoanvien\b[^>]*>([\s\S]*?)<\/table>/i) ||
    html.match(/<table[^>]*\btblDoanvien\b[^>]*>([\s\S]*?)<\/table>/i);

  if (!tab1TableMatch) {
    return null;
  }

  const tbodyMatch = tab1TableMatch[1].match(/<tbody[^>]*>([\s\S]*?)<\/tbody>/i);
  const rowsSource = tbodyMatch ? tbodyMatch[1] : tab1TableMatch[1];
  const rowMatches = [...rowsSource.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)];

  const activities = [];
  for (const rowMatch of rowMatches) {
    const cellMatches = [...rowMatch[1].matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/gi)];
    if (cellMatches.length < 6) continue;

    const stt = stripHtml(cellMatches[0][1]);
    const activityHtml = cellMatches[1][1];
    const anchorMatch = activityHtml.match(/<a\b([^>]*)>([\s\S]*?)<\/a>/i);

    const rawTitle = stripHtml(anchorMatch ? anchorMatch[2] : activityHtml);
    const title = stripParticipantCount(rawTitle);
    if (!title) continue;

    let id = '';
    let link = TARGET_URL;
    if (anchorMatch) {
      const attrs = anchorMatch[1];
      const modalMatch = attrs.match(/data-target=["']#?myModal_(\d+)["']/i);
      if (modalMatch) {
        id = modalMatch[1];
      }
      const hrefMatch = attrs.match(/href=["']([^"']+)["']/i);
      if (hrefMatch) {
        const rawHref = decodeHtmlEntities(hrefMatch[1].trim());
        if (rawHref && rawHref !== '#' && !rawHref.toLowerCase().startsWith('javascript:')) {
          try {
            link = new URL(rawHref, ORIGIN_URL).toString();
          } catch {
            link = TARGET_URL;
          }
        }
      }
    }

    if (!id) {
      id = crypto.createHash('sha1').update(title).digest('hex').slice(0, 10);
    }

    activities.push({
      id,
      stt,
      title,
      semester: stripHtml(cellMatches[2][1]),
      points: stripHtml(cellMatches[3][1]),
      deadline: stripHtml(cellMatches[4][1]),
      status: stripHtml(cellMatches[5][1]),
      link,
    });
  }

  return activities;
}

function buildActivityDiscordPayload(post, { isTest = false } = {}) {
  const prefix = isTest ? '[CHẠY THỬ] ' : '';
  return {
    content: `@everyone 📢 **${prefix}Có hoạt động điểm rèn luyện mới từ Đoàn Thanh niên IUH!**`,
    allowed_mentions: {
      parse: ['everyone'],
    },
    embeds: [
      {
        title: `🆕 ${post.title}`,
        url: post.link,
        color: 0xe63946, // Đỏ nổi bật
        description: `[👉 Bấm vào đây để mở trang hoạt động Đoàn viên IUH](${post.link})`,
        fields: [
          {
            name: '📅 Kết thúc đăng ký',
            value: post.deadline || 'Chưa cập nhật',
            inline: true,
          },
          {
            name: '⭐ Điểm tích luỹ',
            value: post.points ? `${post.points} điểm` : 'Chưa rõ',
            inline: true,
          },
          {
            name: '🎓 Học kỳ',
            value: post.semester || 'Chưa rõ',
            inline: true,
          },
          {
            name: '📌 Trạng thái',
            value: post.status || 'Mới đăng',
            inline: true,
          },
          {
            name: '🆔 Mã hoạt động',
            value: `\`#${post.id}\``,
            inline: true,
          },
        ],
        footer: {
          text: isTest
            ? 'Đoàn Thanh niên IUH • Tin nhắn kiểm thử hệ thống'
            : 'Đoàn Thanh niên IUH • Bot theo dõi tự động',
        },
        timestamp: new Date().toISOString(),
      },
    ],
  };
}

function buildSessionExpiredPayload(reason) {
  return {
    content: '⚠️ **Cảnh báo phiên đăng nhập IUH đã hết hạn!**',
    embeds: [
      {
        title: '🔐 Cần cập nhật lại Cookie đăng nhập (IUH_COOKIE)',
        url: 'https://doantn.iuh.edu.vn/login.html',
        color: 0xf59e0b,
        description:
          'Bot không thể lấy danh sách hoạt động vì trang web yêu cầu đăng nhập lại (có CAPTCHA). Vui lòng đăng nhập trình duyệt và cập nhật biến `IUH_COOKIE` trong `.env` hoặc GitHub Secrets.',
        fields: [
          {
            name: 'Chi tiết',
            value: reason,
            inline: false,
          },
        ],
        footer: {
          text: 'Đoàn Thanh niên IUH • Cảnh báo tự động (nhắc lại tối đa mỗi 6 giờ)',
        },
        timestamp: new Date().toISOString(),
      },
    ],
  };
}

async function sendDiscordPayload(webhookUrl, payload, attempt = 0) {
  const response = await fetch(webhookUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
  });

  if (response.status === 429 && attempt < 5) {
    const rateData = await response.json().catch(() => ({}));
    const waitMs = Math.min(Math.ceil((rateData.retry_after ?? 2) * 1000), 15000);
    await new Promise((resolve) => setTimeout(resolve, waitMs));
    return sendDiscordPayload(webhookUrl, payload, attempt + 1);
  }

  if (!response.ok) {
    const errText = await response.text().catch(() => '');
    throw new Error(`Discord Webhook trả về HTTP ${response.status}: ${errText}`);
  }
}

async function fetchTargetHtml(cookie, maxAttempts = 2) {
  const headers = {
    'User-Agent':
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7',
    Referer: `${ORIGIN_URL}/login.html`,
  };
  if (cookie) {
    headers.Cookie = cookie;
  }

  let lastErr;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      const response = await fetch(TARGET_URL, {
        method: 'GET',
        headers,
        redirect: 'follow',
        signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
      });

      if (response.status >= 500 && attempt < maxAttempts) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
        continue;
      }

      const html = await response.text();
      return {
        status: response.status,
        finalUrl: response.url,
        html,
      };
    } catch (err) {
      lastErr = err;
      if (attempt < maxAttempts) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    }
  }

  throw lastErr;
}

async function main() {
  loadDotEnv();

  const args = new Set(process.argv.slice(2));
  const isTestMode = args.has('--test');
  const isDryRun = args.has('--dry-run');
  const skipExpireAlert = args.has('--skip-expire-alert');
  const webhookUrl = process.env.DISCORD_WEBHOOK_URL?.trim();
  const alertWebhookUrl = process.env.ALERT_WEBHOOK_URL?.trim() || '';
  let { cookie, source: cookieSource } = resolveCookie();

  if (!isDryRun && !webhookUrl) {
    console.error('[ERROR] Thiếu DISCORD_WEBHOOK_URL trong biến môi trường hoặc file .env.');
    process.exit(1);
  }

  if (isTestMode) {
    console.log('[TEST] Đang phân tích dữ liệu mẫu từ DOM thực tế của trang IUH...');
    const samplePosts = parseActivities(SAMPLE_HTML);
    if (!samplePosts || samplePosts.length === 0) {
      console.error('[TEST] Không phân tích được hoạt động nào từ dữ liệu mẫu.');
      process.exit(1);
    }

    const latestPost = samplePosts[0];
    console.log('[TEST] Bài mới nhất phân tích được:', JSON.stringify(latestPost, null, 2));

    const payload = buildActivityDiscordPayload(latestPost, { isTest: true });
    if (isDryRun) {
      console.log('[DRY-RUN] Payload Discord:', JSON.stringify(payload, null, 2));
      return;
    }

    await sendDiscordPayload(webhookUrl, payload);
    console.log('[TEST] Đã gửi thành công 1 bài mới nhất về Discord Webhook!');
    return;
  }

  const state = loadSeenState();
  const nowIso = new Date().toISOString();

  if (!cookie) {
    console.warn(
      '[WARN] Chưa cấu hình PHPSESSID trong session.json hoặc biến IUH_COOKIE. Không thể truy cập trang sau đăng nhập.'
    );
  } else {
    console.log(`[INFO] Đang sử dụng cookie từ ${cookieSource}.`);
  }

  console.log(`[INFO] Đang kiểm tra trang: ${TARGET_URL}`);
  let { status, finalUrl, html } = await fetchTargetHtml(cookie);
  console.log(`[INFO] HTTP ${status} | URL cuối: ${finalUrl}`);

  let usedEnvFallback = false;
  if (isLoginPage(finalUrl, html) && cookieSource === 'session.json') {
    const envCookie = normalizeCookie(process.env.IUH_COOKIE);
    if (envCookie && envCookie !== cookie) {
      console.warn('[WARN] Cookie từ session.json đã hết hạn, thử fallback sang IUH_COOKIE...');
      const fallbackRes = await fetchTargetHtml(envCookie);
      status = fallbackRes.status;
      finalUrl = fallbackRes.finalUrl;
      html = fallbackRes.html;
      cookie = envCookie;
      cookieSource = 'IUH_COOKIE';
      usedEnvFallback = true;
      console.log(`[INFO] Fallback IUH_COOKIE -> HTTP ${status} | URL cuối: ${finalUrl}`);
    }
  }

  if (isLoginPage(finalUrl, html)) {
    const reason = !cookie
      ? 'Không tìm thấy PHPSESSID trong session.json và biến IUH_COOKIE đang trống.'
      : `Trang chuyển hướng về ${finalUrl} (cookie từ ${cookieSource} đã hết hạn hoặc không hợp lệ).`;
    console.error(`[AUTH] ${reason}`);

    if (skipExpireAlert) {
      console.log('[AUTH] Phiên hết hạn/chưa có cookie -> chuyển sang bước đăng nhập dự phòng.');
      process.exit(SESSION_EXPIRED_EXIT_CODE);
    }

    const lastAlertTs = state.session_expired_notified_at
      ? Date.parse(state.session_expired_notified_at)
      : 0;
    const shouldNotify = !lastAlertTs || Date.now() - lastAlertTs >= SESSION_ALERT_COOLDOWN_MS;

    if (shouldNotify && !isDryRun) {
      if (!alertWebhookUrl) {
        console.warn(
          '[AUTH] Chưa cấu hình ALERT_WEBHOOK_URL nên bỏ qua gửi cảnh báo Discord để tránh gửi nhầm vào kênh thông báo ĐRL chính.'
        );
      } else {
        await sendDiscordPayload(alertWebhookUrl, buildSessionExpiredPayload(reason));
        state.last_checked = nowIso;
        state.session_expired_notified_at = nowIso;
        saveSeenState(state);
        console.log('[AUTH] Đã gửi cảnh báo hết hạn phiên đăng nhập tới kênh riêng (ALERT_WEBHOOK_URL).');
      }
    }
    return;
  }

  if (usedEnvFallback && !isDryRun) {
    removeStaleSessionFile();
  }

  const posts = parseActivities(html);
  if (posts === null) {
    throw new Error('Không tìm thấy bảng hoạt động (table.tblDoanvien) trong HTML trả về.');
  }

  const hadSessionAlert = Boolean(state.session_expired_notified_at);
  state.session_expired_notified_at = null;
  state.last_checked = nowIso;

  const seenSet = new Set(state.seen_ids);
  const newPosts = posts.filter((post) => !seenSet.has(post.id));
  console.log(`[INFO] Tổng hoạt động trên trang: ${posts.length} | Bài mới chưa gửi: ${newPosts.length}`);

  // Gửi theo thứ tự từ cũ đến mới để bài mới nhất nằm ở cuối kênh chat
  for (const post of [...newPosts].reverse()) {
    const payload = buildActivityDiscordPayload(post);
    if (isDryRun) {
      console.log(`[DRY-RUN] Sẽ gửi bài #${post.id}: ${post.title}`);
    } else {
      await sendDiscordPayload(webhookUrl, payload);
      console.log(`[SENT] Đã gửi bài #${post.id}: ${post.title}`);
      await new Promise((resolve) => setTimeout(resolve, 800));
    }

    seenSet.add(post.id);
    state.seen_ids.push(post.id);
    state.posts[post.id] = {
      title: post.title,
      semester: post.semester,
      points: post.points,
      deadline: post.deadline,
      status: post.status,
      link: post.link,
      first_seen_at: nowIso,
    };
  }

  // Chỉ ghi lại seen_posts.json khi có bài mới hoặc trạng thái cảnh báo phiên thay đổi,
  // tránh tạo commit thừa trên GitHub Actions mỗi 5 phút khi không có tin mới.
  if (!isDryRun && (newPosts.length > 0 || hadSessionAlert)) {
    saveSeenState(state);
    console.log('[INFO] Đã cập nhật file seen_posts.json.');
  } else if (!isDryRun) {
    console.log('[INFO] Không có bài mới, giữ nguyên seen_posts.json.');
  }
}

if (require.main === module) {
  main().catch((err) => {
    console.error('[FATAL]', err);
    process.exit(1);
  });
}

module.exports = {
  SESSION_PATH,
  SESSION_EXPIRED_EXIT_CODE,
  loadSessionCookie,
  normalizeCookie,
  resolveCookie,
  stripParticipantCount,
  parseActivities,
  buildActivityDiscordPayload,
  buildSessionExpiredPayload,
};
