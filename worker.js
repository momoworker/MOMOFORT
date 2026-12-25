// MOMOFORT Cloudflare Worker — 행망 우회 구글 드라이브 동기화 프록시 (/api/sync) + 정적 자산 서빙
// [v75.0 보안 패치] 하드코딩된 GAS URL 제거 — Cloudflare Worker Secret(GAS_SYNC_URL) 전용
// [v80.61] 미국 전종목(/api/stock, /api/quotes, /api/krx-search?market=US) 실시간 조회·시세·검색 지원

const SEC_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "SAMEORIGIN",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
};

const HTML_CSP = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.tailwindcss.com https://cdn.jsdelivr.net https://s3.tradingview.com https://static.cloudflareinsights.com",
  "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com",
  "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com",
  "img-src 'self' data: blob: https:",
  "connect-src 'self' https://momofort.com https://www.momofort.com https://kiwoom-relay.momofort.com wss://kiwoom-relay.momofort.com https://script.google.com https://script.googleusercontent.com https://cdn.jsdelivr.net https://query1.finance.yahoo.com https://cloudflareinsights.com https://production.dataviz.cnn.io",
  "frame-src 'self' https://s.tradingview.com https://s3.tradingview.com https://www.tradingview.com https://kr.tradingview.com https://www.tradingview-widget.com",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'self'",
].join("; ");

const ALLOWED_ORIGINS = new Set([
  "https://momofort.com",
  "https://www.momofort.com",
]);

function buildCorsHeaders(origin) {
  const isLocal = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(origin || "");
  const allowOrigin = (ALLOWED_ORIGINS.has(origin) || isLocal) ? origin : "https://momofort.com";
  return {
    ...SEC_HEADERS,
    "Access-Control-Allow-Origin": allowOrigin,
    "Vary": "Origin",
    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Sync-Pin, X-Admin-Pin, X-Manage-Pin",
  };
}


// [v80.35] 공통 보안 유틸리티: 상수시간 비교 · PIN 정책 점검 · IP 실패 잠금 · 전역 지연(DoS 방어) · 공개 API 속도 제한
function timingSafeEq(a, b) {
  const sa = String(a || ""), sb = String(b || "");
  const maxLen = Math.max(sa.length, sb.length);
  let diff = sa.length ^ sb.length;
  for (let i = 0; i < maxLen; i++) {
    diff |= (sa.charCodeAt(i) || 0) ^ (sb.charCodeAt(i) || 0);
  }
  return diff === 0;
}

function getClientIp(request) {
  return (request.headers.get("CF-Connecting-IP") || request.headers.get("X-Forwarded-For") || "unknown")
    .split(",")[0].trim().slice(0, 64);
}

function isOwnerAllowlistedIp(env, clientIp) {
  const raw = (env && env.OWNER_IP_ALLOWLIST) ? String(env.OWNER_IP_ALLOWLIST).trim() : "";
  if (!raw || !clientIp) return false;
  return raw.split(",").map(s => s.trim()).filter(Boolean).includes(clientIp);
}

function checkPinStrengthWarning(pin) {
  const s = String(pin || "").trim();
  if (!s) return "";
  if (s.length < 8) return "설정된 PIN이 8자 미만입니다. 8자 이상 영문·숫자 혼합을 권장합니다.";
  if (/^\d+$/.test(s)) return "설정된 PIN이 숫자로만 구성되어 있습니다. 문자 혼합을 권장합니다.";
  return "";
}

// KV는 최종 일관성(eventual consistency)이므로 초당 동시 요청 시 실패 카운터 경합 가능성이 있습니다.
// 엄격한 원자적 카운터가 필요하면 추후 Durable Objects 또는 Cloudflare Rate Limiting 규칙으로 승격하세요.
async function verifyScopedPinWithLockout(env, request, scope, expectedPin, inputPin) {
  const kvStore = env && env.GUESTBOOK_KV ? env.GUESTBOOK_KV : null;
  const clientIp = getClientIp(request);
  const ownerSafe = isOwnerAllowlistedIp(env, clientIp);
  const ipFailKey = `pin_fail:${scope}:${clientIp}`;
  const globalFailKey = `pin_fail_global:${scope}`;
  const nowMs = Date.now();
  const MAX_IP_FAILS = 5;
  const LOCK_MS = 30 * 60 * 1000;
  const policyWarn = checkPinStrengthWarning(expectedPin);

  let hadIpFail = false;
  if (kvStore) {
    try {
      const [ipRec, glRec] = await Promise.all([
        kvStore.get(ipFailKey, "json"),
        kvStore.get(globalFailKey, "json")
      ]);
      hadIpFail = Boolean(ipRec && ((ipRec.count || 0) > 0 || ipRec.lockedUntil));
      if (ipRec && ipRec.lockedUntil && nowMs < ipRec.lockedUntil) {
        const remMin = Math.max(1, Math.ceil((ipRec.lockedUntil - nowMs) / 60000));
        return { ok: false, status: 429, error: `보안 잠금: PIN ${MAX_IP_FAILS}회 이상 오입력으로 약 ${remMin}분간 차단되었습니다.`, policyWarn };
      }
      // [v80.35] 전역 실패 누적 시 DoS 악용 방지를 위해 차단이 아닌 점진적 지연 적용 (소유자 허용 IP는 면제)
      if (!ownerSafe && glRec && (glRec.count || 0) >= 20 && glRec.lastFail && (nowMs - glRec.lastFail) < 900000) {
        const delayMs = Math.min(3000, 1000 + ((glRec.count - 20) * 150));
        await new Promise(r => setTimeout(r, delayMs));
      }
    } catch (_e) {}
  }

  if (!expectedPin || !inputPin || !timingSafeEq(inputPin, expectedPin)) {
    let remMsg = "";
    if (kvStore) {
      try {
        const prevIp = (await kvStore.get(ipFailKey, "json")) || { count: 0 };
        const nextCnt = (prevIp.lastFail && (nowMs - prevIp.lastFail) > LOCK_MS) ? 1 : ((prevIp.count || 0) + 1);
        const nextLockedUntil = nextCnt >= MAX_IP_FAILS ? (nowMs + LOCK_MS) : 0;
        await kvStore.put(ipFailKey, JSON.stringify({ count: nextCnt, lastFail: nowMs, lockedUntil: nextLockedUntil }), { expirationTtl: 3600 });

        const prevGl = (await kvStore.get(globalFailKey, "json")) || { count: 0 };
        const glCnt = (prevGl.lastFail && (nowMs - prevGl.lastFail) > 3600000) ? 1 : ((prevGl.count || 0) + 1);
        await kvStore.put(globalFailKey, JSON.stringify({ count: glCnt, lastFail: nowMs }), { expirationTtl: 3600 });

        if (nextLockedUntil) {
          return { ok: false, status: 429, error: `보안 잠금: PIN ${MAX_IP_FAILS}회 연속 오입력으로 30분간 차단되었습니다.`, policyWarn };
        }
        remMsg = ` (남은 시도: ${Math.max(0, MAX_IP_FAILS - nextCnt)}회)`;
      } catch (_e) {}
    }
    return { ok: false, status: 401, error: `PIN이 일치하지 않습니다.${remMsg}`, policyWarn };
  }

  if (kvStore && hadIpFail) {
    try { await kvStore.delete(ipFailKey); } catch (_e) {}
  }
  return { ok: true, status: 200, policyWarn };
}

// [v80.35] 공개 API IP당 분당 요청 속도 제한 (Isolate 메모리 슬라이딩 윈도우 · 429 반환)
if (!globalThis.__mfRateWin) globalThis.__mfRateWin = new Map();
// [v81.81] 외부 호출 공통 타임아웃 래퍼 (기본 8초, 기존 signal 유지)
function fetchWithTimeout(resource, options = {}, timeoutMs = 8000) {
  const opts = options ? { ...options } : {};
  if (!opts.signal && typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    opts.signal = AbortSignal.timeout(timeoutMs);
  }
  return fetch(resource, opts);
}

// [v81.81] 키움 주문 중복 요청 방지 (10초 이내 동일 주문 거절 · 메모리+KV 병행)
if (!globalThis.__mfOrderDedup) globalThis.__mfOrderDedup = new Map();
async function checkKiwoomOrderDedup(env, dedupKey) {
  const nowMs = Date.now();
  const WINDOW_MS = 10000;
  const memTs = globalThis.__mfOrderDedup.get(dedupKey) || 0;
  if (memTs && (nowMs - memTs) < WINDOW_MS) return true;
  const kvStore = env && env.GUESTBOOK_KV ? env.GUESTBOOK_KV : null;
  if (kvStore) {
    try {
      const prev = await kvStore.get(dedupKey);
      if (prev && (nowMs - Number(prev)) < WINDOW_MS) return true;
    } catch (_e) {}
  }
  globalThis.__mfOrderDedup.set(dedupKey, nowMs);
  if (globalThis.__mfOrderDedup.size > 200) globalThis.__mfOrderDedup.clear();
  if (kvStore) {
    try { await kvStore.put(dedupKey, String(nowMs), { expirationTtl: 60 }); } catch (_e) {}
  }
  return false;
}

async function clearKiwoomOrderDedup(env, dedupKey) {
  if (!dedupKey) return;
  try { globalThis.__mfOrderDedup && globalThis.__mfOrderDedup.delete(dedupKey); } catch (_e) {}
  const kvStore = env && env.GUESTBOOK_KV ? env.GUESTBOOK_KV : null;
  if (kvStore) {
    try { await kvStore.delete(dedupKey); } catch (_e) {}
  }
}

async function sha256Hex16(text) {
  const data = new TextEncoder().encode(String(text || ""));
  const hashBuf = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(hashBuf))
    .map(b => b.toString(16).padStart(2, "0"))
    .join("")
    .slice(0, 16);
}

// [v81.85] 시장가 주문(trdeTp "03") 금액 상한 검증용 현재가 조회 (실패 시 0 반환 -> 주문 거절)
async function fetchLivePriceForOrder(ticker, relayUrl, relaySecret) {
  const tk = String(ticker || "").trim().toUpperCase();
  if (!/^[0-9A-Z]{6}$/.test(tk)) return 0;
  // 1순위: 오라클 키움 중계 서버 시세 API
  if (relayUrl && relaySecret) {
    try {
      const r = await fetchWithTimeout(`${relayUrl}/quote?ticker=${encodeURIComponent(tk)}`, {
        headers: { "X-Relay-Secret": relaySecret },
        signal: AbortSignal.timeout(4000)
      });
      if (r.ok) {
        const j = await r.json().catch(() => null);
        const px = Number((j && (j.price || j.curPrice || j.currentPrice || (j.data && j.data.price))) || 0);
        if (Number.isFinite(px) && px > 0) return Math.round(px);
      }
    } catch (_e) {}
  }
  // 2순위: 네이버 금융 실시간 시세 API 폴백
  try {
    const nr = await fetchWithTimeout(`https://polling.finance.naver.com/api/realtime/domestic/stock/${encodeURIComponent(tk)}`, {
      headers: { "User-Agent": "Mozilla/5.0" },
      signal: AbortSignal.timeout(4000)
    });
    if (nr.ok) {
      const nj = await nr.json().catch(() => null);
      const item = nj && Array.isArray(nj.datas) && nj.datas[0] ? nj.datas[0] : null;
      const rawPx = item ? String(item.closePriceRaw || item.closePrice || "").replace(/[^0-9]/g, "") : "";
      const px = Number(rawPx || 0);
      if (Number.isFinite(px) && px > 0) return Math.round(px);
    }
  } catch (_e) {}
  return 0;
}

// [v81.85] 주의: 아래 ATR 이탈 규칙 상수는 update_data.py 및 update_us_data.py와 반드시 동일한 이름·값을 유지해야 함 (한쪽만 변경 시 판정 불일치 발생)
const ATR_STOP_BUFFER_PCT = 0.005;       // 정규장 종가 방어선 하향 버퍼 0.5% (close < tstop * 0.995)
const ATR_STOP_CONFIRM_DAYS = 2;         // 정규장 종가 기준 2거래일 연속 하향 시 이탈 확정
const ATR_HARD_STOP_MULT = 3.5;          // 3.5×ATR 급락 백스톱 (장중/1일 즉시 이탈)

// [v81.85] 자동감시·텔레그램 알림 ATR 이탈 판정 (update_data.py와 100% 동일 규칙)
// - 장중 가격만으로는 절대 '이탈 확정' 발송 금지(경계만 허용), 3.5×ATR 급락 백스톱만 장중 즉시 이탈 허용
function evaluateAtrStopAlert({ curPrice = 0, stopPrice = 0, hardStopPrice = 0, breachDays = 0, isIntraday = true } = {}) {
  const cur = Number(curPrice) || 0;
  const stop = Number(stopPrice) || 0;
  const hard = Number(hardStopPrice) || 0;
  const days = Math.max(0, Math.floor(Number(breachDays) || 0));
  const bufStop = stop > 0 ? stop * (1 - ATR_STOP_BUFFER_PCT) : 0;

  if (cur <= 0) {
    return { status: "OK", level: "OK", confirmExit: false, allowIntradayAlert: false, bufStop, label: "시세 대기" };
  }
  // 1) 예외: 3.5×ATR 급락 백스톱 — 장중/1일 즉시 이탈 확정
  if (hard > 0 && cur <= hard) {
    return {
      status: "HARD_EXIT",
      level: "EXIT",
      confirmExit: true,
      allowIntradayAlert: true,
      bufStop,
      label: `🚨 급락 백스톱(3.5×ATR ${Math.round(hard).toLocaleString()}원) 즉시 이탈 확정`
    };
  }
  // 2) 정규장 종가 기준 2거래일 연속 -0.5% 버퍼 하향 — 이탈 확정
  if (!isIntraday && days >= ATR_STOP_CONFIRM_DAYS) {
    return {
      status: "CONFIRMED_EXIT",
      level: "EXIT",
      confirmExit: true,
      allowIntradayAlert: false,
      bufStop,
      label: `🔴 ATR 방어선(-0.5% 버퍼 ${Math.round(bufStop).toLocaleString()}원) ${days}거래일 연속 종가 이탈 확정`
    };
  }
  // 3) 장중 하향 — 경계 알림만 (이탈 확정 금지)
  if (isIntraday && bufStop > 0 && cur < bufStop) {
    return {
      status: "INTRADAY_WARN",
      level: "WARN",
      confirmExit: false,
      allowIntradayAlert: true,
      bufStop,
      label: `🟡 장중 ATR 방어선(-0.5% 버퍼) 일시 하향 · 경계(종가 확정 대기)`
    };
  }
  // 4) 정규장 종가 1일차 하향 — 경계
  if (!isIntraday && (days === 1 || (bufStop > 0 && cur < bufStop))) {
    return {
      status: "DAY1_WARN",
      level: "WARN",
      confirmExit: false,
      allowIntradayAlert: false,
      bufStop,
      label: `🟡 ATR 방어선(-0.5% 버퍼) 1/2일차 경계 · 2거래일 연속 시 이탈 확정`
    };
  }
  return { status: "OK", level: "OK", confirmExit: false, allowIntradayAlert: false, bufStop, label: "정상 보유" };
}

