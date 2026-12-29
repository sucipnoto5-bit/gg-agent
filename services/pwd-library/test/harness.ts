/**
 * 测试脚手架：把 Worker 源码打包成一个文件，交给 Miniflare（wrangler 本地开发
 * 用的同一个运行时）跑起来，测试直接打 HTTP。
 *
 * D1、限流绑定、缓存、定时任务都是真运行时的实现，不是替身。想测「某个绑定
 * 缺失」或「生产限额」就临时再起一个独立实例，互不串状态。
 */

import { build } from "esbuild";
import { Miniflare, type MiniflareOptions } from "miniflare";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const here = (rel: string): string => fileURLToPath(new URL(rel, import.meta.url));

/** 建表语句：和生产部署用的是同一份迁移文件。 */
const SCHEMA_FILE = readFileSync(here("../migrations/0001_init.sql"), "utf8");

type WorkerEntry = MiniflareOptions["workers"][number];
type WorkerConfig = Exclude<WorkerEntry["config"], undefined>;

export const ORIGIN = "http://pwd-library.test";
export const ADMIN_TOKEN = "unit-test-admin-token";

// 生产上这两项是 Worker secret；本地运行时里统一用文本绑定，Worker 读法一样
const SECRET_BINDINGS = {
  RL_SECRET: { type: "text", value: "unit-test-secret" },
  ADMIN_TOKEN: { type: "text", value: ADMIN_TOKEN },
} as const;

type Limiter = "UPLOAD_LIMIT" | "LOOKUP_LIMIT" | "REPORT_LIMIT";

const LIMITERS: [Limiter, string][] = [
  ["UPLOAD_LIMIT", "1001"],
  ["LOOKUP_LIMIT", "1002"],
  ["REPORT_LIMIT", "1003"],
];

export type RuntimeOptions = {
  /** 不绑哪些限流器（测「绑定缺失时不放行」）。 */
  without?: Limiter[];
  /** 各限流器的每分钟上限；不写的就是很大的数，等于不拦。 */
  limits?: Partial<Record<Limiter, number>>;
  /** 是否带限速密钥与管理令牌。 */
  secrets?: boolean;
};

let cachedCode: string | undefined;

async function workerCode(): Promise<string> {
  if (cachedCode === undefined) {
    const result = await build({
      entryPoints: [here("../src/index.ts")],
      bundle: true,
      write: false,
      format: "esm",
      target: "es2022",
    });
    const text = result.outputFiles[0]?.text;
    if (text === undefined) throw new Error("Worker 源码打包失败");
    cachedCode = text;
  }
  return cachedCode;
}

/** 起一个独立的本地运行时。绑定用运行时的「环境绑定」写法，含义和 wrangler.jsonc 一一对应。 */
export async function start(options: RuntimeOptions = {}): Promise<Miniflare> {
  const env: Record<string, unknown> = {
    DB: { type: "d1", id: "00000000-0000-0000-0000-000000000000" },
  };
  for (const [name, namespace] of LIMITERS) {
    if (options.without?.includes(name)) continue;
    env[name] = { type: "rate-limit", namespace, simple: { limit: options.limits?.[name] ?? 1_000_000, period: 60 } };
  }
  if (options.secrets !== false) Object.assign(env, SECRET_BINDINGS);
  const config = {
    name: "pwd-library",
    compatibilityDate: "2026-12-01",
    manifest: { mainModule: "index.mjs", modules: { "index.mjs": { type: "esm", contents: await workerCode() } } },
    env,
  } as unknown as WorkerConfig;
  return new Miniflare({ workers: [{ config }] });
}

export type Db = Awaited<ReturnType<Miniflare["getD1Database"]>>;

export const db = (mf: Miniflare): Promise<Db> => mf.getD1Database("DB");

/** 清空全部表和缓存。每个用例开始前调，用例之间互不影响。 */
export async function reset(mf: Miniflare): Promise<void> {
  const d = await db(mf);
  for (const sql of ["DELETE FROM entries", "DELETE FROM reports", "DELETE FROM rl", "DELETE FROM meta"]) {
    await d.prepare(sql).run();
  }
  // 上一个用例查过的桶还留在缓存里，不清会串到下一个用例
  await mf.purgeCache();
}

/** 按迁移文件建表。只在新起的实例上调一次。 */
export async function migrate(mf: Miniflare): Promise<void> {
  const d = await db(mf);
  for (const statement of SCHEMA_FILE.split(";")) {
    if (statement.trim()) await d.prepare(statement).run();
  }
}

/** 一次请求的回答。retryAfter 是 Retry-After 头的原文（秒），只有服务端带了才出现。 */
export type Reply = { status: number; body: any; retryAfter?: string };

type CallOptions = {
  body?: unknown;
  ip?: string;
  headers?: Record<string, string>;
  raw?: string;
  contentType?: string;
};

/** 文档保留的测试网段，一人一个地址。 */
export const ipOf = (n: number): string => `203.0.113.${n}`;

/** 直接向运行时里的 Worker 发一个请求。 */
export async function call(mf: Miniflare, method: string, path: string, options: CallOptions = {}): Promise<Reply> {
  const { body, ip = ipOf(7), headers = {}, raw, contentType } = options;
  const init: RequestInit = { method, headers: { "CF-Connecting-IP": ip, ...headers } };
  if (body !== undefined) {
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  if (raw !== undefined) {
    if (contentType) (init.headers as Record<string, string>)["Content-Type"] = contentType;
    init.body = raw;
  }
  const response = await mf.dispatchFetch(ORIGIN + path, init);
  const reply: Reply = { status: response.status, body: await response.json() };
  const retryAfter = response.headers.get("Retry-After");
  if (retryAfter !== null) reply.retryAfter = retryAfter;
  return reply;
}

/** 被限速的回答里 Retry-After 的秒数：必须是一个正整数，且不超过 max。 */
export function retrySeconds(reply: Reply, max: number): number {
  const seconds = Number(reply.retryAfter);
  if (!Number.isInteger(seconds) || seconds < 1 || seconds > max) {
    throw new Error(`Retry-After 应为 1–${max} 的整数秒，实际是 ${JSON.stringify(reply.retryAfter)}`);
  }
  return seconds;
}

/** 触发一次定时任务（相当于到点了跑 cron）。 */
export async function runCron(mf: Miniflare): Promise<void> {
  await (await mf.getWorker()).scheduled();
}

export type Table = "entries" | "rl" | "meta" | "reports";

// 表名到语句是写死的对照表：SQL 一律不拼字符串
const COUNT_SQL: Record<Table, string> = {
  entries: "SELECT COUNT(*) AS n FROM entries",
  rl: "SELECT COUNT(*) AS n FROM rl",
  meta: "SELECT COUNT(*) AS n FROM meta",
  reports: "SELECT COUNT(*) AS n FROM reports",
};

export async function count(mf: Miniflare, table: Table): Promise<number> {
  const row = await (await db(mf)).prepare(COUNT_SQL[table]).first<{ n: number }>();
  return row?.n ?? -1;
}
