/**
 * 社区密码库的行为测试。
 *
 * 跑在真运行时里（Miniflare，wrangler 本地开发用的那一个）：D1、缓存、
 * 定时任务都是真实现，测试直接打 HTTP，和线上唯一的差别是不出网，而且
 * 每分钟的限流绑定在本地不设防（主实例把它调到不拦）。
 * 每个用例开始前清空数据与缓存，互不影响。
 *
 * 数字（20 / 6 / 5 / 120 …）在这里写死不改：它们是对外承诺的一部分，
 * 改了就该让这些用例红一次。
 */

import type { Miniflare } from "miniflare";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import {
  ADMIN_TOKEN,
  ORIGIN,
  call,
  count,
  db,
  ipOf,
  migrate,
  reset,
  retrySeconds,
  runCron,
  start,
  type Reply,
  type RuntimeOptions,
} from "./harness";

const DAY_SCALE = 1_000_000;

/** 主实例：三个限流器都给到很大的数（等于不拦），带密钥。 */
let main: Miniflare;
/** 用例里临时起的实例，用完即销毁。 */
let extra: Miniflare[] = [];

/** 另起一个独立运行时：测「绑定缺失」「生产限额」「没配密钥」这类主实例测不了的情形。 */
async function fresh(options: RuntimeOptions): Promise<Miniflare> {
  const mf = await start(options);
  await migrate(mf);
  extra.push(mf);
  return mf;
}

beforeAll(async () => {
  main = await start();
  await migrate(main);
});
beforeEach(async () => {
  await reset(main);
});
afterEach(async () => {
  for (const mf of extra.splice(0)) await mf.dispose();
});
afterAll(async () => {
  await main.dispose();
});

/** 第 n 个指纹哈希（64 位小写十六进制）。n 不太大时都在「0000」桶。 */
const hashOf = (n: number) => n.toString(16).padStart(64, "0");

/** 指定前缀桶里的第 n 个指纹哈希。 */
const inBucket = (prefix: string, n: number) => prefix + n.toString(16).padStart(60, "0");

type IdRow = { id: number };
type HashRow = { h: string };

const put = (h: string, pw: string, ip = ipOf(7), mf: Miniflare = main): Promise<Reply> =>
  call(mf, "POST", "/v1/entries", { body: { h, pw }, ip });

const getBucket = (prefix: string, ip = ipOf(7), mf: Miniflare = main): Promise<Reply> =>
  call(mf, "GET", `/v1/lookup/${prefix}`, { ip });

const say = (id: number, ok: boolean, ip = ipOf(7), mf: Miniflare = main): Promise<Reply> =>
  call(mf, "POST", "/v1/report", { body: { id, ok }, ip });

const adminCall = (method: string, path: string, token: string | null = ADMIN_TOKEN, mf = main) =>
  call(mf, method, path, { headers: token === null ? {} : { "X-Admin-Token": token } });

/** 某个指纹在桶里的全部条目，保持服务端给的顺序。 */
async function entriesOf(h: string, mf: Miniflare = main): Promise<(IdRow & HashRow & { pw: string })[]> {
  const entries = (await getBucket(h.slice(0, 4), ipOf(7), mf)).body.entries as (IdRow & HashRow & {
    pw: string;
  })[];
  return entries.filter((e) => e.h === h);
}

const idsOf = async (h: string, mf: Miniflare = main): Promise<number[]> =>
  (await entriesOf(h, mf)).map((e) => e.id);

const sorted = (ids: number[]) => [...ids].sort((a, b) => a - b);

/** Unix 天序号。Date.now 是毫秒，一天的毫秒数是 86400000。 */
const dayNow = () => Math.floor(Date.now() / 86_400_000);

