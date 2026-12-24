// Netlify Functions v2 入口：普通接口复用 server/skland-core.mjs；
// 扫码流程使用 Netlify Blobs 持久化中间会话，并拆成短请求：
// create -> check(1 次上游) -> exchange(3 次) -> box/fetch(2 次)，避免单请求超时与跨实例丢内存。
import { createSklandCore } from "../../server/skland-core.mjs";
import { createClient, STORAGE_CREDENTIAL_KEY, STORAGE_OAUTH_TOKEN_KEY, STORAGE_DID_KEY, STORAGE_USER_ID_KEY } from "skland-kit";
import { getStore } from "@netlify/blobs";
// deploy-trigger: gacha+ark-info+endfield-sanity

const store = getStore({ name: "skland", consistency: "strong" });
const TTL = 10 * 60 * 1000;
const REMEMBER_TTL = 30 * 24 * 3600 * 1000;
const core = createSklandCore({ statelessQr: true, onSession: async (s) => ({ rememberToken: await makeRemember(s) }) });
const QR_PATHS = ["/api/skland/qr/create", "/api/skland/qr/check", "/api/skland/auth/exchange", "/api/skland/box/fetch", "/api/skland/clear", "/api/skland/session/restore", "/api/skland/session/forget", "/api/skland/gacha", "/api/skland/ark-info"];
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


