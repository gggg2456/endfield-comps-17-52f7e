// Netlify Functions v2 入口：普通接口复用 server/skland-core.mjs；
// 扫码流程使用 Netlify Blobs 持久化中间会话，并拆成短请求：
// create -> check(1 次上游) -> exchange(3 次) -> box/fetch(2 次)，避免单请求超时与跨实例丢内存。
import { createSklandCore } from "../../server/skland-core.mjs";
import { createClient, STORAGE_CREDENTIAL_KEY, STORAGE_OAUTH_TOKEN_KEY, STORAGE_DID_KEY, STORAGE_USER_ID_KEY } from "skland-kit";
import { getStore } from "@netlify/blobs";

const store = getStore({ name: "skland", consistency: "strong" });
const TTL = 10 * 60 * 1000;
const REMEMBER_TTL = 30 * 24 * 3600 * 1000;
const core = createSklandCore({ statelessQr: true, onSession: async (s) => ({ rememberToken: await makeRemember(s) }) });
const QR_PATHS = ["/api/skland/qr/create", "/api/skland/qr/check", "/api/skland/auth/exchange", "/api/skland/box/fetch", "/api/skland/clear", "/api/skland/session/restore", "/api/skland/session/forget"];
const REMEMBER_RE = /^[0-9a-f-]{20,60}$/i;
async function makeRemember(s) {
  if (!s || !s.cred || !s.token) return "";
  const token = crypto.randomUUID();
  await store.setJSON("remember:" + token, { cred: s.cred, token: s.token, did: s.did || "", userId: s.userId || "", createdAt: Date.now(), lastUsedAt: Date.now() });
  return token;
}
async function getRemember(token) {
  if (!REMEMBER_RE.test(token || "")) return null;
  try {
    const v = await store.get("remember:" + token, { type: "json" });
    if (!v || !v.cred || !v.token) return null;
    if (Date.now() - (v.lastUsedAt || v.createdAt || 0) > REMEMBER_TTL) { await store.delete("remember:" + token); return null; }
    return v;
  } catch { return null; }
}

function allowOrigin(origin) {
  if (origin === "https://gggg2456.github.io" || origin === "https://gilded-vacherin-d51c84.netlify.app") return origin;
  if (/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(origin)) return origin;
  return "";
}
function json(status, obj, origin, extra) {
  const h = { "Content-Type": "application/json; charset=utf-8", "Access-Control-Allow-Origin": allowOrigin(origin), "Access-Control-Allow-Headers": "Content-Type, Accept, X-Session-Id", "Access-Control-Allow-Methods": "GET, POST, OPTIONS", "Access-Control-Max-Age": "600", ...(extra || {}) };
  if (!h["Access-Control-Allow-Origin"]) delete h["Access-Control-Allow-Origin"];
  return new Response(JSON.stringify(obj), { status, headers: h });
}
function mapStatus(err) {
  const c = err && typeof err === "object" && "cause" in err ? err.cause : null;
  if (!c || typeof c !== "object") return null;
  const st = Number(c.status);
  if (st === 100) return "pending";
  if (st === 101) return "scanned";
  if (st === 102) return "expired";
  return null;
}
async function readBody(request) {
  try { const t = await request.text(); return t ? JSON.parse(t) : {}; } catch { return null; }
}
function sidOf(request) {
  const sid = (request.headers.get("x-session-id") || "").trim();
  return /^[A-Za-z0-9_-]{8,100}$/.test(sid) ? sid : "";
}
async function getJSON(key) {
  try {
    const v = await store.get(key, { type: "json" });
    if (!v) return null;
    if (v.createdAt && Date.now() - v.createdAt > TTL) { try { await store.delete(key); } catch {} return null; }
    return v;
  } catch { return null; }
}
async function del(key) { try { await store.delete(key); } catch {} }