describe("脚手架自检", () => {
  it("不同访问者地址被区分开：同一密码第二个来源上传算一次旁证", async () => {
    const h = hashOf(1);
    expect((await put(h, "a", ipOf(1))).status).toBe(201);
    expect((await put(h, "a", ipOf(2))).body).toMatchObject({ dup: true, counted: true });
    expect(await count(main, "entries")).toBe(1);
  });

  it("每个用例从干净的状态开始：表和缓存都是空的", async () => {
    expect(await count(main, "entries")).toBe(0);
    expect((await getBucket("0000")).body.entries).toEqual([]);
  });
});

describe("公开信息与路由", () => {
  it("GET /v1/info 报前缀长度与单指纹上限", async () => {
    expect(await call(main, "GET", "/v1/info")).toEqual({
      status: 200,
      body: { ok: true, prefix_len: 4, max_per_hash: 6 },
    });
  });

  it("未知路径、方法不对一律 404", async () => {
    expect((await call(main, "GET", "/nope")).status).toBe(404);
    expect((await call(main, "GET", "/v1/entries")).status).toBe(404);
    expect((await call(main, "POST", "/v1/lookup/0000", { body: {} })).status).toBe(404);
    expect((await call(main, "POST", "/v1/admin/stats", { body: {} })).status).toBe(404);
  });

  it("响应头不让任何一方缓存", async () => {
    const raw = await main.dispatchFetch(`${ORIGIN}/v1/lookup/0000`, {
      headers: { "CF-Connecting-IP": ipOf(7) },
    });
    expect(raw.headers.get("Cache-Control")).toBe("no-store");
    expect(raw.headers.get("X-Content-Type-Options")).toBe("nosniff");
  });
});

