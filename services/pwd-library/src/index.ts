/**
 * GG-Agent 社区密码库（Cloudflare Worker + D1）。
 *
 * 三个匿名接口：上传「文件指纹哈希 + 密码」、按哈希前缀查一个桶、回报某条
 * 密码能不能用。没有账号体系，所以设计上假定每个调用方都可能是坏人：
 *
 * - 查询只发哈希前 PREFIX_LEN 位：服务端只知道调用方在找 65536 个桶里的
 *   哪一个，不知道具体是哪个文件。完整比对在客户端做。
 * - 每条密码能不能用，最终由客户端拿真包验证；服务端的排序只决定「先试
 *   哪条」。所以投毒的最坏结果是让客户端多白试几条（客户端自己有条数和
 *   时限），不可能把错密码当成对的。
 * - 每条有一个分数：上传者的成功算 1，之后每个不同来源回报「能用」加 1、
 *   「不能用」减 1。分数掉到 -HIDE_MARGIN 以下才不再返回；之后有人证实它
 *   能用、分数回升，就自动恢复。同一来源一天对同一条只算一次，自己刷不高
 *   自己的条目，也没法靠几次恶意差评把真密码永久埋掉。
 * - 同一指纹最多同时留 MAX_PER_HASH 条；满了就腾掉分数最低、还没被别人
 *   证实过的那一条。
 * - 上传、回报、查询各有每分钟（Worker 限流绑定）和每来源每小时（D1，键
 *   是假名）两道限速，另有全站每日总量。被任何一道拒掉的请求不写库，一天的
 *   写入量因此有上限，刷不出账单也刷不爆额度。
 * - 不记 IP：日志不打，库里只有带过期时间的假名（HMAC，按小时或按天换盐，
 *   过了那个时段就再也对不上人）。
 */

import { minuteVerdict, type MinuteVerdict } from "./limits";

export interface Env {
  DB: D1Database;
  UPLOAD_LIMIT: RateLimit;
  LOOKUP_LIMIT: RateLimit;
  REPORT_LIMIT: RateLimit;
  /** 假名用的密钥（Worker secret）。没配时上传和回报一律 503：宁可先不收，也不无限速地收。 */
  RL_SECRET?: string;
  /** 管理接口令牌（Worker secret）。没配时管理接口一律 404。 */
  ADMIN_TOKEN?: string;
}

type Json = Record<string, unknown>;

interface EntryRow {
  id: number;
  h: string;
  pw: string;
}

interface AdminRow extends EntryRow {
  hits: number;
  misses: number;
  miss_streak: number;
  hidden: number;
  created_at: number;
  last_hit_at: number | null;
}

interface HashRow {
  h: string;
}

/**
 * 客户端查询时发来的哈希前缀长度。65536 个桶：小到服务端认不出文件，一桶通常也就一两页纸。
 * 注意不要 export：入口模块的具名导出会被运行时当成处理器，导出一个数字会让 Worker 起不来。
 */
const PREFIX_LEN = 4;
/** 同一个指纹最多同时留几条密码。一个文件的字节只对应一个密码，留 6 条已经是很宽的余量。 */
const MAX_PER_HASH = 6;
/** 分数（能用 − 不能用）掉到这个负值以下，就不再返回给查询方。 */
const HIDE_MARGIN = 5;
/** 分数到这才算「被别人证实过」，腾位置时不碰它。 */
const CORROBORATED = 2;
const MAX_BUCKET_ENTRIES = 200;
const MAX_BODY_BYTES = 2048;
const MAX_PW_CHARS = 256;
const HOUR = 3600;
const DAY = 24 * HOUR;
const UPLOADS_PER_IP_HOUR = 20;
/**
 * 全站每日上限。定这两个数是为了把一天的写入量压在 D1 免费额度（10 万行）的一半以内：
 * 连后来的清理一起算，一次重复上传最多写 9 行，一次回报最多 6 行（算式见 README「花费」）。
 */
