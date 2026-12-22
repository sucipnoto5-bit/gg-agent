// 客户端层测试：SSE 分帧、错误形态、token 头。
// 页面渲染没测（没引 testing-library）——链路的真实验收在 Python 侧
// tests/test_sidecar_api.py 走真 HTTP，这里只钉住容易悄悄错位的解析逻辑。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  api,
  formatBytes,
  parseSseBuffer,
  passwordGuidance,
  request,
  setToken,
  SidecarError,
  SidecarUnreachable,
} from "../src/api";

afterEach(() => vi.unstubAllGlobals());
// 连接密钥只存在内存；每个用例从空状态开始。
beforeEach(() => setToken(""));

describe("侧车契约", () => {
  it("文件列表和单任务查询只发 GET，不附带请求体", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.files("extracted");
    await api.job("a12");
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/files?zone=extracted", "/api/jobs/a12",
    ]);
    for (const [, init] of fetchMock.mock.calls) {
      expect(init.method).toBe("GET");
      expect(init).not.toHaveProperty("body");
    }
  });

  it("清理和卸载只请求计划，不自动确认或执行", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.cleanupPlan(["downloads/一.zip"]);
    await api.uninstallPlan("games/夏日");
    expect(fetchMock.mock.calls.map(([path, init]) => [path, init.method, JSON.parse(String(init.body))]))
      .toEqual([
        ["/api/cleanup/plan", "POST", { paths: ["downloads/一.zip"] }],
        ["/api/uninstall/plan", "POST", { game: "games/夏日" }],
      ]);
  });

  it("启动前体检只读，发游戏路径；预演部署路径时才带 target_path", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.prelaunch("games/夏日");
    await api.prelaunch("games/夏日", "D:\\Gal\\夏日");
    expect(fetchMock.mock.calls.map(([path, init]) => [path, JSON.parse(String(init.body))])).toEqual([
      ["/api/library/prelaunch", { game: "games/夏日" }],
      ["/api/library/prelaunch", { game: "games/夏日", target_path: "D:\\Gal\\夏日" }],
    ]);
  });

  it("网盘提交回执不包含已下载的文件路径", async () => {
    const result = { route: "pan-engine", state: "submitted", engine_task: "1", provider: "demo", detail: "已提交" };
    vi.stubGlobal("fetch", async () => Response.json({ job: { kind: "download", status: "done", result } }));
    const { job } = await api.download("演示分享文案");
    expect(job.result).toEqual(result);
    expect(job.result).not.toHaveProperty("path");
  });

  it("分卷修复原样带回计划里的改名清单", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ plan: {} }));
    vi.stubGlobal("fetch", fetchMock);
    const renames = [{ from: "g.002 (1)", to: "g.002" }];
    await api.repairVolumes("downloads/g.001", renames);
    expect(fetchMock.mock.calls.map(([path, init]) => [path, init.method, JSON.parse(String(init.body))])).toEqual([
      ["/api/extract/volumes/repair", "POST", { archive: "downloads/g.001", renames }],
    ]);
  });

  it("逐卷校验提交清单并返回后台任务", async () => {
    const job = {
      id: "a12b34c56d78", kind: "volume-verify", label: "g.001", status: "queued",
      progress: null, message: "", result: null, error: null, created_at: 1, updated_at: 1,
    };
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ job }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api.verifyVolumes("downloads/g.001", "MD5  g.001\\n")).resolves.toEqual({ job });
    expect(fetchMock.mock.calls.map(([path, init]) => [path, init.method, JSON.parse(String(init.body))])).toEqual([
      ["/api/extract/volumes/verify", "POST", { archive: "downloads/g.001", checklist: "MD5  g.001\\n" }],
    ]);
  });
});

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

describe("密码库客户端", () => {
  it("密码只进 POST 请求体，URL 里只有条目 id", async () => {
    setToken("test-token-value");
    const secret = "vault-" + "correct-horse-42";
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ entry: { id: 3 }, id: 3, password: secret, entries: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await api.addPassword("vikacg.com", secret, "常用");
    await api.revealPassword(3);
    await api.deletePassword(3);
    await api.checkPasswords();
    await api.passwords();

    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["POST", "/api/passwords"],
      ["POST", "/api/passwords/3/reveal"], // 明文不走 GET，免得进缓存和历史
      ["POST", "/api/passwords/3/delete"],
      ["POST", "/api/passwords/check"],
      ["GET", "/api/passwords"],
    ]);
    for (const [url, init] of calls) {
      expect(url).not.toContain(secret);
      expect((init.headers as Record<string, string>)["X-GG-Token"]).toBe("test-token-value");
    }
    expect(JSON.parse(calls[0][1].body as string)).toEqual({
      site_pattern: "vikacg.com",
      password: secret,
      note: "常用",
    });
    expect(calls[4][1].body).toBeUndefined();
  });

  it("只有 password_required 才引人去加密码，坏记录条数带出来", () => {
    const need = new SidecarError(422, {
      code: "password_required",
      message: "这个包加密了",
      details: { vault_unreadable: 2, hint: "add_password" },
    });
    expect(passwordGuidance(need)).toEqual({ unreadable: 2 });
    // 内层包那种没带 details 的也认，条数按 0
    expect(passwordGuidance(new SidecarError(422, { code: "password_required", message: "x" })))
      .toEqual({ unreadable: 0 });
    expect(passwordGuidance(new SidecarError(409, { code: "extracted_exists", message: "x" })))
      .toBeNull();
    expect(passwordGuidance(new Error("boom"))).toBeNull();
  });
});