describe("上传", () => {
  it("合法上传返回 201 与自增 id；密码原样保存，引号和 SQL 片段不当指令执行", async () => {
    const pw = `a'b"; DROP TABLE entries;--\\`;
    const r = await put(hashOf(1), pw);
    expect(r.status).toBe(201);
    expect(Number.isInteger(r.body.id)).toBe(true);
    expect(await getBucket("0000")).toEqual({
      status: 200,
      body: { entries: [{ id: r.body.id, h: hashOf(1), pw }] },
    });
    expect(await count(main, "entries")).toBe(1);
  });

  it("先查过的空桶会被缓存；上传之后同一个桶必须立刻查得到新条目", async () => {
    expect((await getBucket("0000")).body.entries).toEqual([]);
    await put(hashOf(1), "pw", ipOf(1));
    expect((await getBucket("0000")).body.entries.map((e: IdRow) => e.id)).toHaveLength(1);
  });

  it("同一指纹同一密码重复上传：算作新来源的一次「能用」，不新增条目", async () => {
    const first = await put(hashOf(1), "pw", ipOf(1));
    expect(await put(hashOf(1), "pw", ipOf(2))).toEqual({
      status: 200,
      body: { id: first.body.id, dup: true, counted: true },
    });
    // 同一来源同一天再传：不再计数
    expect((await put(hashOf(1), "pw", ipOf(2))).body.counted).toBe(false);
    const list = await adminCall("GET", "/v1/admin/entries?prefix=0000");
    expect(list.body.entries).toHaveLength(1);
    expect(list.body.entries[0]).toMatchObject({ hits: 2, misses: 0 });
  });

  const bad = [
    { name: "哈希太短", body: { h: "abc", pw: "x" } },
    { name: "哈希是大写", body: { h: hashOf(0xabcdef).toUpperCase(), pw: "x" } },
    { name: "哈希不是字符串", body: { h: 12, pw: "x" } },
    { name: "缺密码", body: { h: hashOf(1) } },
    { name: "空密码", body: { h: hashOf(1), pw: "" } },
    { name: "只有空白", body: { h: hashOf(1), pw: "   " } },
    { name: "带 NUL", body: { h: hashOf(1), pw: "a\u0000b" } },
    { name: "带换行", body: { h: hashOf(1), pw: "line1\nline2" } },
    { name: "超过 256 字符", body: { h: hashOf(1), pw: "x".repeat(257) } },
    { name: "顶层是数组", body: [{ h: hashOf(1), pw: "x" }] },
  ];
  it.each(bad)("不合法的输入一律 400：$name", async ({ body }) => {
    expect((await call(main, "POST", "/v1/entries", { body })).status).toBe(400);
    expect(await count(main, "entries")).toBe(0);
  });

  it("请求体不是 JSON 声明、不是合法 JSON、或者超大：400", async () => {
    const good = JSON.stringify({ h: hashOf(1), pw: "x" });
    expect((await call(main, "POST", "/v1/entries", { raw: good, contentType: "text/plain" })).status).toBe(400);
    expect((await call(main, "POST", "/v1/entries", { raw: "{not json" })).status).toBe(400);
    const big = JSON.stringify({ h: hashOf(1), pw: "x", pad: "y".repeat(3000) });
    expect((await call(main, "POST", "/v1/entries", { raw: big })).status).toBe(400);
    expect(await count(main, "entries")).toBe(0);
  });

  it("同一来源每小时最多 20 次上传，别的来源不受影响", async () => {
    const h = hashOf(9);
    for (let i = 0; i < 20; i++) {
      expect((await put(hashOf(100 + i), `p${i}`)).status).toBe(201);
    }
    expect((await put(h, "one-too-many")).status).toBe(429);
    // 按小时的那道：让等到下一个整点，最多一小时
    expect(retrySeconds(await put(h, "one-too-many"), 3600)).toBeGreaterThan(0);
    expect((await put(h, "other-source", ipOf(8))).status).toBe(201);
  });

  it("超出一小时上限之后，被拒的上传不再写任何东西", async () => {
    for (let i = 0; i < 20; i++) expect((await put(hashOf(100 + i), `p${i}`)).status).toBe(201);
    const snapshot = async () => ({
      rl: await count(main, "rl"),
      meta: await count(main, "meta"),
      entries: await count(main, "entries"),
    });
    const before = await snapshot();
    for (let i = 0; i < 5; i++) {
      expect((await put(hashOf(400 + i), `more-${i}`)).status).toBe(429);
    }
    expect(await snapshot()).toEqual(before);
  });

  it("全站每日上传到量后 429，且不再产生任何写入", async () => {
    await (await db(main)).prepare("INSERT INTO meta(k, v) VALUES('uploads', ?)")
      .bind(dayNow() * DAY_SCALE + 2000)
      .run();
    const refused = await put(hashOf(1), "pw");
    expect(refused.status).toBe(429);
    expect(refused.body).toEqual({ error: "daily_limit" });
    // 按天的那道：让等到下一个 UTC 零点，最多一天
    expect(retrySeconds(refused, 86400)).toBeGreaterThan(0);
    expect(await count(main, "rl")).toBe(0);
    expect(await count(main, "entries")).toBe(0);
  });

  it("同一指纹最多留 6 条；第 7 条进来时腾掉最新的、没被别人证实的那条", async () => {
    const h = hashOf(2);
    const ids: number[] = [];
    for (let i = 0; i < 6; i++) ids.push((await put(h, `pw${i}`)).body.id);
    const seventh = await put(h, "pw6");
    expect(seventh.status).toBe(201);
    expect(sorted(await idsOf(h))).toEqual(sorted([...ids.slice(0, 5), seventh.body.id]));
  });

  it("已有的 6 条都被别人证实时，第 7 条被拒（409），已有的不动", async () => {
    const h = hashOf(3);
    const ids: number[] = [];
    for (let i = 0; i < 6; i++) {
      ids.push((await put(h, `pw${i}`, ipOf(1 + i))).body.id);
      expect((await say(ids[i]!, true, ipOf(60 + i))).body.counted).toBe(true);
    }
    expect(await put(h, "pw6")).toEqual({ status: 409, body: { error: "hash_full" } });
    expect(sorted(await idsOf(h))).toEqual(sorted(ids));
  });
});

