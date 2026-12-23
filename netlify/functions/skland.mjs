// Netlify Functions v2 (Web 标准 Request -> Response) 入口，复用 server/skland-core.mjs。
// 无状态扫码：/qr/check 确认后在同一次请求内完成换取会话与拉取角色卡；scanStatus 100/101/102 已映射为正常轮询状态。
import { createSklandCore } from "../../server/skland-core.mjs";

const core = createSklandCore({ statelessQr: true });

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
