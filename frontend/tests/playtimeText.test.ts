import { describe, expect, it } from "vitest";

import { playtimeText } from "../src/shell/model";

describe("playtimeText", () => {
  it("无记录/0 秒/负数回空串，界面不渲染该行", () => {
    expect(playtimeText(undefined)).toBe("");
    expect(playtimeText(0)).toBe("");
    expect(playtimeText(-5)).toBe("");
  });

  it("秒级、分钟、小时分档", () => {
    expect(playtimeText(30)).toBe("不到 1 分钟");
    expect(playtimeText(300)).toBe("5 分钟");
    expect(playtimeText(12240)).toBe("3 小时 24 分");
  });
});