const UPLOADS_PER_DAY = 2000;
const REPORTS_PER_IP_HOUR = 120;
const REPORTS_PER_DAY = 4000;
/** 查询结果在本机房的缓存时长。上传和回报只清得掉本机房的，别处最多这么久后自然过期。 */
const LOOKUP_CACHE_SECONDS = 300;
/** 每日计数的低位是当天次数，高位是天序号；天数一变，计数自动从 1 重新开始。 */
const DAY_SCALE = 1_000_000;

const HASH_RE = /^[0-9a-f]{64}$/;
const PREFIX_RE = /^[0-9a-f]{4}$/;
const ID_RE = /^[1-9][0-9]{0,9}$/;
const ADMIN_PREFIX_RE = /^[0-9a-f]{1,64}$/;
const ADMIN_TOGGLE_RE = /^\/v1\/admin\/entries\/([1-9][0-9]{0,9})\/(hide|unhide)$/;
// 路由只切出「前缀」这一段；合不合法由 lookup 统一判，别让 400 变成 404
const LOOKUP_RE = /^\/v1\/lookup\/([^/]+)$/;

const JSON_HEADERS = {
  "Content-Type": "application/json; charset=utf-8",
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
};

function json(status: number, body: unknown, extra?: Record<string, string>): Response {
  return new Response(JSON.stringify(body), { status, headers: { ...JSON_HEADERS, ...extra } });
}

/**
 * 429 带 Retry-After（秒）：客户端据此告诉用户要等多久，也据此分清「被限速」
 * 和「没有记录」。限流绑定没配那种 429 不带——那是服务端自己的事，等多久都没用。
 */
const fail = (status: number, code: string, retryAfter?: number): Response =>
  json(status, { error: code }, retryAfter === undefined ? undefined : { "Retry-After": String(retryAfter) });

/** 距离下一个 period 秒的整点还差几秒。按小时、按天的限速以整点为界，过了就能再来。 */
const secondsUntil = (now: number, period: number): number => period - (now % period);

/** 每分钟那道的 429：超了就让等一个窗口（绑定只认 60 秒一档）。 */
const minuteLimited = (verdict: Exclude<MinuteVerdict, "ok">): Response =>
  fail(429, "rate_limited", verdict === "limited" ? 60 : undefined);

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 请求体先按大小封顶再解析：这里只收几百字节的小 JSON，超了就是乱发。 */
async function readObject(request: Request): Promise<Json | null> {
  if (!/^application\/json\s*(;|$)/i.test(request.headers.get("Content-Type") ?? "")) return null;
  const declared = Number(request.headers.get("Content-Length") ?? "0");
  if (Number.isFinite(declared) && declared > MAX_BODY_BYTES) return null;
  const raw = await request.text();
  if (raw.length > MAX_BODY_BYTES) return null;
  try {
    const data: unknown = JSON.parse(raw);
    return isObject(data) ? data : null;
  } catch {
    return null;
  }
}

function validPassword(pw: unknown): pw is string {
  if (typeof pw !== "string") return false;
  if (pw.length === 0 || pw.length > MAX_PW_CHARS || pw.trim() === "") return false;
  // 控制字符一律不收：进了命令行参数或 stdin 都会出事，正常密码里也不会有
  for (const ch of pw) {
    const code = ch.codePointAt(0) ?? 0;
    if (code < 0x20 || code === 0x7f) return false;
  }
  return true;
}

