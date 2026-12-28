import { describe, expect, it } from "vitest";
import { minuteVerdict, underMinuteLimit, type MinuteLimiter } from "../src/limits";

/** 本地运行时不模拟限流绑定，所以「绑定说超限」只能用假限流器测判定逻辑本身。 */
describe("每分钟限流的判定", () => {
  it("绑定缺失：不放行，而且和「超了」分得开", async () => {
    expect(await underMinuteLimit(undefined, "203.0.113.7")).toBe(false);
    expect(await minuteVerdict(undefined, "203.0.113.7")).toBe("unconfigured");
  });

  it("按来源传键；绑定放行才放行，绑定说超限就不放行", async () => {
    const seen: string[] = [];
    let budget = 2;
    const limiter: MinuteLimiter = {
      async limit({ key }) {
        seen.push(key);
        return { success: budget-- > 0 };
      },
    };
    expect(await underMinuteLimit(limiter, "203.0.113.7")).toBe(true);
    expect(await underMinuteLimit(limiter, "203.0.113.7")).toBe(true);
    expect(await underMinuteLimit(limiter, "203.0.113.7")).toBe(false);
    expect(seen).toEqual(["203.0.113.7", "203.0.113.7", "203.0.113.7"]);
  });

  it("三种结论各自成立：超了是超了，不是没配", async () => {
    expect(await minuteVerdict({ limit: async () => ({ success: true }) }, "a")).toBe("ok");
    expect(await minuteVerdict({ limit: async () => ({ success: false }) }, "a")).toBe("limited");
  });
});
