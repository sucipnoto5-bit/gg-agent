// 客户端层测试：SSE 分帧、错误形态、token 头。
// 页面渲染没测（没引 testing-library）——链路的真实验收在 Python 侧
// tests/test_sidecar_api.py 走真 HTTP，这里只钉住容易悄悄错位的解析逻辑。
import { afterEach, describe, expect, it, vi } from "vitest";
import { formatBytes, parseSseBuffer, request, setToken, SidecarError, SidecarUnreachable } from "../src/api";

afterEach(() => vi.unstubAllGlobals());

describe("parseSseBuffer", () => {
  it("切完整帧，留半帧在缓冲里", () => {
    const first = parseSseBuffer(': connected\n\ndata: {"kind":"job","data":{"id":"a"},"ts":1}\n\ndata: {"ki');
    expect(first.events).toHaveLength(1);
    expect(first.events[0].kind).toBe("job");
    expect(first.rest).toBe('data: {"ki');
    const second = parseSseBuffer(first.rest + 'nd":"cleanup","data":{},"ts":2}\n\n: keepalive\n\n');
    expect(second.events.map((e) => e.kind)).toEqual(["cleanup"]);
    expect(second.rest).toBe("");
  });

  it("坏帧不杀整条流", () => {
    const { events } = parseSseBuffer('data: not-json\n\ndata: {"kind":"job","data":{},"ts":1}\n\n');
    expect(events).toHaveLength(1);
  });
});

describe("request", () => {
  it("带 token 头，统一错误形态转成 SidecarError", async () => {
    setToken("test-token-value");
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({ error: { code: "password_required", message: "要密码", details: {} } }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    await expect(request("POST", "/api/extract/jobs", { archive: "downloads/a.7z" })).rejects.toMatchObject({
      status: 422,
      code: "password_required",
    });
    const headers = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<string, string>;
    expect(headers["X-GG-Token"]).toBe("test-token-value");
  });

  it("连不上和后端报错分开", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("fetch failed"); }));
    await expect(request("GET", "/api/status")).rejects.toBeInstanceOf(SidecarUnreachable);
    vi.stubGlobal("fetch", vi.fn(async () => new Response("nope", { status: 500 })));
    await expect(request("GET", "/api/status")).rejects.toBeInstanceOf(SidecarError);
  });
});

describe("formatBytes", () => {
  it("人话大小，未知就说未知", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 ** 3)).toBe("5.0 GB");
    expect(formatBytes(null)).toBe("未知");
  });
});
