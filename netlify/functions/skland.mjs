// Netlify Functions v2 (Web 标准 Request -> Response) 入口，复用 server/skland-core.mjs。
// 使用内存会话完成分步扫码（create -> check -> exchange -> box/fetch），每次请求只做少量上游调用，避免 Netlify 单请求超时。
import { createSklandCore } from "../../server/skland-core.mjs";

const core = createSklandCore({});

export default async function handler(request, context) {
  try {
    return await core.handleWeb(request);
  } catch (e) {
    const origin = request.headers.get("origin") || "";
    const allow = origin === "https://gggg2456.github.io" || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(origin) ? origin : "";
    return new Response(JSON.stringify({ error: "代理暂时不可用" }), {
      status: 502,
      headers: { "Content-Type": "application/json; charset=utf-8", "Access-Control-Allow-Origin": allow },
    });
  }
}

export const config = { path: ["/api/skland/*", "/health"] };