describe("上传的准入：没配好就不收", () => {
  it("没配限速密钥：上传和回报 503，查询照常", async () => {
    const mf = await fresh({ secrets: false });
    expect((await put(hashOf(1), "pw", ipOf(7), mf)).status).toBe(503);
    expect((await say(1, true, ipOf(7), mf)).status).toBe(503);
    expect((await getBucket("0000", ipOf(7), mf)).status).toBe(200);
    expect(await count(mf, "entries")).toBe(0);
  });

  it("限流绑定缺失：429，不会退化成没有限速", async () => {
    // 这种 429 不带 Retry-After：是服务端自己没配好，客户端等多久都没用
    const noUpload = await fresh({ without: ["UPLOAD_LIMIT"] });
    const refused = await put(hashOf(1), "pw", ipOf(7), noUpload);
    expect([refused.status, refused.retryAfter]).toEqual([429, undefined]);
    expect(await count(noUpload, "entries")).toBe(0);

    const noLookup = await fresh({ without: ["LOOKUP_LIMIT"] });
    const lookupRefused = await getBucket("0000", ipOf(7), noLookup);
    expect([lookupRefused.status, lookupRefused.retryAfter]).toEqual([429, undefined]);

    const noReport = await fresh({ without: ["REPORT_LIMIT"] });
    const id = (await put(hashOf(1), "pw", ipOf(7), noReport)).body.id;
    const reportRefused = await say(id, true, ipOf(7), noReport);
    expect([reportRefused.status, reportRefused.retryAfter]).toEqual([429, undefined]);
  });

  // 每分钟限流（上传 6 次 / 查询 120 次 / 回报 30 次）由 Cloudflare 的限流绑定执行。
  // 本地运行时不模拟这个绑定——设了上限也全放行——所以真实的计数在这里测不了，
  // 要到部署后连打验证。能本地验证的两件事：「绑定缺失不放行」（上面）和
  // 「绑定说超限就 429」（limits.spec.ts 用假限流器测判定逻辑）。
});

describe("查询", () => {
  it("只返回该前缀桶里的条目，别的桶不出现", async () => {
    const a = await put(inBucket("0000", 1), "a");
    await put(inBucket("12ab", 1), "b");
    expect((await getBucket("0000")).body.entries).toEqual([
      { id: a.body.id, h: inBucket("0000", 1), pw: "a" },
    ]);
    expect((await getBucket("12ab")).body.entries).toHaveLength(1);
  });

  it.each(["000", "00000", "12AB", "zzzz", "000g"])("前缀 %j 不合法：400", async (prefix) => {
    expect((await call(main, "GET", `/v1/lookup/${prefix}`)).status).toBe(400);
  });

  it("分数掉到 -5 的条目不再返回；之后有人证实能用，自动恢复", async () => {
    const id = (await put(hashOf(4), "pw", ipOf(1))).body.id as number;
    // 上传者 1 分；5 个来源说不能用 → -4，还在；第 6 个 → -5，不返回
    for (let i = 10; i < 15; i++) expect((await say(id, false, ipOf(i))).body.counted).toBe(true);
    expect(await idsOf(hashOf(4))).toEqual([id]);
    expect((await say(id, false, ipOf(15))).body.counted).toBe(true);
    expect(await idsOf(hashOf(4))).toEqual([]);
    // 有人回报能用 → -4，自动回来
    expect((await say(id, true, ipOf(16))).body.counted).toBe(true);
    expect(await idsOf(hashOf(4))).toEqual([id]);
  });

  it("同一指纹下分数高的排在前面", async () => {
    const h = hashOf(5);
    const low = (await put(h, "low", ipOf(1))).body.id as number;
    const high = (await put(h, "high", ipOf(2))).body.id as number;
    expect((await say(high, true, ipOf(3))).body.counted).toBe(true);
    expect((await say(high, true, ipOf(4))).body.counted).toBe(true);
    expect(await idsOf(h)).toEqual([high, low]);
  });
});

