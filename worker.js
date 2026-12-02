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

    if (env && env.ASSETS) {
      return env.ASSETS.fetch(request);
    }
    return new Response("Not Found", { status: 404 });
  },
};