/** 来源假名：HMAC(密钥, 盐 + IP) 的前 16 字节。盐是小时或天的序号，过了那个时段就对不上人。 */
async function pseudonym(secret: string, ip: string, salt: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${salt}|${ip}`));
  return [...new Uint8Array(sig)]
    .slice(0, 16)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

/** 每来源每小时上限。一行一个键，带过期时间。 */
async function withinHourly(
  db: D1Database,
  purpose: string,
  hour: number,
  who: string,
  limit: number,
): Promise<boolean> {
  const key = `${purpose}:${hour}:${who}`;
  // 先读后写：已经超限的来源直接拒，不再动计数表。不然有人连打时每个被拒的请求
  // 都会写一行，白烧全站的写入额度。放行后的那一步仍然写一次再读，计数才是准的。
  const current = await db.prepare("SELECT n FROM rl WHERE k = ?").bind(key).first<number>("n");
  if (current !== null && current >= limit) return false;
  const results = await db.batch([
    db.prepare(
      "INSERT INTO rl(k, exp) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET n = n + 1, exp = excluded.exp",
    ).bind(key, (hour + 2) * HOUR),
    db.prepare("SELECT n FROM rl WHERE k = ?").bind(key),
  ]);
  const row = results[1]?.results[0] as { n?: number } | undefined;
  return (row?.n ?? limit + 1) <= limit;
}

async function dailyCount(db: D1Database, key: string, day: number): Promise<number> {
  const v = await db.prepare("SELECT v FROM meta WHERE k = ?").bind(key).first<number>("v");
  if (v === null || v === undefined) return 0;
  return v >= day * DAY_SCALE && v < (day + 1) * DAY_SCALE ? v - day * DAY_SCALE : 0;
}

/** 记作当天第几次写入。first 为 true 表示今天是第一次，调用方顺手清过期行，省掉专门的读。 */
async function bumpDaily(
  db: D1Database,
  key: string,
  day: number,
): Promise<{ count: number; first: boolean }> {
  const v = await db.prepare(
    "INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET "
      + "v = CASE WHEN v >= ? AND v < ? THEN v + 1 ELSE ? END RETURNING v",
  )
    .bind(key, day * DAY_SCALE + 1, day * DAY_SCALE, (day + 1) * DAY_SCALE, day * DAY_SCALE + 1)
    .first<number>("v");
  const count = (v ?? 0) - day * DAY_SCALE;
  return { count, first: count === 1 };
}

async function purge(db: D1Database, now: number): Promise<void> {
  await db.batch([
    db.prepare("DELETE FROM rl WHERE exp < ?").bind(now - HOUR),
    db.prepare("DELETE FROM reports WHERE day < ?").bind(Math.floor(now / DAY) - 1),
  ]);
}

/** 本机房缓存。本地测试环境可能没有这个服务：拿不到就当没有缓存，功能照常。 */
function edgeCache(): Cache | null {
  try {
    return caches.default;
  } catch {
    return null;
  }
}

/** 让这个桶的缓存失效。只清得到本机房的，别的机房最多 5 分钟后自然过期。 */
function forgetBucket(ctx: ExecutionContext, origin: string, h: string): void {
  const cache = edgeCache();
  if (!cache) return;
  const key = new URL(`/v1/lookup/${h.slice(0, PREFIX_LEN)}`, origin);
  ctx.waitUntil(
    cache.delete(key).catch(() => {
      // 清缓存失败只影响「最多 5 分钟的旧数据」，不值得让这次上传/回报失败
    }),
  );
}

/** 把某个来源的一次「能用」记到一条密码上。同一来源一天对同一条只算一次。 */
async function recordHit(env: Env, entryId: number, who: string, day: number, now: number): Promise<boolean> {
  const inserted = await env.DB.prepare(
    "INSERT INTO reports(day, entry_id, who) VALUES(?, ?, ?) ON CONFLICT DO NOTHING",
  )
    .bind(day, entryId, who)
    .run();
  if (!inserted.meta.changes) return false;
  const changed = await env.DB.prepare(
    "UPDATE entries SET hits = hits + 1, miss_streak = 0, last_hit_at = ? WHERE id = ?",
  )
    .bind(now, entryId)
    .run();
  return changed.meta.changes > 0;
}

/** 回报侧的限速：先看只读的全站量，再记每小时。超了不给假名、只给该等的秒数，调用方什么都不写。 */
async function admitReport(
  env: Env,
  ip: string,
  now: number,
  day: number,
): Promise<{ who: string | null; retryAfter: number | null }> {
  const refused = { who: null, retryAfter: null };
  const minute = await minuteVerdict(env.REPORT_LIMIT, ip);
  if (minute !== "ok") return { who: null, retryAfter: minute === "limited" ? 60 : null };
  if ((await dailyCount(env.DB, "reports", day)) >= REPORTS_PER_DAY) {
    return { who: null, retryAfter: secondsUntil(now, DAY) };
  }
  const secret = env.RL_SECRET;
  if (secret === undefined) return refused;
  const who = await pseudonym(secret, ip, `r${day}`);
  if (!(await withinHourly(env.DB, "rp", Math.floor(now / HOUR), who, REPORTS_PER_IP_HOUR))) {
    return { who: null, retryAfter: secondsUntil(now, HOUR) };
  }
  return { who, retryAfter: null };
}

async function upload(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  ip: string,
  origin: string,
): Promise<Response> {
  const body = await readObject(request);
  const h = body?.h;
  const pw = body?.pw;
  if (body === null || typeof h !== "string" || !HASH_RE.test(h) || !validPassword(pw)) {
    return fail(400, "invalid");
  }
  if (!env.RL_SECRET) return fail(503, "not_configured");
  const minute = await minuteVerdict(env.UPLOAD_LIMIT, ip);
  if (minute !== "ok") return minuteLimited(minute);
  const now = Math.floor(Date.now() / 1000);
  const day = Math.floor(now / DAY);
  // 先做只读的全站检查：已经超限的请求不该再消耗写入额度
  if ((await dailyCount(env.DB, "uploads", day)) >= UPLOADS_PER_DAY) {
    return fail(429, "daily_limit", secondsUntil(now, DAY));
  }
  const hour = Math.floor(now / HOUR);
  const uploader = await pseudonym(env.RL_SECRET, ip, `u${hour}`);
  if (!(await withinHourly(env.DB, "up", hour, uploader, UPLOADS_PER_IP_HOUR))) {
    return fail(429, "rate_limited", secondsUntil(now, HOUR));
  }
  const daily = await bumpDaily(env.DB, "uploads", day);
  if (daily.first) await purge(env.DB, now);

  // 已经有人传过同一个：不新增条目，算作这个来源也拿它开过包
  const existing = await env.DB.prepare("SELECT id FROM entries WHERE h = ? AND pw = ?")
    .bind(h, pw)
    .first<number>("id");
  if (existing !== null) {
    const { who } = await admitReport(env, ip, now, day);
    const counted = who !== null && (await recordHit(env, existing, who, day, now));
    if (counted) {
      await bumpDaily(env.DB, "reports", day);
      forgetBucket(ctx, origin, h);
    }
    return json(200, { id: existing, dup: true, counted });
  }

  // 这个指纹的条目满了：腾掉一条「还没被别人证实过」里分数最低的；腾不出来就拒绝
  const live = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM entries WHERE h = ? AND hidden = 0 AND hits - misses > -?",
  )
    .bind(h, HIDE_MARGIN)
    .first<number>("n");
  if ((live ?? 0) >= MAX_PER_HASH) {
    const worst = await env.DB.prepare(
      "SELECT id, h FROM entries WHERE h = ? AND hidden = 0 AND hits - misses < ? "
        + "ORDER BY hits - misses ASC, id DESC LIMIT 1",
    )
      .bind(h, CORROBORATED)
      .first<EntryRow>();
    if (!worst) return fail(409, "hash_full");
    await env.DB.prepare("UPDATE entries SET hidden = 1 WHERE id = ?").bind(worst.id).run();
  }
  // 上传者的客户端是拿真包验证过才上传的，记 1 分；但这只是「一个人说能用」
  const id = await env.DB.prepare(
    "INSERT INTO entries(h, pw, hits, created_at) VALUES(?, ?, 1, ?) RETURNING id",
  )
    .bind(h, pw, now)
    .first<number>("id");
  forgetBucket(ctx, origin, h);
  return json(201, { id });
}

async function lookup(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  ip: string,
  prefix: string,
): Promise<Response> {
  if (!PREFIX_RE.test(prefix)) return fail(400, "invalid");
  const minute = await minuteVerdict(env.LOOKUP_LIMIT, ip);
  if (minute !== "ok") return minuteLimited(minute);
  const cache = edgeCache();
  const cached = cache ? await cache.match(request).catch(() => undefined) : undefined;
  if (cached) return json(200, await cached.json());
  const { results } = await env.DB.prepare(
    "SELECT id, h, pw FROM entries WHERE h >= ? AND h <= ? AND hidden = 0 AND hits - misses > -? "
      + "ORDER BY h ASC, hits - misses DESC, miss_streak ASC, id ASC LIMIT ?",
  )
    .bind(
      prefix + "0".repeat(64 - PREFIX_LEN),
      prefix + "f".repeat(64 - PREFIX_LEN),
      HIDE_MARGIN,
      MAX_BUCKET_ENTRIES,
    )
    .all<EntryRow>();
  const payload = JSON.stringify({
    entries: results.map((row) => ({ id: row.id, h: row.h, pw: row.pw })),
  });
  if (cache) {
    ctx.waitUntil(
      cache
        .put(
          request,
          new Response(payload, {
            headers: {
              "Content-Type": JSON_HEADERS["Content-Type"],
              "Cache-Control": `max-age=${LOOKUP_CACHE_SECONDS}`,
            },
          }),
        )
        .catch(() => {
          // 写不进缓存只是下次多查一次库
        }),
    );
  }
  return new Response(payload, { status: 200, headers: JSON_HEADERS });
}

async function report(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  ip: string,
  origin: string,
): Promise<Response> {
  const body = await readObject(request);
  const rawId = body?.id;
  const id = typeof rawId === "number" ? rawId : typeof rawId === "string" ? Number(rawId) : NaN;
  const ok = body?.ok;
  if (body === null || !ID_RE.test(String(id)) || typeof ok !== "boolean") {
    return fail(400, "invalid");
  }
  if (!env.RL_SECRET) return fail(503, "not_configured");
  // 先确认这一条存在，再花限速名额和写入额度
  const entry = await env.DB.prepare("SELECT h FROM entries WHERE id = ?").bind(id).first<HashRow>();
  if (!entry) return fail(404, "not_found");
  const now = Math.floor(Date.now() / 1000);
  const day = Math.floor(now / DAY);
  const admitted = await admitReport(env, ip, now, day);
  if (admitted.who === null) return fail(429, "rate_limited", admitted.retryAfter ?? undefined);
  const who = admitted.who;
  const inserted = await env.DB.prepare(
    "INSERT INTO reports(day, entry_id, who) VALUES(?, ?, ?) ON CONFLICT DO NOTHING",
  )
    .bind(day, id, who)
    .run();
  if (!inserted.meta.changes) return json(200, { ok: true, counted: false });
  if (ok) {
    await env.DB.prepare(
      "UPDATE entries SET hits = hits + 1, miss_streak = 0, last_hit_at = ? WHERE id = ?",
    )
      .bind(now, id)
      .run();
  } else {
    await env.DB.prepare(
      "UPDATE entries SET misses = misses + 1, miss_streak = miss_streak + 1 WHERE id = ?",
    )
      .bind(id)
      .run();
  }
  await bumpDaily(env.DB, "reports", day);
  forgetBucket(ctx, origin, entry.h);
  return json(200, { ok: true, counted: true });
}

/** 管理令牌比较：两边先各自做摘要再比，长度不同也不会提前返回。 */
async function adminOk(request: Request, env: Env): Promise<boolean> {
  const token = env.ADMIN_TOKEN;
  if (!token) return false;
  const digest = async (text: string) =>
    new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  const given = request.headers.get("X-Admin-Token") ?? "";
  return crypto.subtle.timingSafeEqual(await digest(given), await digest(token));
}

async function admin(request: Request, env: Env, ctx: ExecutionContext, path: string, url: URL, origin: string) {
  // 令牌不对时和「没有这个接口」一个样，不暴露管理接口是否存在
  if (!(await adminOk(request, env))) return fail(404, "not_found");
  if (path === "/v1/admin/stats" && request.method === "GET") {
    const totals = await env.DB.prepare(
      "SELECT COUNT(*) AS total, COALESCE(SUM(hidden), 0) AS hidden, "
        + "COALESCE(SUM(hits - misses <= -?), 0) AS buried FROM entries",
    )
      .bind(HIDE_MARGIN)
      .first<{ total: number; hidden: number; buried: number }>();
    const day = Math.floor(Date.now() / 1000 / DAY);
    return json(200, {
      entries: totals ?? { total: 0, hidden: 0, buried: 0 },
      uploads_today: await dailyCount(env.DB, "uploads", day),
      reports_today: await dailyCount(env.DB, "reports", day),
      limits: {
        uploads_per_day: UPLOADS_PER_DAY,
        reports_per_day: REPORTS_PER_DAY,
        max_per_hash: MAX_PER_HASH,
        hide_margin: HIDE_MARGIN,
      },
    });
  }
  if (path === "/v1/admin/entries" && request.method === "GET") {
    const prefix = url.searchParams.get("prefix") ?? "";
    if (!ADMIN_PREFIX_RE.test(prefix)) return fail(400, "invalid");
    const { results } = await env.DB.prepare(
      "SELECT id, h, pw, hits, misses, miss_streak, hidden, created_at, last_hit_at FROM entries "
        + "WHERE h >= ? AND h <= ? ORDER BY h, id LIMIT 50",
    )
      .bind(prefix.padEnd(64, "0"), prefix.padEnd(64, "f"))
      .all<AdminRow>();
    return json(200, { entries: results });
  }
  const toggle = path.match(ADMIN_TOGGLE_RE);
  if (toggle && request.method === "POST") {
    const id = Number(toggle[1]);
    const hide = toggle[2] === "hide";
    const entry = await env.DB.prepare("SELECT h FROM entries WHERE id = ?").bind(id).first<HashRow>();
    if (!entry) return fail(404, "not_found");
    await env.DB.prepare("UPDATE entries SET hidden = ? WHERE id = ?").bind(hide ? 1 : 0, id).run();
    forgetBucket(ctx, origin, entry.h);
    return json(200, { id, hidden: hide });
  }
  return fail(404, "not_found");
}

async function route(request: Request, env: Env, ctx: ExecutionContext, url: URL): Promise<Response> {
  const path = url.pathname;
  const ip = request.headers.get("cf-connecting-ip") ?? "unknown";
  const origin = url.origin;
  if ((path === "/" || path === "/v1/info") && request.method === "GET") {
    return json(200, { ok: true, prefix_len: PREFIX_LEN, max_per_hash: MAX_PER_HASH });
  }
  if (path === "/v1/entries" && request.method === "POST") {
    return upload(request, env, ctx, ip, origin);
  }
  const lookupMatch = path.match(LOOKUP_RE);
  if (lookupMatch && request.method === "GET") {
    return lookup(request, env, ctx, ip, lookupMatch[1] ?? "");
  }
  if (path === "/v1/report" && request.method === "POST") {
    return report(request, env, ctx, ip, origin);
  }
  if (path.startsWith("/v1/admin/")) {
    return admin(request, env, ctx, path, url, origin);
  }
  return fail(404, "not_found");
}

export default {
  async fetch(request, env, ctx): Promise<Response> {
    try {
      return await route(request, env, ctx, new URL(request.url));
    } catch (err) {
      // 只打错误类型名：异常消息里理论上可能带着请求内容的片段，不打第二个字
      console.error("pwd-library: 处理失败", err instanceof Error ? err.name : typeof err);
      return fail(500, "internal");
    }
  },
  async scheduled(_controller, env, ctx): Promise<void> {
    ctx.waitUntil(purge(env.DB, Math.floor(Date.now() / 1000)));
  },
} satisfies ExportedHandler<Env>;