async function gachaFetchJson(url, opts) {
  const r = await fetch(url, { ...(opts || {}), headers: { "User-Agent": "Skland/1.32.1 (com.hypergryph.skland; build:103201004; Android 33; ) Okhttp/4.11.0", "Accept-Encoding": "gzip", "Connection": "close", ...(opts && opts.headers ? opts.headers : {}) } });
  const txt = await r.text();
  let j = null; try { j = JSON.parse(txt); } catch {}
  return { status: r.status, json: j || {}, headers: r.headers };
}
async function hypergryphWebToken(sklandToken) {
  const r = await gachaFetchJson("https://as.hypergryph.com/user/oauth2/v2/grant", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ appCode: "be36d44aa36bfb5b", token: sklandToken, type: 1 }) });
  return r.json && r.json.data && r.json.data.token ? r.json.data.token : "";
}
async function roleTokenByUid(uid, webToken) {
  const r = await gachaFetchJson("https://binding-api-account-prod.hypergryph.com/account/binding/v1/u8_token_by_uid", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ uid: String(uid), token: webToken }) });
  return r.json && r.json.data && r.json.data.token ? r.json.data.token : "";
}
function summarizeGacha(records) {
  const total = records.length; const six = records.filter(function (r) { return Number(r.rarity) >= 6; }).length;
  const sorted = records.slice().sort(function (a, b) { return (a.ts || 0) - (b.ts || 0); });
  let pity = 0; sorted.forEach(function (r) { if (Number(r.rarity) >= 6) pity = 0; else pity++; });
  const pools = {}; const sixPools = {};
  records.forEach(function (r) { const p = r.poolName || "未知卡池"; pools[p] = (pools[p] || 0) + 1; if (Number(r.rarity) >= 6) sixPools[p] = (sixPools[p] || 0) + 1; });
  return { total: total, six: six, rate: total ? Number((six / total * 100).toFixed(2)) : 0, avg: six ? Number((total / six).toFixed(1)) : null, pity: sorted.length ? pity : null, pools: pools, sixPools: sixPools, upNote: "接口抽卡记录不含 UP 标记，UP 分布待补；以下为各卡池 6★ 分布" };
}
async function fetchArknightsGacha(webToken, uid) {
  const roleToken = await roleTokenByUid(uid, webToken);
  if (!roleToken) return null;
  const login = await gachaFetchJson("https://ak.hypergryph.com/user/api/role/login", { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ token: roleToken }) });
  let cookie = ""; try { const sc = login.headers.getSetCookie ? login.headers.getSetCookie() : [login.headers.get("set-cookie") || ""]; for (const c of sc) { const m = /ak-user-center=([^;]+)/.exec(c || ""); if (m) cookie = "ak-user-center=" + m[1]; } } catch {}
  if (!cookie) return null;
  const headers = { "X-Account-Token": webToken, "X-Role-Token": roleToken, "Cookie": cookie, "Accept": "application/json" };
  const cateRes = await gachaFetchJson("https://ak.hypergryph.com/user/api/inquiry/gacha/cate?uid=" + encodeURIComponent(uid), { headers });
  const cates = (cateRes.json && cateRes.json.data) || [];
  const records = [];
  for (const cate of cates) {
    let gachaTs = "", pos = "";
    for (let page = 0; page < 30; page++) {
      let url = "https://ak.hypergryph.com/user/api/inquiry/gacha/history?uid=" + encodeURIComponent(uid) + "&category=" + encodeURIComponent(cate.id || "") + "&size=100";
      if (gachaTs && pos !== "") url += "&gachaTs=" + encodeURIComponent(gachaTs) + "&pos=" + encodeURIComponent(pos);
      const r = await gachaFetchJson(url, { headers });
      const data = (r.json && r.json.data) || {}; const list = Array.isArray(data.list) ? data.list : [];
      list.forEach(function (x) { records.push({ name: x.charName || x.charId || "", rarity: Number(x.rarity) || 0, poolName: x.poolName || cate.name || "", ts: Math.floor(Number(x.gachaTs) / 1000) || 0, game: "arknights" }); });
      if (!data.hasMore || !list.length) break;
      const last = list[list.length - 1]; gachaTs = String(last.gachaTs || ""); pos = String(last.pos !== undefined ? last.pos : "");
      if (!gachaTs) break;
    }
  }
  return records;
}
async function fetchEndfieldGacha(webToken, roleId, serverId) {
  const roleToken = await roleTokenByUid(roleId, webToken);
  if (!roleToken) return null;
  const records = [];
  const jobs = [["char", "E_CharacterGachaPoolType_Standard"], ["char", "E_CharacterGachaPoolType_Special"], ["char", "E_CharacterGachaPoolType_Beginner"], ["weapon", ""]];
  for (const job of jobs) {
    const kind = job[0]; const poolType = job[1]; let seq = "";
    for (let page = 0; page < 20; page++) {
      let url = "https://ef-webview.hypergryph.com/api/record/" + kind + "?token=" + encodeURIComponent(roleToken) + "&server_id=" + encodeURIComponent(serverId) + "&lang=zh-cn";
      if (poolType) url += "&pool_type=" + encodeURIComponent(poolType);
      if (seq) url += "&seq_id=" + encodeURIComponent(seq);
      const r = await gachaFetchJson(url);
      if (r.json && r.json.code) break;
      const data = (r.json && r.json.data) || {}; const list = Array.isArray(data.list) ? data.list : [];
      list.forEach(function (x) {
        const name = kind === "weapon" ? (x.weaponName || x.weaponId || "") : (x.charName || x.charId || "");
        records.push({ name: name, rarity: Number(x.rarity) || 0, poolName: x.poolName || (kind === "weapon" ? "武器池" : "角色池"), ts: Math.floor(Number(x.gachaTs) / 1000) || 0, game: "endfield", kind: kind });
      });
      if (!data.hasMore || !list.length) break;
      seq = String(list[list.length - 1].seqId || "");
      if (!seq) break;
    }
  }
  return records;
}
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
  if (path === "/api/skland/gacha" && request.method === "POST") {
    const body = await readBody(request);
    if (body === null) return json(400, { error: "请求体不是合法 JSON" }, origin);
    const remTok = String(body.token || "");
    const rem = await getRemember(remTok);
    if (!rem) return json(401, { error: "请先登录账户", code: "LOGIN_REQUIRED" }, origin);
    const game = String(body.game || "endfield") === "arknights" ? "arknights" : "endfield";
    try {
      const client = createClient({ timeout: 30000 });
      await client.storage.setItems([
        { key: STORAGE_CREDENTIAL_KEY, value: rem.cred },
        { key: STORAGE_OAUTH_TOKEN_KEY, value: rem.token },
        { key: STORAGE_DID_KEY, value: rem.did || "" },
        ...(rem.userId ? [{ key: STORAGE_USER_ID_KEY, value: rem.userId }] : [])
      ]);
      const payload = await core.fetchPayload(client);
      const webToken = await hypergryphWebToken(rem.token);
      if (!webToken) return json(502, { error: "获取通行证令牌失败，请重新同步", code: "GACHA_TOKEN_FAILED" }, origin);
      let records = null;
      if (game === "arknights") {
        const role = (payload.arknightsRoles || [])[0];
        if (!role) return json(404, { error: "该账号未绑定明日方舟角色", code: "NO_ROLE" }, origin);
        records = await fetchArknightsGacha(webToken, role.uid);
      } else {
        const role = payload.selectedRole || (payload.roles || [])[0];
        if (!role) return json(404, { error: "该账号未绑定终末地角色", code: "NO_ROLE" }, origin);
        records = await fetchEndfieldGacha(webToken, role.roleId, role.serverId);
      }
      if (!records) return json(502, { error: "拉取抽卡记录失败，请稍后重试", code: "GACHA_FETCH_FAILED" }, origin);
      const summary = summarizeGacha(records);
      return json(200, { ok: true, game: game, summary: summary, recordCount: records.length }, origin);
    } catch (e) { return json(502, { error: "拉取抽卡记录失败，请稍后重试", code: "GACHA_FAILED" }, origin); }
  }
  if (path === "/api/skland/ark-info" && request.method === "POST") {
    const body = await readBody(request);
    if (body === null) return json(400, { error: "请求体不是合法 JSON" }, origin);
    const rem = await getRemember(String(body.token || ""));
    if (!rem) return json(401, { error: "请先登录账户", code: "LOGIN_REQUIRED" }, origin);
    try {
      const client = createClient({ timeout: 30000 });
      await client.storage.setItems([{ key: STORAGE_CREDENTIAL_KEY, value: rem.cred }, { key: STORAGE_OAUTH_TOKEN_KEY, value: rem.token }, { key: STORAGE_DID_KEY, value: rem.did || "" }, ...(rem.userId ? [{ key: STORAGE_USER_ID_KEY, value: rem.userId }] : [])]);
      const payload = await core.fetchPayload(client);
      const role = (payload.arknightsRoles || [])[0];
      if (!role) return json(404, { error: "该账号未绑定明日方舟角色", code: "NO_ROLE" }, origin);
      const info = await client.collections.player.getInfo({ uid: role.uid });
      const st = info.status || {}; const ap = st.ap || {}; const b = info.building || {};
      const roomsOf = (arr) => Array.isArray(arr) ? arr.map(function (r) { return { level: r.level, chars: (r.chars || []).map(function (c) { return c.name || c.charId || ""; }), speed: r.speed, comfort: r.comfort, formulaId: r.formulaId, state: r.state }; }) : [];
      return json(200, { ok: true, game: "arknights", summary: {
        name: st.name || role.name || "", level: st.level, ap: { current: ap.current, max: ap.max, completeRecoveryTime: ap.completeRecoveryTime, lastApAddTime: ap.lastApAddTime },
        charsCount: Array.isArray(info.chars) ? info.chars.length : null,
        building: { control: roomsOf(b.control ? [b.control] : [])[0] || null, powers: roomsOf(b.powers), manufactures: roomsOf(b.manufactures), tradings: roomsOf(b.tradings), dormitories: roomsOf(b.dormitories), hire: b.hire ? { level: b.hire.level, state: b.hire.state } : null, meeting: b.meeting ? { level: b.meeting.level } : null, labor: b.labor || null, tiredChars: Array.isArray(b.tiredChars) ? b.tiredChars.length : null, furniture: b.furniture || null },
        operators: (Array.isArray(info.chars) ? info.chars : []).map(function (c) { var ci = (info.charInfoMap || {})[c.charId] || {}; return { charId: c.charId, name: ci.name || c.charId || "", rarity: Number(ci.rarity || 0) + 1, level: c.level, elite: c.evolvePhase, mainSkillLvl: c.mainSkillLvl, skills: (c.skills || []).map(function (sk) { return { id: sk.id, sp: sk.specializeLevel }; }), equip: (c.equip || []).map(function (eq) { return { id: eq.id, level: eq.level }; }) }; }).filter(function (o) { return o.name; }),
        routines: info.routine || null, campaign: info.campaign ? { reward: info.campaign.reward || null } : null
      } }, origin);
    } catch (e) { return json(502, { error: "获取明日方舟森空岛信息失败，请稍后重试" }, origin); }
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
