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
  "connect-src 'self' https://momofort.com https://www.momofort.com https://kiwoom-relay.momofort.com wss://kiwoom-relay.momofort.com https://script.google.com https://script.googleusercontent.com https://cdn.jsdelivr.net https://query1.finance.yahoo.com https://cloudflareinsights.com",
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

  if (kvStore) {
    try {
      const [ipRec, glRec] = await Promise.all([
        kvStore.get(ipFailKey, "json"),
        kvStore.get(globalFailKey, "json")
      ]);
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

  if (kvStore) {
    try { await kvStore.delete(ipFailKey); } catch (_e) {}
  }
  return { ok: true, status: 200, policyWarn };
}

// [v80.35] 공개 API IP당 분당 요청 속도 제한 (Isolate 메모리 슬라이딩 윈도우 · 429 반환)
if (!globalThis.__mfRateWin) globalThis.__mfRateWin = new Map();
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
      "/api/etf-reverse", "/api/nw-quotes", "/api/nw-daily", "/api/macro/ai-hw", "/api/market-bottom"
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
          const r = await fetch(rssUrl, {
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
          const r = await fetch(naverUrl, {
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
            const gr = await fetch(gRssUrl, {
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
        const r = await fetch(u, {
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
      try {
        const [ksBars, vixBars] = await Promise.all([fetchYahooChart("^KS11"), fetchYahooChart("^VIX")]);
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
        const dateFmt = `${kstDt.getUTCFullYear()}-${String(kstDt.getUTCMonth() + 1).padStart(2, "0")}-${String(kstDt.getUTCDate()).padStart(2, "0")}`;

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
      if (derivEdgeCache) {
        const cachedResp = await derivEdgeCache.match(derivCacheKey).catch(() => null);
        if (cachedResp) {
          const hitHdrs = new Headers(cachedResp.headers);
          for (const [k, v] of Object.entries(CORS_HEADERS)) hitHdrs.set(k, v);
          hitHdrs.set("X-Deriv-Cache", "HIT");
          return new Response(cachedResp.body, { status: cachedResp.status, headers: hitHdrs });
        }
      }

      // [v80.4] KV 일일 1,000회 PUT 한도 보호용 5분 쓰로틀러 (실시간 응답은 Edge Cache가 담당, KV는 5분 간격 누적)
      if (!globalThis.__mfKvWriteTs) globalThis.__mfKvWriteTs = new Map();
      const canWriteKv = (key, minIntervalMs = 300000) => {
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

      const fetchNaverSpotTime = async (marketType) => {
        const hdrs = {
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
          "Accept": "application/json, text/plain, */*",
          "Referer": "https://stock.naver.com/"
        };
        const fetchPage = async (pg) => {
          const u = `https://stock.naver.com/api/domestic/market/trend/time?marketType=${marketType}&page=${pg}&pageSize=200&size=200`;
          const r = await fetch(u, { headers: hdrs, signal: AbortSignal.timeout(7000) });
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
          // [v73.20] 당일 KV 누적 병합으로 오전(09:00~12:44) 구간 누락 원천 방지
          const spotBiz = latestBiz || todayYmd;
          const kv = (env && env.GUESTBOOK_KV) ? env.GUESTBOOK_KV : null;
          const spotKvKey = `naver_spot_${marketType.toLowerCase()}_${spotBiz}`;
          let prevSpotSig = "";
          if (kv) {
            try {
              const prevSpot = await kv.get(spotKvKey, "json");
              if (Array.isArray(prevSpot)) {
                const lastP = prevSpot[prevSpot.length - 1];
                prevSpotSig = `${prevSpot.length}:${lastP ? `${lastP.t}:${lastP.frg}:${lastP.ins}` : ""}`;
                for (const pr of prevSpot) {
                  if (pr && pr.t && !byTime.has(pr.t)) byTime.set(pr.t, pr);
                }
              }
            } catch (e) {}
          }
          let rows = Array.from(byTime.values()).sort((a, b) => a.t.localeCompare(b.t));
          const latestSpotKey = `naver_spot_${marketType.toLowerCase()}_latest`;
          if (kv && rows.length) {
            const lastR = rows[rows.length - 1];
            const nextSpotSig = `${rows.length}:${lastR ? `${lastR.t}:${lastR.frg}:${lastR.ins}` : ""}`;
            if (nextSpotSig !== prevSpotSig && canWriteKv(spotKvKey, 300000)) {
              try {
                await kv.put(spotKvKey, JSON.stringify(rows), { expirationTtl: 7 * 86400 });
                if (canWriteKv(latestSpotKey, 1800000)) {
                  await kv.put(latestSpotKey, JSON.stringify({ bizdate: spotBiz, rows }), { expirationTtl: 14 * 86400 });
                }
              } catch (e) {}
            }
          } else if (kv && !rows.length) {
            try {
              const lastSaved = await kv.get(latestSpotKey, "json");
              if (lastSaved && Array.isArray(lastSaved.rows) && lastSaved.rows.length) {
                rows = lastSaved.rows;
                if (!latestBiz && lastSaved.bizdate) latestBiz = String(lastSaved.bizdate);
              }
            } catch (e) {}
          }
          return { rows, bizdate: latestBiz };
        } catch (e) {
          return { rows: [], bizdate: "" };
        }
      };

      const NOTICE_DERIV_UNLINKED = "파생 수급(지수선물·콜옵션·풋옵션·주식선물·미니선물)은 Cloudflare Worker Secrets에 KIS_APP_KEY · KIS_APP_SECRET(한국투자증권 OpenAPI)을 등록하면 즉시 활성화됩니다.";

      // [v72.8] 한국투자증권(KIS) OpenAPI 직결 — 장 마감(15:50 KST 이후/주말) 시 KV 캐시 즉시 반환(불필요한 KIS 갱신 중지)
      const fetchKisDerivatives = async () => {
        const appKey = (env && env.KIS_APP_KEY) ? String(env.KIS_APP_KEY).trim() : "";
        const appSecret = (env && env.KIS_APP_SECRET) ? String(env.KIS_APP_SECRET).trim() : "";
        if (!appKey || !appSecret) return { enabled: false };
        const KIS_BASE = "https://openapi.koreainvestment.com:9443";
        const kv = (env && env.GUESTBOOK_KV) ? env.GUESTBOOK_KV : null;

        // 0) 장중 여부 확인 및 기존 KV 캐시 선조회 (평일 08:55~15:50 KST 외에는 저장된 마감 데이터 즉시 반환)
        const kstDay = kstNow.getUTCDay();
        const kstHm = kstNow.getUTCHours() * 100 + kstNow.getUTCMinutes();
        const isDerivLiveWin = (kstDay >= 1 && kstDay <= 5 && kstHm >= 855 && kstHm <= 1550);
        const kvKey = `kis_deriv_eok_series_${todayYmd}`;
        let stored = { call: [], put: [], futures: [], stockFutures: [], mini: [] };
        if (kv) {
          try {
            const prev = await kv.get(kvKey, "json");
            if (prev && typeof prev === "object") stored = { ...stored, ...prev };
          } catch (e) {}
        }
        const latestDerivKey = "kis_deriv_eok_series_latest";
        let hasStored = Object.values(stored).some(arr => Array.isArray(arr) && arr.length > 0);
        if (!isDerivLiveWin && hasStored) {
          return { enabled: true, ok: true, unit: "억원", series: stored, error: "", marketClosed: true };
        }
        if (!isDerivLiveWin && !hasStored && kv) {
          try {
            const lastDeriv = await kv.get(latestDerivKey, "json");
            if (lastDeriv && lastDeriv.series && Object.values(lastDeriv.series).some(arr => Array.isArray(arr) && arr.length > 0)) {
              stored = { ...stored, ...lastDeriv.series };
              hasStored = true;
              return { enabled: true, ok: true, unit: "억원", series: stored, bizdate: lastDeriv.bizdate || "", error: "", marketClosed: true };
            }
          } catch (e) {}
        }

        // 1) Access Token (KV 캐시 우선 -> 1분 1회 발급 제한 보호)
        let token = "";
        if (kv) {
          try {
            const cached = await kv.get("kis_access_token_v1", "json");
            if (cached && cached.token && Number(cached.exp || 0) > Date.now() + 300000) {
              token = cached.token;
            }
          } catch (e) {}
        }
        if (!token) {
          const tr = await fetch(`${KIS_BASE}/oauth2/tokenP`, {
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
          if (kv) {
            try {
              await kv.put("kis_access_token_v1", JSON.stringify({ token, exp: Date.now() + 18 * 3600 * 1000 }), { expirationTtl: 19 * 3600 });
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
            const r = await fetch(u, {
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

        // 3) KV 장중 시계열 누적 (당일 HH:MM 기준 병합, 7일 보관 · [v80.4] 변경 감지 + 5분 쓰로틀)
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

        if (gotAny && kv) {
          const nextDerivSig = _derivSig(stored);
          if ((nextDerivSig !== prevDerivSig || !hasStored) && canWriteKv(kvKey, 300000)) {
            try {
              if (isDerivLiveWin || !hasStored) {
                await kv.put(kvKey, JSON.stringify(stored), { expirationTtl: 7 * 86400 });
              }
              if (canWriteKv(latestDerivKey, 1800000)) {
                await kv.put(latestDerivKey, JSON.stringify({ bizdate: todayYmd, series: stored }), { expirationTtl: 14 * 86400 });
              }
            } catch (e) {}
          }
        } else if (!gotAny && !Object.values(stored).some(arr => arr.length > 0) && kv) {
          try {
            const lastDeriv = await kv.get(latestDerivKey, "json");
            if (lastDeriv && lastDeriv.series && Object.values(lastDeriv.series).some(arr => Array.isArray(arr) && arr.length > 0)) {
              stored = { ...stored, ...lastDeriv.series };
            }
          } catch (e) {}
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
        const relayDerivUrl = (env && env.DERIV_RELAY_URL) ? String(env.DERIV_RELAY_URL).trim().replace(/\/+$/, "") : "";
        const [kospiRes, kosdaqRes, kisRes, relayRes] = await Promise.all([
          fetchNaverSpotTime("KOSPI"),
          fetchNaverSpotTime("KOSDAQ"),
          fetchKisDerivatives(),
          relayDerivUrl
            ? fetch(`${relayDerivUrl}/derivatives${reqDate ? `?date=${reqDate}` : ""}`, {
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
        const dSer = (derivRes && derivRes.ok && derivRes.series) ? derivRes.series : {};
        const callRows = Array.isArray(dSer.call) ? dSer.call : [];
        const putRows = Array.isArray(dSer.put) ? dSer.put : [];
        const futRows = Array.isArray(dSer.futures) ? dSer.futures : [];
        const stkFutRows = Array.isArray(dSer.stockFutures) ? dSer.stockFutures : [];
        const miniRows = Array.isArray(dSer.mini) ? dSer.mini : [];

        const spotAvailable = (kospiRows.length > 0 || kosdaqRows.length > 0);
        const derivAvailable = (futRows.length > 0 || callRows.length > 0 || putRows.length > 0 || stkFutRows.length > 0 || miniRows.length > 0);
        const usedYmd = kospiRes.bizdate || kosdaqRes.bizdate || (derivRes && derivRes.bizdate ? String(derivRes.bizdate).replace(/[^0-9]/g, "") : "") || todayYmd;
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
          derivNotice: derivAvailable ? "" : ((kisRes && kisRes.enabled && kisRes.error) ? `KIS API 응답 오류: ${kisRes.error}` : NOTICE_DERIV_UNLINKED),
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
        }, 10);
      } catch (err) {
        return new Response(JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) }), {
          status: 500,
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
        const blocks = String(htmlTxt || "").split(/(DRAM Spot Price|Module Spot Price|Flash Spot Price|NAND Flash Spot Price)/i);
        for (const blk of blocks) {
          const lw = blk.trim().toLowerCase();
          if (lw === "dram spot price") { curCat = "DRAM"; continue; }
          if (lw === "module spot price") { curCat = "MODULE"; continue; }
          if (lw.includes("flash spot price")) { curCat = "NAND"; continue; }
          const trs = blk.match(/<tr[^>]*>[\s\S]*?<\/tr>/gi) || [];
          for (const tr of trs) {
            const tdMatches = tr.match(/<td[^>]*>[\s\S]*?<\/td>/gi) || [];
            const tds = tdMatches.map(td => td.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());
            if (tds.length < 6) continue;
            const nm = tds[0];
            if (!/(DDR[345]|TLC|MLC|SLC|eMMC|UDIMM|RDIMM|Gb|GB)/i.test(nm)) continue;
            if (/item|high/i.test(nm)) continue;
            const nums = tds.slice(1).map(c => Number(c.replace(/[,%$]/g, "").trim())).filter(n => Number.isFinite(n));
            if (nums.length < 5) continue;
            const [dHigh, dLow, avg, chg] = nums.length >= 6 ? [nums[0], nums[1], nums[4], nums[5]] : [nums[0], nums[1], nums[3], nums[4]];
            if (!(avg > 0)) continue;
            items.push({ category: curCat, name: nm.slice(0, 60), high: Math.round(dHigh * 1000) / 1000, low: Math.round(dLow * 1000) / 1000, avg: Math.round(avg * 1000) / 1000, changePct: Math.round(chg * 100) / 100 });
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
        fetch("https://unitedcompute.ai/api/v1/gpus?vendor=nvidia&min_vram=24", { headers: ua, signal: AbortSignal.timeout(8000) }).then(r => r.ok ? r.json() : null).catch(() => null),
        Promise.all(gpuSpecs.map(([slug]) =>
          fetch(`https://unitedcompute.ai/api/v1/index?index=${slug}&history=daily`, { headers: ua, signal: AbortSignal.timeout(8000) }).then(r => r.ok ? r.json() : null).catch(() => null)
        )),
        fetch("https://www.dramexchange.com/", { headers: ua, signal: AbortSignal.timeout(9000) }).then(r => r.ok ? r.text() : "").catch(() => ""),
        fetch("https://openrouter.ai/rankings", { headers: ua, signal: AbortSignal.timeout(9000) }).then(r => r.ok ? r.text() : "").catch(() => "")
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
        const r = await fetch(`${relayUrl}/intel?ticker=${encodeURIComponent(ticker)}${force}`, {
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
          const r = await fetch(`${relayUrl}/health`, {
            headers: { "X-Relay-Secret": relaySecret },
            signal: AbortSignal.timeout(8000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp({ configured: true, ...j }, r.ok ? 200 : 502);
        }
        if (url.pathname === "/api/kiwoom/account" || url.pathname === "/api/kiwoom/orders" || url.pathname === "/api/kiwoom/watch") {
          const subPath = url.pathname === "/api/kiwoom/account" ? "/account" : (url.pathname === "/api/kiwoom/orders" ? "/orders" : "/watch");
          const refreshQ = url.searchParams.get("refresh") === "1" ? "?refresh=1" : "";
          const r = await fetch(`${relayUrl}${subPath}${refreshQ}`, {
            headers: { "X-Relay-Secret": relaySecret },
            signal: AbortSignal.timeout(18000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
        if (request.method !== "POST") {
          return jsonResp({ ok: false, error: "POST 요청만 허용됩니다." }, 405);
        }
        if (url.pathname === "/api/kiwoom/reserve-buy") {
          const orders = Array.isArray(reqBody && reqBody.orders) ? reqBody.orders : [];
          if (!orders.length) {
            return jsonResp({ ok: false, error: "예약매수할 종목이 비어 있습니다." }, 400);
          }
          const cleanOrders = orders.slice(0, 15).map(o => ({
            ticker: String(o.ticker || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String(o.name || o.ticker || "").slice(0, 40),
            qty: Math.max(0, Math.floor(Number(o.qty) || 0)),
            price: Math.max(0, Math.round(Number(o.price) || 0)),
            trdeTp: ["00", "03", "05"].includes(String(o.trdeTp || "00")) ? String(o.trdeTp || "00") : "00",
            exchange: String(o.exchange || "KRX").toUpperCase() === "NXT" ? "NXT" : "KRX"
          }));
          const r = await fetch(`${relayUrl}/reserve-buy`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify({ orders: cleanOrders }),
            signal: AbortSignal.timeout(25000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/sell") {
          const cleanSell = {
            ticker: String((reqBody && reqBody.ticker) || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String((reqBody && reqBody.name) || "").slice(0, 40),
            qty: Math.max(0, Math.floor(Number((reqBody && reqBody.qty) || 0))),
            price: Math.max(0, Math.round(Number((reqBody && reqBody.price) || 0))),
            trdeTp: ["00", "03", "05"].includes(String((reqBody && reqBody.trdeTp) || "00")) ? String(reqBody.trdeTp || "00") : "00",
            exchange: String((reqBody && reqBody.exchange) || "KRX").toUpperCase() === "NXT" ? "NXT" : "KRX"
          };
          const r = await fetch(`${relayUrl}/sell`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify(cleanSell),
            signal: AbortSignal.timeout(15000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/cancel") {
          const cleanCancel = {
            origOrdNo: String((reqBody && (reqBody.origOrdNo || reqBody.ordNo)) || "").trim().slice(0, 30),
            ticker: String((reqBody && reqBody.ticker) || "").trim().toUpperCase().replace(/^A(?=[0-9A-Z]{6}$)/, "").replace(/[^0-9A-Z]/g, "").padStart(6, "0"),
            name: String((reqBody && reqBody.name) || "").slice(0, 40),
            qty: Math.max(0, Math.floor(Number((reqBody && reqBody.qty) || 0))),
            exchange: String((reqBody && reqBody.exchange) || "KRX").toUpperCase() === "NXT" ? "NXT" : "KRX"
          };
          const r = await fetch(`${relayUrl}/cancel`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify(cleanCancel),
            signal: AbortSignal.timeout(15000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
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
            trailActivatePct: Math.max(0, Math.min(200, Number((reqBody && reqBody.trailActivatePct) || 0))),
            trailDropPct: Math.max(0, Math.min(50, Number((reqBody && reqBody.trailDropPct) || 0))),
            sellRatio: Number((reqBody && reqBody.sellRatio) || 100) === 50 ? 50 : 100,
            resetTrailing: Boolean(reqBody && reqBody.resetTrailing === true)
          };
          const r = await fetch(`${relayUrl}/watch/rule`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify(cleanRule),
            signal: AbortSignal.timeout(15000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
        if (url.pathname === "/api/kiwoom/watch-test") {
          const r = await fetch(`${relayUrl}/watch/test-telegram`, {
            method: "POST",
            headers: { "Content-Type": "application/json; charset=utf-8", "X-Relay-Secret": relaySecret },
            body: JSON.stringify({}),
            signal: AbortSignal.timeout(12000)
          });
          const j = await r.json().catch(() => ({ ok: false, error: "중계 서버 응답 파싱 실패" }));
          return jsonResp(j, r.status);
        }
      } catch (err) {
        return jsonResp({ ok: false, error: `오라클 중계 서버 연결 실패: ${err && err.message ? err.message : err}` }, 502);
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
          upstreamResp = await fetch(targetUrl, {
            method: "GET",
            redirect: "follow",
            headers: { "Accept": "application/json" },
          });
        } else if (request.method === "POST") {
          const rawBody = await request.text();
          let bodyPin = (request.headers.get("X-Sync-Pin") || "").trim();
          if (!bodyPin && rawBody) {
            try { bodyPin = String(JSON.parse(rawBody).pin || "").trim(); } catch (e) {}
          }
          if (!bodyPin) {
            return new Response(JSON.stringify({ ok: false, error: "PIN이 필요합니다." }), {
              status: 401,
              headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
            });
          }
          upstreamResp = await fetch(targetBase, {
            method: "POST",
            redirect: "follow",
            headers: { "Content-Type": "text/plain;charset=utf-8" },
            body: rawBody,
          });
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
          const resp = await fetch(yUrl, {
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
            const nr = await fetch(nUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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
          const r = await fetch(yUrl, {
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
          const nr = await fetch(nfUrl, { headers: { "User-Agent": "Mozilla/5.0" } });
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
            const r = await fetch(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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

      // 1) Primary: Naver domestic realtime batch endpoint (1-shot for all tickers)
      try {
        const batchUrl = `https://polling.finance.naver.com/api/realtime/domestic/stock/${tickers.join(",")}`;
        const r = await fetch(batchUrl, {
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
            if (!/^\d{6}$/.test(code)) continue;
            const price = toNum(d?.closePriceRaw ?? d?.closePrice);
            if (!Number.isFinite(price) || price <= 0) continue;
            let chgPct = toNum(d?.fluctuationsRatioRaw ?? d?.fluctuationsRatio);
            const dirCode = String(d?.compareToPreviousPrice?.code || "");
            if (Number.isFinite(chgPct)) {
              if ((dirCode === "4" || dirCode === "5") && chgPct > 0) chgPct = -chgPct;
              if ((dirCode === "1" || dirCode === "2") && chgPct < 0) chgPct = Math.abs(chgPct);
            } else {
              chgPct = 0;
            }
            quotes[code] = {
              price: Math.round(price),
              changePct: Number(chgPct.toFixed(2)),
              marketStatus: String(d?.marketStatus || ""),
            };
          }
        }
      } catch (e) {}

      // 2) Fallback: fetch any missing tickers in parallel from m.stock.naver.com/api/stock/{tk}/basic
      const missing = tickers.filter(tk => !quotes[tk]);
      if (missing.length) {
        await Promise.all(
          missing.map(async (tk) => {
            try {
              const r = await fetch(`https://m.stock.naver.com/api/stock/${tk}/basic`, {
                headers: {
                  "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
                  "Accept": "application/json",
                },
              });
              if (!r.ok) return;
              const d = await r.json();
              const price = toNum(d?.closePrice);
              if (!Number.isFinite(price) || price <= 0) return;
              let chgPct = toNum(d?.fluctuationsRatio);
              const dirCode = String(d?.compareToPreviousPrice?.code || "");
              if (Number.isFinite(chgPct)) {
                if ((dirCode === "4" || dirCode === "5") && chgPct > 0) chgPct = -chgPct;
                if ((dirCode === "1" || dirCode === "2") && chgPct < 0) chgPct = Math.abs(chgPct);
              } else {
                chgPct = 0;
              }
              quotes[tk] = {
                price: Math.round(price),
                changePct: Number(chgPct.toFixed(2)),
                marketStatus: String(d?.marketStatus || ""),
              };
            } catch (e) {}
          })
        );
      }

      const nowKst = new Date(Date.now() + 9 * 3600 * 1000);
      const hhmmss = nowKst.toISOString().slice(11, 19);
      return new Response(
        JSON.stringify({ ok: Object.keys(quotes).length > 0, count: Object.keys(quotes).length, kstTime: hhmmss, quotes }),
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
          const r = await fetch(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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
        const r = await fetch(acUrl, {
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
              const r = await fetch(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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
              const nr = await fetch(nfUrl, { headers: { "User-Agent": "Mozilla/5.0" } });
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
            const r = await fetch(`https://m.stock.naver.com/api/stock/${tk}/${path}`, { headers: naverHdrs });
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
            const r = await fetch(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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
            const r = await fetch(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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
                const r = await fetch(`https://api.stock.naver.com/stock/${encodeURIComponent(sym)}/basic`, { headers: naverHdrs });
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
              fetch(`https://api.stock.naver.com/stock/${encodeURIComponent(hit.sym)}/integration`, { headers: naverHdrs })
                .then(r => r.ok ? r.json() : null).catch(() => null),
              fetch(`https://api.stock.naver.com/stock/${encodeURIComponent(hit.sym)}/finance/quarter`, { headers: naverHdrs })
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
        const weeklyCandles = bars.map((b, i) => {
          const m4 = sma(closes, i, 4);
          const m13 = sma(closes, i, 13);
          const m26 = sma(closes, i, 26);
          const m52 = sma(closes, i, 52);
          const atr = sma(trs, i, Math.min(14, i + 1)) || (b.high - b.low);
          let hi6 = closes[i];
          for (let k = Math.max(0, i - 5); k <= i; k++) hi6 = Math.max(hi6, closes[k]);
          const tsFloor = b.close > 0 ? b.close * 0.72 : (isUs ? 0.01 : 1);
          const ts = Math.max(tsFloor, hi6 - atr * 2.2);
          const rnd = (val) => val == null ? null : (isUs ? Number(val.toFixed(2)) : Math.round(val));
          return {
            time: b.time, open: b.open, high: b.high, low: b.low, close: b.close, volume: b.volume,
            ma4: rnd(m4), ma13: rnd(m13), ma26: rnd(m26), ma52: rnd(m52), trailingStop: rnd(ts),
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
        const stopNum = lastBar.trailingStop || (isUs ? Number((lastCloseNum * 0.92).toFixed(2)) : Math.round(lastCloseNum * 0.92));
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
          rightBadge: alignWeeks > 0 ? `정배열 ${alignWeeks}주` : "전체검색",
          rightBadgeType: alignWeeks > 0 ? "BUY" : "WATCH",
          alignWeeks,
          prepWeeks: 0,
          score: alignWeeks > 0 ? "추세 양호" : "일반 조회",
          statusLabel: alignedLabel,
          sectorRank: `${exch} 전종목 검색`,
          marketCap: marketCapStr,
          mcapText: marketCapStr,
          dist52wHighPct,
          trailingStopPrice: fmtPx(stopNum),
          buyBand: { tier1: fmtPx(lastCloseNum), tier2: fmtPx(lastBar.ma4 || lastCloseNum) },
          weeklyCandles: weeklyCandles.slice(-115),
          earningsDetail,
          consensusData,
          investorDetail,
          supplyLine: investorDetail ? investorDetail.summaryBadge : "",
          aiSummary: `${stockName}(${tk}) 실시간 조회 결과입니다. 현재 주봉 ${alignedLabel}, 52주 고점 대비 ${dist52wHighPct >= 0 ? "+" : ""}${dist52wHighPct}%, 주봉 ATR 방어선은 ${fmtPx(stopNum)}입니다.`,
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
        const r = await fetch(`https://m.stock.naver.com/api/stock/${tk}/integration`, {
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
              : await fetch(`https://m.stock.naver.com/api/stock/${bp.code}/integration`, {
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
          const r1 = await fetch(`https://m.stock.naver.com/api/stock/${tk}/etf?pageSize=10&page=1`, {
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
            const r2 = await fetch(`https://m.stock.naver.com/api/stock/${tk}/integration`, {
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
            const r = await fetch(yUrl, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } });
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
          const r = await fetch(`https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=1d&range=5d`, {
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
          const r = await fetch("https://m.stock.naver.com/api/index/KPI200/basic", {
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
              fetch(`https://m.stock.naver.com/api/index/KPI200/price?pageSize=60&page=${pg}`, { headers: naverHdrs })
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
        const resp = await fetch(yUrl, {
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
        const rssResp = await fetch(RSS_URL, {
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
        const imgResp = await fetch(parsedU.toString(), {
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
        const resp = await fetch(postUrl, {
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
        return new Response(JSON.stringify({ ok: false, error: String(err) }), {
          status: 500,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8", "Cache-Control": "no-store" },
        });
      }
    }


    // [v70.1] 관리자 PIN 전용 방문자 IP·지역·경로 로그 조회 (/api/visits)
    if (url.pathname === "/api/visits") {
      const kv = env && env.GUESTBOOK_KV;
      const VISIT_KEY = "momofort_visits_v1";
      const managePin = (env && env.MANAGE_PIN) ? String(env.MANAGE_PIN).trim() : ((env && env.ADMIN_PIN) ? String(env.ADMIN_PIN).trim() : "");
      const myIp = request.headers.get("CF-Connecting-IP") || "-";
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
          await kv.put(VISIT_KEY, "[]");
        }
        const raw = kv ? await kv.get(VISIT_KEY) : "[]";
        const list = raw ? JSON.parse(raw) : [];
        const rows = Array.isArray(list) ? list : [];
        const uniqIps = new Set(rows.map(r => r.ip)).size;
        const humanCnt = rows.filter(r => !r.isBot).length;
        const botCnt = rows.length - humanCnt;
        const extCnt = rows.filter(r => !r.isBot && r.ip !== myIp).length;

        const trs = rows.map(r => {
          const isMe = r.ip === myIp;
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
            <h1 style="margin:0;font-size:18px">📡 MOMOFORT 최근 방문자 로그 (최대 100건)</h1>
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

    if (env && env.ASSETS) {
      // [v70.2] 유효 SPA 경로 화이트리스트 — /lander/... 등 해외 스캐너 봇 경로는 즉시 404 반환 및 방문 로그 제외
      const cleanPath = url.pathname.replace(/^\/+|\/+$/g, "");
      // [v79.2] 정적 호스팅 내부/비공개 소스 파일 노출 원천 차단
      if (/\.(py|toml|env|yml|yaml|sh|bak|zip|md|sql|log|key|pem|ini)$/i.test(url.pathname) || /^\/(worker\.js|wrangler\.jsonc?|preview_[^/]*|\.git\/|\.github\/)/i.test(url.pathname)) {
        return new Response("Not Found", { status: 404, headers: { ...SEC_HEADERS, "Cache-Control": "public, max-age=3600" } });
      }
      const validSpaTabs = new Set(["", "onset", "progress", "warning", "longterm", "exit", "portfolio", "journal", "rules", "scorecard", "calendar", "etf", "credit", "derivatives", "supply", "thermometer", "market", "feargreed", "participation", "highlow", "industry", "export", "macro", "blog", "research"]);
      const isValidSpaRoute = validSpaTabs.has(cleanPath) || /^(?=[0-9A-Za-z]{6}$)(?=.*\d)[0-9A-Za-z]{6}$/.test(cleanPath) || /^[A-Za-z]{1,5}(-[A-Za-z])?$/.test(cleanPath);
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
        const isBot = /bot|crawl|spider|slurp|headless|curl|python|wget|preview|lighthouse|uptime|monitor/i.test(ua);
        const device = /iPhone/i.test(ua) ? "iPhone"
          : (/iPad/i.test(ua) ? "iPad"
          : (/Android/i.test(ua) ? "Android"
          : (/Macintosh|Mac OS/i.test(ua) ? "Mac"
          : (/Windows/i.test(ua) ? "Windows" : (isBot ? "Bot" : "Other")))));
        const nowKst = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(5, 16).replace("T", " ");
        console.log(`[VISIT] ${nowKst} | ${ip} | ${loc} | ${url.pathname} | ${device}`);
        // [v80.4] 봇/크롤러는 KV PUT 제외 + 동일 IP 15분(900초) 중복 제외로 KV 일일 쓰기 한도 보호
        if (!isBot && env.GUESTBOOK_KV && ctx && typeof ctx.waitUntil === "function") {
          ctx.waitUntil((async () => {
            try {
              const VISIT_KEY = "momofort_visits_v1";
              const raw = await env.GUESTBOOK_KV.get(VISIT_KEY);
              const list = raw ? JSON.parse(raw) : [];
              const arr = Array.isArray(list) ? list : [];
              const nowMs = Date.now();
              const recentSame = arr.find(x => x.ip === ip && (nowMs - (x.ts || 0)) < 900000);
              if (recentSame) return;
              const next = [{ ts: nowMs, time: nowKst, ip, loc, path: url.pathname, device, isBot: false }, ...arr].slice(0, 100);
              await env.GUESTBOOK_KV.put(VISIT_KEY, JSON.stringify(next));
            } catch (e) {}
          })());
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
