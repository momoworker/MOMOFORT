// MOMOFORT Cloudflare Worker — 행망 우회 구글 드라이브 동기화 프록시 (/api/sync) + 정적 자산 서빙
const DEFAULT_GAS_URL = "https://script.google.com/macros/s/AKfycbxWvyXJCxknefMUqHYX6YSgm5eh8kNwQEt6Z3yDGuTonaAx7t-i0NhOxnehZ1VEZ74y/exec";

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/api/sync") {
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: CORS_HEADERS });
      }
      const targetBase = (env && env.GAS_SYNC_URL) ? env.GAS_SYNC_URL : DEFAULT_GAS_URL;
      try {
        let upstreamResp;
        if (request.method === "GET") {
          const pin = url.searchParams.get("pin") || "";
          const targetUrl = `${targetBase}?pin=${encodeURIComponent(pin)}`;
          upstreamResp = await fetch(targetUrl, {
            method: "GET",
            redirect: "follow",
            headers: { "Accept": "application/json" },
          });
        } else if (request.method === "POST") {
          const rawBody = await request.text();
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
        return new Response(text, {
          status: upstreamResp.status,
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
      const suffixes = mkt.includes("KOSDAQ") ? [".KQ", ".KS"] : [".KS", ".KQ"];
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
            byDate.set(tStr, { time: tStr, open: Math.round(o), high: Math.round(h), low: Math.round(l), close: Math.round(c), volume: Math.round(v) });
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
      return new Response(JSON.stringify({ ok: false, error: "일봉 데이터를 찾지 못했습니다" }), {
        status: 404,
        headers: { ...CORS_HEADERS, "Content-Type": "application/json;charset=utf-8" },
      });
    }

    if (env && env.ASSETS) {
      return env.ASSETS.fetch(request);
    }
    return new Response("Not Found", { status: 404 });
  },
};
