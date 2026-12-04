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
      const tickers = Array.from(
        new Set(
          rawTks
            .split(",")
            .map(s => s.replace(/[^0-9]/g, "").padStart(6, "0"))
            .filter(s => /^\d{6}$/.test(s))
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
            const code = String(d?.itemCode || d?.stockCode || "").replace(/[^0-9]/g, "").padStart(6, "0");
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

    if (env && env.ASSETS) {
      const assetResp = await env.ASSETS.fetch(request);
      if (assetResp.status === 404 && request.method === "GET" && !url.pathname.includes(".")) {
        return env.ASSETS.fetch(new Request(new URL("/index.html", url.origin), request));
      }
      return assetResp;
    }
    return new Response("Not Found", { status: 404 });
  },
};