describe("回报", () => {
  it("能用 / 不能用按来源计数；同一来源一天对同一条只算一次", async () => {
    const id = (await put(hashOf(1), "pw", ipOf(1))).body.id as number;
    expect(await say(id, false, ipOf(2))).toEqual({ status: 200, body: { ok: true, counted: true } });
    expect(await say(id, false, ipOf(2))).toEqual({ status: 200, body: { ok: true, counted: false } });
    expect((await say(id, true, ipOf(2))).body.counted).toBe(false);
    expect((await say(id, true, ipOf(3))).body.counted).toBe(true);
    const list = await adminCall("GET", "/v1/admin/entries?prefix=0000");
    expect(list.body.entries[0]).toMatchObject({ id, hits: 2, misses: 1, miss_streak: 0 });
  });

  it("回报之后，桶的缓存跟着更新（下架的立刻查不到）", async () => {
    const id = (await put(hashOf(6), "pw", ipOf(1))).body.id as number;
    expect(await idsOf(hashOf(6))).toEqual([id]);
    for (let i = 20; i < 26; i++) await say(id, false, ipOf(i));
    expect(await idsOf(hashOf(6))).toEqual([]);
  });

  it("回报不存在的条目 404，不消耗写入", async () => {
    expect((await say(999999, true)).status).toBe(404);
    expect(await count(main, "reports")).toBe(0);
    expect(await count(main, "rl")).toBe(0);
  });

  const bad = [
    { name: "缺 ok", body: { id: 1 } },
    { name: "id 是乱码", body: { id: "abc", ok: true } },
    { name: "id 是 0", body: { id: 0, ok: true } },
    { name: "ok 是字符串", body: { id: 1, ok: "yes" } },
  ];
  it.each(bad)("格式不对（$name）：400", async ({ body }) => {
    expect((await call(main, "POST", "/v1/report", { body })).status).toBe(400);
  });

  it("同一来源每小时最多 120 次回报", async () => {
    const id = (await put(hashOf(1), "pw")).body.id as number;
    for (let i = 0; i < 120; i++) expect((await say(id, true)).status).toBe(200);
    const refused = await say(id, true);
    expect([refused.status, refused.body]).toEqual([429, { error: "rate_limited" }]);
    expect(retrySeconds(refused, 3600)).toBeGreaterThan(0);
    expect((await say(id, true, ipOf(8))).status).toBe(200);
  });

  it("超出一小时上限之后，被拒的回报不再写任何东西", async () => {
    const id = (await put(hashOf(1), "pw")).body.id as number;
    for (let i = 0; i < 120; i++) expect((await say(id, true)).status).toBe(200);
    const snapshot = async () => ({
      rl: await count(main, "rl"),
      meta: await count(main, "meta"),
      reports: await count(main, "reports"),
      entries: await count(main, "entries"),
    });
    const before = await snapshot();
    for (let i = 0; i < 5; i++) {
      expect((await say(id, false)).status).toBe(429);
    }
    expect(await snapshot()).toEqual(before);
  });

  it("全站每日回报到量后 429，且不再产生任何写入", async () => {
    const id = (await put(hashOf(1), "pw")).body.id as number;
    await (await db(main)).prepare("INSERT INTO meta(k, v) VALUES('reports', ?)")
      .bind(dayNow() * DAY_SCALE + 4000)
      .run();
    const before = await count(main, "rl");
    const refused = await say(id, true, ipOf(90));
    expect([refused.status, refused.body]).toEqual([429, { error: "rate_limited" }]);
    expect(retrySeconds(refused, 86400)).toBeGreaterThan(0);
    expect(await count(main, "rl")).toBe(before);
    expect(await count(main, "reports")).toBe(0);
  });
});

