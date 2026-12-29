/**
 * 每分钟限流：Cloudflare 的限流绑定。
 *
 * 单独成模块，是为了能用假限流器直接测「绑定缺失」「绑定说超限」时代码怎么
 * 反应——本地运行时不模拟这个绑定（设了上限也全放行），线上才真正生效。
 */

/** 只用到限流绑定的这一种调用。写成结构类型，测试里可以拿假对象顶替。 */
export interface MinuteLimiter {
  limit(options: { key: string }): Promise<{ success: boolean }>;
}

/**
 * 每分钟那道的结论。「超了」和「没配绑定」对外都是 429，但只有「超了」知道
 * 该等多久（一个窗口）；没配绑定是服务端自己的事，等多久都没用。
 */
export type MinuteVerdict = "ok" | "limited" | "unconfigured";

export async function minuteVerdict(
  limiter: MinuteLimiter | undefined,
  key: string,
): Promise<MinuteVerdict> {
  if (limiter === undefined) return "unconfigured";
  return (await limiter.limit({ key })).success ? "ok" : "limited";
}

/** 限流绑定没配就不干活：宁可这个接口报 429，也不要没有限速地收匿名数据。 */
export async function underMinuteLimit(limiter: MinuteLimiter | undefined, key: string): Promise<boolean> {
  return (await minuteVerdict(limiter, key)) === "ok";
}
