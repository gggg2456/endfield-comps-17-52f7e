// 可复用森空岛代理核心：skland-kit 真实设备 dId/签名、扫码/凭证流程、多用户 X-Session-Id 会话隔离、TTL、限流与 CORS。
// Node 适配器（server/skland-proxy.mjs / Render / 本地）复用本模块。
// token/cred/scanCode/data.content 只驻留服务端内存，不写日志、不返回前端、不持久化。
import { createClient, STORAGE_CREDENTIAL_KEY, STORAGE_OAUTH_TOKEN_KEY, STORAGE_DID_KEY, STORAGE_USER_ID_KEY } from "skland-kit";

export function createSklandCore(options = {}) {
const ALLOWED_ORIGINS = new Set(["https://gggg2456.github.io", "https://gilded-vacherin-d51c84.netlify.app"]);
const ALLOW_LOCAL_RE = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/;
const TTL = 10 * 60 * 1000;
const sessions = new Map();
const scans = new Map();
const rateBuckets = new Map();
const rid = () => (globalThis.crypto?.randomUUID ? crypto.randomUUID().replace(/-/g, "") : Math.random().toString(36).slice(2) + Date.now().toString(36));

function corsHeaders(origin) {
  const ok = !!origin && (ALLOWED_ORIGINS.has(origin) || ALLOW_LOCAL_RE.test(origin));
  return {
    "Access-Control-Allow-Origin": ok ? origin : "",
    "Access-Control-Allow-Headers": "Content-Type, Accept, X-Session-Id",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Max-Age": "600",
    "Cache-Control": "no-store",
    Vary: "Origin",
  };
}
function jsonResponse(status, obj, origin, extra) {
  const headers = { "Content-Type": "application/json; charset=utf-8", ...corsHeaders(origin), ...(extra || {}) };
  for (const k of Object.keys(headers)) if (!headers[k]) delete headers[k];
  return new Response(JSON.stringify(obj), { status, headers });
}
function scanStatusFromError(e) {
  const cause = e && typeof e === "object" && "cause" in e ? e.cause : null;
  if (!cause || typeof cause !== "object") return null;
  const st = Number(cause.status);
  if (st === 100) return "pending";
  if (st === 101) return "scanned";
  if (st === 102) return "expired";
  return null;
}
function originAllowed(origin) { return !origin || ALLOWED_ORIGINS.has(origin) || ALLOW_LOCAL_RE.test(origin); }
function purge() {
  const now = Date.now();
  for (const [k, v] of sessions) if (now - v.created > TTL) sessions.delete(k);
  for (const [k, v] of scans) if (now - v.created > TTL) scans.delete(k);
  for (const [k, v] of rateBuckets) if (now - v.start > 120000) rateBuckets.delete(k);
}
function getSid(headers) {
  const v = String(headers.get("x-session-id") || "").trim();
  return /^[A-Za-z0-9_-]{8,128}$/.test(v) ? v : "";
}
function getIp(headers) {
  return String(headers.get("x-forwarded-for") || headers.get("cf-connecting-ip") || "").split(",")[0].trim() || "unknown";
}
function allowRate(headers, sid, limit) {
  const key = getIp(headers) + "|" + sid;
  const now = Date.now();
  let b = rateBuckets.get(key);
  if (!b || now - b.start > 60000) { b = { start: now, count: 0 }; rateBuckets.set(key, b); }
  b.count++;
  return b.count <= limit;
}
async function readJson(request) {
  try {
    const text = await request.text();
    if (!text) return {};
    if (text.length > 65536) return null;
    return JSON.parse(text);
  } catch { return null; }
}

function pick(obj, keys) {
  if (!obj || typeof obj !== "object") return undefined;
  for (const k of keys) if (obj[k] !== undefined && obj[k] !== null && obj[k] !== "") return obj[k];
  for (const v of Object.values(obj)) if (v && typeof v === "object") { const r = pick(v, keys); if (r !== undefined) return r; }
  return undefined;
}
function endfieldRoles(binding) {
  // skland-kit getBinding() 返回 AppBindingList：list[].bindingList[] 里每个玩家有 gameName/gameId + roles[]（终末地角色字段 roleId/serverId/nickname）
  const tagged = [], other = [], seen = new Set();
  const add = (r, p, bucket) => {
    if (!r || typeof r !== "object" || !r.roleId) return;
    const roleId = String(r.roleId);
    const serverId = String(r.serverId || r.channelMasterId || p?.channelMasterId || "");
    const key = roleId + "|" + serverId;
    if (seen.has(key)) return;
    seen.add(key);
    bucket.push({
      roleId, serverId,
      name: r.nickname || r.roleName || r.name || p?.nickName || p?.nickname || "",
      serverName: r.serverName || r.server || p?.channelName || "",
      level: r.level,
      isDefault: !!(r.isDefault || p?.defaultRole && String(p.defaultRole.roleId) === roleId || p?.isDefault)
    });
  };
  const walkPlayers = (x) => {
    if (!x || typeof x !== "object") return;
    if (Array.isArray(x)) { x.forEach(walkPlayers); return; }
    if (Array.isArray(x.roles) && x.roles.some(r => r && r.roleId)) {
      const isEnd = /终末地|endfield/i.test(String(x.gameName || x.game || x.name || ""));
      x.roles.forEach(r => add(r, x, isEnd ? tagged : other));
    }
    Object.values(x).forEach(v => { if (v && typeof v === "object") walkPlayers(v); });
  };
  walkPlayers(binding);
  let out = tagged.length ? tagged : other;
  if (!out.length) {
    // 兼容旧结构 / 平铺 roleId 对象
    const legacy = [];
    const walk = (x) => {
      if (!x || typeof x !== "object") return;
      if (Array.isArray(x)) { x.forEach(walk); return; }
      if (x.roleId) add(x, null, legacy);
      Object.values(x).forEach(v => { if (v && typeof v === "object") walk(v); });
    };
    walk(binding); out = legacy;
  }
  // 默认角色排前
  return out.slice().sort((a, b) => (b.isDefault ? 1 : 0) - (a.isDefault ? 1 : 0));
}
function normalizeDetail(details) {
  const envelope = details && typeof details === "object" ? details : {};
  const data = envelope.data && typeof envelope.data === "object" ? envelope.data : envelope;
  const detail = data.detail && typeof data.detail === "object" ? data.detail : data;
  const base = detail.base || {};
  const chars = Array.isArray(detail.chars) ? detail.chars : [];
  const characters = [];
  const operatorDetails = [];
  const weapons = [];
  for (const raw of chars) {
    const charData = raw.charData || {};
    const name = String(charData.name || raw.name || "").trim();
    if (!name) continue;
    characters.push(name);
    const nodes = Array.isArray(raw.talent?.latestSpaceshipSkillNodes) ? raw.talent.latestSpaceshipSkillNodes : [];
    operatorDetails.push({ name, level: raw.level, elite: raw.evolvePhase, latestSpaceshipSkillNodes: nodes });
    // 森空岛角色卡把武器放在每个角色的 weapon.weaponData.name（没有顶层 weapons 列表）
    const wn = String(raw.weapon?.weaponData?.name || raw.weapon?.name || raw.weaponName || "").trim();
    if (wn && !weapons.includes(wn)) weapons.push(wn);
  }
  // 武器：森空岛卡片可能包含武器列表，保留可识别名称；没有则空数组
  const wlist = pick(detail, ["weapons", "weaponList", "equipments"]) || [];
  if (Array.isArray(wlist)) for (const w of wlist) {
    const nm = typeof w === "string" ? w : (w && (w.name || w.weaponName || w.cnName));
    if (nm && !weapons.includes(String(nm))) weapons.push(String(nm));
  }
  const fields = {};
  for (const src of [base, detail]) for (const [k, v] of Object.entries(src || {})) {
    if (/cred|token|secret|cookie|auth/i.test(k)) continue;
    if (v !== null && typeof v !== "object") fields[k] = fields[k] ?? v;
  }
  const account = {
    nickname: base.name || base.nickname || undefined,
    uid: base.roleId ? String(base.roleId) : undefined,
    server: base.serverName || base.server || undefined,
    level: base.level !== undefined ? base.level : undefined,
  };
  for (const k of Object.keys(account)) if (account[k] === undefined || account[k] === "") delete account[k];
  // 设施等级（spaceShip.rooms: {type, level}）
  const roomType = { 1: "control", 2: "manufacture1", 3: "manufacture2", 4: "grow", 5: "guest" };
  const roomIdx = { 2: 0, 3: 0 };
  const facilityLevels = {};
  const domainList = Array.isArray(detail.domain) ? detail.domain : [];
  const domain0 = domainList.find((d) => d && d.dungeon) || domainList[0] || null;
  if (domain0 && domain0.dungeon) {
    const dg = domain0.dungeon;
    if (dg.curStamina !== undefined) fields.sanity = Number(dg.curStamina);
    if (dg.maxStamina !== undefined) fields.sanityMax = Number(dg.maxStamina);
    if (dg.maxTs !== undefined) { const ts = Number(dg.maxTs); if (isFinite(ts) && ts > 0) fields.recoverTime = new Date(ts * 1000).toISOString(); }
  }
  const roomList = [];
  if (Array.isArray(detail.spaceShip?.rooms)) roomList.push(...detail.spaceShip.rooms);
  if (Array.isArray(detail.spaceShip?.spaceShip?.rooms)) roomList.push(...detail.spaceShip.spaceShip.rooms);
  for (const dm of domainList) if (dm && Array.isArray(dm.spaceShip?.rooms)) roomList.push(...dm.spaceShip.rooms);
  if (roomList.length) fields.facilitySummary = roomList.map((r) => "T" + r.type + " Lv" + r.level).join(" / ");
  const rooms = roomList;
  if (Array.isArray(rooms)) for (const r of rooms) {
    const type = Number(r.type); if (!type) continue;
    let key = roomType[type] || ("type" + type);
    if (type === 2 || type === 3) { const i = roomIdx[type]++; key = type === 2 ? "mfg" + (i + 1) : "manufacture" + (i + 1); }
    if (facilityLevels[key] === undefined && r.level !== undefined) facilityLevels[key] = r.level;
    if (type === 1) facilityLevels.control = r.level ?? facilityLevels.control;
    if (type === 2) facilityLevels["mfg" + (roomIdx[2])] = r.level;
  }
  return { account, fields, characters, weapons, operatorDetails, facilityLevels };
}
function arknightsRoles(binding) {
  const out = []; const seen = new Set();
  const walk = (x) => {
    if (!x || typeof x !== "object") return;
    if (Array.isArray(x)) { x.forEach(walk); return; }
    const gameName = String(x.gameName || x.game || x.name || "");
    const isEnd = /终末地|endfield/i.test(gameName);
    if (!isEnd && x.uid && (x.nickName || x.nickname || x.name)) {
      const uid = String(x.uid);
      if (!seen.has(uid)) { seen.add(uid); out.push({ uid, name: x.nickName || x.nickname || x.name || "", server: x.channelName || x.serverName || "", gameName: gameName || "明日方舟", isDefault: !!x.isDefault }); }
    }
    Object.values(x).forEach(v => { if (v && typeof v === "object") walk(v); });
  };
  walk(binding);
  return out;
}
async function fetchPayload(client, role) {
  let binding;
  try { binding = await client.collections.player.getBinding(); } catch (e) { e.qrStage = "绑定角色查询"; throw e; }
  const roles = endfieldRoles(binding);
  if (!roles.length) { const e = new Error("该森空岛账号没有可用的终末地角色"); e.qrStage = "绑定角色为空"; throw e; }
  const chosen = role && role.roleId ? (roles.find(r => r.roleId === role.roleId && r.serverId === role.serverId) || roles[0]) : roles[0];
  let details;
  try { details = await client.collections.player.getEndfieldDetails({ roleId: chosen.roleId, serverId: chosen.serverId }); } catch (e) { e.qrStage = "角色详情查询"; throw e; }
  let out;
  try { out = normalizeDetail(details); } catch (e) { e.qrStage = "角色数据解析"; throw e; }
  const acct = out.account || {};
  if (!acct.uid) acct.uid = chosen.roleId;
  if (!acct.server) acct.server = chosen.serverName || chosen.serverId;
  if (!acct.nickname) acct.nickname = chosen.name;
  return { ...out, account: acct, roles, selectedRole: chosen, arknightsRoles: arknightsRoles(binding) };
}
async function statelessQrCheck(ticket, device, origin) {
  if (!ticket || !device) return jsonResponse(400, { error: "缺少扫码票据或设备标识" }, origin);
  try {
    const client = createClient({ timeout: 30000 });
    await client.storage.setItems([{ key: STORAGE_DID_KEY, value: device }]);
    const st = await client.collections.hypergryph.getScanStatus(ticket);
    const raw = String(st?.scanStatus ?? st?.status ?? "").toLowerCase();
    const scanCode = st?.scanCode || st?.scan_code || "";
    let status = "pending";
    if (scanCode) status = "confirmed";
    else if (raw.includes("scan")) status = "scanned";
    else if (raw.includes("expire")) status = "expired";
    else if (raw.includes("cancel")) status = "canceled";
    else if (raw.includes("fail") || raw.includes("error")) status = "failed";
    if (status !== "confirmed") return jsonResponse(200, { status }, origin);
    const oauth = await client.collections.hypergryph.getOAuthTokenByScanCode(scanCode);
    const grant = await client.collections.hypergryph.grantAuthorizeCode(oauth);
    await client.signIn(grant.code);
    const payload = await fetchPayload(client);
    if (!payload.characters.length) return jsonResponse(404, { error: "该账号终末地角色未返回干员列表" }, origin);
    return jsonResponse(200, { status: "confirmed", box: { ...payload, sessionId: rid() } }, origin);
  } catch (e) {
    const mapped = scanStatusFromError(e);
    if (mapped) return jsonResponse(200, { status: mapped }, origin);
    return jsonResponse(502, { error: "扫码状态查询或确认失败，请刷新重试" }, origin);
  }
}
async function handleWeb(request) {
  purge();
  const origin = request.headers.get("origin") || "";
  const url = new URL(request.url || "/", "http://localhost");
  if (request.method === "OPTIONS") {
    if (!originAllowed(origin)) return jsonResponse(403, { error: "origin not allowed" }, origin);
    return new Response(null, { status: 204, headers: corsHeaders(origin) });
  }
  if (!originAllowed(origin)) return jsonResponse(403, { error: "origin not allowed" }, origin);
  if (request.method === "GET" && (url.pathname === "/health" || url.pathname === "/api/skland/health")) {
    return jsonResponse(200, { ok: true, service: "skland-proxy", runtime: "node", backend: "skland-kit", version: "0.3.5" }, origin);
  }
  const sid = getSid(request.headers);
  if (!sid) return jsonResponse(400, { error: "会话标识缺失或无效，请重新打开森空岛同步弹窗" }, origin);
  const path = url.pathname;
  if (options.rejectQrOnVercel && path.startsWith("/api/skland/qr")) {
    return jsonResponse(501, { error: "当前部署不支持扫码轮询，请使用下方代码/凭证输入；如需扫码请使用本地常驻 Node 后端", code: "VERCEL_QR_UNSUPPORTED" }, origin);
  }
  const isQrCreate = request.method === "POST" && path === "/api/skland/qr/create";
  const isToken = request.method === "POST" && path === "/api/skland/token";
  if (!allowRate(request.headers, sid, (isQrCreate || isToken) ? 10 : 20)) {
    return jsonResponse(429, { error: "请求过于频繁，请稍后再试", code: "RATE_LIMITED" }, origin, { "Retry-After": "60" });
  }
  if (request.method === "GET" && path === "/api/skland/qr/check") {
    const ticket = url.searchParams.get("ticket") || "";
    if (options.statelessQr) {
      const device = url.searchParams.get("device") || "";
      if (device && device !== "skland-kit") return statelessQrCheck(ticket, device, origin);
    }
    const key = sid + "|" + ticket;
    const scan = scans.get(key);
    if (!scan) return jsonResponse(404, { error: "会话不存在或已过期" }, origin);
    try {
      const st = await scan.client.collections.hypergryph.getScanStatus(ticket);
      const raw = String(st?.scanStatus ?? st?.status ?? "").toLowerCase();
      const scanCode = st?.scanCode || st?.scan_code || "";
      if (scanCode) scan.scanCode = scanCode;
      let status = "pending";
      if (scanCode) status = "confirmed";
      else if (raw.includes("scan")) status = "scanned";
      else if (raw.includes("expire")) status = "expired";
      else if (raw.includes("cancel")) status = "canceled";
      else if (raw.includes("fail") || raw.includes("error")) status = "failed";
      return jsonResponse(200, { status }, origin);
    } catch (e) {
      const mapped = scanStatusFromError(e);
      if (mapped) return jsonResponse(200, { status: mapped }, origin);
      return jsonResponse(502, { error: "扫码状态查询失败，请刷新重试" }, origin);
    }
  }
  if (request.method !== "POST") return jsonResponse(404, { error: "not found" }, origin);
  const b = await readJson(request);
  if (b === null) return jsonResponse(400, { error: "请求体不是合法 JSON" }, origin);
  if (path === "/api/skland/qr/create") {
    try {
      const client = createClient({ timeout: 30000 });
      const data = await client.collections.hypergryph.generateScanLoginUrl();
      const ticket = data.scanId || data.scan_id || data.ticket;
      const qrUrl = data.scanUrl || data.scan_url || data.qrUrl || data.url;
      if (!ticket || !qrUrl) return jsonResponse(502, { error: "扫码接口返回异常" }, origin);
      for (const [k, v] of scans) if (k.startsWith(sid + "|") && Date.now() - v.created > 2 * 60 * 1000) scans.delete(k);
      const ip = getIp(request.headers);
      const sidScans = [...scans.keys()].filter((k) => k.startsWith(sid + "|")).length;
      const ipScans = [...scans.values()].filter((v) => v.ip === ip).length;
      if (sidScans >= 3 || ipScans >= 20) return jsonResponse(429, { error: "扫码会话过多，请稍后再试", code: "TOO_MANY_SCANS" }, origin);
      scans.set(sid + "|" + ticket, { client, created: Date.now(), scanCode: "", ip });
      let device = "skland-kit";
      if (options.statelessQr) { try { device = (await client.storage.getItem(STORAGE_DID_KEY)) || device; } catch (e) {} }
      return jsonResponse(200, { ticket, qrUrl, device }, origin);
    } catch (e) { return jsonResponse(502, { error: "扫码上游不可用，请稍后重试" }, origin); }
  }
  if (path === "/api/skland/auth/exchange") {
    const ticket = String(b.ticket || "");
    if (!ticket) return jsonResponse(400, { error: "缺少扫码票据" }, origin);
    const key = sid + "|" + ticket;
    const scan = scans.get(key);
    if (!scan) return jsonResponse(404, { error: "会话不存在或已过期" }, origin);
    try {
      if (!scan.scanCode) {
        const st = await scan.client.collections.hypergryph.getScanStatus(ticket);
        scan.scanCode = st?.scanCode || st?.scan_code || "";
      }
      if (!scan.scanCode) return jsonResponse(400, { error: "扫码尚未确认" }, origin);
      const oauth = await scan.client.collections.hypergryph.getOAuthTokenByScanCode(scan.scanCode);
      const grant = await scan.client.collections.hypergryph.grantAuthorizeCode(oauth);
      const auth = await scan.client.signIn(grant.code);
      scans.delete(key);
      const sessionId = rid();
      sessions.set(sid + "|" + sessionId, { client: scan.client, created: Date.now() });
      return jsonResponse(200, { ok: true, sessionId }, origin);
    } catch (e) { return jsonResponse(502, { error: "登录凭证换取失败，请重新扫码" }, origin); }
  }
  if (path === "/api/skland/box/fetch") {
    const sessionId = String(b.sessionId || "");
    const s = sessions.get(sid + "|" + sessionId);
    if (!s) return jsonResponse(404, { error: "会话不存在或已过期" }, origin);
    try {
      const payload = await fetchPayload(s.client, b.role);
      if (!payload.characters.length) return jsonResponse(404, { error: "该账号终末地角色未返回干员列表" }, origin);
      sessions.delete(sid + "|" + sessionId); // 拉取成功后立即释放凭据
      return jsonResponse(200, { ...payload, sessionId }, origin);
    } catch (e) { return jsonResponse(502, { error: "角色卡查询失败，请稍后重试" }, origin); }
  }
  if (path === "/api/skland/token") {
    let raw = String(b.cred || "").trim();
    if (!raw) return jsonResponse(400, { error: "缺少凭证代码" }, origin);
    try {
      if (raw.startsWith("{")) { const j = JSON.parse(raw); raw = String(j?.data?.content || j?.content || "").trim(); }
    } catch (e) {}
    if (raw.length >= 2 && ((raw[0] === '"' && raw.endsWith('"')) || (raw[0] === "'" && raw.endsWith("'")))) raw = raw.slice(1, -1).trim();
    if (!raw) return jsonResponse(400, { error: "缺少凭证代码" }, origin);
    const parts = raw.split(",");
    try {
      let client;
      if (parts.length === 2 && parts[0].trim() && parts[1].trim()) {
        client = createClient({ timeout: 30000 });
        await client.storage.setItems([{ key: STORAGE_CREDENTIAL_KEY, value: parts[0].trim() }, { key: STORAGE_OAUTH_TOKEN_KEY, value: parts[1].trim() }]);
      } else {
        client = createClient({ timeout: 30000 });
        const grant = await client.collections.hypergryph.grantAuthorizeCode(raw);
        await client.signIn(grant.code);
      }
      const payload = await fetchPayload(client, b.role);
      const sessionId = rid();
      let extra = null;
      if (typeof options.onSession === "function") {
        try {
          extra = await options.onSession({
            cred: await client.storage.getItem(STORAGE_CREDENTIAL_KEY),
            token: await client.storage.getItem(STORAGE_OAUTH_TOKEN_KEY),
            did: (await client.storage.getItem(STORAGE_DID_KEY)) || "",
            userId: (await client.storage.getItem(STORAGE_USER_ID_KEY)) || ""
          });
        } catch (e) {}
      }
      // 凭证流程返回后即释放服务端凭据（不写入 sessions）
      return jsonResponse(200, { ...payload, sessionId, ...(extra || {}) }, origin);
    } catch (e) { return jsonResponse(502, { error: "凭证无效或上游不可用" }, origin); }
  }
  if (path === "/api/skland/clear") {
    for (const k of [...sessions.keys()]) if (k.startsWith(sid + "|")) sessions.delete(k);
    for (const k of [...scans.keys()]) if (k.startsWith(sid + "|")) scans.delete(k);
    return jsonResponse(200, { ok: true }, origin);
  }
  return jsonResponse(404, { error: "not found" }, origin);
}

  return { handleWeb, fetchPayload };
}