describe("管理接口", () => {
  it("没有令牌、令牌不对：一律 404，和接口不存在一样", async () => {
    expect((await adminCall("GET", "/v1/admin/stats", null)).status).toBe(404);
    expect((await adminCall("GET", "/v1/admin/stats", "wrong")).status).toBe(404);
    expect((await adminCall("POST", "/v1/admin/entries/1/hide", "wrong")).status).toBe(404);
  });

  it("没配管理令牌时，带什么都进不去", async () => {
    const mf = await fresh({ secrets: false });
    expect((await adminCall("GET", "/v1/admin/stats", "", mf)).status).toBe(404);
    expect((await adminCall("GET", "/v1/admin/stats", ADMIN_TOKEN, mf)).status).toBe(404);
  });

  it("统计、按前缀列表、下架与恢复", async () => {
    const id = (await put(hashOf(1), "pw")).body.id as number;
    const stats = await adminCall("GET", "/v1/admin/stats");
    expect(stats.body.entries).toEqual({ total: 1, hidden: 0, buried: 0 });
    expect(stats.body.uploads_today).toBe(1);
    expect(stats.body.limits.max_per_hash).toBe(6);

    const list = await adminCall("GET", "/v1/admin/entries?prefix=0000");
    expect(list.body.entries[0]).toMatchObject({ id, h: hashOf(1), pw: "pw", hits: 1 });
    expect((await adminCall("GET", "/v1/admin/entries?prefix=xyz")).status).toBe(400);

    expect(await adminCall("POST", `/v1/admin/entries/${id}/hide`)).toEqual({
      status: 200,
      body: { id, hidden: true },
    });
    expect((await getBucket("0000")).body.entries).toEqual([]);
    expect((await adminCall("POST", `/v1/admin/entries/${id}/unhide`)).body.hidden).toBe(false);
    expect(await idsOf(hashOf(1))).toEqual([id]);
    expect((await adminCall("POST", "/v1/admin/entries/999999/hide")).status).toBe(404);
  });

  it("统计把被埋掉的和手动下架的分开算", async () => {
    const buried = (await put(hashOf(1), "pw", ipOf(1))).body.id as number;
    const hidden = (await put(hashOf(2), "pw2", ipOf(1))).body.id as number;
    for (let i = 10; i < 16; i++) await say(buried, false, ipOf(i));
    await adminCall("POST", `/v1/admin/entries/${hidden}/hide`);
    expect((await adminCall("GET", "/v1/admin/stats")).body.entries).toEqual({
      total: 2,
      hidden: 1,
      buried: 1,
    });
  });
});

describe("定时清理", () => {
  it("清掉过期的限速行和两天前的回报记录，保留还在有效期内的", async () => {
    const now = Math.floor(Date.now() / 1000);
    const id = (await put(hashOf(1), "pw")).body.id as number;
    await say(id, true, ipOf(2));
    // 上面两步各留下一行当前小时的限速记录，它们还没过期，应该留着
    const d = await db(main);
    await d.prepare("INSERT INTO rl(k, exp) VALUES('up:1:expired', 1)").run();
    await d.prepare("INSERT INTO rl(k, exp) VALUES('up:2:expired', ?)").bind(now - 7200).run();
    await d.prepare("INSERT INTO reports(day, entry_id, who) VALUES(?, ?, 'ancient')")
      .bind(dayNow() - 3, id)
      .run();
    await runCron(main);
    const left = await d.prepare("SELECT k FROM rl ORDER BY k").all<{ k: string }>();
    const keys = left.results.map((row) => row.k);
    expect(keys.some((k) => k.startsWith("up:1:expired") || k.startsWith("up:2:expired"))).toBe(false);
    expect(keys.some((k) => k.startsWith("rp:"))).toBe(true);
    expect(keys.some((k) => k.startsWith("up:"))).toBe(true);
    expect(await count(main, "reports")).toBe(1);
  });

  it("当天第一次上传时顺手清一遍（不依赖定时任务）", async () => {
    const now = Math.floor(Date.now() / 1000);
    await (await db(main)).prepare("INSERT INTO rl(k, exp) VALUES('up:9:expired', ?)")
      .bind(now - 7200)
      .run();
    expect((await put(hashOf(1), "pw")).status).toBe(201);
    const left = await (await db(main)).prepare("SELECT k FROM rl").all<{ k: string }>();
    expect(left.results.map((row) => row.k).some((k) => k.startsWith("up:9:expired"))).toBe(false);
  });
});
