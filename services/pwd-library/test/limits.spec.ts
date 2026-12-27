import { describe, expect, it } from "vitest";
import { underMinuteLimit, type MinuteLimiter } from "../src/limits";

/** 本地运行时不模拟限流绑定，所以「绑定说超限」只能用假限流器测判定逻辑本身。 */
describe("每分钟限流的判定", () => {
  it("绑定缺失：不放行", async () => {
    expect(await underMinuteLimit(undefined, "203.0.113.7")).toBe(false);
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
});