async function handleQr(request, url, path, origin) {
  if (request.method === "OPTIONS") {
    const h = { "Access-Control-Allow-Origin": allowOrigin(origin), "Access-Control-Allow-Headers": "Content-Type, Accept, X-Session-Id", "Access-Control-Allow-Methods": "GET, POST, OPTIONS", "Access-Control-Max-Age": "600" };
    if (!h["Access-Control-Allow-Origin"]) delete h["Access-Control-Allow-Origin"];
    return new Response(null, { status: 204, headers: h });
  }
  const sid = sidOf(request);
  if (!sid) return json(400, { error: "缺少会话标识" }, origin);
  const store_ = { store, get: getJSON, set: (k, v) => store.setJSON(k, v), del };
  if (path === "/api/skland/qr/create" && request.method === "POST") {
    try {
      const client = createClient({ timeout: 30000 });
      const data = await client.collections.hypergryph.generateScanLoginUrl();
      const ticket = data.scanId || data.scan_id || data.ticket;
      const qrUrl = data.scanUrl || data.scan_url || data.qrUrl || data.url;
      if (!ticket || !qrUrl) return json(502, { error: "扫码接口返回异常" }, origin);
      const device = (await client.storage.getItem(STORAGE_DID_KEY)) || "skland-kit";
      await store_.set("scan:" + sid + ":" + ticket, { ticket, device, createdAt: Date.now() });
      return json(200, { ticket, qrUrl, device }, origin);
    } catch { return json(502, { error: "扫码上游不可用，请稍后重试" }, origin); }
  }
  if (path === "/api/skland/qr/check" && request.method === "GET") {
    const ticket = url.searchParams.get("ticket") || "";
    const scan = await store_.get("scan:" + sid + ":" + ticket);
    if (!scan) return json(404, { error: "会话不存在或已过期" }, origin);
    try {
      const client = createClient({ timeout: 30000 });
      await client.storage.setItems([{ key: STORAGE_DID_KEY, value: scan.device }]);
      const st = await client.collections.hypergryph.getScanStatus(ticket);
      const raw = String(st?.scanStatus ?? st?.status ?? "").toLowerCase();
      const scanCode = st?.scanCode || st?.scan_code || "";
      let status = "pending";
      if (scanCode) status = "confirmed";
      else if (raw.includes("scan")) status = "scanned";
      else if (raw.includes("expire")) status = "expired";
      else if (raw.includes("cancel")) status = "canceled";
      else if (raw.includes("fail") || raw.includes("error")) status = "failed";
      if (scanCode) await store_.set("scan:" + sid + ":" + ticket, { ...scan, scanCode });
      return json(200, { status }, origin);
    } catch (e) {
      const m = mapStatus(e);
      if (m) return json(200, { status: m }, origin);
      return json(502, { error: "扫码状态查询失败，请刷新重试" }, origin);
    }
  }
  if (path === "/api/skland/auth/exchange" && request.method === "POST") {
    const body = await readBody(request);
    if (body === null) return json(400, { error: "请求体不是合法 JSON" }, origin);
    const ticket = String(body.ticket || "");
    const scan = await store_.get("scan:" + sid + ":" + ticket);
    if (!scan) return json(404, { error: "会话不存在或已过期" }, origin);
    if (!scan.scanCode) return json(409, { error: "请等待扫码确认后再继续" }, origin);
    try {
      const client = createClient({ timeout: 30000 });
      await client.storage.setItems([{ key: STORAGE_DID_KEY, value: scan.device }]);
      const oauth = await client.collections.hypergryph.getOAuthTokenByScanCode(scan.scanCode);
      const grant = await client.collections.hypergryph.grantAuthorizeCode(oauth);
      const auth = await client.signIn(grant.code);
      const cred = await client.storage.getItem(STORAGE_CREDENTIAL_KEY);
      const token = await client.storage.getItem(STORAGE_OAUTH_TOKEN_KEY);
      const did = (await client.storage.getItem(STORAGE_DID_KEY)) || scan.device;
      const userId = auth?.userId || (await client.storage.getItem(STORAGE_USER_ID_KEY)) || "";
      if (!cred || !token) return json(502, { error: "换取会话失败，请刷新二维码重试" }, origin);
      const sessionId = crypto.randomUUID();
      await store_.set("sess:" + sid + ":" + sessionId, { cred, token, did, userId, createdAt: Date.now() });
      await store_.del("scan:" + sid + ":" + ticket);
      const rememberToken = await makeRemember({ cred, token, did, userId });
      return json(200, { ok: true, sessionId, rememberToken }, origin);
    } catch { return json(502, { error: "换取会话失败，请刷新二维码重试" }, origin); }
  }
  if (path === "/api/skland/box/fetch" && request.method === "POST") {
    const body = await readBody(request);
    if (body === null) return json(400, { error: "请求体不是合法 JSON" }, origin);
    const sessionId = String(body.sessionId || "");
    const sess = await store_.get("sess:" + sid + ":" + sessionId);
    if (!sess) return json(404, { error: "会话不存在或已过期，请重新扫码" }, origin);
    try {
      const client = createClient({ timeout: 30000 });
      const items = [
        { key: STORAGE_CREDENTIAL_KEY, value: sess.cred },
        { key: STORAGE_OAUTH_TOKEN_KEY, value: sess.token },
        { key: STORAGE_DID_KEY, value: sess.did },
      ];
      if (sess.userId) items.push({ key: STORAGE_USER_ID_KEY, value: sess.userId });
      await client.storage.setItems(items);
      const payload = await core.fetchPayload(client);
      if (!payload.characters.length) return json(404, { error: "该账号终末地角色未返回干员列表" }, origin);
      await store_.del("sess:" + sid + ":" + sessionId);
      return json(200, { ...payload, sessionId }, origin);
    } catch (e) {
      const stage = (e && e.qrStage) || "处理角色数据";
      let detail = "";
      try { const c = e && e.cause; if (c) detail = String(c.msg || c.message || (c.code !== undefined ? ("code " + c.code) : "")).replace(/[A-Za-z0-9+/=_-]{24,}/g, "").slice(0, 40); } catch {}
      return json(502, { error: "获取账号信息失败（" + stage + (detail ? "：" + detail : "") + "），请刷新二维码重试" }, origin);
    }
  }
  if (path === "/api/skland/session/restore" && request.method === "POST") {
    const body = await readBody(request);
    if (body === null) return json(400, { error: "请求体不是合法 JSON" }, origin);
    const token = String(body.token || "");
    const rem = await getRemember(token);
    if (!rem) return json(404, { error: "登录信息已失效，请重新同步", code: "REMEMBER_EXPIRED" }, origin);
    try {
      const client = createClient({ timeout: 30000 });
      await client.storage.setItems([
        { key: STORAGE_CREDENTIAL_KEY, value: rem.cred },
        { key: STORAGE_OAUTH_TOKEN_KEY, value: rem.token },
        { key: STORAGE_DID_KEY, value: rem.did || "" },
        ...(rem.userId ? [{ key: STORAGE_USER_ID_KEY, value: rem.userId }] : [])
      ]);
      let payload = null;
      try { payload = await core.fetchPayload(client); } catch (e) {
        try {
          await client.refresh();
          payload = await core.fetchPayload(client);
        } catch (e2) { return json(502, { error: "自动恢复登录失败，请重新同步", code: "REMEMBER_FAILED" }, origin); }
      }
      const cred = await client.storage.getItem(STORAGE_CREDENTIAL_KEY) || rem.cred;
      const newToken = await client.storage.getItem(STORAGE_OAUTH_TOKEN_KEY) || rem.token;
      const did = (await client.storage.getItem(STORAGE_DID_KEY)) || rem.did || "";
      await store.setJSON("remember:" + token, { ...rem, cred, token: newToken, did, lastUsedAt: Date.now() });
      return json(200, { ...payload, sessionId: crypto.randomUUID(), rememberToken: token }, origin);
    } catch { return json(502, { error: "自动恢复登录失败，请重新同步" }, origin); }
  }
  if (path === "/api/skland/session/forget" && request.method === "POST") {
    const body = await readBody(request) || {};
    const token = String(body.token || "");
    if (REMEMBER_RE.test(token)) await store.del("remember:" + token);
    return json(200, { ok: true }, origin);
  }
  if (path === "/api/skland/clear" && request.method === "POST") {
    try {
      const body = await readBody(request) || {};
      if (body.sessionId) await store_.del("sess:" + sid + ":" + String(body.sessionId));
      if (body.ticket) await store_.del("scan:" + sid + ":" + String(body.ticket));
      if (body.rememberToken && REMEMBER_RE.test(String(body.rememberToken))) await store_.del("remember:" + String(body.rememberToken));
    } catch {}
    return json(200, { ok: true }, origin);
  }
  return json(404, { error: "not found" }, origin);
}

export default async function handler(request, context) {
  const origin = request.headers.get("origin") || "";
  try {
    const url = new URL(request.url);
    if (QR_PATHS.includes(url.pathname)) return await handleQr(request, url, url.pathname, origin);
    return await core.handleWeb(request);
  } catch (e) {
    return json(502, { error: "代理暂时不可用" }, origin);
  }
}

export const config = { path: ["/api/skland/*", "/health"] };
