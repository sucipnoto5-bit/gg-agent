import { describe, expect, it } from "vitest";
import { downloadHandoffUrl } from "../src/shell/downloadHandoff";

const origin = "https://game.sakugal.one";

describe("樱之歌下载页交接", () => {
  it("把游戏详情页定位到下载标签", () => {
    expect(downloadHandoffUrl(` ${origin}/game/1036#review `)).toBe(
      `${origin}/game/1036?tab=download`,
    );
  });

  it("保留文件确认页的编码参数", () => {
    const url = `${origin}/action/direct-download?file=%E6%B5%8B%E8%AF%95.rar&back=%2Fgame%2F1036`;
    expect(downloadHandoffUrl(url)).toBe(url);
  });

  it.each([
    "https://downloads.example.org/game.rar",
    `${origin}/files/game.rar`,
    `${origin}/action/direct-download-other?file=game.rar`,
    "https://game.sakugal.one.example.org/game/1036",
    "https://game.sakugal.one@example.org/game/1036",
    "https://user@game.sakugal.one/game/1036",
    "http://game.sakugal.one/game/1036",
    `${origin}/game/1036 extra text`,
    "javascript:alert(1)",
  ])("不把 %s 当作下载确认页", (url) => {
    expect(downloadHandoffUrl(url)).toBeNull();
  });
});