function checkPublicApiRateLimit(request, pathname, limitPerMin = 60) {
  const ip = getClientIp(request);
  const now = Date.now();
  const winMs = 60 * 1000;
  const bucketKey = `${ip}:${pathname.split("/").slice(0, 3).join("/")}`;
  let rec = globalThis.__mfRateWin.get(bucketKey);
  if (!rec || (now - rec.start) >= winMs) {
    rec = { start: now, count: 1 };
  } else {
    rec.count += 1;
  }
  globalThis.__mfRateWin.set(bucketKey, rec);
  if (globalThis.__mfRateWin.size > 2000) {
    for (const [k, v] of globalThis.__mfRateWin.entries()) {
      if ((now - v.start) >= winMs) globalThis.__mfRateWin.delete(k);
    }
  }
  return { allowed: rec.count <= limitPerMin, remaining: Math.max(0, limitPerMin - rec.count), count: rec.count };
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const CORS_HEADERS = buildCorsHeaders(request.headers.get("Origin") || "");

    // [v80.35] 공개 API 남용 방지 속도 제한 (IP당 분당 60회, 초과 시 429)
    const PUBLIC_RATE_LIMITED = new Set([
      "/api/quotes", "/api/stock", "/api/stock-news", "/api/supply", "/api/derivatives",
      "/api/etf", "/api/krx-search", "/api/intraday", "/api/daily", "/api/peers",
      "/api/etf-reverse", "/api/nw-quotes", "/api/nw-daily", "/api/macro/ai-hw", "/api/market-bottom", "/api/cnn-fg"
    ]);
    if (request.method !== "OPTIONS" && PUBLIC_RATE_LIMITED.has(url.pathname)) {
      const rl = checkPublicApiRateLimit(request, url.pathname, 60);
      if (!rl.allowed) {
        return new Response(JSON.stringify({ ok: false, error: "요청이 너무 많습니다. 1분 후 다시 시도해 주세요." }), {
          status: 429,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Retry-After": "60", "Cache-Control": "no-store" }
        });
      }
    }

    // [v79.0] 검색엔진 크롤링 표준 파일 (/robots.txt, /sitemap.xml)
    if (url.pathname === "/robots.txt") {
      const robotsTxt = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /api/",
        "",
        "Sitemap: https://momofort.com/sitemap.xml",
        "",
      ].join("\n");
      return new Response(robotsTxt, {
        status: 200,
        headers: {
          ...SEC_HEADERS,
          "Content-Type": "text/plain; charset=utf-8",
          "Cache-Control": "public, max-age=86400",
        },
      });
    }

    if (url.pathname === "/sitemap.xml") {
      const todayIso = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
      const routes = [
        { path: "/", priority: "1.0", freq: "daily" },
        { path: "/calendar", priority: "0.8", freq: "daily" },
        { path: "/etf", priority: "0.8", freq: "daily" },
        { path: "/derivatives", priority: "0.8", freq: "daily" },
        { path: "/thermometer", priority: "0.8", freq: "daily" },
        { path: "/industry", priority: "0.8", freq: "daily" },
        { path: "/export", priority: "0.7", freq: "weekly" },
        { path: "/macro", priority: "0.9", freq: "daily" },
        { path: "/blog", priority: "0.7", freq: "weekly" },
        { path: "/study", priority: "0.8", freq: "weekly" },
        { path: "/journal", priority: "0.7", freq: "daily" },
        { path: "/portfolio", priority: "0.7", freq: "daily" },
      ];
      const xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        ...routes.map(r => `  <url><loc>https://momofort.com${r.path}</loc><lastmod>${todayIso}</lastmod><changefreq>${r.freq}</changefreq><priority>${r.priority}</priority></url>`),
        "</urlset>",
      ].join("\n");
      return new Response(xml, {
        status: 200,
        headers: {
          ...SEC_HEADERS,
          "Content-Type": "application/xml; charset=utf-8",
          "Cache-Control": "public, max-age=3600",
        },
      });
    }

    // =========================================================================
    // [v71.11] 키움 REST API 예약매수 중계 프록시 (/api/kiwoom/status, /api/kiwoom/reserve-buy)
    // - 관리자 PIN(ADMIN_PIN) 검증 후 오라클 고정 IP 중계 서버(KIWOOM_RELAY_URL)로 전달
    // =========================================================================
    // =========================================================================
    // [v72.1] 2트랙 수급 실시간 API (/api/derivatives, /api/supply)
    // - Track 1: 네이버 증권 현행 공개 JSON API (stock.naver.com) 국내 현물 코스피·코스닥 시간별 수급
    // - Track 2: 오라클 KIS 중계 서버(env.DERIV_RELAY_URL) 연동 시 파생 5종(콜·풋·지수선물·주식선물·미니선물) 병합
    // =========================================================================

    // =========================================================================
    // [v73.3] 종목별 최신 뉴스 1~3줄 (/api/stock-news?code=...&market=KR|US)
    // =========================================================================
    if (url.pathname === "/api/stock-news") {
      if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS_HEADERS });
      const code = String(url.searchParams.get("code") || "").trim().toUpperCase();
      const market = String(url.searchParams.get("market") || "KR").trim().toUpperCase();
      const stockName = String(url.searchParams.get("name") || "").trim();
      if (!code) {
        return new Response(JSON.stringify({ ok: false, items: [] }), {
          status: 400, headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
        });
      }
      const kstNow = new Date(Date.now() + 9 * 3600 * 1000);
      const todayYmd = `${kstNow.getUTCFullYear()}${String(kstNow.getUTCMonth() + 1).padStart(2, "0")}${String(kstNow.getUTCDate()).padStart(2, "0")}`;
      const stripHtml = (s) => String(s || "").replace(/<[^>]*>/g, "").replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&#39;/g, "'").trim();

      try {
        let items = [];
        if (market === "US" || !/^(?=[0-9A-Z]{6}$)(?=.*\d)[0-9A-Z]{6}$/.test(code)) {
          const rssUrl = `https://feeds.finance.yahoo.com/rss/2.0/headline?s=${encodeURIComponent(code)}&region=US&lang=en-US`;
          const r = await fetchWithTimeout(rssUrl, {
            headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" },
            signal: AbortSignal.timeout(5500)
          });
          if (r.ok) {
            const xml = await r.text();
            const blocks = xml.match(/<item>([\s\S]*?)<\/item>/g) || [];
            for (const b of blocks.slice(0, 3)) {
              const tM = b.match(/<title>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?<\/title>/);
              const lM = b.match(/<link>([\s\S]*?)<\/link>/);
              const dM = b.match(/<pubDate>([\s\S]*?)<\/pubDate>/);
              const title = stripHtml(tM ? tM[1] : "");
              const link = stripHtml(lM ? lM[1] : "");
              if (!title) continue;
              let dateStr = "";
              let isToday = false;
              if (dM && dM[1]) {
                const dt = new Date(dM[1].trim());
                if (!Number.isNaN(dt.getTime())) {
                  const kd = new Date(dt.getTime() + 9 * 3600 * 1000);
                  const ymd = `${kd.getUTCFullYear()}${String(kd.getUTCMonth() + 1).padStart(2, "0")}${String(kd.getUTCDate()).padStart(2, "0")}`;
                  isToday = (ymd === todayYmd);
                  dateStr = `${String(kd.getUTCMonth() + 1).padStart(2, "0")}/${String(kd.getUTCDate()).padStart(2, "0")} ${String(kd.getUTCHours()).padStart(2, "0")}:${String(kd.getUTCMinutes()).padStart(2, "0")}`;
                }
              }
              items.push({ title, office: "Yahoo Finance", date: dateStr, url: link, isToday });
            }
          }
        } else {
          const naverUrl = `https://m.stock.naver.com/api/news/stock/${encodeURIComponent(code)}?pageSize=4`;
          const r = await fetchWithTimeout(naverUrl, {
            headers: {
              "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
              "Referer": `https://m.stock.naver.com/domestic/stock/${code}/news`,
              "Accept": "application/json"
            },
            signal: AbortSignal.timeout(5500)
          });
          if (r.ok) {
            const j = await r.json();
            const groups = Array.isArray(j) ? j : (Array.isArray(j && j.items) ? [{ items: j.items }] : []);
            const flat = [];
            for (const g of groups) {
              if (Array.isArray(g && g.items)) flat.push(...g.items);
              else if (g && g.title) flat.push(g);
            }
            for (const it of flat.slice(0, 3)) {
              const title = stripHtml(it.title || it.tit || "");
              if (!title) continue;
              const dtRaw = String(it.datetime || it.dt || "").replace(/[^0-9]/g, "");
              const isToday = dtRaw.startsWith(todayYmd);
              const dateStr = dtRaw.length >= 12
                ? `${dtRaw.slice(4, 6)}/${dtRaw.slice(6, 8)} ${dtRaw.slice(8, 10)}:${dtRaw.slice(10, 12)}`
                : (dtRaw.length >= 8 ? `${dtRaw.slice(4, 6)}/${dtRaw.slice(6, 8)}` : "");
              const oid = it.officeId || it.oid || "";
              const aid = it.articleId || it.aid || "";
              const link = (oid && aid)
                ? `https://n.news.naver.com/mnews/article/${oid}/${aid}`
                : (it.link || `https://m.stock.naver.com/domestic/stock/${code}/news`);
              items.push({ title, office: stripHtml(it.officeName || it.ohnm || "뉴스"), date: dateStr, url: link, isToday });
            }
          }
          // [v73.20] 네이버 모바일 뉴스 미응답/빈 배열 시 Google News RSS 자동 폴백
          if (!items.length) {
            const qTerm = stockName ? `"${stockName}" 주식` : `${code} 주식`;
            const gRssUrl = `https://news.google.com/rss/search?q=${encodeURIComponent(qTerm)}&hl=ko&gl=KR&ceid=KR:ko`;
            const gr = await fetchWithTimeout(gRssUrl, {
              headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" },
              signal: AbortSignal.timeout(5500)
            }).catch(() => null);
            if (gr && gr.ok) {
              const xml = await gr.text();
              const blocks = xml.match(/<item>([\s\S]*?)<\/item>/g) || [];
              for (const b of blocks.slice(0, 3)) {
                const tM = b.match(/<title>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?<\/title>/);
                const lM = b.match(/<link>([\s\S]*?)<\/link>/);
                const dM = b.match(/<pubDate>([\s\S]*?)<\/pubDate>/);
                const sM = b.match(/<source[^>]*>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?<\/source>/);
                let title = stripHtml(tM ? tM[1] : "");
                const office = stripHtml(sM ? sM[1] : "뉴스");
                if (office && title.endsWith(` - ${office}`)) title = title.slice(0, -(office.length + 3)).trim();
                const link = stripHtml(lM ? lM[1] : "");
                if (!title) continue;
                let dateStr = "";
                let isToday = false;
                if (dM && dM[1]) {
                  const dt = new Date(dM[1].trim());
                  if (!Number.isNaN(dt.getTime())) {
                    const kd = new Date(dt.getTime() + 9 * 3600 * 1000);
                    const ymd = `${kd.getUTCFullYear()}${String(kd.getUTCMonth() + 1).padStart(2, "0")}${String(kd.getUTCDate()).padStart(2, "0")}`;
                    isToday = (ymd === todayYmd);
                    dateStr = `${String(kd.getUTCMonth() + 1).padStart(2, "0")}/${String(kd.getUTCDate()).padStart(2, "0")} ${String(kd.getUTCHours()).padStart(2, "0")}:${String(kd.getUTCMinutes()).padStart(2, "0")}`;
                  }
                }
                items.push({ title, office, date: dateStr, url: link || `https://m.stock.naver.com/domestic/stock/${code}/news`, isToday });
              }
            }
          }
        }
        return new Response(JSON.stringify({ ok: true, code, market, items }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "public, max-age=300" }
        });
      } catch (e) {
        return new Response(JSON.stringify({ ok: false, items: [], error: String(e && e.message ? e.message : e) }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "public, max-age=60" }
        });
      }
    }

    // =========================================================================
    // [v73.3] 코스피 단기 바닥 6개 정량 체크리스트 (/api/market-bottom)
    // =========================================================================
    if (url.pathname === "/api/market-bottom") {
      if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS_HEADERS });
      const fetchYahooChart = async (sym) => {
        const u = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?range=3mo&interval=1d`;
        const r = await fetchWithTimeout(u, {
          headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" },
          signal: AbortSignal.timeout(6000)
        });
        if (!r.ok) return null;
        const j = await r.json();
        const res = j && j.chart && Array.isArray(j.chart.result) ? j.chart.result[0] : null;
        if (!res || !res.indicators || !res.indicators.quote || !res.indicators.quote[0]) return null;
        const ts = res.timestamp || [];
        const q = res.indicators.quote[0];
        const bars = [];
        for (let i = 0; i < ts.length; i++) {
          const c = Number(q.close && q.close[i]);
          if (!Number.isFinite(c) || c <= 0) continue;
          bars.push({
            ts: ts[i],
            o: Number(q.open && q.open[i]) || c,
            h: Number(q.high && q.high[i]) || c,
            l: Number(q.low && q.low[i]) || c,
            c,
            v: Number(q.volume && q.volume[i]) || 0
          });
        }
        return bars;
      };
      // [v81.78] 네이버 금융 KOSPI 일봉 1순위 (Yahoo ^KS11 당일 종가 null 지연 방어)
      const fetchNaverKospiDaily = async () => {
        try {
          const u = "https://fchart.stock.naver.com/sise.nhn?symbol=KOSPI&timeframe=day&count=90&requestType=0";
          const r = await fetchWithTimeout(u, {
            headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" },
            signal: AbortSignal.timeout(6000)
          });
          if (!r.ok) return null;
          const xml = await r.text();
          const bars = [];
          const re = /data="(\d{8})\|([^|"]+)\|([^|"]+)\|([^|"]+)\|([^|"]+)\|([^|"]+)"/g;
          let m;
          while ((m = re.exec(xml)) !== null) {
            const c = Number(m[5]);
            if (!Number.isFinite(c) || c <= 0) continue;
            const ymd = m[1];
            const dateStr = `${ymd.slice(0, 4)}-${ymd.slice(4, 6)}-${ymd.slice(6, 8)}`;
            const ts = Math.floor(Date.parse(`${dateStr}T00:00:00Z`) / 1000);
            bars.push({
              ts,
              dateStr,
              o: Number(m[2]) || c,
              h: Number(m[3]) || c,
              l: Number(m[4]) || c,
              c,
              v: Number(m[6]) || 0
            });
          }
          return bars.length >= 22 ? bars : null;
        } catch (e) {
          return null;
        }
      };
      try {
        const [naverKsBars, vixBars] = await Promise.all([fetchNaverKospiDaily(), fetchYahooChart("^VIX")]);
        const ksBars = (naverKsBars && naverKsBars.length >= 22) ? naverKsBars : await fetchYahooChart("^KS11");
        if (!ksBars || ksBars.length < 22) {
          return new Response(JSON.stringify({ ok: false, error: "코스피 일봉 부족" }), {
            status: 200, headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
          });
        }
        const last = ksBars[ksBars.length - 1];
        const prev = ksBars[ksBars.length - 2];
        const win20 = ksBars.slice(-20);
        const closes20 = win20.map(b => b.c);
        const ma20 = closes20.reduce((a, b) => a + b, 0) / closes20.length;
        const std20 = Math.sqrt(closes20.reduce((s, x) => s + (x - ma20) ** 2, 0) / closes20.length) || 1;
        const high20 = Math.max(...win20.map(b => b.h));
        const zMa20 = (last.c - ma20) / std20;
        const zHigh20 = (last.c - high20) / std20;
        const dd20Pct = ((last.c - high20) / high20) * 100;

        // Wilder RSI(14)
        let gains = 0, losses = 0;
        const startIdx = Math.max(1, ksBars.length - 14);
        for (let i = startIdx; i < ksBars.length; i++) {
          const diff = ksBars[i].c - ksBars[i - 1].c;
          if (diff >= 0) gains += diff; else losses -= diff;
        }
        const rs = losses === 0 ? 100 : (gains / 14) / (losses / 14);
        const rsi14 = 100 - (100 / (1 + rs));

        // VIX 20일 고점 대비 꺾임
        let vixClose = null, vixDropPct = 0, vixMet = false;
        if (vixBars && vixBars.length >= 5) {
          const vWin = vixBars.slice(-20);
          vixClose = vWin[vWin.length - 1].c;
          const vHigh = Math.max(...vWin.map(b => b.h));
          vixDropPct = vHigh > 0 ? ((vixClose - vHigh) / vHigh) * 100 : 0;
          vixMet = vixDropPct <= -15;
        }

        // 투매형 거래량 + 아래꼬리
        const vols = win20.slice(0, -1).map(b => b.v).filter(v => v > 0);
        const volMa = vols.length ? vols.reduce((a, b) => a + b, 0) / vols.length : 0;
        const volRatio = volMa > 0 ? last.v / volMa : 0;
        const dayRange = Math.max(0.0001, last.h - last.l);
        const lowerWickRatio = (Math.min(last.o, last.c) - last.l) / dayRange;
        const capitMet = (volRatio >= 1.25 && lowerWickRatio >= 0.35);

        // 장대 양봉 반등
        const dayChgPct = prev.c > 0 ? ((last.c - prev.c) / prev.c) * 100 : 0;
        const bodyRatio = (last.c - last.o) / dayRange;
        const reboundMet = (last.c > last.o && dayChgPct >= 1.5 && bodyRatio >= 0.5);

        const checks = [
          { id: "ma20", name: "과매도 (20일선 대비 -1.5σ 이하)", met: zMa20 <= -1.5, detail: `${zMa20 >= 0 ? "+" : ""}${zMa20.toFixed(2)}σ` },
          { id: "dd20", name: "20일 고점 대비 큰 낙폭 (-3σ 또는 -7%)", met: (zHigh20 <= -3.0 || dd20Pct <= -7.0), detail: `${dd20Pct.toFixed(1)}%` },
          { id: "rsi", name: "RSI(14) 35 이하 과매도", met: rsi14 <= 35, detail: `RSI ${rsi14.toFixed(1)}` },
          { id: "vix", name: "VIX 고점 대비 -15% 이상 꺾임", met: vixMet, detail: vixClose ? `VIX ${vixClose.toFixed(1)} (${vixDropPct.toFixed(0)}%)` : "-" },
          { id: "wick", name: "투매 거래량 + 아래꼬리 방어", met: capitMet, detail: `거래량 ${volRatio.toFixed(1)}배 · 꼬리 ${Math.round(lowerWickRatio * 100)}%` },
          { id: "candle", name: "장대 양봉 반등 (+1.5%↑)", met: reboundMet, detail: `${dayChgPct >= 0 ? "+" : ""}${dayChgPct.toFixed(2)}%` }
        ];
        const metCount = checks.filter(c => c.met).length;
        const label = metCount >= 4 ? "강한 단기 바닥 구간" : (metCount >= 2 ? "과매도·반등 경계" : "평시·중립 구간");
        const kstDt = new Date(last.ts * 1000 + 9 * 3600 * 1000);
        const dateFmt = last.dateStr || `${kstDt.getUTCFullYear()}-${String(kstDt.getUTCMonth() + 1).padStart(2, "0")}-${String(kstDt.getUTCDate()).padStart(2, "0")}`;

        return new Response(JSON.stringify({
          ok: true,
          date: dateFmt,
          kospiClose: Number(last.c.toFixed(2)),
          rsi14: Number(rsi14.toFixed(1)),
          vixClose: vixClose ? Number(vixClose.toFixed(2)) : null,
          metCount,
          total: 6,
          label,
          checks
        }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "public, max-age=600" }
        });
      } catch (e) {
        return new Response(JSON.stringify({ ok: false, error: String(e && e.message ? e.message : e) }), {
          status: 200, headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
        });
      }
    }

    if (url.pathname === "/api/derivatives" || url.pathname === "/api/supply") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const kstNow = new Date(Date.now() + 9 * 3600 * 1000);
      const pad2 = n => String(n).padStart(2, "0");
      const fmtYmd = d => `${d.getUTCFullYear()}${pad2(d.getUTCMonth() + 1)}${pad2(d.getUTCDate())}`;
      const reqDate = (url.searchParams.get("date") || "").replace(/[^0-9]/g, "");
      const todayYmd = /^\d{8}$/.test(reqDate) ? reqDate : fmtYmd(kstNow);

      // [v80.4] Cloudflare 무료 무제한 Edge Cache (caches.default, 15초) — 폴링 부하·KV PUT 절감
      const derivEdgeCache = (typeof caches !== "undefined" && caches.default) ? caches.default : null;
      const derivCacheKey = new Request(`https://momofort.com/api/derivatives?date=${todayYmd}`, { method: "GET" });
      const isDerivForceRefresh = (url.searchParams.get("cron") === "1" || url.searchParams.get("refresh") === "1");
      if (derivEdgeCache && !isDerivForceRefresh) {
        const cachedResp = await derivEdgeCache.match(derivCacheKey).catch(() => null);
        if (cachedResp) {
          const hitHdrs = new Headers(cachedResp.headers);
          for (const [k, v] of Object.entries(CORS_HEADERS)) hitHdrs.set(k, v);
          hitHdrs.set("X-Deriv-Cache", "HIT");
          return new Response(cachedResp.body, { status: cachedResp.status, headers: hitHdrs });
        }
      }

      // [v81.04] KV 일일 1,000회 PUT 한도 보호용 15분 쓰로틀러 (실시간 응답은 Edge Cache가 담당, KV는 15분 간격 백업)
      if (!globalThis.__mfKvWriteTs) globalThis.__mfKvWriteTs = new Map();
      const canWriteKv = (key, minIntervalMs = 900000) => {
        const last = globalThis.__mfKvWriteTs.get(key) || 0;
        if (Date.now() - last < minIntervalMs) return false;
        globalThis.__mfKvWriteTs.set(key, Date.now());
        return true;
      };

      const jsonOut = (obj, maxAge) => {
        const resp = new Response(JSON.stringify(obj), {
          status: 200,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": `public, max-age=${maxAge}, s-maxage=${maxAge}`,
            "X-Deriv-Cache": "MISS",
          }
        });
        if (derivEdgeCache && obj && obj.ok && maxAge > 0) {
          const putTask = derivEdgeCache.put(derivCacheKey, resp.clone()).catch(() => {});
          if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(putTask);
        }
        return resp;
      };

      const INST_CODES = new Set(["1000", "2000", "3000", "3100", "4000", "5000", "6000"]);
      const FRG_CODES = new Set(["9000", "9001"]);
      const fmtTime = (raw) => {
        const s = String(raw || "").trim();
        const colonM = s.match(/(\d{2}):(\d{2})/);
        if (colonM) return `${colonM[1]}:${colonM[2]}`;
        const digits = s.replace(/[^0-9]/g, "");
        if (digits.length >= 12) return `${digits.slice(8, 10)}:${digits.slice(10, 12)}`;
        if (digits.length >= 4) return `${digits.slice(0, 2)}:${digits.slice(2, 4)}`;
        return "";
      };

      const fetchNaverSpotTime = async (marketType, prevSaved = null) => {
        const hdrs = {
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
          "Accept": "application/json, text/plain, */*",
          "Referer": "https://stock.naver.com/"
        };
        const fetchPage = async (pg) => {
          const u = `https://stock.naver.com/api/domestic/market/trend/time?marketType=${marketType}&page=${pg}&pageSize=200&size=200`;
          const r = await fetchWithTimeout(u, { headers: hdrs, signal: AbortSignal.timeout(7000) });
          if (!r.ok) return [];
          const j = await r.json();
          return Array.isArray(j && j.content) ? j.content : (Array.isArray(j && j.result) ? j.result : []);
        };
        try {
          const p1 = await fetchPage(1);
          let all = p1;
          if (p1.length >= 20) {
            const rest = await Promise.all([2, 3, 4, 5, 6].map(pg => fetchPage(pg).catch(() => [])));
            for (const arr of rest) {
              if (arr.length) all = all.concat(arr);
            }
          }
          const byTime = new Map();
          let latestBiz = "";
          for (const row of all) {
            const hhmm = fmtTime(row && row.time);
            if (!hhmm) continue;
            if (row.bizdate && String(row.bizdate) > latestBiz) latestBiz = String(row.bizdate).replace(/[^0-9]/g, "");
            let indW = 0, frgW = 0, insW = 0, etcW = 0;
            const nets = Array.isArray(row.netAmounts) ? row.netAmounts : [];
            for (const na of nets) {
              const g = String(na && na.investorGubun != null ? na.investorGubun : "").trim();
              const dv = Number(na && na.diffValue != null ? na.diffValue : 0);
              if (!Number.isFinite(dv)) continue;
              if (g === "8000") indW += dv;
              else if (FRG_CODES.has(g)) frgW += dv;
              else if (INST_CODES.has(g)) insW += dv;
              else if (g === "7100") etcW += dv;
            }
            const toEok = (w) => Math.round((w / 100000000) * 10) / 10;
            if (!byTime.has(hhmm)) {
              byTime.set(hhmm, { t: hhmm, ind: toEok(indW), frg: toEok(frgW), ins: toEok(insW), etc: toEok(etcW) });
            }
          }
          // [v81.33] 현물·파생 통합 단일 KV 키(mf_market_flow_latest_v1) 사용 — 개별 KV get/put 제거
          const spotBiz = latestBiz || todayYmd;
          if (prevSaved && Array.isArray(prevSaved.rows) && String(prevSaved.bizdate || "") === spotBiz) {
            for (const pr of prevSaved.rows) {
              if (pr && pr.t && !byTime.has(pr.t)) byTime.set(pr.t, pr);
            }
          }
          let rows = Array.from(byTime.values()).sort((a, b) => a.t.localeCompare(b.t));
          if (!rows.length && prevSaved && Array.isArray(prevSaved.rows) && prevSaved.rows.length) {
            rows = prevSaved.rows;
            if (!latestBiz && prevSaved.bizdate) latestBiz = String(prevSaved.bizdate);
          }
          return { rows, bizdate: latestBiz };
        } catch (e) {
          return { rows: [], bizdate: "" };
        }
      };

      const NOTICE_DERIV_UNLINKED = "파생 수급(지수선물·콜옵션·풋옵션·주식선물·미니선물)은 Cloudflare Worker Secrets에 KIS_APP_KEY · KIS_APP_SECRET(한국투자증권 OpenAPI)을 등록하면 즉시 활성화됩니다.";

      // [v72.8] 한국투자증권(KIS) OpenAPI 직결 — 장 마감(15:50 KST 이후/주말/평일 공휴일) 시 KV 캐시 즉시 반환(불필요한 KIS 갱신 중지)
      const fetchKisDerivatives = async (prevDerivObj = null, spotBizYmd = "") => {
        const appKey = (env && env.KIS_APP_KEY) ? String(env.KIS_APP_KEY).trim() : "";
        const appSecret = (env && env.KIS_APP_SECRET) ? String(env.KIS_APP_SECRET).trim() : "";
        if (!appKey || !appSecret) return { enabled: false };
        const KIS_BASE = "https://openapi.koreainvestment.com:9443";
        const kv = (env && env.GUESTBOOK_KV) ? env.GUESTBOOK_KV : null;

        // 0) 장중 여부 확인 및 기존 KV 캐시 선조회 (평일 08:55~15:50 KST 외 또는 네이버 현물 영업일 기준 평일 휴장/개장 전에는 저장된 마감 데이터 즉시 반환)
        const kstDay = kstNow.getUTCDay();
        const kstHm = kstNow.getUTCHours() * 100 + kstNow.getUTCMinutes();
        const normSpotBiz = String(spotBizYmd || "").replace(/[^0-9]/g, "");
        const isHolidayOrPreOpen = Boolean(normSpotBiz && normSpotBiz !== todayYmd);
        const isDerivLiveWin = (kstDay >= 1 && kstDay <= 5 && kstHm >= 855 && kstHm <= 1550) && !isHolidayOrPreOpen;
        // [v81.33] 현물·파생 통합 단일 KV 키(mf_market_flow_latest_v1) 사용 — 개별 KV get/put 제거
        let stored = { call: [], put: [], futures: [], stockFutures: [], mini: [] };
        if (prevDerivObj && prevDerivObj.series && typeof prevDerivObj.series === "object") {
          if (String(prevDerivObj.bizdate || "") === todayYmd) {
            stored = { ...stored, ...prevDerivObj.series };
          }
        }
        let hasStored = Object.values(stored).some(arr => Array.isArray(arr) && arr.length > 0);
        if (!isDerivLiveWin) {
          if (hasStored) {
            return { enabled: true, ok: true, unit: "억원", series: stored, bizdate: todayYmd, error: "", marketClosed: true };
          }
          if (prevDerivObj && prevDerivObj.series && Object.values(prevDerivObj.series).some(arr => Array.isArray(arr) && arr.length > 0)) {
            stored = { ...stored, ...prevDerivObj.series };
            return { enabled: true, ok: true, unit: "억원", series: stored, bizdate: prevDerivObj.bizdate || "", error: "", marketClosed: true };
          }
        }

        // 1) Access Token (메모리 캐시 -> KV 캐시 -> 1분 1회 발급 제한 보호)
        let token = "";
        if (globalThis.__mfKisToken && globalThis.__mfKisToken.token && Number(globalThis.__mfKisToken.exp || 0) > Date.now() + 300000) {
          token = globalThis.__mfKisToken.token;
        }
        if (!token && kv) {
          try {
            const cached = await kv.get("kis_access_token_v1", "json");
            if (cached && cached.token && Number(cached.exp || 0) > Date.now() + 300000) {
              token = cached.token;
              globalThis.__mfKisToken = { token, exp: Number(cached.exp) };
            }
          } catch (e) {}
        }
        if (!token) {
          const tr = await fetchWithTimeout(`${KIS_BASE}/oauth2/tokenP`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=UTF-8" },
            body: JSON.stringify({ grant_type: "client_credentials", appkey: appKey, appsecret: appSecret }),
            signal: AbortSignal.timeout(7000)
          });
          const tj = await tr.json().catch(() => ({}));
          token = tj.access_token || "";
          if (!token) {
            return { enabled: true, ok: false, error: `KIS 토큰 발급 실패: ${tj.error_description || tj.msg1 || tr.status}` };
          }
          const expMs = Date.now() + 18 * 3600 * 1000;
          globalThis.__mfKisToken = { token, exp: expMs };
          if (kv) {
            try {
              await kv.put("kis_access_token_v1", JSON.stringify({ token, exp: expMs }), { expirationTtl: 19 * 3600 });
            } catch (e) {}
          }
        }

        // 2) FHPTJ04030000 (시장별 투자자매매동향 시세) 5종 병렬 호출
        const targets = [
          { key: "futures", iscd: "K2I", iscd2: "F001" },
          { key: "call", iscd: "K2I", iscd2: "OC01" },
          { key: "put", iscd: "K2I", iscd2: "OP01" },
          { key: "stockFutures", iscd: "999", iscd2: "S001" }
        ];
        const parseKisRow = (row) => {
          if (!row || typeof row !== "object") return null;
          // [v79.1] KIS FHPTJ04030000 순매수 거래대금(백만원) -> 억원(/100) 통일
          const toEokFromMil = (v) => {
            if (v === undefined || v === null || v === "") return null;
            const n = Number(v);
            return Number.isFinite(n) ? Math.round((n / 100) * 10) / 10 : null;
          };
          const frg = toEokFromMil(row.frgn_ntby_tr_pbmn);
          const ins = toEokFromMil(row.orgn_ntby_tr_pbmn);
          const ind = toEokFromMil(row.prsn_ntby_tr_pbmn);
          if (frg === null && ins === null && ind === null) return null;
          const rawT = String(row.stck_cntg_hour || row.bsop_hour || "").replace(/[^0-9]/g, "");
          const hhmm = rawT.length >= 4
            ? `${rawT.slice(0, 2)}:${rawT.slice(2, 4)}`
            : (kstHm > 1545 ? "15:45" : `${pad2(kstNow.getUTCHours())}:${pad2(kstNow.getUTCMinutes())}`);
          return { t: hhmm, frg: frg ?? 0, ins: ins ?? 0, ind: ind ?? 0 };
        };

        const fetched = await Promise.all(targets.map(async (tg) => {
          try {
            const u = `${KIS_BASE}/uapi/domestic-stock/v1/quotations/inquire-investor-time-by-market?fid_input_iscd=${tg.iscd}&fid_input_iscd_2=${tg.iscd2}`;
            const r = await fetchWithTimeout(u, {
              headers: {
                "Content-Type": "application/json; charset=UTF-8",
                "authorization": `Bearer ${token}`,
                "appkey": appKey,
                "appsecret": appSecret,
                "tr_id": "FHPTJ04030000",
                "custtype": "P"
              },
              signal: AbortSignal.timeout(7000)
            });
            const j = await r.json().catch(() => ({}));
            if (j.rt_cd && j.rt_cd !== "0") {
              return { key: tg.key, rows: [], err: j.msg1 || j.rt_cd };
            }
            const outRaw = Array.isArray(j.output) ? j.output : (j.output ? [j.output] : []);
            const rows = outRaw.map(parseKisRow).filter(Boolean);
            return { key: tg.key, rows, err: "" };
          } catch (e) {
            return { key: tg.key, rows: [], err: String(e && e.message ? e.message : e) };
          }
        }));

        // 3) KV 장중 시계열 누적 (당일 HH:MM 기준 병합 · 평일 공휴일 동일 마감 스냅샷 덮어쓰기 방지 가드)
        const prevBizYmd = String((prevDerivObj && prevDerivObj.bizdate) || "").replace(/[^0-9]/g, "");
        const prevSeriesObj = (prevDerivObj && prevDerivObj.series && typeof prevDerivObj.series === "object") ? prevDerivObj.series : null;
        if (prevSeriesObj && prevBizYmd && prevBizYmd !== todayYmd) {
          const prevHasMulti = Object.values(prevSeriesObj).some(arr => Array.isArray(arr) && arr.length >= 2);
          const fetchedWithRows = fetched.filter(it => it.rows && it.rows.length > 0);
          const allSameAsPrevClose = prevHasMulti && fetchedWithRows.length > 0 && fetchedWithRows.every(it => {
            const prevArr = Array.isArray(prevSeriesObj[it.key]) ? prevSeriesObj[it.key] : [];
            if (!prevArr.length || it.rows.length !== 1) return false;
            const prevLast = prevArr[prevArr.length - 1];
            const cur = it.rows[0];
            return prevLast && cur && prevLast.frg === cur.frg && prevLast.ins === cur.ins && prevLast.ind === cur.ind;
          });
          if (allSameAsPrevClose) {
            return {
              enabled: true,
              ok: true,
              unit: "억원",
              series: { ...stored, ...prevSeriesObj },
              bizdate: prevBizYmd,
              error: "",
              marketClosed: true
            };
          }
        }
        const _derivSig = (sObj) => Object.keys(sObj || {}).sort().map(k => {
          const arr = Array.isArray(sObj[k]) ? sObj[k] : [];
          const lp = arr[arr.length - 1];
          return `${k}:${arr.length}:${lp ? `${lp.t}:${lp.frg}:${lp.ins}` : ""}`;
        }).join("|");
        const prevDerivSig = _derivSig(stored);
        let gotAny = false;
        let firstErr = "";
        for (const item of fetched) {
          if (item.err && !firstErr) firstErr = item.err;
          if (!item.rows.length) continue;
          gotAny = true;
          const byT = new Map();
          for (const p of (stored[item.key] || [])) { if (p && p.t) byT.set(p.t, p); }
          for (const p of item.rows) { byT.set(p.t, p); }
          stored[item.key] = Array.from(byT.values()).sort((a, b) => a.t.localeCompare(b.t)).slice(-300);
        }

        if (!gotAny && !Object.values(stored).some(arr => arr.length > 0) && prevDerivObj && prevDerivObj.series) {
          if (Object.values(prevDerivObj.series).some(arr => Array.isArray(arr) && arr.length > 0)) {
            stored = { ...stored, ...prevDerivObj.series };
          }
        }

        return {
          enabled: true,
          ok: gotAny || Object.values(stored).some(arr => arr.length > 0),
          unit: "억원",
          series: stored,
          error: gotAny ? "" : firstErr
        };
      };

      try {
        // [v81.33] 현물(코스피·코스닥) + 파생 통합 단일 KV 키 (1 GET, 30분 전역 쓰로틀 1 PUT -> 일 ~14건)
        const FLOW_KV_KEY = "mf_market_flow_latest_v1";
        const flowKv = (env && env.GUESTBOOK_KV) ? env.GUESTBOOK_KV : null;
        let prevFlow = null;
        if (flowKv) {
          try { prevFlow = await flowKv.get(FLOW_KV_KEY, "json"); } catch (e) {}
        }
        if (!prevFlow && globalThis.__mfFlowMem) {
          prevFlow = globalThis.__mfFlowMem;
        }
        const prevFlowUpdatedAt = Number((prevFlow && prevFlow.updatedAt) || 0);
        const prevFlowSig = (prevFlow && prevFlow.sig) ? String(prevFlow.sig) : "";
        const prevKospi = (prevFlow && prevFlow.kospi) ? { bizdate: prevFlow.bizdate || "", rows: prevFlow.kospi } : null;
        const prevKosdaq = (prevFlow && prevFlow.kosdaq) ? { bizdate: prevFlow.bizdate || "", rows: prevFlow.kosdaq } : null;
        const prevDeriv = (prevFlow && prevFlow.deriv) ? { bizdate: prevFlow.bizdate || "", series: prevFlow.deriv } : null;

        const relayDerivUrl = (env && env.DERIV_RELAY_URL) ? String(env.DERIV_RELAY_URL).trim().replace(/\/+$/, "") : "";
        const [kospiRes, kosdaqRes] = await Promise.all([
          fetchNaverSpotTime("KOSPI", prevKospi),
          fetchNaverSpotTime("KOSDAQ", prevKosdaq)
        ]);
        const spotBizYmd = String(kospiRes.bizdate || kosdaqRes.bizdate || "").replace(/[^0-9]/g, "");
        const [kisRes, relayRes] = await Promise.all([
          fetchKisDerivatives(prevDeriv, spotBizYmd),
          relayDerivUrl
            ? fetchWithTimeout(`${relayDerivUrl}/derivatives${reqDate ? `?date=${reqDate}` : ""}`, {
                headers: env.KIWOOM_RELAY_SECRET ? { "X-Relay-Secret": String(env.KIWOOM_RELAY_SECRET).trim() } : {},
                signal: AbortSignal.timeout(6000)
              }).then(r => r.ok ? r.json() : null).catch(() => null)
            : Promise.resolve(null)
        ]);
        const derivRes = (kisRes && kisRes.enabled && kisRes.ok) ? kisRes : relayRes;

        // [v80.24] 현물 수급 장 마감(15:30) 이후 및 연속 동일값 중복행 압축
        const compactSpotRows = (rows) => {
          const out = [];
          for (const r of (rows || [])) {
            if (!r || !r.t) continue;
            if (String(r.t) > "15:35") continue;
            const prev = out.length ? out[out.length - 1] : null;
            if (prev && prev.frg === r.frg && prev.ins === r.ins && prev.ind === r.ind && (prev.etc || 0) === (r.etc || 0)) {
              continue;
            }
            out.push(r);
          }
          return out;
        };
        const kospiRows = compactSpotRows(kospiRes.rows || []);
        const kosdaqRows = compactSpotRows(kosdaqRes.rows || []);
        const usedYmd = kospiRes.bizdate || kosdaqRes.bizdate || (derivRes && derivRes.bizdate ? String(derivRes.bizdate).replace(/[^0-9]/g, "") : "") || todayYmd;
        const dSer = (derivRes && derivRes.ok && derivRes.series) ? derivRes.series : {};
        const prevFlowDeriv = (prevFlow && prevFlow.deriv && String(prevFlow.bizdate || "") === String(usedYmd)) ? prevFlow.deriv : null;
        const pickSafeDeriv = (key) => {
          const nextArr = Array.isArray(dSer[key]) ? dSer[key] : [];
          const prevArr = (prevFlowDeriv && Array.isArray(prevFlowDeriv[key])) ? prevFlowDeriv[key] : [];
          if (prevArr.length >= 2 && nextArr.length < prevArr.length) return prevArr;
          return nextArr;
        };
        const callRows = pickSafeDeriv("call");
        const putRows = pickSafeDeriv("put");
        const futRows = pickSafeDeriv("futures");
        const stkFutRows = pickSafeDeriv("stockFutures");
        const miniRows = pickSafeDeriv("mini");

        const spotAvailable = (kospiRows.length > 0 || kosdaqRows.length > 0);
        const derivAvailable = (futRows.length > 0 || callRows.length > 0 || putRows.length > 0 || stkFutRows.length > 0 || miniRows.length > 0);

        // [v81.33] 통합 단일 키 저장 (전역 30분 쓰로틀 + 변경 감지 + Isolate 메모리 상시 유지)
        if (spotAvailable || derivAvailable) {
          const nowFlowMs = Date.now();
          const lastKs = kospiRows[kospiRows.length - 1];
          const lastKq = kosdaqRows[kosdaqRows.length - 1];
          const lastFt = futRows[futRows.length - 1];
          const lastCl = callRows[callRows.length - 1];
          const lastPt = putRows[putRows.length - 1];
          const lastSf = stkFutRows[stkFutRows.length - 1];
          const nextFlowSig = `${usedYmd}|ks:${kospiRows.length}:${lastKs ? `${lastKs.t}:${lastKs.frg}` : ""}|kq:${kosdaqRows.length}:${lastKq ? `${lastKq.t}:${lastKq.frg}` : ""}|ft:${futRows.length}:${lastFt ? `${lastFt.t}:${lastFt.frg}` : ""}|cl:${callRows.length}:${lastCl ? `${lastCl.t}` : ""}|pt:${putRows.length}:${lastPt ? `${lastPt.t}` : ""}|sf:${stkFutRows.length}:${lastSf ? `${lastSf.t}` : ""}`;
          const nextFlowObj = {
            bizdate: usedYmd,
            updatedAt: nowFlowMs,
            sig: nextFlowSig,
            kospi: kospiRows,
            kosdaq: kosdaqRows,
            deriv: { call: callRows, put: putRows, futures: futRows, stockFutures: stkFutRows, mini: miniRows }
          };
          globalThis.__mfFlowMem = nextFlowObj;
          const kstDayNow = kstNow.getUTCDay();
          const kstHmNow = kstNow.getUTCHours() * 100 + kstNow.getUTCMinutes();
          const isDerivLiveNow = (kstDayNow >= 1 && kstDayNow <= 5 && kstHmNow >= 855 && kstHmNow <= 1550) && !(spotBizYmd && spotBizYmd !== todayYmd);
          const minFlowInterval = isDerivLiveNow ? 300000 : 1800000; // [v81.78] 장중 5분(~83회/일), 장외 30분
          const isClosingSnap = (kstHmNow >= 1538 && kstHmNow <= 1552 && (nowFlowMs - prevFlowUpdatedAt) >= 300000);
          const flowIntervalOk = (nowFlowMs - prevFlowUpdatedAt) >= minFlowInterval || !prevFlow || isClosingSnap;
          if (flowKv && nextFlowSig !== prevFlowSig && flowIntervalOk && canWriteKv(FLOW_KV_KEY, isClosingSnap ? 300000 : minFlowInterval)) {
            const putFlowTask = flowKv.put(FLOW_KV_KEY, JSON.stringify(nextFlowObj), { expirationTtl: 14 * 86400 }).catch(() => {});
            if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(putFlowTask);
            else await putFlowTask;
          }
        }
        const bizFmt = usedYmd.length === 8 ? `${usedYmd.slice(0, 4)}-${usedYmd.slice(4, 6)}-${usedYmd.slice(6, 8)}` : todayYmd;

        const snapAt = (arr, hhmm) => {
          if (!arr || !arr.length) return null;
          let best = null;
          for (const r of arr) { if (r.t <= hhmm) best = r; }
          return best;
        };
        const curHmStr = `${pad2(kstNow.getUTCHours())}:${pad2(kstNow.getUTCMinutes())}`;
        const isSameBizToday = (usedYmd === fmtYmd(kstNow));
        const buildReport = (hhmm, label) => {
          if (isSameBizToday && curHmStr < hhmm) {
            return { ready: false, time: hhmm, label };
          }
          const ks = snapAt(kospiRows, hhmm);
          const kq = snapAt(kosdaqRows, hhmm);
          const ft = snapAt(futRows, hhmm);
          if (!ks && !kq && !ft) return { ready: false, time: hhmm, label };
          const frgSum = (ks ? ks.frg : 0) + (kq ? kq.frg : 0);
          const insSum = (ks ? ks.ins : 0) + (kq ? kq.ins : 0);
          const stance = (frgSum > 0 && insSum > 0)
            ? "외인·기관 동반 순매수 (현물 수급 우호)"
            : (frgSum < 0 && insSum < 0)
              ? "외인·기관 동반 순매도 (방어 우위)"
              : (frgSum > 0 ? "외인 매수 주도 · 기관 매도 혼조" : "기관 매수 방어 · 외인 매도 혼조");
          return { ready: true, time: hhmm, label, stance, kospi: ks, kosdaq: kq, futures: ft };
        };

        return jsonOut({
          ok: true,
          available: spotAvailable || derivAvailable,
          spotAvailable,
          derivAvailable,
          source: derivAvailable ? "naver+kis" : (spotAvailable ? "naver_spot" : "none"),
          unit: "억원",
          derivUnit: (derivRes && derivRes.unit) ? derivRes.unit : "억원",
          bizdate: bizFmt,
          updatedAt: `${pad2(kstNow.getUTCHours())}:${pad2(kstNow.getUTCMinutes())}:${pad2(kstNow.getUTCSeconds())} KST`,
          notice: spotAvailable ? "" : "현물 수급 데이터를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.",
          derivNotice: (kisRes && kisRes.enabled && kisRes.error) ? (derivAvailable ? `파생 최신 갱신 지연 (KIS API 오류: ${kisRes.error})` : `KIS API 응답 오류: ${kisRes.error}`) : (derivAvailable ? "" : NOTICE_DERIV_UNLINKED),
          series: {
            kospi: kospiRows,
            kosdaq: kosdaqRows,
            call: callRows,
            put: putRows,
            futures: futRows,
            stockFutures: stkFutRows,
            mini: miniRows
          },
          summary: {
            kospi: kospiRows.length ? kospiRows[kospiRows.length - 1] : null,
            kosdaq: kosdaqRows.length ? kosdaqRows[kosdaqRows.length - 1] : null
          },
          reports: {
            "12:00": buildReport("12:00", "12:00 장중 중간 수급 리포트"),
            "16:15": buildReport("16:15", "16:15 장 마감 종합 수급 리포트")
          }
        }, (kstNow.getUTCDay() >= 1 && kstNow.getUTCDay() <= 5 && (kstNow.getUTCHours() * 100 + kstNow.getUTCMinutes()) >= 855 && (kstNow.getUTCHours() * 100 + kstNow.getUTCMinutes()) <= 1550) ? 30 : 300);
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) }), {
          status: 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
        });
      }
    }

    // [v81.36] CNN 공식 미국 공포·탐욕 지수 실시간 프록시 (/api/cnn-fg, 10분 Edge 캐시)
    if (url.pathname === "/api/cnn-fg") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const cfCache = caches.default;
      const cacheKey = new Request("https://momofort.com/__cache_cnn_fg_v1");
      if (url.searchParams.get("refresh") !== "1") {
        const cached = await cfCache.match(cacheKey);
        if (cached) return cached;
      }
      try {
        const d30 = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
        const cnnUrl = `https://production.dataviz.cnn.io/index/fearandgreed/graphdata/${d30}`;
        const r = await fetchWithTimeout(cnnUrl, {
          headers: {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Referer": "https://edition.cnn.com/"
          }
        });
        if (!r.ok) {
          return new Response(JSON.stringify({ ok: false, status: r.status }), {
            status: 502,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
          });
        }
        const body = await r.text();
        const resp = new Response(body, {
          status: 200,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "public, max-age=600"
          }
        });
        try { await cfCache.put(cacheKey, resp.clone()); } catch (e) {}
        return resp;
      } catch (e) {
        return new Response(JSON.stringify({ ok: false, error: String(e) }), {
          status: 502,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
        });
      }
    }

    // [v76.0] 매크로 AI 인프라 실시간 조회 (/api/macro/ai-hw: United Compute GPU 임대료 + DRAMeXchange 메모리 현물가)
    if (url.pathname === "/api/macro/ai-hw") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const cacheKey = new Request("https://momofort.com/__cache_ai_hw_v1");
      const forceRefresh = url.searchParams.get("refresh") === "1";
      const cfCache = caches.default;
      if (!forceRefresh) {
        const hit = await cfCache.match(cacheKey);
        if (hit) {
          const cloned = new Response(hit.body, hit);
          cloned.headers.set("Access-Control-Allow-Origin", CORS_HEADERS["Access-Control-Allow-Origin"]);
          cloned.headers.set("Vary", "Origin");
          return cloned;
        }
      }
      const gpuSpecs = [
        ["b300", "NVIDIA B300", "288GB HBM3e · Blackwell Ultra"],
        ["b200", "NVIDIA B200", "192GB HBM3e · Blackwell"],
        ["h200", "NVIDIA H200", "141GB HBM3e · Hopper"],
        ["h100", "NVIDIA H100", "80GB HBM3 · Hopper"],
        ["a100", "NVIDIA A100", "80GB HBM2e · Ampere"],
        ["rtx-5090", "RTX 5090", "32GB GDDR7 · Blackwell"]
      ];
      const extractPts = (obj) => {
        let arr = Array.isArray(obj) ? obj : [];
        if (!arr.length && obj && typeof obj === "object") {
          // [v76.2_fix] 실제 응답: {indexes:[{daily:[{date,close,...}]}]}
          if (Array.isArray(obj.indexes) && obj.indexes[0] && typeof obj.indexes[0] === "object") {
            for (const k of ["daily", "history", "data", "points", "series"]) {
              if (Array.isArray(obj.indexes[0][k]) && obj.indexes[0][k].length) { arr = obj.indexes[0][k]; break; }
            }
          }
          if (!arr.length) {
            for (const k of ["history", "data", "points", "series", "values", "observations"]) {
              if (Array.isArray(obj[k]) && obj[k].length) { arr = obj[k]; break; }
            }
          }
          if (!arr.length && obj.index && typeof obj.index === "object") {
            for (const k of ["history", "data", "points", "series"]) {
              if (Array.isArray(obj.index[k]) && obj.index[k].length) { arr = obj.index[k]; break; }
            }
          }
        }
        const byD = {};
        for (const r of arr) {
          if (!r || typeof r !== "object") continue;
          const d = String(r.date || r.timestamp || r.time || r.t || "").slice(0, 10);
          if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) continue;
          for (const vk of ["close", "price", "median", "median_price", "value", "v", "avg", "usd_per_hour", "index"]) {
            const fv = Number(r[vk]);
            if (Number.isFinite(fv) && fv > 0) { byD[d] = Math.round(fv * 1000) / 1000; break; }
          }
        }
        return Object.keys(byD).sort().slice(-180).map(t => ({ t, v: byD[t] }));
      };
      const parseDramHtml = (htmlTxt) => {
        const items = [];
        let curCat = "DRAM";
        const blocks = String(htmlTxt || "").split(/(DRAM Spot Price|Module Spot Price|Flash Spot Price|NAND Flash Spot Price|PC-Client OEM SSD Contract Price|SSD Street Price|Memory Card Price|eMMC Contract Price)/i);
        for (const blk of blocks) {
          const lw = blk.trim().toLowerCase();
          if (lw === "dram spot price") { curCat = "DRAM"; continue; }
          if (lw === "module spot price") { curCat = "MODULE"; continue; }
          if (lw.includes("flash spot price")) { curCat = "NAND"; continue; }
          if (lw.includes("oem ssd contract price")) { curCat = "SSD_CONTRACT"; continue; }
          if (lw === "ssd street price" || lw === "memory card price" || lw === "emmc contract price") { curCat = "SKIP"; continue; }
          if (curCat === "SKIP") continue;
          let secDate = "";
          if (curCat === "SSD_CONTRACT") {
            const dm = blk.slice(0, 300).match(/([A-Z][a-z]{2}\.?\s*\d{1,2}\s+\d{4})/);
            if (dm) secDate = dm[1].trim();
          }
          const trs = blk.match(/<tr[^>]*>[\s\S]*?<\/tr>/gi) || [];
          for (const tr of trs) {
            const tdMatches = tr.match(/<td[^>]*>[\s\S]*?<\/td>/gi) || [];
            const tds = tdMatches.map(td => td.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
            if (tds.length < (curCat === "SSD_CONTRACT" ? 4 : 6)) continue;
            const nm = tds[0];
            if (!/(DDR[345]|TLC|MLC|SLC|eMMC|UDIMM|RDIMM|Gb|GB|TB|mSATA|PCIe)/i.test(nm)) continue;
            if (/item|high/i.test(nm)) continue;
            const nums = tds.slice(1).map(c => Number(c.replace(/[,%$]/g, "").trim())).filter(n => Number.isFinite(n));
            let dHigh, dLow, avg, chg;
            if (curCat === "SSD_CONTRACT") {
              if (nums.length < 3) continue;
              [dHigh, dLow, avg, chg] = [nums[0], nums[1], nums[2], null];
            } else {
              if (nums.length < 5) continue;
              [dHigh, dLow, avg, chg] = nums.length >= 6 ? [nums[0], nums[1], nums[4], nums[5]] : [nums[0], nums[1], nums[3], nums[4]];
            }
            if (!(avg > 0)) continue;
            const rowObj = { category: curCat, name: nm.slice(0, 60), high: Math.round(dHigh * 1000) / 1000, low: Math.round(dLow * 1000) / 1000, avg: Math.round(avg * 1000) / 1000, changePct: chg != null ? Math.round(chg * 100) / 100 : null };
            if (secDate) rowObj.date = secDate;
            items.push(rowObj);
          }
        }
        const seen = new Set();
        return items.filter(x => { const k = x.category + "|" + x.name; if (seen.has(k)) return false; seen.add(k); return true; });
      };

      const ua = { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36", "Accept": "application/json,text/html,*/*" };
      const parseOpenRouterTokens = (html) => {
        if (!html) return { weeklyTotalT: 0, dailyTotalT: 0, topModels: [], marketShare: [] };
        const clean = html.replace(/<script[\s\S]*?<\/script>/gi, " ").replace(/<style[\s\S]*?<\/style>/gi, " ");
        const toTrillion = (valStr) => {
          const m = String(valStr || "").replace(/,/g, "").match(/([0-9]+(?:\.[0-9]+)?)\s*([TBMK])/i);
          if (!m) return 0;
          const v = parseFloat(m[1]), u = m[2].toUpperCase();
          return u === "T" ? v : (u === "B" ? v / 1000 : (u === "M" ? v / 1e6 : v / 1e9));
        };
        const normChange = (rawChg, htmlTail) => {
          const s = String(rawChg || "").replace(/\s+/g, "").trim();
          if (!s) return "";
          if (s.startsWith("↑")) return "+" + s.slice(1);
          if (s.startsWith("↓")) return "-" + s.slice(1);
          if (s.startsWith("+") || s.startsWith("-")) return s;
          const tail = String(htmlTail || "");
          if (/text-red|text-rose|arrow-down|chevron-down|↓/i.test(tail)) return "-" + s;
          if (/text-green|text-emerald|arrow-up|chevron-up|↑/i.test(tail)) return "+" + s;
          return s;
        };
        const topModels = [], seen = new Set();
        const pushRow = (model, author, tokStr, chg) => {
          const mClean = String(model || "").replace(/&amp;/g, "&").replace(/&nbsp;/g, " ").replace(/\s+/g, " ").trim();
          const aClean = String(author || "").trim();
          const key = (mClean + "|" + aClean).toLowerCase();
          if (!mClean || mClean.length < 2 || !aClean || seen.has(key)) return;
          if (/market share|leaderboard|rankings|tokens processed|all models|this week|this month|today/i.test(mClean)) return;
          const tokT = Math.round(toTrillion(tokStr) * 1000) / 1000;
          if (!(tokT > 0)) return;
          seen.add(key);
          topModels.push({ rank: topModels.length + 1, model: mClean, author: aClean, tokensText: tokStr.replace(/\s+/g, ""), tokensT: tokT, change: chg });
        };

        // Layer 1: HTML anchor-based extraction (preserves full model names like "Nemotron 3 Ultra (free)", "Gemini 4 Neon")
        const anchorRe = /<a[^>]+href=["']\/([a-z0-9_-]{2,28})\/[a-z0-9._:@-]+["'][^>]*>([^<]{2,72})<\/a>/gi;
        let am;
        while ((am = anchorRe.exec(clean)) !== null && topModels.length < 10) {
          const slugAuth = am[1].trim();
          const rawName = am[2].trim();
          if (/^(models|rankings|docs|apps|chat|keys|credits|settings|enterprise|pricing|about|blog)$/i.test(slugAuth)) continue;
          const slice = clean.slice(am.index + am[0].length, am.index + am[0].length + 900);
          const tokM = slice.match(/by\s*(?:<[^>]+>\s*)*([a-z0-9_-]{2,28})[\s\S]{0,450}?([0-9]+(?:\.[0-9]+)?\s*[TBM])\s*(?:<[^>]+>\s*)*tokens?(?:[\s\S]{0,220}?([↑↓+-]?\s*[0-9]+%))?/i);
          if (!tokM) continue;
          const htmlTail = slice.slice(tokM.index || 0, (tokM.index || 0) + tokM[0].length + 120);
          const chg = normChange(tokM[3] || "", htmlTail);
          pushRow(rawName, tokM[1] || slugAuth, tokM[2], chg);
        }

        const plain = clean.replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/\s+/g, " ");
        // Layer 2: Backward-bounded plain-text fallback (never chops mid-name digits like "Nemotron 3" or "Gemini 4")
        if (topModels.length < 5) {
          topModels.length = 0;
          seen.clear();
          const byRe = /\bby\s+([a-z0-9_-]{2,28})\s+([0-9]+(?:\.[0-9]+)?[TBM])\s*tokens?(?:\s*([↑↓+-]?\s*[0-9]+%))?/gi;
          let prevEnd = 0, bm;
          while ((bm = byRe.exec(plain)) !== null && topModels.length < 10) {
            const winStart = Math.max(prevEnd, bm.index - 110);
            let seg = plain.slice(winStart, bm.index).trim();
            seg = seg
              .replace(/^.*(?:Tokens\s+processed|LLM\s+Leaderboard|All\s+models|This\s+Week|This\s+Month|Today|Rankings|Change)\s*/i, "")
              .replace(/^\d{1,2}\.\s*/, "")
              .replace(/^\d{1,2}\s+(?=[A-Za-z])/, "")
              .trim();
            if (seg.length > 64) {
              const tailM = seg.match(/(?:^|\s)\d{1,2}\.\s+([A-Za-z0-9][A-Za-z0-9 ._:/()-]{1,56})$/);
              if (tailM) seg = tailM[1].trim();
            }
            const chg = normChange(bm[3] || "", "");
            pushRow(seg, bm[1], bm[2], chg);
            prevEnd = bm.index + bm[0].length;
          }
        }
        const marketShare = [];
        const msIdx = plain.search(/Market\s+Share/i);
        if (msIdx >= 0) {
          const msSlice = plain.slice(msIdx, msIdx + 2000);
          const msRe = /\b([A-Za-z][A-Za-z0-9 ._-]{1,20})\s+([0-9]+(?:\.[0-9]+)?[TBM])\s+([0-9]+(?:\.[0-9]+)?)%/g;
          let mm;
          while ((mm = msRe.exec(msSlice)) !== null && marketShare.length < 8) {
            const prov = mm[1].trim();
            if (/share|other|rank/i.test(prov)) continue;
            marketShare.push({ provider: prov, volumeText: mm[2], sharePct: parseFloat(mm[3]) });
          }
        }
        const weeklyTotalT = Math.round(topModels.reduce((a, b) => a + (b.tokensT || 0), 0) * 100) / 100;
        if (!marketShare.length && topModels.length && weeklyTotalT > 0) {
          const byAuth = {};
          for (const tm of topModels) {
            const a = tm.author || "unknown";
            byAuth[a] = (byAuth[a] || 0) + (tm.tokensT || 0);
          }
          Object.entries(byAuth)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 8)
            .forEach(([prov, volT]) => {
              marketShare.push({
                provider: prov,
                volumeText: (Math.round(volT * 10) / 10) + "T",
                sharePct: Math.round((volT / weeklyTotalT) * 1000) / 10
              });
            });
        }
        return { weeklyTotalT, dailyTotalT: Math.round((weeklyTotalT / 7) * 100) / 100, topModels, marketShare };
      };

      const [gpusRes, idxResults, dramRes, orHtml] = await Promise.all([
        fetchWithTimeout("https://unitedcompute.ai/api/v1/gpus?vendor=nvidia&min_vram=24", { headers: ua, signal: AbortSignal.timeout(8000) }).then(r => r.ok ? r.json() : null).catch(() => null),
        Promise.all(gpuSpecs.map(([slug]) =>
          fetchWithTimeout(`https://unitedcompute.ai/api/v1/index?index=${slug}&history=daily`, { headers: ua, signal: AbortSignal.timeout(8000) }).then(r => r.ok ? r.json() : null).catch(() => null)
        )),
        fetchWithTimeout("https://www.dramexchange.com/", { headers: ua, signal: AbortSignal.timeout(9000) }).then(r => r.ok ? r.text() : "").catch(() => ""),
        fetchWithTimeout("https://openrouter.ai/rankings", { headers: ua, signal: AbortSignal.timeout(9000) }).then(r => r.ok ? r.text() : "").catch(() => "")
      ]);

      const gList = Array.isArray(gpusRes) ? gpusRes : ((gpusRes && (gpusRes.gpus || gpusRes.data)) || []);
      const models = [];
      gpuSpecs.forEach(([slug, name, spec], i) => {
        const j = idxResults[i];
        const entry = (j && Array.isArray(j.indexes) && j.indexes[0] && typeof j.indexes[0] === "object") ? j.indexes[0] : null;
        const series = extractPts(j);
        let latest = series.length ? series[series.length - 1].v : null;
        if (latest == null && entry && Number(entry.value) > 0) latest = Math.round(Number(entry.value) * 1000) / 1000;
        if (latest == null && j && typeof j === "object") {
          for (const vk of ["price", "median", "current", "latest", "value"]) {
            const fv = Number(j[vk]);
            if (Number.isFinite(fv) && fv > 0) { latest = Math.round(fv * 1000) / 1000; break; }
          }
        }
        const meta = gList.find(g => g && String(g.id || g.slug || g.name || "").toLowerCase().replace(/[-\s]/g, "").includes(slug.replace(/-/g, "")));
        let cheapest = null, providers = null;
        if (entry) {
          const cc = Number(entry.clouds);
          if (Number.isFinite(cc) && cc > 0) providers = Math.floor(cc);
          const cons = (Array.isArray(entry.constituents) ? entry.constituents : [])
            .map(c => Number(c && c.price_per_hour)).filter(v => Number.isFinite(v) && v > 0);
          if (cons.length) cheapest = Math.round(Math.min(...cons) * 1000) / 1000;
        }
        if (meta) {
          for (const ck of ["cheapest", "cheapest_price_per_hour", "min_price", "lowest_price", "price_min", "datacenter_min"]) {
            if (cheapest != null) break;
            const fv = Number(meta[ck]); if (Number.isFinite(fv) && fv > 0) { cheapest = Math.round(fv * 1000) / 1000; break; }
          }
          for (const pk of ["providers", "provider_count", "clouds", "cloud_count", "offer_count", "offers_in_stock"]) {
            if (providers != null) break;
            const iv = Number(meta[pk]); if (Number.isFinite(iv) && iv > 0) { providers = Math.floor(iv); break; }
          }
          if (latest == null && cheapest != null) latest = cheapest;
        }
        if (latest != null) {
          const chg7d = (series.length >= 8 && series[series.length - 8].v > 0) ? Math.round(((latest / series[series.length - 8].v) - 1) * 10000) / 100 : null;
          // [v76.2_fix] 30일 미만 이력이면 30일 변화율을 만들지 않음(— 표시)
          const chg30d = (series.length >= 31 && series[series.length - 31].v > 0) ? Math.round(((latest / series[series.length - 31].v) - 1) * 10000) / 100 : null;
          models.push({ id: slug, name, spec, price: latest, cheapest, providers, chg7d, chg30d, series });
        }
      });

      const memItems = parseDramHtml(dramRes);
      const nowKstStr = new Date(Date.now() + 9 * 3600 * 1000).toISOString().replace("T", " ").slice(0, 16) + " KST";
      const aiTokenParsed = parseOpenRouterTokens(orHtml);
      const outObj = {
        ok: true,
        gpu: { updatedAt: nowKstStr, source: "United Compute (59+ Cloud GPU Index)", models },
        memory: { updatedAt: nowKstStr, source: "DRAMeXchange (TrendForce)", items: memItems },
        aiTokens: { updatedAt: nowKstStr, source: "OpenRouter Live Rankings (openrouter.ai/rankings)", ...aiTokenParsed }
      };
      const resp = new Response(JSON.stringify(outObj), {
        status: 200,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "public, max-age=1800" }
      });
      if (models.length || memItems.length || (aiTokenParsed && aiTokenParsed.topModels && aiTokenParsed.topModels.length)) {
        try { await cfCache.put(cacheKey, resp.clone()); } catch (e) {}
      }
      return resp;
    }

    // [v80.3] 키움 실시간 종목 인텔리전스 프록시 (읽기 전용 · 5호가/체결강도/프로그램/거래원 · 8초 Cloudflare Edge 공유 캐시)
    if (url.pathname === "/api/kiwoom/intel") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      if (request.method !== "GET") {
        return new Response(JSON.stringify({ ok: false, error: "Method Not Allowed" }), {
          status: 405,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" }
        });
      }
      const ticker = String(url.searchParams.get("ticker") || "").trim().toUpperCase();
      if (!/^(?=[0-9A-Z]{6}$)(?=.*\d)[0-9A-Z]{6}$/.test(ticker)) {
        return new Response(JSON.stringify({ ok: false, error: "유효한 국내 6자리 종목코드가 필요합니다." }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" }
        });
      }
      const relayUrl = (env && env.KIWOOM_RELAY_URL) ? String(env.KIWOOM_RELAY_URL).trim().replace(/\/+$/, "") : "";
      const relaySecret = (env && env.KIWOOM_RELAY_SECRET) ? String(env.KIWOOM_RELAY_SECRET).trim() : "";
      if (!relayUrl || !relaySecret) {
        return new Response(JSON.stringify({ ok: false, error: "키움 중계 서버가 아직 연결되지 않았습니다." }), {
          status: 503,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" }
        });
      }
      const force = url.searchParams.get("refresh") === "1" ? "&refresh=1" : "";
      const edgeCache = (typeof caches !== "undefined" && caches.default) ? caches.default : null;
      const cacheKey = new Request(`https://momofort.com/api/kiwoom/intel?ticker=${encodeURIComponent(ticker)}`, { method: "GET" });
      if (edgeCache && !force) {
        const hit = await edgeCache.match(cacheKey).catch(() => null);
        if (hit) {
          const hitHeaders = new Headers(hit.headers);
          for (const [k, v] of Object.entries(CORS_HEADERS)) hitHeaders.set(k, v);
          hitHeaders.set("X-Intel-Cache", "HIT");
          return new Response(hit.body, { status: hit.status, headers: hitHeaders });
        }
      }
      try {
        const r = await fetchWithTimeout(`${relayUrl}/intel?ticker=${encodeURIComponent(ticker)}${force}`, {
          method: "GET",
          headers: { "X-Relay-Secret": relaySecret },
          signal: AbortSignal.timeout(9000)
        });
        const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
        const cacheable = Boolean(r.ok && j && j.ok && !force);
        const resp = new Response(JSON.stringify(j), {
          status: r.status,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": cacheable ? "public, max-age=8, s-maxage=8" : "no-store",
            "X-Intel-Cache": "MISS",
          }
        });
        if (edgeCache && cacheable) {
          const putTask = edgeCache.put(cacheKey, resp.clone()).catch(() => {});
          if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(putTask);
        }
        return resp;
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: `키움 중계 서버 연결 실패: ${err && err.message ? err.message : err}` }), {
          status: 502,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    if (url.pathname.startsWith("/api/kiwoom/")) {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const allowedPaths = [
        "/api/kiwoom/status",
        "/api/kiwoom/account",
        "/api/kiwoom/orders",
        "/api/kiwoom/reserve-buy",
        "/api/kiwoom/sell",
        "/api/kiwoom/cancel",
        "/api/kiwoom/watch",
        "/api/kiwoom/watch-rule",
        "/api/kiwoom/watch-test",
      ];
      if (!allowedPaths.includes(url.pathname)) {
        return new Response(JSON.stringify({ ok: false, error: "Not Found" }), {
          status: 404,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
        });
      }
      const adminPin = (env && env.ADMIN_PIN) ? String(env.ADMIN_PIN).trim() : "";
      const relayUrl = (env && env.KIWOOM_RELAY_URL) ? String(env.KIWOOM_RELAY_URL).trim().replace(/\/+$/, "") : "";
      const relaySecret = (env && env.KIWOOM_RELAY_SECRET) ? String(env.KIWOOM_RELAY_SECRET).trim() : "";
      const jsonResp = (obj, status = 200) => new Response(JSON.stringify(obj), {
        status,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" }
      });

      if (!adminPin) {
        return jsonResp({ ok: false, error: "Cloudflare Worker에 ADMIN_PIN이 설정되지 않았습니다." }, 503);
      }
      // [v80.37] ?pin= 쿼리 파라미터 차단 · 공통 상수시간 비교/IP 잠금(전역 잠금 DoS 제거) · PIN 정책 경고
      if (url.searchParams.has("pin")) {
        return jsonResp({ ok: false, error: "보안 정책상 PIN은 URL 쿼리(?pin=)로 전달할 수 없습니다. 요청 헤더(X-Admin-Pin)를 사용해 주세요." }, 400);
      }
      let reqBody = null;
      let inputPin = (request.headers.get("X-Admin-Pin") || "").trim();
      if (request.method === "POST") {
        try { reqBody = await request.json(); } catch (e) { return jsonResp({ ok: false, error: "잘못된 JSON 요청입니다." }, 400); }
        if (!inputPin && reqBody && reqBody.pin) inputPin = String(reqBody.pin).trim();
      }
      const authRes = await verifyScopedPinWithLockout(env, request, "kiwoom", adminPin, inputPin);
      if (!authRes.ok) {
        return jsonResp({ ok: false, error: authRes.error, ...(authRes.policyWarn ? { pinPolicyWarning: authRes.policyWarn } : {}) }, authRes.status);
      }
      if (!relayUrl || !relaySecret) {
        return jsonResp({
          ok: false,
          configured: false,
          error: "오라클 중계 서버가 아직 연결되지 않았습니다. Cloudflare Worker Secrets에 KIWOOM_RELAY_URL과 KIWOOM_RELAY_SECRET을 등록해 주세요."
        }, 503);
      }
      try {
        if (url.pathname === "/api/kiwoom/status") {
          const r = await fetchWithTimeout(`${relayUrl}/health`, {
            headers: { "X-Relay-Secret": relaySecret },
            signal: AbortSignal.timeout(8000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp({ configured: true, ...j }, r.ok ? 200 : 502);
        }
        if (url.pathname === "/api/kiwoom/account" || url.pathname === "/api/kiwoom/orders" || url.pathname === "/api/kiwoom/watch") {
          const subPath = url.pathname === "/api/kiwoom/account" ? "/account" : (url.pathname === "/api/kiwoom/orders" ? "/orders" : "/watch");
          const refreshQ = url.searchParams.get("refresh") === "1" ? "?refresh=1" : "";
          const r = await fetchWithTimeout(`${relayUrl}${subPath}${refreshQ}`, {
            headers: { "X-Relay-Secret": relaySecret },
            signal: AbortSignal.timeout(18000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: `중계 서버 응답 파싱 실패 (HTTP ${r.status})` }));
          if (url.pathname === "/api/kiwoom/watch") {
            const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().replace("T", " ").slice(0, 16) + " KST";
            const nextKst = new Date(Date.now() + 9 * 3600 * 1000 + 20 * 1000).toISOString().replace("T", " ").slice(11, 19) + " KST";
            if (r.ok && j && j.ok) {
              globalThis.__mfWatchFailedSince = null;
              globalThis.__mfWatchLastSuccessAt = nowKst;
              const kstNowObj = new Date(Date.now() + 9 * 3600 * 1000);
              const kstDow = kstNowObj.getUTCDay();
              const kstHm = kstNowObj.getUTCHours() * 100 + kstNowObj.getUTCMinutes();
              const isKrIntradayNow = (kstDow >= 1 && kstDow <= 5 && kstHm >= 900 && kstHm < 1530);
              const rulesArr = (Array.isArray(j.rules) ? j.rules : []).map(rule => {
                if (!rule || typeof rule !== "object") return rule;
                const atrAlert = evaluateAtrStopAlert({
                  curPrice: rule.curPrice || rule.lastPrice || 0,
                  stopPrice: rule.stopPrice || 0,
                  hardStopPrice: rule.hardStopPrice || rule.stopHardPrice || 0,
                  breachDays: rule.stopBreachDays || rule.breachDays || 0,
                  isIntraday: isKrIntradayNow
                });
                return { ...rule, atrAlert };
              });
              const activeCnt = Number.isFinite(Number(j.activeCount)) ? Number(j.activeCount) : rulesArr.filter(x => x && x.enabled).length;
              return jsonResp({
                ...j,
                rules: rulesArr,
                atrStopRule: { bufferPct: ATR_STOP_BUFFER_PCT, confirmDays: ATR_STOP_CONFIRM_DAYS, hardStopMult: ATR_HARD_STOP_MULT },
                checkedAt: nowKst,
                lastRunAt: j.wsLastMsgAt || j.lastCheckAt || nowKst,
                nextRunAt: j.wsConnected ? `실시간 감시 중 (화면 갱신 ${nextKst})` : `20초 폴링 대기 (${nextKst})`,
                lastResult: j.wsError ? `부분 경고: ${j.wsError}` : (j.wsConnected ? "정상 (WebSocket 실시간 연결)" : "정상 (장외/폴백 감시 대기)"),
                watchTargetCount: activeCnt,
                totalRuleCount: rulesArr.length,
                failedSince: null
              }, 200);
            } else {
              if (!globalThis.__mfWatchFailedSince) globalThis.__mfWatchFailedSince = nowKst;
              return jsonResp({
                ...j,
                ok: false,
                error: (j && j.error) || `중계 서버 오류 (HTTP ${r.status})`,
                failReason: (j && j.error) || `중계 서버 HTTP ${r.status} 응답`,
                httpStatus: r.status,
                checkedAt: nowKst,
                failedSince: globalThis.__mfWatchFailedSince,
                lastSuccessAt: globalThis.__mfWatchLastSuccessAt || null,
                lastRunAt: globalThis.__mfWatchLastSuccessAt || "기록 없음",
                nextRunAt: `20초 후 자동 재시도 (${nextKst})`,
                activeCount: 0
              }, r.status || 502);
            }
          }
          return jsonResp(j, r.status);
        }
        if (request.method !== "POST") {
          return jsonResp({ ok: false, error: "POST 요청만 허용됩니다." }, 405);
        }
        const MAX_ORDER_KRW = Math.max(100000, Number(env && env.KIWOOM_MAX_ORDER_KRW) || 30000000);
        const MAX_RESERVE_TOTAL_KRW = Math.max(MAX_ORDER_KRW, Number(env && env.KIWOOM_MAX_RESERVE_TOTAL_KRW) || 100000000);
        const MAX_ORDER_QTY = Math.max(1, Math.floor(Number(env && env.KIWOOM_MAX_QTY) || 1000));
        if (url.pathname === "/api/kiwoom/reserve-buy") {
          const orders = Array.isArray(reqBody && reqBody.orders) ? reqBody.orders : [];
          if (!orders.length) {
            return jsonResp({ ok: false, error: "예약매수할 종목이 비어 있습니다." }, 400);
          }
          const cleanOrders = orders.slice(0, 15).map(o => ({
            ticker: String(o.ticker || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String(o.name || o.ticker || "").slice(0, 40),
            qty: Math.floor(Number(o.qty) || 0),
            price: Math.round(Number(o.price) || 0),
            trdeTp: ["00", "03", "05"].includes(String(o.trdeTp || "00")) ? String(o.trdeTp || "00") : "00",
            exchange: String(o.exchange || "KRX").toUpperCase() === "NXT" ? "NXT" : "KRX"
          }));
          let totalAmt = 0;
          for (const o of cleanOrders) {
            if (!/^[0-9A-Z]{6}$/.test(o.ticker) || o.ticker === "000000") {
              return jsonResp({ ok: false, error: `유효하지 않은 종목코드입니다: ${o.ticker}` }, 400);
            }
            if (o.qty < 1) {
              return jsonResp({ ok: false, error: `${o.name || o.ticker}: 주문 수량은 1주 이상이어야 합니다.` }, 400);
            }
            if (o.qty > MAX_ORDER_QTY) {
              return jsonResp({ ok: false, error: `${o.name || o.ticker}: 주문 수량(${o.qty.toLocaleString()}주)이 상한(${MAX_ORDER_QTY.toLocaleString()}주)을 초과했습니다.` }, 400);
            }
            if (o.trdeTp === "00" && o.price < 1) {
              return jsonResp({ ok: false, error: `${o.name || o.ticker}: 지정가 주문 가격은 1원 이상이어야 합니다.` }, 400);
            }
            // [v81.85] 시장가(03) 또는 가격 미입력 주문은 현재가 조회로 추정 금액 상한 검증 (실패 시 거절)
            let effPrice = o.price;
            if (o.trdeTp === "03" || effPrice < 1) {
              effPrice = await fetchLivePriceForOrder(o.ticker, relayUrl, relaySecret);
              if (effPrice < 1) {
                return jsonResp({ ok: false, error: `${o.name || o.ticker}: 현재가 조회 실패로 시장가 주문 금액 상한을 검증할 수 없어 거절되었습니다.` }, 400);
              }
            }
            const ordAmt = o.qty * effPrice;
            if (ordAmt > MAX_ORDER_KRW) {
              return jsonResp({ ok: false, error: `${o.name || o.ticker}: 1건 주문 추정 금액(${ordAmt.toLocaleString()}원)이 상한(${MAX_ORDER_KRW.toLocaleString()}원)을 초과했습니다.` }, 400);
            }
            totalAmt += ordAmt;
          }
          if (totalAmt > MAX_RESERVE_TOTAL_KRW) {
            return jsonResp({ ok: false, error: `예약매수 총액(${totalAmt.toLocaleString()}원)이 상한(${MAX_RESERVE_TOTAL_KRW.toLocaleString()}원)을 초과했습니다.` }, 400);
          }
          const buyRawSig = cleanOrders.map(o => `${o.ticker}:${o.qty}:${o.price}:${o.trdeTp}:${o.exchange}`).join("|");
          const buyDedupKey = `kiwoom_dedup:buy:${await sha256Hex16(buyRawSig)}`;
          if (await checkKiwoomOrderDedup(env, buyDedupKey)) {
            console.log(`[KIWOOM_ORDER] reserve-buy REJECTED(409_DUP) count=${cleanOrders.length}`);
            return jsonResp({ ok: false, error: "동일한 예약매수 주문이 10초 이내 중복 요청되어 차단되었습니다." }, 409);
          }
          let r;
          try {
            r = await fetchWithTimeout(`${relayUrl}/reserve-buy`, {
              method: "POST",
              headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
              body: JSON.stringify({ orders: cleanOrders }),
              signal: AbortSignal.timeout(25000)
            });
          } catch (relayErr) {
            await clearKiwoomOrderDedup(env, buyDedupKey);
            throw relayErr;
          }
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          if (!r.ok || !(j && j.ok)) {
            await clearKiwoomOrderDedup(env, buyDedupKey);
          }
          console.log(`[KIWOOM_ORDER] reserve-buy status=${r.status} ok=${Boolean(j && j.ok)} count=${cleanOrders.length} tickers=${cleanOrders.map(o => o.ticker).join(",")}`);
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/sell") {
          const cleanSell = {
            ticker: String((reqBody && reqBody.ticker) || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String((reqBody && reqBody.name) || "").slice(0, 40),
            qty: Math.floor(Number((reqBody && reqBody.qty) || 0)),
            price: Math.round(Number((reqBody && reqBody.price) || 0)),
            trdeTp: ["00", "03", "05"].includes(String((reqBody && reqBody.trdeTp) || "00")) ? String(reqBody.trdeTp || "00") : "00",
            exchange: String((reqBody && reqBody.exchange) || "KRX").toUpperCase() === "NXT" ? "NXT" : "KRX"
          };
          if (!/^[0-9A-Z]{6}$/.test(cleanSell.ticker) || cleanSell.ticker === "000000") {
            return jsonResp({ ok: false, error: "유효하지 않은 매도 종목코드입니다." }, 400);
          }
          if (cleanSell.qty < 1) {
            return jsonResp({ ok: false, error: "매도 수량은 1주 이상이어야 합니다." }, 400);
          }
          if (cleanSell.qty > MAX_ORDER_QTY) {
            return jsonResp({ ok: false, error: `매도 수량(${cleanSell.qty.toLocaleString()}주)이 상한(${MAX_ORDER_QTY.toLocaleString()}주)을 초과했습니다.` }, 400);
          }
          if (cleanSell.trdeTp === "00" && cleanSell.price < 1) {
            return jsonResp({ ok: false, error: "지정가 매도 가격은 1원 이상이어야 합니다." }, 400);
          }
          // [v82.06] 시장가(03) 매도는 급락장 청산 차단 방지를 위해 현재가 조회 실패 시 수량 상한(MAX_ORDER_QTY)만 적용 후 통과 + 경고 표기
          let effSellPrice = cleanSell.price;
          let sellAmountCapUnverified = false;
          if (cleanSell.trdeTp === "03" || effSellPrice < 1) {
            effSellPrice = await fetchLivePriceForOrder(cleanSell.ticker, relayUrl, relaySecret);
            if (effSellPrice < 1) {
              sellAmountCapUnverified = true;
              console.warn(`[KIWOOM_ORDER] sell quote_unavailable ticker=${cleanSell.ticker} qty=${cleanSell.qty} (금액 상한 미검증 · 수량 상한만 적용)`);
            }
          }
          const sellAmt = effSellPrice > 0 ? (cleanSell.qty * effSellPrice) : 0;
          if (sellAmt > MAX_ORDER_KRW) {
            return jsonResp({ ok: false, error: `매도 주문 추정 금액(${sellAmt.toLocaleString()}원)이 상한(${MAX_ORDER_KRW.toLocaleString()}원)을 초과했습니다.` }, 400);
          }
          const sellDedupKey = `kiwoom_dedup:sell:${cleanSell.ticker}:${cleanSell.qty}:${cleanSell.price}:${cleanSell.trdeTp}:${cleanSell.exchange}`;
          if (await checkKiwoomOrderDedup(env, sellDedupKey)) {
            console.log(`[KIWOOM_ORDER] sell REJECTED(409_DUP) ticker=${cleanSell.ticker} qty=${cleanSell.qty}`);
            return jsonResp({ ok: false, error: "동일한 매도 주문이 10초 이내 중복 요청되어 차단되었습니다." }, 409);
          }
          let r;
          try {
            r = await fetchWithTimeout(`${relayUrl}/sell`, {
              method: "POST",
              headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
              body: JSON.stringify(cleanSell),
              signal: AbortSignal.timeout(15000)
            });
          } catch (relayErr) {
            await clearKiwoomOrderDedup(env, sellDedupKey);
            throw relayErr;
          }
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          if (!r.ok || !(j && j.ok)) {
            await clearKiwoomOrderDedup(env, sellDedupKey);
          }
          if (sellAmountCapUnverified && j && typeof j === "object") {
            j.amountCapUnverified = true;
            j.warning = "금액 상한 미검증 (현재가 조회 실패 — 수량 상한만 적용)";
          }
          console.log(`[KIWOOM_ORDER] sell status=${r.status} ok=${Boolean(j && j.ok)} ticker=${cleanSell.ticker} qty=${cleanSell.qty} unverified=${sellAmountCapUnverified}`);
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/cancel") {
          const cleanCancel = {
            origOrdNo: String((reqBody && (reqBody.origOrdNo || reqBody.ordNo)) || "").trim().slice(0, 30),
            ticker: String((reqBody && reqBody.ticker) || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String((reqBody && reqBody.name) || "").slice(0, 40),
            qty: Math.floor(Number((reqBody && reqBody.qty) || 0)),
            exchange: String((reqBody && reqBody.exchange) || "KRX").toUpperCase() === "NXT" ? "NXT" : "KRX"
          };
          if (!cleanCancel.origOrdNo) {
            return jsonResp({ ok: false, error: "취소할 원주문번호(origOrdNo)가 필요합니다." }, 400);
          }
          if (cleanCancel.qty < 1) {
            return jsonResp({ ok: false, error: "취소 수량은 1주 이상이어야 합니다." }, 400);
          }
          if (await checkKiwoomOrderDedup(env, `kiwoom_dedup:cancel:${cleanCancel.origOrdNo}:${cleanCancel.ticker}:${cleanCancel.qty}`)) {
            console.log(`[KIWOOM_ORDER] cancel REJECTED(409_DUP) ordNo=${cleanCancel.origOrdNo}`);
            return jsonResp({ ok: false, error: "동일한 취소 주문이 10초 이내 중복 요청되어 차단되었습니다." }, 409);
          }
          const r = await fetchWithTimeout(`${relayUrl}/cancel`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify(cleanCancel),
            signal: AbortSignal.timeout(15000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          console.log(`[KIWOOM_ORDER] cancel status=${r.status} ok=${Boolean(j && j.ok)} ordNo=${cleanCancel.origOrdNo} ticker=${cleanCancel.ticker}`);
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/watch-rule") {
          const cleanRule = {
            action: ["save", "delete", "rearm"].includes(String((reqBody && reqBody.action) || "save")) ? String(reqBody.action || "save") : "save",
            ticker: String((reqBody && reqBody.ticker) || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String((reqBody && reqBody.name) || "").slice(0, 40),
            enabled: Boolean(reqBody && reqBody.enabled !== undefined ? reqBody.enabled : true),
            autoSell: Boolean(reqBody && reqBody.autoSell === true),
            avgPrice: Math.max(0, Math.round(Number((reqBody && reqBody.avgPrice) || 0))),
            curPrice: Math.max(0, Math.round(Number((reqBody && reqBody.curPrice) || 0))),
            qty: Math.max(0, Math.floor(Number((reqBody && reqBody.qty) || 0))),
            stopPrice: Math.max(0, Math.round(Number((reqBody && reqBody.stopPrice) || 0))),
            hardStopPrice: Math.max(0, Math.round(Number((reqBody && (reqBody.hardStopPrice || reqBody.stopHardPrice)) || 0))),
            atrBufferPct: ATR_STOP_BUFFER_PCT,
            atrConfirmDays: ATR_STOP_CONFIRM_DAYS,
            atrHardStopMult: ATR_HARD_STOP_MULT,
            intradayWarnOnly: true,
            allowIntradayExitOnlyOnHardStop: true,
            trailActivatePct: Math.max(0, Math.min(200, Number((reqBody && reqBody.trailActivatePct) || 0))),
            trailDropPct: Math.max(0, Math.min(50, Number((reqBody && reqBody.trailDropPct) || 0))),
            sellRatio: Number((reqBody && reqBody.sellRatio) || 100) === 50 ? 50 : 100,
            resetTrailing: Boolean(reqBody && reqBody.resetTrailing === true)
          };
          const r = await fetchWithTimeout(`${relayUrl}/watch/rule`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify(cleanRule),
            signal: AbortSignal.timeout(15000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/watch-test") {
          const r = await fetchWithTimeout(`${relayUrl}/watch/test-telegram`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify({}),
            signal: AbortSignal.timeout(12000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
      } catch (err) {
        const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().replace("T", " ").slice(0, 16) + " KST";
        const errMsg = `오라클 중계 서버 연결 실패: ${err && err.message ? err.message : err}`;
        if (url.pathname === "/api/kiwoom/watch") {
          if (!globalThis.__mfWatchFailedSince) globalThis.__mfWatchFailedSince = nowKst;
          return jsonResp({
            ok: false,
            error: errMsg,
            failReason: errMsg,
            httpStatus: 502,
            checkedAt: nowKst,
            failedSince: globalThis.__mfWatchFailedSince,
            lastSuccessAt: globalThis.__mfWatchLastSuccessAt || null,
            lastRunAt: globalThis.__mfWatchLastSuccessAt || "기록 없음",
            nextRunAt: "수동 새로고침 또는 20초 후 재시도",
            activeCount: 0
          }, 502);
        }
        return jsonResp({ ok: false, error: errMsg }, 502);
      }
    }

    if (url.pathname === "/api/sync") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const targetBase = (env && env.GAS_SYNC_URL) ? String(env.GAS_SYNC_URL).trim() : "";
      if (!targetBase) {
        return new Response(JSON.stringify({ ok: false, error: "Cloudflare Worker Secrets에 GAS_SYNC_URL이 설정되지 않았습니다." }), {
          status: 503,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8" }
        });
      }
      // [v81.81] /api/sync PIN 무차별 대입 방어 (pin_fail:sync:{ip} · 5회 실패 시 30분 429 잠금)
      const syncKv = env && env.GUESTBOOK_KV ? env.GUESTBOOK_KV : null;
      const syncIp = getClientIp(request);
      const syncIpFailKey = `pin_fail:sync:${syncIp}`;
      const syncGlobalFailKey = "pin_fail_global:sync";
      const SYNC_MAX_FAILS = 5;
      const SYNC_LOCK_MS = 30 * 60 * 1000;
      const syncNowMs = Date.now();
      let hadSyncFail = false;
      if (syncKv) {
        try {
          const ipRec = await syncKv.get(syncIpFailKey, "json");
          hadSyncFail = Boolean(ipRec && ((ipRec.count || 0) > 0 || ipRec.lockedUntil));
          if (ipRec && ipRec.lockedUntil && syncNowMs < ipRec.lockedUntil) {
            const remMin = Math.max(1, Math.ceil((ipRec.lockedUntil - syncNowMs) / 60000));
            return new Response(JSON.stringify({ ok: false, error: `보안 잠금: 동기화 PIN ${SYNC_MAX_FAILS}회 오입력으로 약 ${remMin}분간 차단되었습니다.` }), {
              status: 429,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
        } catch (_e) {}
      }
      try {
        let upstreamResp;
        if (request.method === "GET") {
          if (url.searchParams.has("pin")) {
            return new Response(JSON.stringify({ ok: false, error: "보안 정책상 PIN은 URL 쿼리(?pin=)로 전달할 수 없습니다. X-Sync-Pin 헤더를 사용해 주세요." }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const pin = (request.headers.get("X-Sync-Pin") || "").trim();
          if (!pin) {
            return new Response(JSON.stringify({ ok: false, error: "PIN이 필요합니다." }), {
              status: 401,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const targetUrl = `${targetBase}?pin=${encodeURIComponent(pin)}`;
          upstreamResp = await fetchWithTimeout(targetUrl, {
            method: "GET",
            redirect: "follow",
            headers: { "Accept": "application/json" },
          }, 12000);
        } else if (request.method === "POST") {
          const rawBody = await request.text();
          const headerPin = (request.headers.get("X-Sync-Pin") || "").trim();
          let bodyPin = headerPin;
          let forwardBody = rawBody;
          if (rawBody) {
            try {
              const parsedReq = JSON.parse(rawBody);
              if (!bodyPin) bodyPin = String((parsedReq && parsedReq.pin) || "").trim();
              if (headerPin && parsedReq && typeof parsedReq === "object" && !parsedReq.pin) {
                parsedReq.pin = headerPin;
                forwardBody = JSON.stringify(parsedReq);
              }
            } catch (e) {}
          }
          if (!bodyPin) {
            return new Response(JSON.stringify({ ok: false, error: "PIN이 필요합니다." }), {
              status: 401,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          upstreamResp = await fetchWithTimeout(targetBase, {
            method: "POST",
            redirect: "follow",
            headers: { "Content-Type": "text/plain;charset=utf-8" },
            body: forwardBody,
          }, 12000);
        } else {
          return new Response(JSON.stringify({ ok: false, error: "Method not allowed" }), {
            status: 405,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
          });
        }

        const text = await upstreamResp.text();
        let outStatus = upstreamResp.status;
        try {
          const parsed = JSON.parse(text);
          if (parsed && parsed.ok === false && /pin|인증|권한|일치/i.test(String(parsed.error || ""))) {
            outStatus = 401;
          }
        } catch (e) {}
        if (syncKv) {
          if (outStatus === 401) {
            try {
              const prevIp = (await syncKv.get(syncIpFailKey, "json")) || { count: 0 };
              const nextCnt = (prevIp.lastFail && (syncNowMs - prevIp.lastFail) > SYNC_LOCK_MS) ? 1 : ((prevIp.count || 0) + 1);
              const nextLockedUntil = nextCnt >= SYNC_MAX_FAILS ? (syncNowMs + SYNC_LOCK_MS) : 0;
              await syncKv.put(syncIpFailKey, JSON.stringify({ count: nextCnt, lastFail: syncNowMs, lockedUntil: nextLockedUntil }), { expirationTtl: 3600 });
              const prevGl = (await syncKv.get(syncGlobalFailKey, "json")) || { count: 0 };
              const glCnt = (prevGl.lastFail && (syncNowMs - prevGl.lastFail) > 3600000) ? 1 : ((prevGl.count || 0) + 1);
              await syncKv.put(syncGlobalFailKey, JSON.stringify({ count: glCnt, lastFail: syncNowMs }), { expirationTtl: 3600 });
              if (nextLockedUntil) {
                return new Response(JSON.stringify({ ok: false, error: `보안 잠금: 동기화 PIN ${SYNC_MAX_FAILS}회 연속 오입력으로 30분간 차단되었습니다.` }), {
                  status: 429,
                  headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
                });
              }
            } catch (_e) {}
          } else if (outStatus >= 200 && outStatus < 300 && hadSyncFail) {
            try { await syncKv.delete(syncIpFailKey); } catch (_e) {}
          }
        }
        return new Response(text, {
          status: outStatus,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": "application/json;charset=utf-8",
            "Cache-Control": "no-store",
          },
        });
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: "프록시 오류: " + String(err) }), {
          status: 502,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
        });
      }
    }


    // [v71.6] 종목 분봉 차트 API (/api/intraday?ticker=012750&interval=5m|15m|30m|60m&market=KOSPI|KOSDAQ|US)
    if (url.pathname === "/api/intraday") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const rawTk = String(url.searchParams.get("ticker") || "").trim();
      const rawIv = String(url.searchParams.get("interval") || "15m").trim().toLowerCase();
      const rawMkt = String(url.searchParams.get("market") || "KR").trim().toUpperCase();
      const ivRangeMap = { "5m": "5d", "15m": "1mo", "30m": "1mo", "60m": "3mo" };
      const interval = ivRangeMap[rawIv] ? rawIv : "15m";
      const range = ivRangeMap[interval];
      const isUs = rawMkt === "US" || /^[A-Za-z]{1,5}(-[A-Za-z])?$/.test(rawTk);
      const tkClean = isUs ? rawTk.toUpperCase() : rawTk.trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");
      if (!tkClean || (!isUs && !/^[0-9A-Z]{6}$/.test(tkClean))) {
        return new Response(JSON.stringify({ ok: false, error: "Invalid ticker", candles: [] }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const candidates = isUs
        ? [tkClean]
        : (rawMkt.includes("KOSDAQ") ? [`${tkClean}.KQ`, `${tkClean}.KS`] : [`${tkClean}.KS`, `${tkClean}.KQ`]);

      try {
        let bestBars = [];
        for (const ySym of candidates) {
          const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ySym)}?interval=${interval}&range=${range}`;
          const resp = await fetchWithTimeout(yUrl, {
            headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" },
            cf: { cacheTtl: 30, cacheEverything: true }
          });
          if (!resp.ok) continue;
          const j = await resp.json();
          const r0 = ((j.chart || {}).result || [null])[0];
          const ts = (r0 && r0.timestamp) || [];
          const q0 = (((r0 && r0.indicators) || {}).quote || [{}])[0] || {};
          if (!ts.length) continue;
          const tzOffsetSec = isUs ? -5 * 3600 : 9 * 3600;
          const byTs = new Map();
          for (let i = 0; i < ts.length; i++) {
            const c = (q0.close || [])[i];
            if (c == null || !isFinite(c) || c <= 0) continue;
            const o = (q0.open || [])[i];
            const h = (q0.high || [])[i];
            const l = (q0.low || [])[i];
            const v = (q0.volume || [])[i];
            const tSec = Math.floor(Number(ts[i])) + tzOffsetSec;
            const ov = (o != null && isFinite(o) && o > 0) ? Number(o) : Number(c);
            const hv = (h != null && isFinite(h) && h > 0) ? Number(h) : Math.max(ov, Number(c));
            const lv = (l != null && isFinite(l) && l > 0) ? Number(l) : Math.min(ov, Number(c));
            const cv = Number(c);
            const rnd = (x) => isUs ? Number(x.toFixed(2)) : Math.round(x);
            byTs.set(tSec, {
              time: tSec,
              open: rnd(ov),
              high: rnd(hv),
              low: rnd(lv),
              close: rnd(cv),
              volume: (v != null && isFinite(v) && v >= 0) ? Math.round(Number(v)) : 0
            });
          }
          const sorted = Array.from(byTs.values()).sort((a, b) => a.time - b.time);
          if (sorted.length > bestBars.length) {
            bestBars = sorted;
            break;
          }
        }
        if (!bestBars.length && !isUs) {
          try {
            const nowKst = new Date(Date.now() + 9 * 3600 * 1000);
            const startKst = new Date(nowKst.getTime() - 7 * 86400 * 1000);
            const fmtDt = (d) => d.toISOString().replace(/[-:T]/g, "").slice(0, 12);
            const nUrl = `https://api.stock.naver.com/chart/domestic/item/${encodeURIComponent(tkClean)}/minute?startDateTime=${fmtDt(startKst)}&endDateTime=${fmtDt(nowKst)}`;
            const nr = await fetchWithTimeout(nUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
            if (nr.ok) {
              const arr = await nr.json();
              if (Array.isArray(arr) && arr.length) {
                const stepMin = parseInt(interval, 10) || 15;
                const stepSec = stepMin * 60;
                const buckets = new Map();
                for (const row of arr) {
                  const dt = String(row.localDateTime || "");
                  if (dt.length < 12) continue;
                  const ms = Date.UTC(Number(dt.slice(0,4)), Number(dt.slice(4,6))-1, Number(dt.slice(6,8)), Number(dt.slice(8,10)), Number(dt.slice(10,12)));
                  const tSec = Math.floor(ms / 1000);
                  const bKey = Math.floor(tSec / stepSec) * stepSec;
                  const c = Math.round(Number(row.currentPrice || row.closePrice || 0));
                  if (!(c > 0)) continue;
                  const o = Math.round(Number(row.openPrice || c)) || c;
                  const h = Math.round(Number(row.highPrice || Math.max(o, c))) || Math.max(o, c);
                  const l = Math.round(Number(row.lowPrice || Math.min(o, c))) || Math.min(o, c);
                  const v = Math.round(Number(row.accumulatedTradingVolume || row.volume || 0)) || 0;
                  const prev = buckets.get(bKey);
                  if (!prev) {
                    buckets.set(bKey, { time: bKey, open: o, high: h, low: l, close: c, volume: v });
                  } else {
                    prev.high = Math.max(prev.high, h);
                    prev.low = Math.min(prev.low, l);
                    prev.close = c;
                    prev.volume = Math.max(prev.volume, v);
                  }
                }
                const sorted = Array.from(buckets.values()).sort((a, b) => a.time - b.time);
                if (sorted.length) bestBars = sorted;
              }
            }
          } catch (e) {}
        }
        return new Response(JSON.stringify({ ok: bestBars.length > 0, ticker: tkClean, interval, count: bestBars.length, candles: bestBars }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": bestBars.length ? "public, max-age=30" : "no-store" }
        });
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err), candles: [] }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    if (url.pathname === "/api/daily") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const tk = (url.searchParams.get("ticker") || "").trim();
      const mkt = (url.searchParams.get("market") || "KOSPI").toUpperCase();
      if (!tk) {
        return new Response(JSON.stringify({ ok: false, error: "ticker required" }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
        });
      }
      const isUsMkt = mkt === "US" || /^[A-Z]{1,5}(-[A-Z])?$/.test(tk);
      const suffixes = isUsMkt ? [""] : (mkt.includes("KOSDAQ") ? [".KQ", ".KS"] : [".KS", ".KQ"]);
      for (const sfx of suffixes) {
        try {
          const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(tk + sfx)}?range=1y&interval=1d`;
          const r = await fetchWithTimeout(yUrl, {
            headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" },
          });
          if (!r.ok) continue;
          const j = await r.json();
          const res = j && j.chart && j.chart.result && j.chart.result[0];
          if (!res || !res.timestamp || !res.timestamp.length) continue;
          const ts = res.timestamp;
          const q = (res.indicators && res.indicators.quote && res.indicators.quote[0]) || {};
          const byDate = new Map();
          for (let i = 0; i < ts.length; i++) {
            const c = q.close && q.close[i];
            if (c === null || c === undefined || c <= 0) continue;
            // KST(+9h) 기준 날짜로 변환 및 동일 날짜 중복 제거 (Lightweight Charts 중복 타임스탬프 에러 방지)
            const d = new Date((ts[i] + 9 * 3600) * 1000);
            const tStr = d.toISOString().slice(0, 10);
            const o = (q.open && q.open[i] != null) ? q.open[i] : c;
            const h = (q.high && q.high[i] != null) ? q.high[i] : Math.max(o, c);
            const l = (q.low && q.low[i] != null) ? q.low[i] : Math.min(o, c);
            const v = (q.volume && q.volume[i] != null) ? q.volume[i] : 0;
            const rnd = (val) => isUsMkt ? Number(val.toFixed(2)) : Math.round(val);
            byDate.set(tStr, { time: tStr, open: rnd(o), high: rnd(h), low: rnd(l), close: rnd(c), volume: Math.round(v) });
          }
          const candles = Array.from(byDate.values()).sort((a, b) => a.time.localeCompare(b.time));
          if (candles.length >= 5) {
            return new Response(JSON.stringify({ ok: true, symbol: tk + sfx, candles }), {
              status: 200,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=300" },
            });
          }
        } catch (e) {}
      }
      if (!isUsMkt) {
        try {
          const tkKr = tk.toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");
          const nfUrl = `https://fchart.stock.naver.com/sise.nhn?symbol=${encodeURIComponent(tkKr)}&timeframe=day&count=260&requestType=0`;
          const nr = await fetchWithTimeout(nfUrl, { headers: { "User-Agent": "Mozilla/5.0" } });
          if (nr.ok) {
            const xml = await nr.text();
            const byDate = new Map();
            const itemRe = /data="([0-9]{8})\|([0-9.]+)\|([0-9.]+)\|([0-9.]+)\|([0-9.]+)\|([0-9.]+)"/g;
            let im;
            while ((im = itemRe.exec(xml)) !== null) {
              const dt = im[1];
              const c = Math.round(Number(im[5]));
              if (!(c > 0)) continue;
              const o = Math.round(Number(im[2])) || c;
              const h = Math.round(Number(im[3])) || Math.max(o, c);
              const l = Math.round(Number(im[4])) || Math.min(o, c);
              const v = Math.round(Number(im[6])) || 0;
              const tStr = `${dt.slice(0, 4)}-${dt.slice(4, 6)}-${dt.slice(6, 8)}`;
              byDate.set(tStr, { time: tStr, open: o, high: h, low: l, close: c, volume: v });
            }
            const candles = Array.from(byDate.values()).sort((a, b) => a.time.localeCompare(b.time));
            if (candles.length >= 2) {
              return new Response(JSON.stringify({ ok: true, symbol: tkKr + ".NAVER", candles }), {
                status: 200,
                headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=300" },
              });
            }
          }
        } catch (e) {}
      }
      return new Response(JSON.stringify({ ok: false, error: "일봉 데이터를 찾지 못했습니다" }), {
        status: 404,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
      });
    }


    if (url.pathname === "/api/quotes") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const rawTks = (url.searchParams.get("tickers") || "").trim();
      const reqMkt = String(url.searchParams.get("market") || "").trim().toUpperCase();
      const usTickers = Array.from(
        new Set(
          rawTks
            .split(",")
            .map(s => s.trim().toUpperCase())
            .filter(s => /^[A-Z]{1,5}(-[A-Z])?$/.test(s))
        )
      ).slice(0, 15);
      if ((reqMkt === "US" || (!rawTks.match(/\d{6}/) && usTickers.length > 0)) && usTickers.length > 0) {
        const quotes = {};
        await Promise.all(usTickers.map(async (sym) => {
          try {
            const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?range=5d&interval=1d`;
            const r = await fetchWithTimeout(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
            if (!r.ok) return;
            const j = await r.json();
            const res = j?.chart?.result?.[0];
            if (!res) return;
            const meta = res.meta || {};
            const closes = (res.indicators?.quote?.[0]?.close || []).filter(v => v != null && Number.isFinite(v) && v > 0);
            const cur = Number.isFinite(meta.regularMarketPrice) && meta.regularMarketPrice > 0
              ? meta.regularMarketPrice
              : (closes.length ? closes[closes.length - 1] : NaN);
            let prev = Number.isFinite(meta.previousClose) && meta.previousClose > 0
              ? meta.previousClose
              : (Number.isFinite(meta.chartPreviousClose) && meta.chartPreviousClose > 0 ? meta.chartPreviousClose : NaN);
            if (closes.length >= 2) {
              const lastC = closes[closes.length - 1];
              const prevC = closes[closes.length - 2];
              if (Number.isFinite(cur) && Math.abs(lastC - cur) / Math.max(cur, 0.01) < 0.005) prev = prevC;
              else if (!Number.isFinite(prev)) prev = lastC;
            }
            if (!Number.isFinite(cur) || cur <= 0) return;
            const chgPct = (Number.isFinite(prev) && prev > 0) ? Number((((cur / prev) - 1) * 100).toFixed(2)) : 0;
            quotes[sym] = {
              price: Number(cur.toFixed(2)),
              chgPct,
              prevClose: Number.isFinite(prev) ? Number(prev.toFixed(2)) : 0,
              name: String(meta.shortName || meta.longName || sym),
              currency: "USD",
            };
          } catch (e) {}
        }));
        return new Response(JSON.stringify({ ok: true, market: "US", quotes, updatedAt: new Date().toISOString() }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=30" },
        });
      }
      const tickers = Array.from(
        new Set(
          rawTks
            .split(",")
            .map(s => s.trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"))
            .filter(s => /^[0-9A-Z]{6}$/.test(s))
        )
      ).slice(0, 30);

      if (!tickers.length) {
        return new Response(JSON.stringify({ ok: false, error: "tickers required", quotes: {} }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
        });
      }

      const quotes = {};
      const toNum = (v) => {
        if (v === null || v === undefined) return NaN;
        const n = Number(String(v).replace(/[^0-9.-]/g, ""));
        return Number.isFinite(n) ? n : NaN;
      };

      const nowKst = new Date(Date.now() + 9 * 3600 * 1000);
      const kstDay = nowKst.getUTCDay();
      const kstHm = nowKst.getUTCHours() * 100 + nowKst.getUTCMinutes();
      const isWeekday = kstDay >= 1 && kstDay <= 5;
      const topSession = !isWeekday
        ? "CLOSED"
        : (kstHm >= 800 && kstHm < 900)
          ? "NXT_PRE"
          : (kstHm >= 900 && kstHm < 1530)
            ? "KRX"
            : (kstHm >= 1530 && kstHm < 2000)
              ? "NXT_AFTER"
              : "CLOSED";

      const parseSignedChg = (rawPct, dirCode) => {
        let v = toNum(rawPct);
        if (!Number.isFinite(v)) return 0;
        const dc = String(dirCode || "");
        if ((dc === "4" || dc === "5") && v > 0) v = -v;
        if ((dc === "1" || dc === "2") && v < 0) v = Math.abs(v);
        return Number(v.toFixed(2));
      };

      const pickQuote = (d) => {
        const regPrice = toNum(d?.closePriceRaw ?? d?.closePrice);
        const regChg = parseSignedChg(d?.fluctuationsRatioRaw ?? d?.fluctuationsRatio, d?.compareToPreviousPrice?.code);
        const mktSt = String(d?.marketStatus || "");
        const over = d?.overMarketPriceInfo;
        const overPrice = toNum(over?.overPrice);
        const overType = String(over?.tradingSessionType || "");
        const overSt = String(over?.overMarketStatus || "");
        const useNxt =
          mktSt !== "OPEN" &&
          Number.isFinite(overPrice) && overPrice > 0 &&
          (
            overSt === "OPEN" ||
            (topSession === "NXT_PRE" && overType === "PRE_MARKET") ||
            (topSession === "NXT_AFTER" && overType === "AFTER_MARKET")
          );
        if (useNxt) {
          const overChg = parseSignedChg(over?.fluctuationsRatio, over?.compareToPreviousPrice?.code);
          const sess = overType === "PRE_MARKET" ? "NXT_PRE" : (overType === "AFTER_MARKET" ? "NXT_AFTER" : topSession);
          return {
            price: Math.round(overPrice),
            changePct: overChg,
            marketStatus: `NXT_${overType || "OVER"}`,
            session: sess,
            regularClose: Number.isFinite(regPrice) && regPrice > 0 ? Math.round(regPrice) : undefined,
          };
        }
        if (!Number.isFinite(regPrice) || regPrice <= 0) return null;
        return {
          price: Math.round(regPrice),
          changePct: regChg,
          marketStatus: mktSt,
          session: mktSt === "OPEN" ? "KRX" : "CLOSED",
        };
      };

      // 1) Primary: Naver domestic realtime batch endpoint (1-shot for all tickers, includes NXT overMarketPriceInfo)
      try {
        const batchUrl = `https://polling.finance.naver.com/api/realtime/domestic/stock/${tickers.join(",")}`;
        const r = await fetchWithTimeout(batchUrl, {
          headers: {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
            "Accept": "application/json",
            "Referer": "https://m.stock.naver.com/",
          },
        });
        if (r.ok) {
          const j = await r.json();
          const list = Array.isArray(j?.datas) ? j.datas : (Array.isArray(j) ? j : []);
          for (const d of list) {
            const code = String(d?.itemCode || d?.stockCode || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");
            if (!/^[0-9A-Z]{6}$/.test(code)) continue;
            const q = pickQuote(d);
            if (q) quotes[code] = q;
          }
        }
      } catch (e) {}

      // 2) Fallback: fetch any missing tickers in parallel from m.stock.naver.com/api/stock/{tk}/basic
      const missing = tickers.filter(tk => !quotes[tk]);
      if (missing.length) {
        await Promise.all(
          missing.map(async (tk) => {
            try {
              const r = await fetchWithTimeout(`https://m.stock.naver.com/api/stock/${tk}/basic`, {
                headers: {
                  "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
                  "Accept": "application/json",
                },
              });
              if (!r.ok) return;
              const d = await r.json();
              const q = pickQuote(d);
              if (q) quotes[tk] = q;
            } catch (e) {}
          })
        );
      }

      const hhmmss = nowKst.toISOString().slice(11, 19);
      return new Response(
        JSON.stringify({ ok: Object.keys(quotes).length > 0, count: Object.keys(quotes).length, kstTime: hhmmss, session: topSession, quotes }),
        {
          status: 200,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": "application/json;charset=utf-8",
            "Cache-Control": "no-store",
          },
        }
      );
    }


    if (url.pathname === "/api/krx-search") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const q = (url.searchParams.get("q") || "").trim();
      const sMkt = String(url.searchParams.get("market") || "").trim().toUpperCase();
      if (!q) {
        return new Response(JSON.stringify({ ok: true, items: [] }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
        });
      }
      if (sMkt === "US") {
        try {
          const yUrl = `https://query1.finance.yahoo.com/v1/finance/search?q=${encodeURIComponent(q)}&quotesCount=14&newsCount=0`;
          const r = await fetchWithTimeout(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
          if (r.ok) {
            const j = await r.json();
            const rawQ = Array.isArray(j?.quotes) ? j.quotes : [];
            const items = [];
            const seen = new Set();
            for (const it of rawQ) {
              const sym = String(it?.symbol || "").trim().toUpperCase();
              const qt = String(it?.quoteType || "").toUpperCase();
              if (!/^[A-Z]{1,5}(-[A-Z])?$/.test(sym) || seen.has(sym)) continue;
              if (qt && !["EQUITY", "ETF"].includes(qt)) continue;
              const nm = String(it?.shortname || it?.longname || sym).trim();
              seen.add(sym);
              items.push({ t: sym, n: nm, m: "US" });
              if (items.length >= 14) break;
            }
            return new Response(JSON.stringify({ ok: true, items }), {
              status: 200,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=300" },
            });
          }
        } catch (e) {}
        return new Response(JSON.stringify({ ok: false, items: [] }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
        });
      }
      try {
        const acUrl = `https://ac.stock.naver.com/ac?q=${encodeURIComponent(q)}&target=stock`;
        const r = await fetchWithTimeout(acUrl, {
          headers: {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
            "Referer": "https://m.stock.naver.com/",
          },
        });
        if (r.ok) {
          const j = await r.json();
          const raw = Array.isArray(j?.items) ? j.items : [];
          const items = [];
          for (const it of raw) {
            const code = String(it?.code || "").trim();
            const name = String(it?.name || "").trim();
            const typeCode = String(it?.typeCode || it?.market || "").toUpperCase();
            if (!/^\d{6}$/.test(code) || !name) continue;
            if (it?.nationCode && String(it.nationCode).toUpperCase() !== "KOR") continue;
            const mkt = typeCode.includes("KOSDAQ") ? "KOSDAQ" : (typeCode.includes("KONEX") ? "KONEX" : "KOSPI");
            items.push({ t: code, n: name, m: mkt });
            if (items.length >= 15) break;
          }
          return new Response(JSON.stringify({ ok: true, items }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=300" },
          });
        }
      } catch (e) {}
      return new Response(JSON.stringify({ ok: false, items: [] }), {
        status: 200,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
      });
    }

    if (url.pathname === "/api/stock") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      try {
        const rawTk = (url.searchParams.get("ticker") || "").trim();
        const rawMkt = (url.searchParams.get("market") || "KOSPI").toUpperCase();
        if (!rawTk) {
          return new Response(JSON.stringify({ ok: false, error: "ticker required" }), {
            status: 400,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
          });
        }
        const isUs = rawMkt === "US" || /^[A-Za-z]{1,5}(-[A-Za-z])?$/.test(rawTk);
        const tk = isUs ? rawTk.toUpperCase() : rawTk.trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");

        const toNum = (v) => {
          if (v === null || v === undefined) return NaN;
          const cleaned = String(v).replace(/[^0-9.\-]/g, "");
          if (!cleaned || cleaned === "-" || cleaned === "." || cleaned === "-.") return NaN;
          const n = Number(cleaned);
          return Number.isFinite(n) ? n : NaN;
        };
        const fmtEok = (v) => {
          if (!Number.isFinite(v)) return "—";
          return Math.round(v).toLocaleString("ko-KR") + "억";
        };
        const naverHdrs = {
          "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
          "Accept": "application/json",
        };
        const sectionErrors = [];

        async function fetchYahooWeekly(ticker, mktHint) {
          const suffixes = isUs ? [""] : (mktHint.includes("KOSDAQ") ? [".KQ", ".KS"] : [".KS", ".KQ"]);
          for (const sfx of suffixes) {
            try {
              const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker + sfx)}?range=3y&interval=1wk`;
              const r = await fetchWithTimeout(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
              if (!r.ok) continue;
              const j = await r.json();
              const res = j?.chart?.result?.[0];
              if (!res?.timestamp?.length) continue;
              const ts = res.timestamp;
              const q = res.indicators?.quote?.[0] || {};
              const meta = res.meta || {};
              const byDate = new Map();
              for (let i = 0; i < ts.length; i++) {
                const c = q.close?.[i];
                if (c == null || !Number.isFinite(c) || c <= 0 || !Number.isFinite(ts[i])) continue;
                const d = new Date((ts[i] + 9 * 3600) * 1000);
                if (Number.isNaN(d.getTime())) continue;
                const tStr = d.toISOString().slice(0, 10);
                const o = q.open?.[i] != null && Number.isFinite(q.open[i]) ? q.open[i] : c;
                const h = q.high?.[i] != null && Number.isFinite(q.high[i]) ? q.high[i] : Math.max(o, c);
                const l = q.low?.[i] != null && Number.isFinite(q.low[i]) ? q.low[i] : Math.min(o, c);
                const v = q.volume?.[i] != null && Number.isFinite(q.volume[i]) ? q.volume[i] : 0;
                const rnd = (val) => isUs ? Number(val.toFixed(2)) : Math.round(val);
                byDate.set(tStr, { time: tStr, open: rnd(o), high: rnd(h), low: rnd(l), close: rnd(c), volume: Math.round(v) });
              }
              const bars = Array.from(byDate.values()).sort((a, b) => a.time.localeCompare(b.time));
              if (bars.length >= 10) {
                return { bars, symbol: ticker + sfx, metaName: meta.shortName || meta.longName || ticker };
              }
            } catch (e) {}
          }
          if (!isUs) {
            try {
              const nfUrl = `https://fchart.stock.naver.com/sise.nhn?symbol=${encodeURIComponent(ticker)}&timeframe=week&count=160&requestType=0`;
              const nr = await fetchWithTimeout(nfUrl, { headers: { "User-Agent": "Mozilla/5.0" } });
              if (nr.ok) {
                const xml = await nr.text();
                const byDate = new Map();
                const itemRe = /data="([0-9]{8})\|([0-9.]+)\|([0-9.]+)\|([0-9.]+)\|([0-9.]+)\|([0-9.]+)"/g;
                let im;
                while ((im = itemRe.exec(xml)) !== null) {
                  const dt = im[1];
                  const c = Math.round(Number(im[5]));
                  if (!(c > 0)) continue;
                  const o = Math.round(Number(im[2])) || c;
                  const h = Math.round(Number(im[3])) || Math.max(o, c);
                  const l = Math.round(Number(im[4])) || Math.min(o, c);
                  const v = Math.round(Number(im[6])) || 0;
                  const tStr = `${dt.slice(0, 4)}-${dt.slice(4, 6)}-${dt.slice(6, 8)}`;
                  byDate.set(tStr, { time: tStr, open: o, high: h, low: l, close: c, volume: v });
                }
                const bars = Array.from(byDate.values()).sort((a, b) => a.time.localeCompare(b.time));
                if (bars.length >= 2) {
                  return { bars, symbol: ticker + ".NAVER", metaName: ticker };
                }
              }
            } catch (e) {}
          }
          return { bars: [], symbol: ticker, metaName: ticker };
        }

        const fmtUsdM = (v, compact = false) => {
          if (!Number.isFinite(v)) return "—";
          const abs = Math.abs(v);
          const sign = v < 0 ? "-" : "";
          if (abs >= 1000) return `${sign}$${(abs / 1000).toFixed(compact ? 1 : 2)}B`;
          return `${sign}$${Math.round(abs).toLocaleString("en-US")}M`;
        };
        const toQuarterLabel = (yr, mo) => {
          const mNum = parseInt(mo, 10) || 1;
          const qn = mNum <= 3 ? 1 : (mNum <= 6 ? 2 : (mNum <= 9 ? 3 : 4));
          return `${yr} ${qn}Q`;
        };

        async function fetchNaverJson(path) {
          try {
            const r = await fetchWithTimeout(`https://m.stock.naver.com/api/stock/${tk}/${path}`, { headers: naverHdrs });
            if (!r.ok) {
              sectionErrors.push(`${path}:HTTP${r.status}`);
              return null;
            }
            return await r.json();
          } catch (e) {
            sectionErrors.push(`${path}:${String(e)}`);
            return null;
          }
        }

        async function fetchYahooDailyQuote(ticker) {
          try {
            const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker)}?range=1y&interval=1d&events=div`;
            const r = await fetchWithTimeout(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
            if (!r.ok) return null;
            const j = await r.json();
            const res = j?.chart?.result?.[0];
            if (!res) return null;
            const meta = res.meta || {};
            const closes = (res.indicators?.quote?.[0]?.close || []).filter(v => v != null && Number.isFinite(v) && v > 0);
            const cur = Number.isFinite(meta.regularMarketPrice) && meta.regularMarketPrice > 0
              ? meta.regularMarketPrice
              : (closes.length ? closes[closes.length - 1] : NaN);
            let prev = Number.isFinite(meta.previousClose) && meta.previousClose > 0
              ? meta.previousClose
              : (Number.isFinite(meta.chartPreviousClose) && meta.chartPreviousClose > 0 ? meta.chartPreviousClose : NaN);
            if (closes.length >= 2) {
              const lastC = closes[closes.length - 1];
              const prevC = closes[closes.length - 2];
              if (Number.isFinite(cur) && Math.abs(lastC - cur) / Math.max(cur, 0.01) < 0.005) {
                prev = prevC;
              } else if (!Number.isFinite(prev)) {
                prev = lastC;
              }
            }
            // [v80.63] TTM 배당수익률 실측 계산 (최근 365일 배당 합계 / 현재가)
            let divYieldPct = null;
            try {
              const divs = res.events?.dividends;
              if (divs && typeof divs === "object" && Number.isFinite(cur) && cur > 0) {
                const cutoffSec = Math.floor(Date.now() / 1000) - (366 * 86400);
                let ttmDiv = 0;
                for (const d of Object.values(divs)) {
                  const amt = Number(d?.amount);
                  const dt = Number(d?.date || 0);
                  if (Number.isFinite(amt) && amt > 0 && (dt === 0 || dt >= cutoffSec)) {
                    ttmDiv += amt;
                  }
                }
                if (ttmDiv > 0) {
                  divYieldPct = Number(((ttmDiv / cur) * 100).toFixed(2));
                }
              }
            } catch (e) {}
            return {
              price: Number.isFinite(cur) ? Number(cur.toFixed(2)) : NaN,
              prevClose: Number.isFinite(prev) ? Number(prev.toFixed(2)) : NaN,
              exchangeName: String(meta.exchangeName || ""),
              divYieldPct,
            };
          } catch (e) {
            sectionErrors.push("yDaily:" + String(e));
            return null;
          }
        }

        async function fetchYahooUsFinancials(ticker) {
          try {
            const nowSec = Math.floor(Date.now() / 1000) + 86400;
            const startSec = nowSec - Math.floor(4.5 * 365 * 86400);
            const yUrl = `https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/${encodeURIComponent(ticker)}?type=quarterlyTotalRevenue,quarterlyOperatingIncome,quarterlyNetIncome,quarterlyStockholdersEquity,forwardPeRatio,trailingPeRatio,trailingPbRatio&period1=${startSec}&period2=${nowSec}`;
            const r = await fetchWithTimeout(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
            if (!r.ok) {
              sectionErrors.push(`yFin:HTTP${r.status}`);
              return null;
            }
            const j = await r.json();
            const results = Array.isArray(j?.timeseries?.result) ? j.timeseries.result : [];
            const byDate = new Map();
            const netIncByDate = new Map();
            const equityByDate = new Map();
            let fwdPeNum = null;
            let trailPeNum = null;
            let pbNum = null;
            const pickLatestRaw = (arr, minV, maxV) => {
              if (!Array.isArray(arr) || !arr.length) return null;
              const sorted = arr
                .filter(it => it && Number.isFinite(it?.reportedValue?.raw))
                .sort((a, b) => String(a.asOfDate || "").localeCompare(String(b.asOfDate || "")));
              for (let i = sorted.length - 1; i >= 0; i--) {
                const v = Number(sorted[i].reportedValue.raw);
                if (Number.isFinite(v) && v > minV && v < maxV) return v;
              }
              return null;
            };
            for (const block of results) {
              if (!block || typeof block !== "object") continue;
              const revArr = Array.isArray(block.quarterlyTotalRevenue) ? block.quarterlyTotalRevenue : [];
              for (const item of revArr) {
                const dt = String(item?.asOfDate || "").slice(0, 10);
                const raw = item?.reportedValue?.raw;
                if (!/^\d{4}-\d{2}-\d{2}$/.test(dt) || !Number.isFinite(raw)) continue;
                const entry = byDate.get(dt) || { time: dt, rev: null, op: null };
                entry.rev = Math.round(raw / 1e6);
                byDate.set(dt, entry);
              }
              const opArr = Array.isArray(block.quarterlyOperatingIncome) ? block.quarterlyOperatingIncome : [];
              for (const item of opArr) {
                const dt = String(item?.asOfDate || "").slice(0, 10);
                const raw = item?.reportedValue?.raw;
                if (!/^\d{4}-\d{2}-\d{2}$/.test(dt) || !Number.isFinite(raw)) continue;
                const entry = byDate.get(dt) || { time: dt, rev: null, op: null };
                entry.op = Math.round(raw / 1e6);
                byDate.set(dt, entry);
              }
              const niArr = Array.isArray(block.quarterlyNetIncome) ? block.quarterlyNetIncome : [];
              for (const item of niArr) {
                const dt = String(item?.asOfDate || "").slice(0, 10);
                const raw = item?.reportedValue?.raw;
                if (/^\d{4}-\d{2}-\d{2}$/.test(dt) && Number.isFinite(raw)) netIncByDate.set(dt, raw);
              }
              const eqArr = Array.isArray(block.quarterlyStockholdersEquity) ? block.quarterlyStockholdersEquity : [];
              for (const item of eqArr) {
                const dt = String(item?.asOfDate || "").slice(0, 10);
                const raw = item?.reportedValue?.raw;
                if (/^\d{4}-\d{2}-\d{2}$/.test(dt) && Number.isFinite(raw) && raw > 0) equityByDate.set(dt, raw);
              }
              if (fwdPeNum == null) fwdPeNum = pickLatestRaw(block.forwardPeRatio, 0, 1000);
              if (trailPeNum == null) trailPeNum = pickLatestRaw(block.trailingPeRatio, 0, 1000);
              if (pbNum == null) pbNum = pickLatestRaw(block.trailingPbRatio, 0, 500);
            }
            let roePct = null;
            try {
              const niDates = Array.from(netIncByDate.keys()).sort();
              const eqDates = Array.from(equityByDate.keys()).sort();
              if (niDates.length >= 4 && eqDates.length >= 1) {
                const ttmNi = niDates.slice(-4).reduce((s, d) => s + netIncByDate.get(d), 0);
                const latestEq = equityByDate.get(eqDates[eqDates.length - 1]);
                if (latestEq > 0) {
                  roePct = Number(((ttmNi / latestEq) * 100).toFixed(1));
                }
              }
            } catch (e) {}
            const rows = Array.from(byDate.values())
              .filter(x => x.rev !== null || x.op !== null)
              .sort((a, b) => a.time.localeCompare(b.time))
              .map(x => {
                const yr = x.time.slice(0, 4);
                const mo = x.time.slice(5, 7);
                return {
                  time: x.time,
                  q: `${yr}.${mo}`,
                  label: toQuarterLabel(yr, mo),
                  rev: x.rev != null ? x.rev : 0,
                  op: x.op != null ? x.op : 0,
                  isEstimate: false,
                };
              });
            if (!rows.length && fwdPeNum == null && trailPeNum == null && pbNum == null && roePct == null) return null;
            const out = rows.slice();
            out.valuation = { fwdPeNum, trailPeNum, pbNum, roePct };
            return out;
          } catch (e) {
            sectionErrors.push("yFin:" + String(e));
            return null;
          }
        }

        async function fetchNaverUsBundle(ticker) {
          try {
            const symCandidates = [`${ticker}.O`, `${ticker}.N`, `${ticker}.A`];
            const basicResults = await Promise.all(symCandidates.map(async (sym) => {
              try {
                const r = await fetchWithTimeout(`https://api.stock.naver.com/stock/${encodeURIComponent(sym)}/basic`, { headers: naverHdrs });
                if (!r.ok) return null;
                const data = await r.json();
                if (data && (data.closePrice || data.stockName)) return { sym, data };
                return null;
              } catch (e) {
                return null;
              }
            }));
            const hit = basicResults.find(Boolean);
            if (!hit) return { basic: null, integ: null, finQ: null };
            const [integ, finQ] = await Promise.all([
              fetchWithTimeout(`https://api.stock.naver.com/stock/${encodeURIComponent(hit.sym)}/integration`, { headers: naverHdrs })
                .then(r => r.ok ? r.json() : null).catch(() => null),
              fetchWithTimeout(`https://api.stock.naver.com/stock/${encodeURIComponent(hit.sym)}/finance/quarter`, { headers: naverHdrs })
                .then(r => r.ok ? r.json() : null).catch(() => null),
            ]);
            return { basic: hit.data, integ, finQ };
          } catch (e) {
            sectionErrors.push("naverUs:" + String(e));
            return { basic: null, integ: null, finQ: null };
          }
        }

        const [yRes, krBasic, krInteg, krFinQ, trend, usDaily, usYFin, usNaver] = await Promise.all([
          fetchYahooWeekly(tk, rawMkt),
          isUs ? Promise.resolve(null) : fetchNaverJson("basic"),
          isUs ? Promise.resolve(null) : fetchNaverJson("integration"),
          isUs ? Promise.resolve(null) : fetchNaverJson("finance/quarter"),
          isUs ? Promise.resolve(null) : fetchNaverJson("trend?pageSize=60&page=1"),
          isUs ? fetchYahooDailyQuote(tk) : Promise.resolve(null),
          isUs ? fetchYahooUsFinancials(tk) : Promise.resolve(null),
          isUs ? fetchNaverUsBundle(tk) : Promise.resolve(null),
        ]);
        const basic = isUs ? (usNaver?.basic || null) : krBasic;
        const integ = isUs ? (usNaver?.integ || null) : krInteg;
        const finQ = isUs ? (usNaver?.finQ || null) : krFinQ;

        const bars = Array.isArray(yRes?.bars) ? yRes.bars : [];
        if (!bars.length && !basic) {
          return new Response(JSON.stringify({ ok: false, error: "종목 데이터를 찾지 못했습니다.", _errors: sectionErrors }), {
            status: 404,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
          });
        }

        const closes = bars.map(b => b.close);
        const highs = bars.map(b => b.high);
        const sma = (arr, idx, win) => {
          if (idx + 1 < win) return null;
          let s = 0;
          for (let k = idx - win + 1; k <= idx; k++) s += arr[k];
          return s / win;
        };
        const trs = bars.map((b, i) => {
          if (i === 0) return b.high - b.low;
          const pc = closes[i - 1];
          return Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
        });
        const roundKrxTick = (v) => {
          if (!Number.isFinite(v)) return 0;
          const p = Math.round(v);
          if (p <= 0) return 0;
          const step = p < 2000 ? 1 : p < 5000 ? 5 : p < 20000 ? 10 : p < 50000 ? 50 : p < 200000 ? 100 : p < 500000 ? 500 : 1000;
          return Math.round(p / step) * step;
        };
        let prevStopB = 0;
        let prevStopHard = 0;
        const stopFloor = isUs ? 0.01 : 0;
        const weeklyCandles = bars.map((b, i) => {
          const m4 = sma(closes, i, 4);
          const m13 = sma(closes, i, 13);
          const m26 = sma(closes, i, 26);
          const m52 = sma(closes, i, 52);
          const atr = sma(trs, i, Math.min(14, i + 1)) || (b.high - b.low);
          const rnd = (val) => val == null ? null : (isUs ? Number(val.toFixed(2)) : Math.round(val));
          // [v82.25] 한·미 공통 B안 방어선 (Close20 - 2.5×ATR14, 3.5×ATR 백스톱, 미반올림 래칫, KR 호가단위 / US 소수2자리)
          let close20 = closes[i];
          for (let k = Math.max(0, i - 19); k <= i; k++) close20 = Math.max(close20, closes[k]);
          const rawB = Math.max(stopFloor, close20 - 2.5 * atr);
          const rawHard = Math.max(stopFloor, close20 - 3.5 * atr);
          const aligned = (m4 != null && m13 != null && m26 != null && m52 != null && m4 >= m13 && m13 >= m26 && m26 >= m52);
          const curBRaw = (aligned && prevStopB > 0 && b.close >= prevStopB) ? Math.max(prevStopB, rawB) : rawB;
          const curHardRaw = (aligned && prevStopHard > 0 && b.close >= prevStopHard) ? Math.max(prevStopHard, rawHard) : rawHard;
          const curB = isUs ? Number(curBRaw.toFixed(2)) : roundKrxTick(curBRaw);
          const curHard = isUs
            ? Number(Math.min(curBRaw, curHardRaw).toFixed(2))
            : (curB > 0 ? Math.min(curB, roundKrxTick(curHardRaw)) : 0);
          prevStopB = curBRaw;
          prevStopHard = curHardRaw;
          return {
            time: b.time, open: b.open, high: b.high, low: b.low, close: b.close, volume: b.volume,
            ma4: rnd(m4), ma13: rnd(m13), ma26: rnd(m26), ma52: rnd(m52),
            trailingStop: curB, tstopHard: curHard,
          };
        });

        let alignWeeks = 0;
        for (let i = weeklyCandles.length - 1; i >= 0; i--) {
          const w = weeklyCandles[i];
          if (w.ma4 != null && w.ma13 != null && w.ma26 != null && w.ma52 != null && w.ma4 >= w.ma13 && w.ma13 >= w.ma26 && w.ma26 >= w.ma52) alignWeeks++;
          else break;
        }

        const lastBar = weeklyCandles[weeklyCandles.length - 1] || {};
        const prevBar = weeklyCandles[weeklyCandles.length - 2] || lastBar;
        const basicPrice = toNum(basic?.closePrice);
        const yDailyPrice = usDaily && Number.isFinite(usDaily.price) && usDaily.price > 0 ? usDaily.price : NaN;
        const lastCloseNum = Number.isFinite(basicPrice) && basicPrice > 0
          ? (isUs ? Number(basicPrice.toFixed(2)) : Math.round(basicPrice))
          : (Number.isFinite(yDailyPrice) ? yDailyPrice : (lastBar.close || 0));
        let chgPct = toNum(basic?.fluctuationsRatio);
        if (Number.isFinite(chgPct)) {
          const dirCode = String(basic?.compareToPreviousPrice?.code || "");
          if ((dirCode === "4" || dirCode === "5") && chgPct > 0) chgPct = -chgPct;
          if ((dirCode === "1" || dirCode === "2") && chgPct < 0) chgPct = Math.abs(chgPct);
        } else if (isUs && usDaily && Number.isFinite(usDaily.prevClose) && usDaily.prevClose > 0 && lastCloseNum > 0) {
          chgPct = Number((((lastCloseNum / usDaily.prevClose) - 1) * 100).toFixed(2));
        } else if (prevBar.close > 0 && lastCloseNum > 0) {
          chgPct = Number((((lastCloseNum / prevBar.close) - 1) * 100).toFixed(2));
        } else {
          chgPct = 0;
        }

        const tail52 = highs.slice(-52);
        const high52 = tail52.length ? Math.max(...tail52) : lastCloseNum;
        const dist52wHighPct = high52 > 0 ? Number((((lastCloseNum / high52) - 1) * 100).toFixed(1)) : 0;
        const stopNum = Number(lastBar.trailingStop || 0) > 0 ? Number(lastBar.trailingStop) : 0; // [v82.22 P2] 0.92 대체값 제거 — 산출 불가 시 0
        const fmtPx = (v) => isUs
          ? ("$" + Number(v || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }))
          : (Math.round(Number(v || 0)).toLocaleString("ko-KR") + "원");

        // 1) Integration (marketCap, PER, PBR, consensus)
        let marketCapStr = "—";
        let consensusData = null;
        try {
          const infos = [
            ...(Array.isArray(integ?.totalInfos) ? integ.totalInfos : []),
            ...(Array.isArray(basic?.stockItemTotalInfos) ? basic.stockItemTotalInfos : []),
          ];
          const isValidMetricStr = (s) => {
            const t = String(s || "").trim();
            return Boolean(t && t !== "N/A" && t !== "-" && t !== "—" && t !== "0" && t !== "0.00배" && t !== "0배");
          };
          const findInfo = (codes, keyRegex = null) => {
            const codeList = Array.isArray(codes) ? codes : [codes];
            for (const code of codeList) {
              const hit = infos.find(x => x && x.code === code && isValidMetricStr(x.value));
              if (hit) return String(hit.value).trim();
            }
            if (keyRegex) {
              const hit = infos.find(x => x && keyRegex.test(String(x.key || "")) && isValidMetricStr(x.value));
              if (hit) return String(hit.value).trim();
            }
            return "";
          };
          const fmtRatioVal = (raw, suffix) => {
            const s = String(raw || "").trim();
            if (!s) return "";
            if (s.endsWith(suffix)) return s;
            const n = toNum(s);
            return Number.isFinite(n) ? `${n.toFixed(suffix === "배" ? 1 : 2)}${suffix}` : s;
          };
          const yVal = (isUs && usYFin && usYFin.valuation) ? usYFin.valuation : {};
          marketCapStr = findInfo(["marketValue", "marketValueHangeul"], /시가총액/) || "—";
          const cnsPerStr = findInfo(["cnsPer", "forwardPer", "fwdPer"], /추정\s*PER|선행\s*PER|Fwd\s*PER/i);
          const perStr = findInfo(["per", "trailingPer"], /^PER(\(|$|\s)/i);
          let bestPerStr = cnsPerStr || "";
          if (!bestPerStr && Number.isFinite(yVal.fwdPeNum)) {
            bestPerStr = `${yVal.fwdPeNum.toFixed(1)}배`;
          } else if (!bestPerStr && perStr) {
            bestPerStr = fmtRatioVal(perStr, "배");
          } else if (!bestPerStr && Number.isFinite(yVal.trailPeNum)) {
            bestPerStr = `${yVal.trailPeNum.toFixed(1)}배 (TTM)`;
          } else if (bestPerStr) {
            bestPerStr = fmtRatioVal(bestPerStr, "배");
          }

          let pbrStr = findInfo(["pbr", "trailingPbr"], /^PBR(\(|$|\s)/i);
          if (pbrStr) pbrStr = fmtRatioVal(pbrStr, "배");
          else if (Number.isFinite(yVal.pbNum)) pbrStr = `${yVal.pbNum.toFixed(2)}배`;

          let roeStr = findInfo(["roe"], /^ROE(\(|$|\s)/i);
          if (roeStr) {
            const rn = toNum(roeStr);
            roeStr = Number.isFinite(rn) ? `${rn.toFixed(1)}%` : roeStr;
          } else if (Number.isFinite(yVal.roePct)) {
            roeStr = `${yVal.roePct.toFixed(1)}%`;
          }

          let divStr = findInfo(["dividendYieldRatio", "dividendYield", "divYield"], /배당수익률/);
          if (divStr) {
            const dn = toNum(divStr);
            divStr = Number.isFinite(dn) ? `${dn.toFixed(2)}%` : divStr;
          } else if (isUs && Number.isFinite(usDaily?.divYieldPct)) {
            divStr = `${usDaily.divYieldPct.toFixed(2)}%`;
          }

          const cons = (integ && typeof integ === "object" && integ.consensusInfo) ? integ.consensusInfo : {};
          const tp = toNum(cons.priceTargetMean);
          const hasTp = Number.isFinite(tp) && tp > 0;
          const hasPer = Boolean(bestPerStr && bestPerStr !== "N/A" && bestPerStr !== "-");
          const hasPbr = Boolean(pbrStr && pbrStr !== "N/A" && pbrStr !== "-");
          const hasRoe = Boolean(roeStr && roeStr !== "N/A" && roeStr !== "-");
          const hasDiv = Boolean(divStr && divStr !== "N/A" && divStr !== "-");
          // Compute peer/sector PER if industryCompareInfo exists
          let sectorPerStr = "—";
          let perDiffText = "";
          try {
            const peers = Array.isArray(integ?.industryCompareInfo) ? integ.industryCompareInfo : [];
            const peerPers = peers.map(p => toNum(p?.per)).filter(v => Number.isFinite(v) && v > 0 && v < 200);
            if (peerPers.length) {
              const avgPeerPer = peerPers.reduce((a, b) => a + b, 0) / peerPers.length;
              sectorPerStr = `${avgPeerPer.toFixed(1)}배`;
              const myPerNum = toNum(bestPerStr);
              if (Number.isFinite(myPerNum) && myPerNum > 0) {
                const diffPct = ((myPerNum / avgPeerPer) - 1) * 100;
                perDiffText = diffPct <= -10 ? `업종 대비 ${Math.abs(diffPct).toFixed(0)}% 저평가`
                  : (diffPct >= 10 ? `업종 대비 +${diffPct.toFixed(0)}% 프리미엄` : "업종 평균 수준");
              }
            }
          } catch (e) {}
          if (hasTp || hasPer || hasPbr || hasRoe || hasDiv) {
            const upside = (hasTp && lastCloseNum > 0) ? (((tp / lastCloseNum) - 1) * 100) : 0;
            const recNum = toNum(cons.recommMean);
            const ratingLbl = Number.isFinite(recNum)
              ? (recNum >= 4.0 ? "매수(BUY)" : (recNum >= 3.0 ? "중립(HOLD)" : "매도(SELL)"))
              : "";
            consensusData = {
              targetPrice: hasTp ? fmtPx(tp) : "—",
              targetPriceNum: hasTp ? (isUs ? Number(tp.toFixed(2)) : Math.round(tp)) : 0,
              upsideText: hasTp ? `${upside >= 0 ? "+" : ""}${upside.toFixed(1)}%` : "—",
              upsidePct: hasTp ? Number(upside.toFixed(1)) : 0,
              rating: ratingLbl,
              ratingText: cons.recommMean ? `투자의견 ${cons.recommMean}` : (hasTp ? "컨센서스" : "밸류에이션"),
              fwdPer: hasPer ? bestPerStr : "—",
              pbr: hasPbr ? pbrStr : "—",
              roe: hasRoe ? roeStr : "—",
              divYield: hasDiv ? divStr : "—",
              sectorPer: sectorPerStr,
              perDiffText,
              analystCount: cons.analystCount || "",
            };
          }
        } catch (e) { sectionErrors.push("integ:" + String(e)); }

        // 2) Quarterly Finance (earningsDetail)
        let earningsDetail = null;
        try {
          if (isUs && Array.isArray(usYFin) && usYFin.length) {
            const actuals = usYFin;
            const latest = actuals[actuals.length - 1];
            const yoyBase = actuals.length >= 5 ? actuals[actuals.length - 5] : null;
            const revYoY = (yoyBase && yoyBase.rev > 0) ? (((latest.rev / yoyBase.rev) - 1) * 100) : null;
            const opYoY = (yoyBase && yoyBase.op > 0) ? (((latest.op / yoyBase.op) - 1) * 100) : null;
            const hist12 = actuals.slice(-12).map((it, idx, arr) => ({
              ...it,
              prevOp: idx >= 4 ? arr[idx - 4].op : null,
            }));
            earningsDetail = {
              unit: "USD_M",
              periodLabel: latest.label,
              consolidation: "연결",
              revValue: fmtUsdM(latest.rev, false),
              revYoY: revYoY != null ? `${revYoY >= 0 ? "+" : ""}${revYoY.toFixed(1)}%` : "—",
              revPositive: revYoY == null ? true : revYoY >= 0,
              opValue: fmtUsdM(latest.op, false),
              opYoY: opYoY != null ? `${opYoY >= 0 ? "+" : ""}${opYoY.toFixed(1)}%` : (latest.op >= 0 ? "흑자" : "적자"),
              opPositive: opYoY != null ? opYoY >= 0 : latest.op >= 0,
              opYoYText: opYoY != null ? `영익 ${opYoY >= 0 ? "+" : ""}${opYoY.toFixed(1)}%` : `영익 ${fmtUsdM(latest.op, false)}`,
              history12Q: hist12,
              future4Q: [],
            };
          } else if (finQ && finQ.financeInfo && typeof finQ.financeInfo === "object") {
            const trList = Array.isArray(finQ.financeInfo.trTitleList) ? finQ.financeInfo.trTitleList : [];
            const rowList = Array.isArray(finQ.financeInfo.rowList) ? finQ.financeInfo.rowList : [];
            const revRow = rowList.find(r => r && ["매출액", "영업수익", "순영업수익", "이자수익", "보험수익"].includes(String(r.title || "").trim()))
              || rowList.find(r => r && (String(r.title || "").includes("매출액") || String(r.title || "").includes("영업수익")));
            const opRow = rowList.find(r => r && String(r.title || "").trim() === "영업이익")
              || rowList.find(r => r && String(r.title || "").includes("영업이익") && !String(r.title || "").includes("률"));

            const getCellNum = (row, k) => {
              if (!row || !row.columns || typeof row.columns !== "object" || row.columns[k] == null) return NaN;
              const cell = row.columns[k];
              const raw = (typeof cell === "object" && cell !== null) ? cell.value : cell;
              return toNum(raw);
            };

            const keysOrdered = trList.length
              ? trList.map(c => ({ key: String(c?.key || ""), title: String(c?.title || ""), isCons: String(c?.isConsensus || "") === "Y" }))
              : Object.keys((opRow && opRow.columns) || (revRow && revRow.columns) || {}).sort().map(k => ({ key: k, title: k, isCons: k.endsWith("E") }));

            const qMap = new Map();
            for (const col of keysOrdered) {
              const key = col.key;
              if (!key) continue;
              const m = (key + " " + col.title).match(/(\d{4})[./-]?(\d{2})/);
              if (!m) continue;
              const yr = m[1], mo = m[2];
              const timeStr = `${yr}-${mo}-28`;
              const revV = getCellNum(revRow, key);
              const opV = getCellNum(opRow, key);
              if (!Number.isFinite(revV) && !Number.isFinite(opV)) continue;
              const isEst = col.isCons || key.endsWith("E");
              qMap.set(timeStr, {
                time: timeStr,
                q: `${yr}.${mo}`, label: `${yr}.${mo}`,
                rev: Number.isFinite(revV) ? Math.round(revV) : 0,
                op: Number.isFinite(opV) ? Math.round(opV) : 0,
                isEstimate: isEst,
              });
            }
            const allQ = Array.from(qMap.values()).sort((a, b) => a.time.localeCompare(b.time));
            if (allQ.length) {
              const actuals = allQ.filter(x => !x.isEstimate);
              const estimates = allQ.filter(x => x.isEstimate);
              const latest = actuals[actuals.length - 1] || allQ[allQ.length - 1];
              const yoyBase = actuals.length >= 5 ? actuals[actuals.length - 5] : null;
              const revYoY = (yoyBase && yoyBase.rev > 0) ? (((latest.rev / yoyBase.rev) - 1) * 100) : null;
              const opYoY = (yoyBase && yoyBase.op > 0) ? (((latest.op / yoyBase.op) - 1) * 100) : null;
              const hist12 = actuals.slice(-12).map((it, idx, arr) => ({
                ...it,
                prevOp: idx >= 4 ? arr[idx - 4].op : null,
              }));
              const fmtFinAmt = isUs ? (v => fmtUsdM(v, false)) : fmtEok;
              earningsDetail = {
                ...(isUs ? { unit: "USD_M" } : {}),
                periodLabel: latest.label,
                consolidation: "연결",
                revValue: fmtFinAmt(latest.rev),
                revYoY: revYoY != null ? `${revYoY >= 0 ? "+" : ""}${revYoY.toFixed(1)}%` : "—",
                revPositive: revYoY == null ? true : revYoY >= 0,
                opValue: fmtFinAmt(latest.op),
                opYoY: opYoY != null ? `${opYoY >= 0 ? "+" : ""}${opYoY.toFixed(1)}%` : (latest.op >= 0 ? "흑자" : "적자"),
                opPositive: opYoY != null ? opYoY >= 0 : latest.op >= 0,
                opYoYText: opYoY != null ? `영익 ${opYoY >= 0 ? "+" : ""}${opYoY.toFixed(1)}%` : `영익 ${fmtFinAmt(latest.op)}`,
                history12Q: hist12,
                future4Q: estimates.slice(0, 4),
              };
              if (estimates.length) {
                if (!consensusData) {
                  consensusData = { targetPrice: "—", targetPriceNum: 0, upsideText: "—", upsidePct: 0, fwdPer: "—", pbr: "—", ratingText: "추정치" };
                }
                consensusData.future4Q = estimates.slice(0, 4);
              }
            }
          }
        } catch (e) { sectionErrors.push("finQ:" + String(e)); }

        // 3) 60D Investor Trend (investorDetail)
        let investorDetail = null;
        try {
          let trendRows = Array.isArray(trend)
            ? trend
            : (Array.isArray(trend?.dealTrendInfos) ? trend.dealTrendInfos : (Array.isArray(trend?.result) ? trend.result : []));
          if (trendRows.length < 5 && Array.isArray(integ?.dealTrendInfos) && integ.dealTrendInfos.length) {
            trendRows = integ.dealTrendInfos;
          }
          if (trendRows.length >= 2) {
            const byDt = new Map();
            for (const row of trendRows.slice(0, 65)) {
              if (!row || typeof row !== "object") continue;
              const rawDt = String(row.bizdate || row.localTradedAt || "").replace(/[^0-9]/g, "").slice(0, 8);
              if (rawDt.length !== 8) continue;
              const dt = `${rawDt.slice(0, 4)}-${rawDt.slice(4, 6)}-${rawDt.slice(6, 8)}`;
              const px = Math.abs(toNum(row.closePrice)) || lastCloseNum || 0;
              const fSh = toNum(row.foreignerPureBuyQuant) || 0;
              const iSh = toNum(row.organPureBuyQuant) || 0;
              const fPct = toNum(row.foreignerHoldRatio);
              byDt.set(dt, {
                dt, px, fEok: (fSh * px) / 1e8, iEok: (iSh * px) / 1e8,
                fPct: Number.isFinite(fPct) ? fPct : null,
              });
            }
            const ordered = Array.from(byDt.values()).sort((a, b) => a.dt.localeCompare(b.dt)).slice(-60);
            if (ordered.length >= 2) {
              let cumF = 0, cumI = 0, lastForPct = 0;
              const series60D = [];
              const dailyF = [], dailyI = [];
              for (const r of ordered) {
                if (r.fPct !== null) lastForPct = r.fPct;
                cumF += r.fEok;
                cumI += r.iEok;
                dailyF.push(r.fEok);
                dailyI.push(r.iEok);
                series60D.push({
                  time: r.dt,
                  foreignPct: Number(lastForPct.toFixed(2)),
                  instDailyEok: Number(r.iEok.toFixed(1)),
                  instCumEok: Number(cumI.toFixed(1)),
                });
              }
              const sumTail = (arr, n) => arr.slice(-n).reduce((a, b) => a + b, 0);
              const streakOf = (arr) => {
                if (!arr.length) return { pos: true, txt: "중립" };
                const lastPos = arr[arr.length - 1] >= 0;
                let cnt = 0;
                for (let k = arr.length - 1; k >= 0; k--) {
                  if ((arr[k] >= 0) === lastPos) cnt++;
                  else break;
                }
                return { pos: lastPos, txt: `${cnt}일 연속 ${lastPos ? "순매수" : "순매도"}` };
              };
              const fmtNet = (v) => `${v >= 0 ? "+" : ""}${Math.round(v).toLocaleString("ko-KR")}억`;
              const f5 = sumTail(dailyF, 5), f20 = sumTail(dailyF, 20), f60 = sumTail(dailyF, 60);
              const i5 = sumTail(dailyI, 5), i20 = sumTail(dailyI, 20), i60 = sumTail(dailyI, 60);
              const stF = streakOf(dailyF), stI = streakOf(dailyI);
              const hr20 = series60D[Math.max(0, series60D.length - 20)].foreignPct;
              const hrDiff = Number((lastForPct - hr20).toFixed(2));
              const bothBuy = f20 > 0 && i20 > 0;
              const summaryBadge = bothBuy
                ? `외인·기관 20일 동반 순매수 (${fmtNet(f20 + i20)})`
                : (f20 > 0 ? `외국인 20일 순매수 ${fmtNet(f20)}` : (i20 > 0 ? `기관 20일 순매수 ${fmtNet(i20)}` : `20일 수급 관망 (외 ${fmtNet(f20)} · 기 ${fmtNet(i20)})`));
              investorDetail = {
                summaryBadge,
                actors: [
                  { name: "기관 (연기금·투신·사모)", role: `최근 60일 누적 ${fmtNet(i60)}`, streakText: stI.txt, streakPositive: stI.pos, net5d: fmtNet(i5), net20d: fmtNet(i20) },
                  { name: "외국인 수급", role: `현재 외인지분 ${lastForPct.toFixed(2)}% (20일 ${hrDiff >= 0 ? "+" : ""}${hrDiff.toFixed(2)}%p)`, streakText: stF.txt, streakPositive: stF.pos, net5d: fmtNet(f5), net20d: fmtNet(f20) },
                  { name: "외인+기관 합산", role: "스마트머니 동반 유입 여부", streakText: (i5 > 0 && f5 > 0) ? "쌍끌이 유입" : (i5 > 0 ? "기관 주도" : (f5 > 0 ? "외인 주도" : "혼조/유출")), streakPositive: (i5 + f5) > 0, net5d: fmtNet(i5 + f5), net20d: fmtNet(i20 + f20) },
                ],
                series60D,
              };
            }
          }
        } catch (e) { sectionErrors.push("trend:" + String(e)); }

        const stockName = isUs ? String(yRes.metaName || basic?.stockNameEng || basic?.stockName || tk).trim() : String(basic?.stockName || yRes.metaName || tk).trim();
        const exch = isUs ? "US" : (String(basic?.stockExchangeType?.name || rawMkt).toUpperCase().includes("KOSDAQ") ? "KOSDAQ" : "KOSPI");
        const alignedLabel = alignWeeks > 0 ? `주봉 정배열 ${alignWeeks}주` : "비정배열 · 실시간 조회";

        // [v81.70] 실시간 전종목 검색 간이 12점 채점 (주봉·변동성·거래대금·시총·과열 기준)
        const _isFullAligned = (w) => w && w.ma4 != null && w.ma13 != null && w.ma26 != null && w.ma52 != null && w.ma4 >= w.ma13 && w.ma13 >= w.ma26 && w.ma26 >= w.ma52;
        let prepWeeks = 0;
        for (let i = weeklyCandles.length - 1 - alignWeeks; i >= 0 && prepWeeks < 52; i--) {
          if (!_isFullAligned(weeklyCandles[i])) prepWeeks++;
          else break;
        }
        const _ma52Now = lastBar.ma52 || 0;
        const _ma52Prev = (weeklyCandles[Math.max(0, weeklyCandles.length - 5)] || {}).ma52 || _ma52Now;
        const _ma52Rising = _ma52Now >= _ma52Prev * 0.995;
        const _notOverheated = !(lastBar.ma26 > 0 && lastBar.ma4 > 0 && (lastBar.ma4 / lastBar.ma26) > 1.25)
          && !(lastBar.ma13 > 0 && lastCloseNum > 0 && (lastCloseNum / lastBar.ma13) > 1.22);
        const _cvOf = (arr) => {
          if (!arr.length) return 1;
          const m = arr.reduce((a, b) => a + b, 0) / arr.length;
          if (m <= 0) return 1;
          const v = arr.reduce((a, b) => a + (b - m) * (b - m), 0) / arr.length;
          return Math.sqrt(v) / m;
        };
        const _cRecent = closes.slice(-12);
        const _cPrior = closes.slice(-24, -12);
        const _cvContracted = _cRecent.length >= 8 && (_cvOf(_cRecent) <= 0.09 || (_cPrior.length >= 8 && _cvOf(_cRecent) < _cvOf(_cPrior) * 0.92));
        const _wkTurns = weeklyCandles.slice(-20).map(w => (Number(w.close) || 0) * (Number(w.volume) || 0)).filter(v => v > 0);
        const _turn4 = _wkTurns.slice(-4).length ? _wkTurns.slice(-4).reduce((a, b) => a + b, 0) / _wkTurns.slice(-4).length : 0;
        const _turn20 = _wkTurns.length ? _wkTurns.reduce((a, b) => a + b, 0) / _wkTurns.length : 0;
        const _volRecovered = _turn20 > 0 && _turn4 >= _turn20 * 1.05;
        const _avgDailyTurnEok = isUs ? (_turn4 / 5 / 1e6) : (_turn4 / 5 / 1e8);
        const _parseMcapEok = (s) => {
          const t = String(s || "").replace(/,/g, "");
          if (isUs) {
            const tm = t.match(/([0-9.]+)\s*T/i); if (tm) return Number(tm[1]) * 1000;
            const bm = t.match(/([0-9.]+)\s*B/i); if (bm) return Number(bm[1]);
            const mm = t.match(/([0-9.]+)\s*M/i); if (mm) return Number(mm[1]) / 1000;
            return 0;
          }
          const jo = t.match(/(\d+)\s*조/);
          const eok = t.match(/(\d+)\s*억/);
          return (jo ? Number(jo[1]) * 10000 : 0) + (eok ? Number(eok[1]) : 0);
        };
        const _mcapUnit = _parseMcapEok(marketCapStr);
        const _mcapPass = isUs ? (_mcapUnit >= 1) : (_mcapUnit >= 1000);
        const _turnPass = isUs ? (_avgDailyTurnEok >= 5) : (_avgDailyTurnEok >= 50);

        const _s1 = alignWeeks === 0 ? 0.0 : (alignWeeks <= 6 ? 3.0 : (alignWeeks <= 10 ? 1.8 : 1.0));
        const _s2 = alignWeeks === 0 ? 0.0 : (prepWeeks >= 25 ? 3.0 : (prepWeeks >= 20 ? 2.5 : (prepWeeks >= 15 ? 1.5 : 0.5)));
        const _s3 = dist52wHighPct >= -10 ? 2.0 : (dist52wHighPct >= -22 ? 1.5 : (dist52wHighPct >= -35 ? 1.0 : 0.0));
        const _s4 = _cvContracted ? 1.0 : 0.0;
        const _s5 = _volRecovered ? 1.0 : 0.0;
        const _s6 = _notOverheated ? 1.0 : 0.0;
        const _bTurn = _turnPass ? 0.5 : 0.0;
        const _bMcap = _mcapPass ? 0.5 : 0.0;
        const _liveTotal = Number(Math.max(0.0, Math.min(12.0, _s1 + _s2 + _s3 + _s4 + _s5 + _s6 + _bTurn + _bMcap)).toFixed(1));
        const _isLiveB = (alignWeeks >= 1 && alignWeeks <= 6) && (prepWeeks >= 20) && _notOverheated && _ma52Rising;
        const _liveGrade = alignWeeks === 0 ? "비정배열" : (_isLiveB ? "B(간이)" : "W(간이)");
        const _liveScoreBreakdown = [
          { label: alignWeeks > 0 ? `정배열 경과 (${alignWeeks}주)` : "비정배열 (미충족)", score: `${_s1}/3`, passed: _s1 >= 1.8 },
          { label: alignWeeks > 0 ? `준비기간 (${prepWeeks}주)` : `기반 형성 중 (${prepWeeks}주)`, score: `${_s2}/3`, passed: _s2 >= 1.5 },
          { label: "변동성 수축", score: `${_s4}/1`, passed: _s4 > 0 },
          { label: "거래대금 회복", score: `${_s5}/1`, passed: _s5 > 0 },
          { label: `52주 추세강도 (${dist52wHighPct >= 0 ? "+" : ""}${dist52wHighPct}%)`, score: `${_s3}/2`, passed: _s3 >= 1.5 },
          { label: _notOverheated ? "과열 아님" : "단기 과열 주의", score: `${_s6}/1`, passed: _s6 > 0 },
          { label: "보너스: 거래대금 가점", score: `${_bTurn}/0.5`, passed: _bTurn > 0 },
          { label: "보너스: 시총 가점", score: `${_bMcap}/0.5`, passed: _bMcap > 0 },
        ];
        const _liveGradeReason = `실시간 간이 채점 · 총점 ${_liveTotal}점/12 · ${alignedLabel} · 준비 ${prepWeeks}주 · 시총 ${marketCapStr} · 52주 고점대비 ${dist52wHighPct >= 0 ? "+" : ""}${dist52wHighPct}% (전종목 상대RS 미반영)`;

        const stockObj = {
          id: (isUs ? "US-SEARCH-" : "KR-SEARCH-") + tk,
          country: isUs ? "US" : "KR",
          currency: isUs ? "USD" : "KRW",
          stage: "search",
          name: stockName,
          ticker: tk,
          exchange: exch,
          price: lastCloseNum,
          lastClose: fmtPx(lastCloseNum),
          priceText: fmtPx(lastCloseNum),
          changePct: chgPct,
          changeText: `${chgPct >= 0 ? "+" : ""}${chgPct.toFixed(2)}%`,
          priceStandard: isUs ? "Yahoo 실시간 주봉" : "KRX · 네이버 실시간 조회",
          priceDate: lastBar.time || new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10),
          industry: isUs ? "US Listed" : `${exch} 상장사`,
          subIndustry: alignedLabel,
          rightBadge: _liveGrade,
          rightBadgeType: _isLiveB ? "BUY" : "WATCH",
          alignWeeks,
          prepWeeks,
          score: _liveTotal,
          scoreBreakdown: _liveScoreBreakdown,
          gradeReason: _liveGradeReason,
          statusLabel: alignedLabel,
          sectorRank: `${exch} 전종목 검색`,
          marketCap: marketCapStr,
          mcapText: marketCapStr,
          dist52wHighPct,
          trailingStopPrice: stopNum > 0 ? fmtPx(stopNum) : "산출 불가",
          trailingStopHardPrice: (Number(lastBar.tstopHard || 0) > 0 ? fmtPx(Number(lastBar.tstopHard)) : "산출 불가"),
          buyBand: { tier1: fmtPx(lastCloseNum), tier2: fmtPx(lastBar.ma4 || lastCloseNum) },
          weeklyCandles: weeklyCandles.slice(-115),
          earningsDetail,
          consensusData,
          investorDetail,
          supplyLine: investorDetail ? investorDetail.summaryBadge : "",
          aiSummary: `${stockName}(${tk}) 실시간 조회 결과입니다. 현재 주봉 ${alignedLabel}, 실시간 간이 점수 ${_liveTotal}/12, 52주 고점 대비 ${dist52wHighPct >= 0 ? "+" : ""}${dist52wHighPct}%, 주봉 ATR 방어선은 ${stopNum > 0 ? fmtPx(stopNum) : "산출 불가"}입니다.`,
        };

        const cacheHdr = (earningsDetail && (isUs || investorDetail)) ? "public, max-age=180" : "no-store";
        return new Response(JSON.stringify({ ok: true, stock: stockObj, _errors: sectionErrors }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": cacheHdr },
        });
      } catch (fatalErr) {
        return new Response(JSON.stringify({ ok: false, error: "worker_exception: " + String(fatalErr) }), {
          status: 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
        });
      }
    }


    // [v71.2] 동종 업계(Peer) 밸류에이션·대장주 비교 API (/api/peers?ticker=005930)
    if (url.pathname === "/api/peers") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const tk = String(url.searchParams.get("ticker") || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");
      if (!/^[0-9A-Z]{6}$/.test(tk)) {
        return new Response(JSON.stringify({ ok: false, error: "Invalid ticker", peers: [] }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const naverHdrs = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://m.stock.naver.com/"
      };
      try {
        const r = await fetchWithTimeout(`https://m.stock.naver.com/api/stock/${tk}/integration`, {
          headers: naverHdrs,
          cf: { cacheTtl: 3600, cacheEverything: true }
        });
        if (!r.ok) {
          return new Response(JSON.stringify({ ok: false, error: `HTTP ${r.status}`, peers: [] }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
          });
        }
        const j = await r.json();
        const rawPeers = Array.isArray(j?.industryCompareInfo) ? j.industryCompareInfo : [];
        const toNum = (v) => Number(String(v ?? "").replace(/[^0-9.\-]/g, ""));
        const cleanVal = (v) => {
          const s = String(v ?? "").trim();
          return (!s || s === "N/A" || s === "-" || s === "null" || s === "undefined") ? "—" : s;
        };
        const basePeers = rawPeers.slice(0, 6).map(p => {
          const code = String(p.itemCode || p.reutersCode || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");
          const name = String(p.stockName || p.itemName || "").trim();
          const price = toNum(p.closePrice);
          let chgPct = toNum(p.fluctuationsRatio);
          const dir = String((p.compareToPreviousPrice && p.compareToPreviousPrice.code) || "");
          if ((dir === "4" || dir === "5") && chgPct > 0) chgPct = -chgPct;
          if ((dir === "1" || dir === "2") && chgPct < 0) chgPct = Math.abs(chgPct);
          return {
            code,
            name,
            price: isFinite(price) && price > 0 ? Math.round(price) : 0,
            changePct: isFinite(chgPct) ? Number(chgPct.toFixed(2)) : 0,
            marketCap: cleanVal(p.marketValue || p.marketCap),
            per: cleanVal(p.per),
            pbr: cleanVal(p.pbr),
            roe: cleanVal(p.roe)
          };
        }).filter(x => x.name && /^\d{6}$/.test(x.code));

        // [v71.5] 네이버 industryCompareInfo에 PER/PBR이 누락되는 경우 각 피어 /integration totalInfos를 병렬 보강
        const extractInfo = (infos, codeKey) => {
          const hit = (Array.isArray(infos) ? infos : []).find(it => it && it.code === codeKey);
          return cleanVal(hit && hit.value);
        };
        const peers = await Promise.all(basePeers.map(async (bp) => {
          if (bp.per !== "—" && bp.pbr !== "—" && bp.marketCap !== "—") return bp;
          try {
            const pj = (bp.code === tk)
              ? j
              : await fetchWithTimeout(`https://m.stock.naver.com/api/stock/${bp.code}/integration`, {
                  headers: naverHdrs,
                  cf: { cacheTtl: 3600, cacheEverything: true }
                }).then(pr => pr.ok ? pr.json() : null).catch(() => null);
            const infos = pj && pj.totalInfos;
            if (Array.isArray(infos)) {
              const cnsPer = extractInfo(infos, "cnsPer");
              const curPer = extractInfo(infos, "per");
              const curPbr = extractInfo(infos, "pbr");
              const curMcap = extractInfo(infos, "marketValue");
              if (bp.per === "—") bp.per = cnsPer !== "—" ? cnsPer : curPer;
              if (bp.pbr === "—") bp.pbr = curPbr;
              if (bp.marketCap === "—") bp.marketCap = curMcap;
            }
          } catch (e) {}
          return bp;
        }));
        return new Response(JSON.stringify({ ok: true, ticker: tk, count: peers.length, peers }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=3600" }
        });
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err), peers: [] }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    // [v71.0] 개별 종목 -> 편입 ETF 역검색 API (/api/etf-reverse?ticker=005930)
    if (url.pathname === "/api/etf-reverse") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const tk = String(url.searchParams.get("ticker") || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0");
      if (!/^[0-9A-Z]{6}$/.test(tk)) {
        return new Response(JSON.stringify({ ok: false, error: "Invalid ticker", etfs: [] }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const naverHdrs = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://m.stock.naver.com/"
      };
      try {
        let rawList = [];
        try {
          const r1 = await fetchWithTimeout(`https://m.stock.naver.com/api/stock/${tk}/etf?pageSize=10&page=1`, {
            headers: naverHdrs,
            cf: { cacheTtl: 3600, cacheEverything: true }
          });
          if (r1.ok) {
            const j1 = await r1.json();
            rawList = Array.isArray(j1) ? j1 : (Array.isArray(j1?.etfList) ? j1.etfList : (Array.isArray(j1?.stocks) ? j1.stocks : []));
          }
        } catch (e) {}
        if (!rawList.length) {
          try {
            const r2 = await fetchWithTimeout(`https://m.stock.naver.com/api/stock/${tk}/integration`, {
              headers: naverHdrs,
              cf: { cacheTtl: 3600, cacheEverything: true }
            });
            if (r2.ok) {
              const j2 = await r2.json();
              if (Array.isArray(j2?.etfList)) rawList = j2.etfList;
            }
          } catch (e) {}
        }
        const toNum = (v) => Number(String(v ?? "").replace(/[^0-9.\-]/g, ""));
        const etfs = rawList.map(x => {
          const code = String(x.itemCode || x.reutersCode || x.stockCode || "").replace(/[^0-9A-Za-z]/g, "").slice(0, 6);
          const name = String(x.itemName || x.stockName || x.name || "").trim();
          const weight = toNum(x.weight ?? x.etfWeight ?? x.holdingRatio ?? x.ratio ?? 0);
          const price = toNum(x.closePrice ?? x.nowVal ?? x.price ?? 0);
          let chgPct = toNum(x.fluctuationsRatio ?? x.changeRate ?? 0);
          const dir = String((x.compareToPreviousPrice && x.compareToPreviousPrice.code) || "");
          if ((dir === "4" || dir === "5") && chgPct > 0) chgPct = -chgPct;
          if ((dir === "1" || dir === "2") && chgPct < 0) chgPct = Math.abs(chgPct);
          return {
            code,
            name,
            weight: isFinite(weight) && weight > 0 ? Number(weight.toFixed(2)) : 0,
            price: isFinite(price) && price > 0 ? Math.round(price) : 0,
            changePct: isFinite(chgPct) ? Number(chgPct.toFixed(2)) : 0
          };
        }).filter(x => x.name && x.code).sort((a, b) => (b.weight || 0) - (a.weight || 0)).slice(0, 6);

        return new Response(JSON.stringify({ ok: true, ticker: tk, count: etfs.length, etfs }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=3600" }
        });
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err), etfs: [] }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    if (url.pathname === "/api/etf") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      try {
        const mkt = (url.searchParams.get("market") || "KR").toUpperCase() === "US" ? "US" : "KR";
        const ETF_LIST = mkt === "US" ? [
          { t: "SPY",  n: "S&P 500 (SPY)",       cat: "INDEX",  sym: "SPY" },
          { t: "QQQ",  n: "나스닥 100 (QQQ)",     cat: "INDEX",  sym: "QQQ" },
          { t: "IWM",  n: "러셀 2000 (IWM)",      cat: "INDEX",  sym: "IWM" },
          { t: "DIA",  n: "다우존스 30 (DIA)",    cat: "INDEX",  sym: "DIA" },
          { t: "SMH",  n: "반도체 (SMH)",         cat: "SECTOR", sym: "SMH" },
          { t: "XLK",  n: "정보기술 (XLK)",       cat: "SECTOR", sym: "XLK" },
          { t: "XLF",  n: "금융 (XLF)",           cat: "SECTOR", sym: "XLF" },
          { t: "XLI",  n: "산업재 (XLI)",         cat: "SECTOR", sym: "XLI" },
          { t: "XLE",  n: "에너지 (XLE)",         cat: "SECTOR", sym: "XLE" },
          { t: "XLV",  n: "헬스케어 (XLV)",       cat: "SECTOR", sym: "XLV" },
          { t: "XLU",  n: "유틸리티 (XLU)",       cat: "SECTOR", sym: "XLU" },
          { t: "XLY",  n: "임의소비재 (XLY)",     cat: "SECTOR", sym: "XLY" },
          { t: "TLT",  n: "미 국채 20년+ (TLT)",  cat: "ASSET",  sym: "TLT" },
          { t: "GLD",  n: "금 현물 (GLD)",        cat: "ASSET",  sym: "GLD" },
          { t: "SLV",  n: "은 현물 (SLV)",        cat: "ASSET",  sym: "SLV" },
          { t: "IBIT", n: "비트코인 현물 (IBIT)", cat: "ASSET",  sym: "IBIT" },
        ] : [
          { t: "069500", n: "KODEX 200",               cat: "INDEX",  sym: "069500.KS" },
          { t: "229200", n: "KODEX 코스닥150",          cat: "INDEX",  sym: "229200.KS" },
          { t: "091160", n: "KODEX 반도체",             cat: "SECTOR", sym: "091160.KS" },
          { t: "466920", n: "SOL 조선TOP3플러스",       cat: "SECTOR", sym: "466920.KS" },
          { t: "449450", n: "PLUS K방산",               cat: "SECTOR", sym: "449450.KS" },
          { t: "487240", n: "KODEX AI전력핵심설비",     cat: "SECTOR", sym: "487240.KS" },
          { t: "305720", n: "KODEX 2차전지산업",        cat: "SECTOR", sym: "305720.KS" },
          { t: "091180", n: "KODEX 자동차",             cat: "SECTOR", sym: "091180.KS" },
          { t: "244580", n: "KODEX 바이오",             cat: "SECTOR", sym: "244580.KS" },
          { t: "091170", n: "KODEX 은행",               cat: "SECTOR", sym: "091170.KS" },
          { t: "102970", n: "KODEX 증권",               cat: "SECTOR", sym: "102970.KS" },
          { t: "305080", n: "TIGER 미국채10년선물",     cat: "ASSET",  sym: "305080.KS" },
          { t: "132030", n: "KODEX 골드선물(H)",        cat: "ASSET",  sym: "132030.KS" },
          { t: "360750", n: "TIGER 미국S&P500",         cat: "INDEX",  sym: "360750.KS" },
        ];

        const fetchOneEtf = async (item) => {
          try {
            const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(item.sym)}?range=1y&interval=1d`;
            const r = await fetchWithTimeout(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
            if (!r.ok) return null;
            const j = await r.json();
            const res = j?.chart?.result?.[0];
            const ts = Array.isArray(res?.timestamp) ? res.timestamp : [];
            const q = res?.indicators?.quote?.[0] || {};
            const byDt = new Map();
            for (let i = 0; i < ts.length; i++) {
              const cv = q.close?.[i];
              if (cv == null || !Number.isFinite(cv) || cv <= 0 || !Number.isFinite(ts[i])) continue;
              const dt = new Date((ts[i] + 9 * 3600) * 1000).toISOString().slice(0, 10);
              const hv = (q.high?.[i] != null && Number.isFinite(q.high[i])) ? q.high[i] : cv;
              byDt.set(dt, { c: cv, h: hv });
            }
            const bars = Array.from(byDt.entries()).sort((a, b) => a[0].localeCompare(b[0])).map(x => x[1]);
            if (bars.length < 10) return null;
            const rawC = bars.map(b => b.c);
            const rawH = bars.map(b => b.h);
            const last = rawC[rawC.length - 1];
            const pct = (ago) => {
              const idx = rawC.length - 1 - ago;
              if (idx < 0 || rawC[idx] <= 0) return null;
              return Number((((last / rawC[idx]) - 1) * 100).toFixed(1));
            };
            const avgTail = (w) => rawC.length >= w ? rawC.slice(-w).reduce((a, b) => a + b, 0) / w : null;
            const ma20 = avgTail(20), ma60 = avgTail(60), ma120 = avgTail(120);
            const r1w = pct(5), r1m = pct(21), r3m = pct(63), r6m = pct(126);
            let trend = "WEAK";
            if (ma20 && ma60 && ma120 && ma20 >= ma60 && ma60 >= ma120 && last >= ma20 * 0.98) trend = "ALIGNED";
            else if (ma20 && last >= ma20 && (r1m === null || r1m > 0)) trend = "UP";
            const hi52 = rawH.length ? Math.max(...rawH) : last;
            const dist52w = hi52 > 0 ? Number((((last / hi52) - 1) * 100).toFixed(1)) : 0;
            return {
              t: item.t,
              n: item.n,
              cat: item.cat,
              m: mkt === "US" ? "US" : "KOSPI",
              c: mkt === "US" ? Number(last.toFixed(2)) : Math.round(last),
              r1w,
              r1m,
              r3m,
              r6m,
              dist52w,
              trend,
            };
          } catch (e) {
            return null;
          }
        };

        const rawItems = await Promise.all(ETF_LIST.map(fetchOneEtf));
        const items = rawItems.filter(Boolean);
        return new Response(JSON.stringify({
          ok: items.length > 0,
          market: mkt,
          updatedAt: new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 16).replace("T", " ") + " KST",
          items,
        }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": items.length ? "public, max-age=1800" : "no-store" },
        });
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err), items: [] }), {
          status: 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
        });
      }
    }



    // [v70.29] 라이브 전광판 6대 지표 실시간 시세 API (/api/nw-quotes) — CORS·단위 오류 없이 서버 병렬 조회
    if (url.pathname === "/api/nw-quotes") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const force = url.searchParams.get("refresh") === "1";
      const fetchYahooSpot = async (sym) => {
        try {
          const r = await fetchWithTimeout(`https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=1d&range=5d`, {
            headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" },
            cf: force ? { cacheTtl: 0, cacheEverything: false } : { cacheTtl: 30, cacheEverything: true }
          });
          if (!r.ok) return null;
          const j = await r.json();
          const r0 = ((j.chart || {}).result || [null])[0];
          const meta = (r0 && r0.meta) || {};
          // [v80.9] Yahoo range=5d에서 meta.chartPreviousClose는 5~6거래일 전 종가이므로 전일 종가 계산에서 배제
          const tsArr = (r0 && Array.isArray(r0.timestamp)) ? r0.timestamp : [];
          const rawCloses = ((((r0 && r0.indicators) || {}).quote || [{}])[0].close || []);
          const bars = [];
          for (let i = 0; i < rawCloses.length; i++) {
            const v = Number(rawCloses[i]);
            if (isFinite(v) && v > 0) bars.push({ t: Number(tsArr[i] || 0), c: v });
          }
          const price = Number(meta.regularMarketPrice || (bars.length ? bars[bars.length - 1].c : 0));
          if (!isFinite(price) || price <= 0) return null;
          let prev = Number(meta.regularMarketPreviousClose || meta.previousClose || 0);
          if (!isFinite(prev) || prev <= 0 || Math.abs(prev - price) < 1e-9) {
            if (bars.length >= 2) {
              const lastBar = bars[bars.length - 1];
              const mktTime = Number(meta.regularMarketTime || 0);
              const sameDay = mktTime > 0 && lastBar.t > 0 && Math.abs(mktTime - lastBar.t) < 18 * 3600;
              const samePrice = Math.abs(price - lastBar.c) / Math.max(price, 1e-9) < 1e-5;
              prev = (sameDay || samePrice) ? bars[bars.length - 2].c : lastBar.c;
            } else {
              prev = Number(meta.chartPreviousClose || price);
            }
          }
          if (!isFinite(prev) || prev <= 0) prev = price;
          const chg = price - prev;
          const chgPct = prev > 0 ? (chg / prev) * 100 : 0;
          return { price: Number(price.toFixed(2)), chg: Number(chg.toFixed(2)), chgPct: Number(chgPct.toFixed(2)) };
        } catch (e) { return null; }
      };
      const fetchNaverKpi200Spot = async () => {
        try {
          const r = await fetchWithTimeout("https://m.stock.naver.com/api/index/KPI200/basic", {
            headers: {
              "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
              "Accept": "application/json", "Referer": "https://m.stock.naver.com/"
            },
            cf: force ? { cacheTtl: 0, cacheEverything: false } : { cacheTtl: 30, cacheEverything: true }
          });
          if (!r.ok) return null;
          const j = await r.json();
          const p = Number(String(j.closePrice || "0").replace(/,/g, ""));
          if (!isFinite(p) || p <= 0) return null;
          let chg = Number(String(j.compareToPreviousClosePrice || "0").replace(/,/g, ""));
          let pct = Number(String(j.fluctuationsRatio || "0").replace(/,/g, ""));
          const dir = String((j.compareToPreviousPrice && j.compareToPreviousPrice.code) || "");
          if ((dir === "4" || dir === "5") && pct > 0) { pct = -pct; chg = -Math.abs(chg); }
          if ((dir === "1" || dir === "2") && pct < 0) { pct = Math.abs(pct); chg = Math.abs(chg); }
          return { price: Number(p.toFixed(2)), chg: Number(chg.toFixed(2)), chgPct: Number(pct.toFixed(2)) };
        } catch (e) { return null; }
      };

      const [ewy, ks200, sox, qqq, krw, wti] = await Promise.all([
        fetchYahooSpot("EWY"),
        fetchNaverKpi200Spot().then(v => v || fetchYahooSpot("^KS200")),
        fetchYahooSpot("^SOX"),
        fetchYahooSpot("QQQ"),
        fetchYahooSpot("KRW=X"),
        fetchYahooSpot("CL=F"),
      ]);
      const quotes = {};
      if (ewy) quotes.k200_night = ewy;
      if (ks200) quotes.kospi200_spot = ks200;
      if (sox) quotes.sox_index = sox;
      if (qqq) quotes.nq_futures = qqq;
      if (krw) quotes.usdkrw_night = krw;
      if (wti) quotes.wti_oil = wti;

      const kstTime = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(11, 16);
      return new Response(JSON.stringify({ ok: Object.keys(quotes).length > 0, kstTime, quotes }), {
        status: 200,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": force ? "no-store" : "public, max-age=30" }
      });
    }

    // [v69.5] 라이브 전광판 한국식 1년 일봉 캔들 API (/api/nw-daily?sym=EWY|^KS200|^SOX|QQQ|KRW=X|CL=F)
    if (url.pathname === "/api/nw-daily") {
      try {
        const rawSym = String(url.searchParams.get("sym") || "").trim();
        const symAliasMap = {
          "AMEX:EWY": "EWY", "k200_night": "EWY",
          "KRX:KOSPI200": "^KS200", "kospi200_spot": "^KS200",
          "INDEXNASDAQ:SOX": "^SOX", "NASDAQ:SOX": "^SOX", "sox_index": "^SOX",
          "NASDAQ:QQQ": "QQQ", "nq_futures": "QQQ",
          "FX_IDC:USDKRW": "KRW=X", "usdkrw_night": "KRW=X",
          "TVC:USOIL": "CL=F", "NYMEX:CL1!": "CL=F", "wti_oil": "CL=F",
        };
        const mappedSym = symAliasMap[rawSym] || rawSym;
        const allowedSyms = new Set(["EWY", "^KS200", "^SOX", "QQQ", "KRW=X", "CL=F", "^GSPC", "^IXIC", "SOXX", "DX-Y.NYB"]);
        const sym = allowedSyms.has(mappedSym) ? mappedSym : "EWY";
        // [v70.28] 코스피200(^KS200)은 Yahoo 1년 일봉이 1봉만 반환되는 경우가 있어 네이버 공식 KPI200 일봉 API(5페이지=300거래일) 최우선 사용
        if (sym === "^KS200") {
          try {
            const naverHdrs = {
              "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
              "Accept": "application/json, text/plain, */*",
              "Referer": "https://m.stock.naver.com/"
            };
            const pages = await Promise.all([1, 2, 3, 4, 5].map(pg =>
              fetchWithTimeout(`https://m.stock.naver.com/api/index/KPI200/price?pageSize=60&page=${pg}`, { headers: naverHdrs })
                .then(r => r.ok ? r.json() : [])
                .catch(() => [])
            ));
            const byDateN = new Map();
            const numOf = (v) => Number(String(v || "0").replace(/,/g, ""));
            for (const arr of pages) {
              if (!Array.isArray(arr)) continue;
              for (const r of arr) {
                if (!r || typeof r !== "object") continue;
                const dt = String(r.localTradedAt || "").slice(0, 10);
                const c = numOf(r.closePrice);
                if (dt.length !== 10 || !isFinite(c) || c <= 0) continue;
                const o = numOf(r.openPrice) || c;
                const h = numOf(r.highPrice) || Math.max(o, c);
                const l = numOf(r.lowPrice) || Math.min(o, c);
                byDateN.set(dt, {
                  time: dt,
                  open: Number(o.toFixed(2)),
                  high: Number(h.toFixed(2)),
                  low: Number(l.toFixed(2)),
                  close: Number(c.toFixed(2))
                });
              }
            }
            const barsN = Array.from(byDateN.values()).sort((a, b) => a.time.localeCompare(b.time)).slice(-260);
            if (barsN.length >= 20) {
              const closesN = [];
              const avgN = (arr, n) => arr.length >= n ? Number((arr.slice(-n).reduce((s, x) => s + x, 0) / n).toFixed(2)) : null;
              const seriesN = barsN.map(b => {
                closesN.push(b.close);
                return { ...b, ma5: avgN(closesN, 5), ma20: avgN(closesN, 20), ma60: avgN(closesN, 60), ma120: avgN(closesN, 120) };
              });
              return new Response(JSON.stringify({ ok: true, sym, source: "naver-kpi200", series: seriesN }), {
                status: 200,
                headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=300" }
              });
            }
          } catch (e) {}
        }
        const yUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=1d&range=1y`;
        const resp = await fetchWithTimeout(yUrl, {
          headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" }
        });
        if (!resp.ok) {
          return new Response(JSON.stringify({ ok: false, error: `Yahoo HTTP ${resp.status}`, series: [] }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
          });
        }
        const j = await resp.json();
        const r0 = ((j.chart || {}).result || [null])[0];
        const ts = (r0 && r0.timestamp) || [];
        const q0 = (((r0 && r0.indicators) || {}).quote || [{}])[0] || {};
        const byDate = new Map();
        for (let i = 0; i < ts.length; i++) {
          const c = (q0.close || [])[i];
          if (c == null || !isFinite(c) || c <= 0) continue;
          const o = (q0.open || [])[i];
          const h = (q0.high || [])[i];
          const l = (q0.low || [])[i];
          const dt = new Date(ts[i] * 1000).toISOString().slice(0, 10);
          const ov = (o != null && isFinite(o) && o > 0) ? Number(o) : Number(c);
          const hv = (h != null && isFinite(h) && h > 0) ? Number(h) : Math.max(ov, Number(c));
          const lv = (l != null && isFinite(l) && l > 0) ? Number(l) : Math.min(ov, Number(c));
          byDate.set(dt, {
            time: dt,
            open: Number(ov.toFixed(2)),
            high: Number(hv.toFixed(2)),
            low: Number(lv.toFixed(2)),
            close: Number(Number(c).toFixed(2))
          });
        }
        const bars = Array.from(byDate.values()).sort((a, b) => a.time.localeCompare(b.time));
        const closes = [];
        const avg = (arr, n) => arr.length >= n ? Number((arr.slice(-n).reduce((s, x) => s + x, 0) / n).toFixed(2)) : null;
        const series = bars.map(b => {
          closes.push(b.close);
          return {
            ...b,
            ma5: avg(closes, 5),
            ma20: avg(closes, 20),
            ma60: avg(closes, 60),
            ma120: avg(closes, 120)
          };
        });
        return new Response(JSON.stringify({ ok: series.length > 0, sym, series }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": series.length ? "public, max-age=300" : "no-store" }
        });
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err), series: [] }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    // [v70.12] 네이버 블로그 RSS 자동 연동 API (/api/blog-posts) — 지정 카테고리만 필터링
    if (url.pathname === "/api/blog-posts") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: { ...CORS_HEADERS } });
      }
      if (request.method !== "GET") {
        return new Response(JSON.stringify({ ok: false, error: "Method Not Allowed" }), {
          status: 405,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const BLOG_ID = "chulsung2";
      const RSS_URL = `https://rss.blog.naver.com/${BLOG_ID}.xml`;
      const forceRefresh = url.searchParams.get("refresh") === "1";
      const ALLOWED_CAT_NORMS = new Set(["주식일일시황", "장중색각", "장중생각", "장중시황"]);

      const decodeXml = (s) => {
        if (!s) return "";
        return String(s)
          .replace(/^<!\[CDATA\[([\s\S]*?)\]\]>$/, "$1")
          .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1")
          .replace(/&nbsp;/gi, " ")
          .replace(/&amp;/gi, "&")
          .replace(/&lt;/gi, "<")
          .replace(/&gt;/gi, ">")
          .replace(/&quot;/gi, '"')
          .replace(/&#39;|&apos;/gi, "'")
          .replace(/&#(\d+);/g, (_, n) => {
            try { return String.fromCodePoint(parseInt(n, 10)); } catch { return ""; }
          })
          .replace(/&#x([0-9a-fA-F]+);/g, (_, h) => {
            try { return String.fromCodePoint(parseInt(h, 16)); } catch { return ""; }
          });
      };
      const stripHtml = (s) => decodeXml(s).replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
      const formatBodyText = (s) => {
        const decoded = decodeXml(s)
          .replace(/<br\s*\/?>/gi, "\n")
          .replace(/<\/(p|div|li|h[1-6]|blockquote|tr)>/gi, "\n\n")
          .replace(/<[^>]*>/g, "")
          .replace(/\r\n?/g, "\n")
          .replace(/[ \t]+\n/g, "\n")
          .replace(/\n[ \t]+/g, "\n")
          .replace(/\n{3,}/g, "\n\n")
          .trim();
        return decoded;
      };
      const extractTag = (xml, tag) => {
        const m = xml.match(new RegExp(`<${tag}(?:\\s[^>]*)?>([\\s\\S]*?)<\\/${tag}>`, "i"));
        return m ? decodeXml(m[1].trim()).trim() : "";
      };
      const fmtKstDate = (pubDateStr) => {
        const d = new Date(pubDateStr);
        if (isNaN(d.getTime())) return { kst: pubDateStr || "", ts: 0 };
        const kst = new Date(d.getTime() + 9 * 3600 * 1000).toISOString().slice(0, 16).replace("T", " ");
        return { kst, ts: d.getTime() };
      };

      try {
        const rssResp = await fetchWithTimeout(RSS_URL, {
          headers: {
            "User-Agent": "Mozilla/5.0 (compatible; MOMOFORT/1.0; +https://momofort.com)",
            "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8"
          },
          cf: forceRefresh ? { cacheTtl: 0, cacheEverything: false } : { cacheTtl: 300, cacheEverything: true }
        });
        if (!rssResp.ok) {
          return new Response(JSON.stringify({ ok: false, error: `Feed HTTP ${rssResp.status}` }), {
            status: 502,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
          });
        }
        const xmlText = await rssResp.text();
        const itemMatches = xmlText.match(/<item\b[\s\S]*?<\/item>/gi) || [];
        const matched = [];
        const catCountMap = {};

        for (let idx = 0; idx < itemMatches.length; idx++) {
          const rawItem = itemMatches[idx];
          const categoryRaw = stripHtml(extractTag(rawItem, "category"));
          const catNorm = categoryRaw.replace(/\s+/g, "");
          if (!ALLOWED_CAT_NORMS.has(catNorm)) continue;

          const title = stripHtml(extractTag(rawItem, "title"));
          const rawLink = extractTag(rawItem, "link");
          const logNoM = rawLink.match(/\/(\d{8,20})(?:[/?#]|$)/) || rawLink.match(/logNo=(\d{8,20})/i);
          const logNo = logNoM ? logNoM[1] : `p_${idx}`;
          const rawDesc = extractTag(rawItem, "description");
          const body = formatBodyText(rawDesc);
          const descFlat = stripHtml(rawDesc);
          const descFixed = (!/^1[.)]\s/.test(descFlat) && /\s2\.\s/.test(descFlat)) ? ("1. " + descFlat) : descFlat;
          const excerpt = descFixed.length > 150 ? (descFixed.slice(0, 150).trim() + "…") : descFixed;
          const pubRaw = extractTag(rawItem, "pubDate");
          const { kst, ts } = fmtKstDate(pubRaw);

          if (!title) continue;
          catCountMap[categoryRaw] = (catCountMap[categoryRaw] || 0) + 1;
          matched.push({ id: logNo, title, category: categoryRaw, excerpt, body, date: kst, ts });
        }

        matched.sort((a, b) => (b.ts || 0) - (a.ts || 0));
        const categories = Object.entries(catCountMap).map(([name, count]) => ({ name, count }));
        const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 16).replace("T", " ");

        return new Response(JSON.stringify({
          ok: true,
          updatedAt: nowKst,
          count: matched.length,
          categories,
          posts: matched
        }), {
          status: 200,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": "application/json;charset=utf-8",
            "Cache-Control": forceRefresh ? "no-store" : "public, max-age=300"
          }
        });
      } catch (e) {
        return new Response(JSON.stringify({ ok: false, error: String(e?.message || e) }), {
          status: 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    // [v80.7] 네이버 블로그 본문 이미지 안전 프록시 (/api/blog-img?u=...) — 핫링크 Referer 우회 + 24시간 엣지 캐시
    if (url.pathname === "/api/blog-img") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      if (request.method !== "GET") {
        return new Response("Method Not Allowed", { status: 405, headers: CORS_HEADERS });
      }
      const rawU = (url.searchParams.get("u") || "").trim();
      let parsedU;
      try { parsedU = new URL(rawU); } catch { parsedU = null; }
      const allowedHost = parsedU && parsedU.protocol === "https:" && /(?:^|\.)(?:pstatic\.net|naver\.net)$/i.test(parsedU.hostname) && !/\/static\//i.test(parsedU.pathname);
      if (!allowedHost) {
        return new Response("Forbidden image host", { status: 400, headers: CORS_HEADERS });
      }
      try {
        const imgResp = await fetchWithTimeout(parsedU.toString(), {
          headers: {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Referer": "https://m.blog.naver.com/",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
          },
          cf: { cacheTtl: 86400, cacheEverything: true }
        });
        if (!imgResp.ok) {
          return new Response("Upstream image error", { status: 502, headers: CORS_HEADERS });
        }
        const ct = imgResp.headers.get("content-type") || "image/jpeg";
        if (!/^image\//i.test(ct)) {
          return new Response("Not an image", { status: 415, headers: CORS_HEADERS });
        }
        return new Response(imgResp.body, {
          status: 200,
          headers: {
            ...CORS_HEADERS,
            "Content-Type": ct,
            "Cache-Control": "public, max-age=86400"
          }
        });
      } catch {
        return new Response("Image proxy fetch failed", { status: 502, headers: CORS_HEADERS });
      }
    }

    // [v80.7] 블로그 개별 글 전문 조회 API (/api/blog-post?id=<logNo>) — 원본 문단·줄바꿈·본문 사진 순서 보존, 외부 주소 비노출
    if (url.pathname === "/api/blog-post") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      if (request.method !== "GET") {
        return new Response(JSON.stringify({ ok: false, error: "Method Not Allowed" }), {
          status: 405,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const logNo = (url.searchParams.get("id") || "").trim();
      if (!/^\d{8,20}$/.test(logNo)) {
        return new Response(JSON.stringify({ ok: false, error: "Invalid post id" }), {
          status: 400,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const BLOG_ID = "chulsung2";
      const postUrl = `https://m.blog.naver.com/${BLOG_ID}/${logNo}`;

      const decodeHtml = (s) => String(s || "")
        .replace(/&nbsp;/gi, " ")
        .replace(/&amp;/gi, "&")
        .replace(/&lt;/gi, "<")
        .replace(/&gt;/gi, ">")
        .replace(/&quot;/gi, '"')
        .replace(/&#39;|&apos;/gi, "'")
        .replace(/&#(\d+);/g, (_, n) => {
          try { return String.fromCodePoint(parseInt(n, 10)); } catch { return ""; }
        })
        .replace(/&#x([0-9a-fA-F]+);/g, (_, h) => {
          try { return String.fromCodePoint(parseInt(h, 16)); } catch { return ""; }
        })
        .replace(/[\u200B-\u200D\uFEFF]/g, "");

      try {
        const resp = await fetchWithTimeout(postUrl, {
          headers: {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9"
          },
          cf: { cacheTtl: 1800, cacheEverything: true }
        });
        if (!resp.ok) {
          return new Response(JSON.stringify({ ok: false, error: `HTTP ${resp.status}` }), {
            status: 502,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
          });
        }
        const html = await resp.text();
        const paragraphs = [];
        const blocks = [];

        const normalizeNaverImgUrl = (raw) => {
          let u = decodeHtml(String(raw || "")).trim();
          if (!u || /^data:/i.test(u)) return "";
          if (u.startsWith("//")) u = "https:" + u;
          u = u.replace(/^http:\/\//i, "https://");
          // 저화질 블러 프리뷰(?type=w80_blur, w80, w2 등)를 본문 해상도(w800)로 승격
          u = u.replace(/([?&]type=)w\d+(?:_blur)?\b/i, "$1w800");
          try {
            const p = new URL(u);
            if (p.protocol !== "https:") return "";
            if (!/(?:^|\.)(?:pstatic\.net|naver\.net)$/i.test(p.hostname)) return "";
            // 스티커·프로필·UI 스프라이트 제외
            if (/\/static\/|\/ogq\/|storep-phinf|blogpfthumb|emoticon/i.test(p.hostname + p.pathname)) return "";
            return p.toString();
          } catch {
            return "";
          }
        };

        const imgDedupKey = (u) => {
          try {
            const p = new URL(u);
            return p.pathname.toLowerCase();
          } catch {
            return String(u || "").toLowerCase();
          }
        };

        const extractImgFromTag = (tag) => {
          if (/se-sticker-image|se-oglink-thumbnail|se-profile/i.test(tag)) return null;
          const lazyM = tag.match(/\bdata-lazy-src=["']([^"']+)["']/i);
          const dataSrcM = tag.match(/\bdata-src=["']([^"']+)["']/i);
          const srcM = tag.match(/\bsrc=["']([^"']+)["']/i);
          const altM = tag.match(/\balt=["']([^"']*)["']/i);
          const rawUrl = (lazyM && lazyM[1]) || (dataSrcM && dataSrcM[1]) || (srcM && srcM[1]) || "";
          const imgUrl = normalizeNaverImgUrl(rawUrl);
          if (!imgUrl) return null;
          return {
            raw: imgUrl,
            key: imgDedupKey(imgUrl),
            src: `/api/blog-img?u=${encodeURIComponent(imgUrl)}`,
            alt: decodeHtml((altM && altM[1]) || "").trim().slice(0, 120)
          };
        };

        const extractImgFromLinkData = (tag) => {
          const ldM = tag.match(/\bdata-linkdata=["']([^"']+)["']/i);
          if (!ldM) return null;
          try {
            const obj = JSON.parse(decodeHtml(ldM[1]));
            const imgUrl = normalizeNaverImgUrl(obj && (obj.src || obj.originalUrl || obj.url));
            if (!imgUrl) return null;
            return {
              raw: imgUrl,
              key: imgDedupKey(imgUrl),
              src: `/api/blog-img?u=${encodeURIComponent(imgUrl)}`,
              alt: ""
            };
          } catch {
            return null;
          }
        };

        // 1) SmartEditor ONE: 본문 컨테이너 영역만 슬라이싱 (하단 관련글/프로필 이미지 혼입 방지)
        const seContainerIdx = html.indexOf("se-main-container");
        let scopeHtml = seContainerIdx >= 0 ? html.slice(seContainerIdx) : html;
        const endMarkers = ['class="post_tag', 'id="post_tag', 'class="section_t1', 'class="post_btn', 'class="area_sympathy', 'id="comment_area'];
        let cutIdx = scopeHtml.length;
        for (const mk of endMarkers) {
          const pos = scopeHtml.indexOf(mk, 100);
          if (pos > 0 && pos < cutIdx) cutIdx = pos;
        }
        scopeHtml = scopeHtml.slice(0, cutIdx);

        scopeHtml = scopeHtml.replace(/<ol\b[^>]*>([\s\S]*?)<\/ol>/gi, (olFull, olInner) => {
          let num = 0;
          return olInner.replace(/<li\b[^>]*>([\s\S]*?)<\/li>/gi, (liFull, liInner) => {
            num += 1;
            const prefix = `${num}. `;
            if (/<p\b[^>]*class="[^"]*se-text-paragraph[^"]*"[^>]*>/i.test(liInner)) {
              return liInner.replace(/(<p\b[^>]*class="[^"]*se-text-paragraph[^"]*"[^>]*>)/i, `$1${prefix}`);
            }
            return `<p class="se-text-paragraph">${prefix}${liInner}</p>`;
          });
        });
        scopeHtml = scopeHtml.replace(/<ul\b[^>]*>([\s\S]*?)<\/ul>/gi, (ulFull, ulInner) => {
          return ulInner.replace(/<li\b[^>]*>([\s\S]*?)<\/li>/gi, (liFull, liInner) => {
            if (/<p\b[^>]*class="[^"]*se-text-paragraph[^"]*"[^>]*>/i.test(liInner)) {
              return liInner.replace(/(<p\b[^>]*class="[^"]*se-text-paragraph[^"]*"[^>]*>)/i, `$1• `);
            }
            return `<p class="se-text-paragraph">• ${liInner}</p>`;
          });
        });

        // 문단(<p class="se-text-paragraph">), 이미지 링크(data-linkdata), 본문 <img>를 문서 순서대로 추출
        const tokenRegex = /<p\b[^>]*class="[^"]*se-text-paragraph[^"]*"[^>]*>([\s\S]*?)<\/p>|<a\b[^>]*class="[^"]*se-module-image-link[^"]*"[^>]*>|<img\b[^>]*>/gi;
        let m;
        const seenImgKeys = new Set();
        while ((m = tokenRegex.exec(scopeHtml)) !== null) {
          if (m[1] !== undefined) {
            const inner = m[1]
              .replace(/<br\s*\/?>/gi, "\n")
              .replace(/<[^>]*>/g, "");
            const cleaned = decodeHtml(inner)
              .split("\n")
              .map(l => l.replace(/\s+/g, " ").trim())
              .join("\n")
              .trim();
            if (cleaned) {
              paragraphs.push(cleaned);
              blocks.push({ type: "text", text: cleaned });
            } else if (paragraphs.length > 0 && paragraphs[paragraphs.length - 1] !== "") {
              paragraphs.push("");
              if (blocks.length > 0 && blocks[blocks.length - 1].type === "text") {
                blocks.push({ type: "spacer" });
              }
            }
          } else if (/^<a\b/i.test(m[0])) {
            const imgObj = extractImgFromLinkData(m[0]);
            if (imgObj && !seenImgKeys.has(imgObj.key)) {
              seenImgKeys.add(imgObj.key);
              blocks.push({ type: "image", src: imgObj.src, alt: imgObj.alt });
            }
          } else {
            const imgObj = extractImgFromTag(m[0]);
            if (imgObj && !seenImgKeys.has(imgObj.key)) {
              seenImgKeys.add(imgObj.key);
              blocks.push({ type: "image", src: imgObj.src, alt: imgObj.alt });
            }
          }
        }

        // 2) Fallback for older SmartEditor 2.0 posts (postViewArea / post_ct)
        if (!blocks.length) {
          const fbM = html.match(/<div\b[^>]*(?:id="postViewArea"|class="[^"]*post_ct[^"]*")[^>]*>([\s\S]*?)<\/div>\s*(?:<div\b[^>]*class="[^"]*(?:post_tag|section_t1|post_btn)|<!--)/i);
          if (fbM) {
            const cleanedArea = fbM[1]
              .replace(/<script[\s\S]*?<\/script>/gi, "")
              .replace(/<style[\s\S]*?<\/style>/gi, "");
            const parts = cleanedArea.split(/(<img\b[^>]*>)/gi);
            for (const part of parts) {
              if (/^<img\b/i.test(part)) {
                const imgObj = extractImgFromTag(part);
                if (imgObj) blocks.push({ type: "image", src: imgObj.src, alt: imgObj.alt });
              } else {
                const txt = decodeHtml(
                  part
                    .replace(/<br\s*\/?>/gi, "\n")
                    .replace(/<\/(p|div|li|h[1-6]|blockquote)>/gi, "\n\n")
                    .replace(/<[^>]*>/g, "")
                );
                txt.split(/\n+/).map(x => x.trim()).filter(Boolean).forEach(line => {
                  paragraphs.push(line);
                  blocks.push({ type: "text", text: line });
                });
              }
            }
          }
        }

        // Trim trailing blank spacers
        while (paragraphs.length && paragraphs[paragraphs.length - 1] === "") paragraphs.pop();
        while (blocks.length && blocks[blocks.length - 1].type === "spacer") blocks.pop();

        const imageCount = blocks.filter(b => b.type === "image").length;
        return new Response(JSON.stringify({
          ok: true,
          id: logNo,
          imageCount,
          paragraphs,
          blocks,
          body: paragraphs.join("\n")
        }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "public, max-age=1800" }
        });
      } catch (e) {
        return new Response(JSON.stringify({ ok: false, error: String(e?.message || e) }), {
          status: 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
    }

    // [v69] 공개 한줄 방명록 · 종목 의견 (/api/guestbook, Cloudflare KV 바인딩: GUESTBOOK_KV)
    if (url.pathname === "/api/guestbook") {
      const kv = env && env.GUESTBOOK_KV;
      const GB_KEY = "momofort_guestbook_v1";
      const sha256Hex = async (txt) => {
        if (!txt) return "";
        const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("momo_gb_" + String(txt)));
        return Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, "0")).join("");
      };

      if (!kv) {
        return new Response(JSON.stringify({
          ok: true,
          kvBound: false,
          posts: [],
          message: "Cloudflare Workers에 GUESTBOOK_KV 네임스페이스를 연결하면 모든 방문자가 실시간으로 방명록을 공유합니다.",
        }), {
          status: 200,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
        });
      }

      try {
        if (request.method === "GET") {
          const raw = await kv.get(GB_KEY);
          const list = raw ? JSON.parse(raw) : [];
          const safeList = (Array.isArray(list) ? list : []).slice(0, 100).map(p => ({
            id: p.id,
            title: p.title || "",
            nickname: p.nickname,
            tag: p.tag || "자유",
            content: p.content,
            createdAt: p.createdAt,
            updatedAt: p.updatedAt || "",
            hasPw: Boolean(p.pwHash),
          }));
          return new Response(JSON.stringify({ ok: true, kvBound: true, posts: safeList }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
          });
        }

        if (request.method === "POST") {
          const body = await request.json().catch(() => ({}));
          if (body && body.hp) {
            return new Response(JSON.stringify({ ok: false, error: "Invalid request" }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const ip = request.headers.get("CF-Connecting-IP") || "anon";
          const rlKey = `rl:${ip}`;
          const recent = await kv.get(rlKey);
          if (recent && (Date.now() - Number(recent)) < 20000) {
            return new Response(JSON.stringify({ ok: false, error: "도배 방지를 위해 20초 뒤에 다시 작성해 주세요." }), {
              status: 429,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const nickname = String(body.nickname || "익명").trim().slice(0, 20) || "익명";
          const allowedTags = ["자유", "종목의견", "질문", "피드백"];
          const tag = allowedTags.includes(String(body.tag || "")) ? String(body.tag) : "자유";
          const title = String(body.title || "").trim().slice(0, 80);
          const content = String(body.content || "").trim().slice(0, 2000);
          const password = String(body.password || "").trim().slice(0, 20);
          if (content.length < 2) {
            return new Response(JSON.stringify({ ok: false, error: "내용을 2자 이상 입력해 주세요." }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          if (password.length < 2) {
            return new Response(JSON.stringify({ ok: false, error: "수정·삭제용 비밀번호를 2자 이상 설정해 주세요." }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const pwHash = await sha256Hex(password);
          const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 16).replace("T", " ");
          const newPost = {
            id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
            title,
            nickname,
            tag,
            content,
            createdAt: nowKst,
            updatedAt: "",
            pwHash,
          };
          const raw = await kv.get(GB_KEY);
          const list = raw ? JSON.parse(raw) : [];
          const nextList = [newPost, ...(Array.isArray(list) ? list : [])].slice(0, 150);
          await kv.put(GB_KEY, JSON.stringify(nextList));
          await kv.put(rlKey, String(Date.now()), { expirationTtl: 60 });
          return new Response(JSON.stringify({
            ok: true,
            kvBound: true,
            post: { id: newPost.id, title: newPost.title, nickname: newPost.nickname, tag: newPost.tag, content: newPost.content, createdAt: newPost.createdAt, updatedAt: "", hasPw: true },
          }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
          });
        }

        if (request.method === "PUT") {
          const body = await request.json().catch(() => ({}));
          const targetId = String(body.id || "").trim();
          const inputSecret = String(body.password || body.adminPin || "").trim();
          const allowedTags = ["자유", "종목의견", "질문", "피드백"];
          const tag = allowedTags.includes(String(body.tag || "")) ? String(body.tag) : "자유";
          const title = String(body.title || "").trim().slice(0, 80);
          const content = String(body.content || "").trim().slice(0, 2000);
          if (!targetId || !inputSecret) {
            return new Response(JSON.stringify({ ok: false, error: "비밀번호를 입력해 주세요." }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          if (content.length < 2) {
            return new Response(JSON.stringify({ ok: false, error: "내용을 2자 이상 입력해 주세요." }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const raw = await kv.get(GB_KEY);
          const list = raw ? JSON.parse(raw) : [];
          const idx = (Array.isArray(list) ? list : []).findIndex(p => p.id === targetId);
          if (idx < 0) {
            return new Response(JSON.stringify({ ok: false, error: "글을 찾을 수 없습니다." }), {
              status: 404,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const managePin = (env && env.MANAGE_PIN) ? String(env.MANAGE_PIN).trim() : ((env && env.ADMIN_PIN) ? String(env.ADMIN_PIN).trim() : "");
          const inputHash = await sha256Hex(inputSecret);
          const isOwner = Boolean(list[idx].pwHash && timingSafeEq(list[idx].pwHash, inputHash));
          let isAdmin = false;
          if (!isOwner && managePin) {
            const mAuth = await verifyScopedPinWithLockout(env, request, "guestbook", managePin, inputSecret);
            if (mAuth.status === 429) {
              return new Response(JSON.stringify({ ok: false, error: mAuth.error }), {
                status: 429,
                headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
              });
            }
            isAdmin = mAuth.ok;
          }
          if (!isAdmin && !isOwner) {
            return new Response(JSON.stringify({ ok: false, error: "비밀번호 또는 관리 PIN이 일치하지 않습니다." }), {
              status: 403,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 16).replace("T", " ");
          list[idx].tag = tag;
          list[idx].title = title;
          list[idx].content = content;
          list[idx].updatedAt = nowKst;
          await kv.put(GB_KEY, JSON.stringify(list));
          return new Response(JSON.stringify({
            ok: true,
            post: { id: list[idx].id, title: list[idx].title, nickname: list[idx].nickname, tag: list[idx].tag, content: list[idx].content, createdAt: list[idx].createdAt, updatedAt: list[idx].updatedAt, hasPw: Boolean(list[idx].pwHash) },
          }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
          });
        }

        if (request.method === "DELETE") {
          const body = await request.json().catch(() => ({}));
          const targetId = String(body.id || "").trim();
          const inputSecret = String(body.password || body.adminPin || "").trim();
          if (!targetId || !inputSecret) {
            return new Response(JSON.stringify({ ok: false, error: "비밀번호 또는 관리자 PIN을 입력해 주세요." }), {
              status: 400,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const raw = await kv.get(GB_KEY);
          const list = raw ? JSON.parse(raw) : [];
          const idx = (Array.isArray(list) ? list : []).findIndex(p => p.id === targetId);
          if (idx < 0) {
            return new Response(JSON.stringify({ ok: false, error: "이미 삭제된 글입니다." }), {
              status: 404,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          const managePin = (env && env.MANAGE_PIN) ? String(env.MANAGE_PIN).trim() : ((env && env.ADMIN_PIN) ? String(env.ADMIN_PIN).trim() : "");
          const inputHash = await sha256Hex(inputSecret);
          const isOwner = Boolean(list[idx].pwHash && timingSafeEq(list[idx].pwHash, inputHash));
          let isAdmin = false;
          if (!isOwner && managePin) {
            const mAuth = await verifyScopedPinWithLockout(env, request, "guestbook", managePin, inputSecret);
            if (mAuth.status === 429) {
              return new Response(JSON.stringify({ ok: false, error: mAuth.error }), {
                status: 429,
                headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
              });
            }
            isAdmin = mAuth.ok;
          }
          if (!isAdmin && !isOwner) {
            return new Response(JSON.stringify({ ok: false, error: "비밀번호 또는 관리 PIN이 일치하지 않습니다." }), {
              status: 403,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          list.splice(idx, 1);
          await kv.put(GB_KEY, JSON.stringify(list));
          return new Response(JSON.stringify({ ok: true, deleted: targetId }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
          });
        }

        return new Response(JSON.stringify({ ok: false, error: "Method not allowed" }), {
          status: 405,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
        });
      } catch (err) {
        const errMsg = String(err && err.message ? err.message : err);
        const isQuota = /429|limit|quota|exceeded/i.test(errMsg);
        if (request.method === "GET") {
          return new Response(JSON.stringify({
            ok: true,
            kvBound: true,
            degraded: true,
            posts: [],
            notice: isQuota ? "일시적으로 방명록 저장소 한도에 도달해 잠시 조회가 지연되고 있습니다." : "방명록을 불러오는 중 일시적 오류가 발생했습니다."
          }), {
            status: 200,
            headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
          });
        }
        return new Response(JSON.stringify({
          ok: false,
          error: isQuota ? "일시적으로 저장소 일일 쓰기 한도에 도달했습니다. 잠시 후 다시 시도해 주세요." : errMsg
        }), {
          status: isQuota ? 503 : 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
        });
      }
    }


    // [v81.34] 읽기 전용 방문자 집계 요약 (/api/visits-summary — IP 미노출, Edge Cache 5분, KV 쓰기 0회)
    if (url.pathname === "/api/visits-summary") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      if (request.method !== "GET") {
        return new Response(JSON.stringify({ ok: false, error: "Method not allowed" }), {
          status: 405,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" }
        });
      }
      const sumCache = (typeof caches !== "undefined" && caches.default) ? caches.default : null;
      const sumCacheKey = new Request("https://momofort.com/api/visits-summary", { method: "GET" });
      if (sumCache) {
        const hit = await sumCache.match(sumCacheKey).catch(() => null);
        if (hit) {
          const h = new Headers(hit.headers);
          for (const [k, v] of Object.entries(CORS_HEADERS)) h.set(k, v);
          h.set("X-Visits-Cache", "HIT");
          return new Response(hit.body, { status: hit.status, headers: h });
        }
      }
      const kv = env && env.GUESTBOOK_KV;
      const VISIT_KEY = "momofort_visits_v1";
      let rows = [];
      let degraded = false;
      if (kv) {
        try {
          const raw = await kv.get(VISIT_KEY);
          const parsed = raw ? JSON.parse(raw) : [];
          if (Array.isArray(parsed)) rows = parsed;
        } catch (_e) {
          degraded = true;
        }
      }
      const kstNow = new Date(Date.now() + 9 * 3600 * 1000);
      const todayMmDd = kstNow.toISOString().slice(5, 10);
      const nowKstStr = kstNow.toISOString().slice(0, 16).replace("T", " ") + " KST";
      const inc = (map, k) => { const key = String(k || "-"); map[key] = (map[key] || 0) + 1; };
      const topEntries = (obj, n = 10) => Object.entries(obj).sort((a, b) => b[1] - a[1]).slice(0, n).map(([k, v]) => ({ key: k, count: v }));

      const summarize = (list) => {
        const ipSet = new Set();
        const byPath = {}, byDevice = {}, byRegion = {}, byHour = {}, byDate = {};
        let human = 0, bot = 0;
        for (const r of list) {
          if (!r || typeof r !== "object") continue;
          if (r.isBot) bot++; else human++;
          if (r.ip) ipSet.add(r.ip);
          inc(byPath, r.path || "/");
          inc(byDevice, r.device || "Other");
          inc(byRegion, r.loc || "-");
          const t = String(r.time || "");
          if (t.length >= 5) inc(byDate, t.slice(0, 5));
          if (t.length >= 8) inc(byHour, t.slice(6, 8) + "시");
        }
        return {
          total: list.length,
          human,
          bot,
          uniqueVisitors: ipSet.size,
          byDate: Object.entries(byDate).sort((a, b) => b[0].localeCompare(a[0])).map(([date, count]) => ({ date, count })),
          topPaths: topEntries(byPath, 10),
          byDevice: topEntries(byDevice, 8),
          topRegions: topEntries(byRegion, 10),
          byHour: Object.entries(byHour).sort((a, b) => a[0].localeCompare(b[0])).map(([hour, count]) => ({ hour, count }))
        };
      };

      const todayRows = rows.filter(r => r && String(r.time || "").startsWith(todayMmDd));
      const payload = {
        ok: true,
        degraded,
        generatedAt: nowKstStr,
        todayMmDd,
        note: "최근 200건 기준(동일 IP 12h 중복 제외·전역 2분 쓰로틀 적용 후 집계, 개인 IP 미포함)",
        latestVisitTime: rows.length && rows[0] ? String(rows[0].time || "") : "",
        today: summarize(todayRows),
        recent: summarize(rows)
      };
      const resp = new Response(JSON.stringify(payload), {
        status: 200,
        headers: {
          ...CORS_HEADERS,
          "Content-Type": "application/json;charset=utf-8",
          "Cache-Control": "public, max-age=300, s-maxage=300",
          "X-Visits-Cache": "MISS"
        }
      });
      if (sumCache && !degraded) {
        const putTask = sumCache.put(sumCacheKey, resp.clone()).catch(() => {});
        if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(putTask);
      }
      return resp;
    }

    // [v70.1] 관리자 PIN 전용 방문자 IP·지역·경로 로그 조회 (/api/visits)
    if (url.pathname === "/api/visits") {
      const kv = env && env.GUESTBOOK_KV;
      const VISIT_KEY = "momofort_visits_v1";
      const managePin = (env && env.MANAGE_PIN) ? String(env.MANAGE_PIN).trim() : ((env && env.ADMIN_PIN) ? String(env.ADMIN_PIN).trim() : "");
      const myIp = request.headers.get("CF-Connecting-IP") || "-";
      const myMaskedIp = myIp.includes(".")
        ? myIp.replace(/\.\d+$/, ".x")
        : (myIp.includes(":") ? myIp.split(":").slice(0, 3).join(":") + "::x" : myIp);
      const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

      if (request.method === "GET") {
        const loginHtml = `<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"><title>MOMOFORT 방문자 로그</title>
        <style>body{margin:0;background:#0d1117;color:#e6edf3;font-family:-apple-system,BlinkMacSystemFont,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:16px}
        .card{width:100%;max-width:360px;background:#161b22;border:1px solid #30363d;border-radius:14px;padding:24px;box-sizing:border-box}
        h1{margin:0 0 8px;font-size:18px}p{margin:0 0 16px;font-size:12px;color:#8b949e}
        input{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:8px;border:1px solid #30363d;background:#0d1117;color:#fff;font-size:14px;margin-bottom:10px}
        button{width:100%;padding:10px;border:0;border-radius:8px;background:#2563eb;color:#fff;font-weight:700;font-size:14px;cursor:pointer}
        .ip{margin-top:12px;font-size:11px;color:#8b949e;text-align:center;font-family:monospace}</style></head>
        <body><form class="card" method="POST" action="/api/visits">
          <h1>🔒 관리자 방문자 로그</h1>
          <p>Cloudflare Settings에 등록한 MANAGE_PIN(관리 전용 PIN)을 입력하세요.</p>
          <input type="password" name="pin" placeholder="MANAGE_PIN" required autofocus />
          <button type="submit">로그 조회</button>
          <div class="ip">현재 내 IP: ${esc(myIp)}</div>
        </form></body></html>`;
        return new Response(loginHtml, {
          status: 200,
          headers: { ...SEC_HEADERS, "Content-Type": "text/html;charset=utf-8", "Cache-Control": "no-store" }
        });
      }

      if (request.method === "POST") {
        let pin = "";
        let action = "";
        const ct = request.headers.get("Content-Type") || "";
        if (ct.includes("application/json")) {
          const b = await request.json().catch(() => ({}));
          pin = String(b.pin || "").trim();
          action = String(b.action || "").trim();
        } else {
          const fd = await request.formData().catch(() => null);
          pin = fd ? String(fd.get("pin") || "").trim() : "";
          action = fd ? String(fd.get("action") || "").trim() : "";
        }
        const vAuth = await verifyScopedPinWithLockout(env, request, "visits", managePin, pin);
        if (!vAuth.ok) {
          return new Response(`<!DOCTYPE html><html lang='ko'><meta charset='UTF-8'><body style='background:#0d1117;color:#f87171;font-family:sans-serif;padding:40px;text-align:center'><h2>❌ ${esc(vAuth.error)}</h2><a href='/api/visits' style='color:#60a5fa'>다시 입력</a></body></html>`, {
            status: vAuth.status || 401,
            headers: { ...SEC_HEADERS, "Content-Type": "text/html;charset=utf-8", "Cache-Control": "no-store" }
          });
        }
        if (kv && action === "clear") {
          try { await kv.put(VISIT_KEY, "[]"); } catch (_e) {}
        }
        let raw = "[]";
        if (kv) {
          try { raw = (await kv.get(VISIT_KEY)) || "[]"; } catch (_e) { raw = "[]"; }
        }
        const list = raw ? JSON.parse(raw) : [];
        const rows = Array.isArray(list) ? list : [];
        const uniqIps = new Set(rows.map(r => r.ip)).size;
        const humanCnt = rows.filter(r => !r.isBot).length;
        const botCnt = rows.length - humanCnt;
        const extCnt = rows.filter(r => !r.isBot && r.ip !== myIp && r.ip !== myMaskedIp).length;

        const trs = rows.map(r => {
          const isMe = (r.ip === myIp || r.ip === myMaskedIp);
          const badge = r.isBot
            ? "<span style='color:#9ca3af'>🤖 봇</span>"
            : (isMe ? "<span style='color:#60a5fa;font-weight:700'>🙋 나</span>" : "<span style='color:#34d399;font-weight:700'>👤 외부</span>");
          return `<tr style="border-bottom:1px solid #21262d">
            <td style="padding:8px 10px;white-space:nowrap;font-family:monospace;color:#8b949e">${esc(r.time)}</td>
            <td style="padding:8px 10px;white-space:nowrap">${badge}</td>
            <td style="padding:8px 10px;font-family:monospace;color:#e6edf3">${esc(r.ip)}</td>
            <td style="padding:8px 10px;white-space:nowrap">${esc(r.loc)}</td>
            <td style="padding:8px 10px;font-family:monospace;color:#93c5fd">${esc(r.path)}</td>
            <td style="padding:8px 10px;white-space:nowrap;color:#9ca3af">${esc(r.device)}</td>
          </tr>`;
        }).join("") || "<tr><td colspan='6' style='padding:24px;text-align:center;color:#8b949e'>아직 기록된 방문이 없습니다.</td></tr>";

        const tableHtml = `<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"><title>MOMOFORT 방문자 로그</title>
        <style>body{margin:0;background:#0d1117;color:#e6edf3;font-family:-apple-system,BlinkMacSystemFont,sans-serif;padding:16px}
        .wrap{max-width:980px;margin:0 auto}.top{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;margin-bottom:14px}
        .pills{display:flex;flex-wrap:wrap;gap:8px;font-size:12px;font-family:monospace}.pill{background:#161b22;border:1px solid #30363d;padding:5px 10px;border-radius:8px}
        .box{background:#161b22;border:1px solid #30363d;border-radius:12px;overflow-x:auto}
        table{width:100%;border-collapse:collapse;font-size:12px}th{text-align:left;padding:10px;background:#0d1117;color:#8b949e;border-bottom:1px solid #30363d;white-space:nowrap}
        button{padding:6px 12px;border-radius:8px;border:1px solid #30363d;background:#21262d;color:#e6edf3;font-size:12px;cursor:pointer}</style></head>
        <body><div class="wrap">
          <div class="top">
            <h1 style="margin:0;font-size:18px">📡 MOMOFORT 최근 방문자 로그 (최대 200건 · 전역 2분/동일IP 12시간)</h1>
            <div style="display:flex;gap:8px">
              <form method="POST" action="/api/visits" style="margin:0"><input type="hidden" name="pin" value="${esc(pin)}"><button type="submit">↻ 새로고침</button></form>
              <form method="POST" action="/api/visits" style="margin:0" onsubmit="return confirm('방문 로그를 모두 비울까요?')"><input type="hidden" name="pin" value="${esc(pin)}"><input type="hidden" name="action" value="clear"><button type="submit" style="color:#f87171">초기화</button></form>
              <a href="/" style="padding:6px 12px;border-radius:8px;border:1px solid #30363d;background:#161b22;color:#93c5fd;font-size:12px;text-decoration:none">홈으로</a>
            </div>
          </div>
          <div class="pills" style="margin-bottom:14px">
            <div class="pill">내 IP: <strong style="color:#60a5fa">${esc(myIp)}</strong></div>
            <div class="pill">고유 IP: <strong>${uniqIps}개</strong></div>
            <div class="pill">외부 사람: <strong style="color:#34d399">${extCnt}건</strong></div>
            <div class="pill">전체 사람: <strong>${humanCnt}건</strong></div>
            <div class="pill">봇: <strong style="color:#9ca3af">${botCnt}건</strong></div>
          </div>
          <div class="box"><table><thead><tr><th>시각 (KST)</th><th>구분</th><th>IP 주소</th><th>지역 (국가·도시)</th><th>방문 경로</th><th>기기</th></tr></thead><tbody>${trs}</tbody></table></div>
        </div></body></html>`;
        return new Response(tableHtml, {
          status: 200,
          headers: { ...SEC_HEADERS, "Content-Type": "text/html;charset=utf-8", "Cache-Control": "no-store" }
        });
      }
      return new Response("Method Not Allowed", { status: 405 });
    }

    // [v80.92] 방패 로고 OG 썸네일 직접 서빙 (바이너리 자동배포 누락 우회 + 캐시 버스팅)
    if ((request.method === "GET" || request.method === "HEAD") && (url.pathname === "/og-shield.png" || url.pathname === "/og-image.png")) {
      const bin = atob(OG_SHIELD_PNG_B64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new Response(request.method === "HEAD" ? null : bytes, {
        status: 200,
        headers: {
          "Content-Type": "image/png",
          "Content-Length": String(bytes.length),
          "Cache-Control": "public, max-age=86400",
          "X-Content-Type-Options": "nosniff"
        }
      });
    }

    if (env && env.ASSETS) {
      // [v70.2] 유효 SPA 경로 화이트리스트 — /lander/... 등 해외 스캐너 봇 경로는 즉시 404 반환 및 방문 로그 제외
      const cleanPath = url.pathname.replace(/^\/+|\/+$/g, "");
      // [v79.2] 정적 호스팅 내부/비공개 소스 파일 노출 원천 차단
      if (/\.(py|toml|env|yml|yaml|sh|bak|zip|md|sql|log|key|pem|ini)$/i.test(url.pathname) || /^\/(worker\.js|wrangler\.jsonc?|preview_[^/]*|\.git\/|\.github\/)/i.test(url.pathname)) {
        return new Response("Not Found", { status: 404, headers: { ...SEC_HEADERS, "Cache-Control": "public, max-age=3600" } });
      }
      const validSpaTabs = new Set(["", "onset", "progress", "warning", "longterm", "exit", "portfolio", "orders", "journal", "rules", "scorecard", "calendar", "etf", "credit", "derivatives", "supply", "thermometer", "market", "feargreed", "participation", "highlow", "industry", "export", "macro", "blog", "study", "research"]);
      const scannerProbes = new Set(["wp", "admin", "login", "php", "env", "git", "cgi", "sql", "bak", "cms", "ftp", "ssh", "xml", "rss", "feed", "ads", "test", "shell", "eval", "setup"]);
      const hasTrailingSlash = url.pathname.length > 1 && url.pathname.endsWith("/");
      const isTickerPath = !hasTrailingSlash && !scannerProbes.has(cleanPath.toLowerCase()) && /^[A-Za-z]{1,5}(-[A-Za-z])?$/.test(cleanPath);
      const isValidSpaRoute = validSpaTabs.has(cleanPath) || /^study\/[a-z0-9-]+$/i.test(cleanPath) || /^(?=[0-9A-Za-z]{6}$)(?=.*\d)[0-9A-Za-z]{6}$/.test(cleanPath) || isTickerPath;
      if (request.method === "GET" && !url.pathname.includes(".") && !isValidSpaRoute) {
        return new Response("Not Found", { status: 404, headers: { ...SEC_HEADERS, "Cache-Control": "public, max-age=3600" } });
      }
      // [v70.1] 페이지 접속 비동기 방문자 로그 (유효 SPA 경로만 기록, 동일 IP·경로 3분 중복 제외)
      if (request.method === "GET" && !url.pathname.startsWith("/api/") && !url.pathname.includes(".") && isValidSpaRoute) {
        const _rawIp = request.headers.get("CF-Connecting-IP") || "-";
        const ip = _rawIp.includes(".")
          ? _rawIp.replace(/\.\d+$/, ".x")
          : (_rawIp.includes(":") ? _rawIp.split(":").slice(0, 3).join(":") + "::x" : _rawIp);
        const ua = request.headers.get("User-Agent") || "";
        const cf = request.cf || {};
        const loc = [cf.country || "", cf.city || ""].filter(Boolean).join(" · ") || "-";
        const isBot = !ua.trim() || /bot|crawl|spider|slurp|headless|curl|python|wget|preview|lighthouse|uptime|monitor|facebookexternalhit|kakaotalk-scrap|whatsapp|applebot|yandex|semrush|ahrefs|bytespider|gptbot|claudebot|anthropic|perplexity|axios|node-fetch|okhttp|java\/|go-http-client|scrapy|playwright|puppeteer|selenium/i.test(ua);
        const device = /iPhone/i.test(ua) ? "iPhone"
          : (/iPad/i.test(ua) ? "iPad"
          : (/Android/i.test(ua) ? "Android"
          : (/Macintosh|Mac OS/i.test(ua) ? "Mac"
          : (/Windows/i.test(ua) ? "Windows" : (isBot ? "Bot" : "Other")))));
        const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(5, 16).replace("T", " ");
        console.log(`[VISIT] ${nowKst} | ${ip} | ${loc} | ${url.pathname} | ${device}`);
        // [v81.79] 무료 KV(일 1,000 쓰기) 안전 한도 내 방문자 집계 최적화: 전역 2분 쓰로틀(이론상 최대 720/일) + 동일 IP 12시간 중복 제외 + 최근 200건 보관
        if (!isBot && env.GUESTBOOK_KV && ctx && typeof ctx.waitUntil === "function") {
          if (!globalThis.__mfVisitIpTs) globalThis.__mfVisitIpTs = new Map();
          const nowVisitMs = Date.now();
          const memLastIp = globalThis.__mfVisitIpTs.get(ip) || 0;
          const memLastGlobal = globalThis.__mfVisitGlobalTs || 0;
          if ((nowVisitMs - memLastIp) >= 43200000 && (nowVisitMs - memLastGlobal) >= 120000) {
            globalThis.__mfVisitIpTs.set(ip, nowVisitMs);
            if (globalThis.__mfVisitIpTs.size > 500) globalThis.__mfVisitIpTs.clear();
            ctx.waitUntil((async () => {
              try {
                const VISIT_KEY = "momofort_visits_v1";
                const raw = await env.GUESTBOOK_KV.get(VISIT_KEY);
                const list = raw ? JSON.parse(raw) : [];
                const arr = Array.isArray(list) ? list : [];
                const nowMs = Date.now();
                if (arr.length && (nowMs - (arr[0].ts || 0)) < 120000) return;
                const recentSame = arr.find(x => x.ip === ip && (nowMs - (x.ts || 0)) < 43200000);
                if (recentSame) return;
                globalThis.__mfVisitGlobalTs = nowMs;
                const next = [{ ts: nowMs, time: nowKst, ip, loc, path: url.pathname, device, isBot: false }, ...arr].slice(0, 200);
                await env.GUESTBOOK_KV.put(VISIT_KEY, JSON.stringify(next));
              } catch (e) {}
            })());
          }
        }
      }
      const assetResp = await env.ASSETS.fetch(request);
      const finalResp = (assetResp.status === 404 && request.method === "GET" && !url.pathname.includes("."))
        ? await env.ASSETS.fetch(new Request(new URL("/", url.origin), request))
        : assetResp;
      const hdrs = new Headers(finalResp.headers);
      Object.entries(SEC_HEADERS).forEach(([k, v]) => { if (!hdrs.has(k)) hdrs.set(k, v); });
      const ct = (hdrs.get("Content-Type") || "").toLowerCase();
      if (ct.includes("text/html") && !hdrs.has("Content-Security-Policy")) {
        hdrs.set("Content-Security-Policy", HTML_CSP);
      }
      if (url.pathname === "/sw.js" || url.pathname === "/manifest.webmanifest") {
        hdrs.set("Cache-Control", "no-cache, no-store, must-revalidate");
      } else if (/\/(data|us_data)\.json$/i.test(url.pathname)) {
        hdrs.set("Cache-Control", "public, max-age=60, stale-while-revalidate=300");
      }
      return new Response(finalResp.body, { status: finalResp.status, statusText: finalResp.statusText, headers: hdrs });
    }
    return new Response("Not Found", { status: 404 });
  },

  // [v72.8] 평일 파생 장중(KST 08:55~15:50) 매 2분 자동 실행 — 거래 종료 후 불필요한 갱신 중지
  async scheduled(event, env, ctx) {
    if (!env || !env.KIS_APP_KEY || !env.KIS_APP_SECRET) return;
    const kst = new Date(Date.now() + 9 * 3600 * 1000);
    const d = kst.getUTCDay();
    const hm = kst.getUTCHours() * 100 + kst.getUTCMinutes();
    if (d < 1 || d > 5 || hm < 855 || hm > 1550) return;
    try {
      await this.fetch(new Request("https://momofort.com/api/derivatives?cron=1"), env, ctx);
    } catch (e) {}
  },
};

const OG_SHIELD_PNG_B64 = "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";
