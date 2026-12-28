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
  storageLocationErrorText,
  SidecarError,
  SidecarUnreachable,
} from "../src/api";

afterEach(() => vi.unstubAllGlobals());
// 连接密钥只存在内存；每个用例从空状态开始。
beforeEach(() => setToken(""));

describe("侧车契约", () => {
  it("Agent 建会话可带模型，切模型走会话 /model 端点", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) =>
      Response.json({ session: { id: "s1", model_id: "glm-5.3-flash" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api.agentSessionCreate("codebuddy", "glm-5.3-flash");
    await api.agentSessionModel("s 1", "hy4std");
    expect(fetchMock.mock.calls.map(([path, init]) => [path, init.method, JSON.parse(String(init.body))]))
      .toEqual([
        ["/api/agent/sessions", "POST", { kernel_id: "codebuddy", model_id: "glm-5.3-flash" }],
        ["/api/agent/sessions/s%201/model", "POST", { id: "s 1", model_id: "hy4std" }],
      ]);
  });

  it("Agent prompt 可携带换内核交接 handoff，不带时不附加字段", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) =>
      Response.json({ session: { id: "s1" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api.agentPrompt("s1", "继续", "用户：之前的背景");
    await api.agentPrompt("s1", "第二轮");
    expect(fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init.body)))).toEqual([
      { id: "s1", text: "继续", handoff: "用户：之前的背景" },
      { id: "s1", text: "第二轮" },
    ]);
  });

  it("扫码进度问 qrPoll 并编码 provider/qr_id，不拿验证码列表当进度", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ state: "waiting" }));
    vi.stubGlobal("fetch", fetchMock);
    await api.qrPoll("baidu", "qr 1/2");
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
      "/api/downloads/qr/poll?provider=baidu&qr_id=qr%201%2F2",
    ]);
  });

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

  it("一键启动：plan 只拼链不执行，launch 真启动，profile 走 GET/POST，feedback 回报", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    const req = { game: "games/海风来信", mode: "locale" as const, region: "ja-JP" as const };
    await api.launchPlan(req);
    await api.launch({ ...req, wait_seconds: 3 });
    await api.launchProfileGet("games/海风来信");
    await api.launchProfileSave({ game: "games/海风来信", tool: "le", run_as_admin: false });
    await api.launchFeedback({ game: "games/海风来信", outcome: "failure", tool: "le", exit_code: 1 });

    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["POST", "/api/library/launch/plan"],
      ["POST", "/api/library/launch"],
      ["GET", "/api/library/launch/profile?game=games%2F%E6%B5%B7%E9%A3%8E%E6%9D%A5%E4%BF%A1"],
      ["POST", "/api/library/launch/profile"],
      ["POST", "/api/library/launch/feedback"],
    ]);
    expect(JSON.parse(calls[0][1].body as string)).toEqual(req);
    expect(JSON.parse(calls[1][1].body as string)).toEqual({ ...req, wait_seconds: 3 });
    expect(calls[2][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[4][1].body as string)).toEqual({
      game: "games/海风来信", outcome: "failure", tool: "le", exit_code: 1,
    });
  });

  it("VNDB 匹配只发标题，补丁检查带本体版本/发行版与补丁输入", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.vndbMatch("海风来信");
    await api.patchCheck({
      game_version: "v1.0",
      game_edition: "download",
      patch: { name: "海风汉化", version: "v1.2", text: "机翻 下载版专用" },
    });
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["POST", "/api/vndb/match"],
      ["POST", "/api/translate/patch-check"],
    ]);
    expect(JSON.parse(calls[0][1].body as string)).toEqual({ title: "海风来信" });
    expect(JSON.parse(calls[1][1].body as string)).toEqual({
      game_version: "v1.0",
      game_edition: "download",
      patch: { name: "海风汉化", version: "v1.2", text: "机翻 下载版专用" },
    });
  });

  it("翻译工坊：来源状态只读 GET，启停与配置各走各的路", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.lunaWsStatus();
    await api.lunaWsProbe(2333);
    await api.lunaWsStart();
    await api.lunaWsStop();
    await api.translateInfo();
    await api.translateSave({ backends: [{ kind: "ollama", enabled: true }] });
    await api.translateTest("google_free");
    await api.translateText({ text: "こんにちは", backend: "ollama" });
    await api.clipboardStatus();
    await api.clipboardStart(true);
    await api.clipboardStop();

    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["GET", "/api/translate/luna-ws/status"],
      ["POST", "/api/translate/luna-ws/probe"],
      ["POST", "/api/translate/luna-ws/start"],
      ["POST", "/api/translate/luna-ws/stop"],
      ["GET", "/api/translate/backends"],
      ["POST", "/api/translate/backends"],
      ["POST", "/api/translate/backends/test"],
      ["POST", "/api/translate"],
      ["GET", "/api/translate/clipboard/status"],
      ["POST", "/api/translate/clipboard/start"],
      ["POST", "/api/translate/clipboard/stop"],
    ]);
    expect(calls[0][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[1][1].body as string)).toEqual({ port: 2333 });
    expect(JSON.parse(calls[2][1].body as string)).toEqual({});
    expect(calls[4][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[6][1].body as string)).toEqual({ kind: "google_free" });
    expect(JSON.parse(calls[7][1].body as string)).toEqual({ text: "こんにちは", backend: "ollama" });
    expect(calls[8][1]).not.toHaveProperty("body");
    // 剪贴板内容会被送去翻译：云后端在链上必须显式 confirm=true 才开启。
    expect(JSON.parse(calls[9][1].body as string)).toEqual({ confirm: true });
  });

  it("网盘文件浏览：列表走 GET 查询串（中文路径编码），下载 POST 进请求体", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.panDriveList("aliyun");
    await api.panDriveList("uc", "/合集/子目录");
    await api.panDriveDownload("uc", [{ id: "f1", name: "游戏.zip", isDir: false, size: 12, path: "/合集/游戏.zip" }]);
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["GET", "/api/pan/drive/list?provider=aliyun&path=&refresh=0"],
      ["GET", `/api/pan/drive/list?provider=uc&path=${encodeURIComponent("/合集/子目录")}&refresh=0`],
      ["POST", "/api/pan/drive/download"],
    ]);
    expect(calls[0][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[2][1].body as string).entries[0].path).toBe("/合集/游戏.zip");
  });

  it("任务历史按条件查询；取消和重试只认路径里的任务 id，补的密码只进重试请求体", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ job: {} }));
    vi.stubGlobal("fetch", fetchMock);
    setToken("test-token-value");
    const secret = "pw-for-retry";
    await api.jobs();
    await api.jobs({ status: "failed", limit: 50 });
    await api.cancelJob("a12");
    await api.retryJob("a12");
    await api.retryJob("a12", { password: secret });

    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["GET", "/api/jobs"],
      ["GET", "/api/jobs?status=failed&limit=50"],
      ["POST", "/api/jobs/a12/cancel"],
      ["POST", "/api/jobs/a12/retry"],
      ["POST", "/api/jobs/a12/retry"],
    ]);
    expect(calls[0][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[2][1].body as string)).toEqual({});
    expect(JSON.parse(calls[3][1].body as string)).toEqual({});
    expect(JSON.parse(calls[4][1].body as string)).toEqual({ password: secret });
    for (const [url] of calls) expect(url).not.toContain(secret);
  });

  it("隔离区恢复与过期清理都先要计划，确认带明确同意，执行只带计划与一次性令牌", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.quarantine();
    await api.quarantineRestorePlan("extracted/.quarantine/2026-12-22/a.abc");
    await api.quarantineRestoreConfirm("p1");
    await api.quarantineRestore("p1", "tok-1");
    await api.quarantinePurgePlan();
    await api.quarantinePurgePlan(["a", "b"]);
    await api.quarantinePurgeConfirm("p2");
    await api.quarantinePurge("p2", "tok-2");

    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["GET", "/api/quarantine"],
      ["POST", "/api/quarantine/restore/plan"],
      ["POST", "/api/quarantine/restore/confirm"],
      ["POST", "/api/quarantine/restore"],
      ["POST", "/api/quarantine/purge/plan"],
      ["POST", "/api/quarantine/purge/plan"],
      ["POST", "/api/quarantine/purge/confirm"],
      ["POST", "/api/quarantine/purge"],
    ]);
    expect(calls[0][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[1][1].body as string)).toEqual({ path: "extracted/.quarantine/2026-12-22/a.abc" });
    expect(JSON.parse(calls[2][1].body as string)).toEqual({ plan_id: "p1", confirmed: true });
    expect(JSON.parse(calls[3][1].body as string)).toEqual({ plan_id: "p1", confirmation_token: "tok-1" });
    expect(JSON.parse(calls[4][1].body as string)).toEqual({});
    expect(JSON.parse(calls[5][1].body as string)).toEqual({ paths: ["a", "b"] });
    expect(JSON.parse(calls[6][1].body as string)).toEqual({
      plan_id: "p2", confirmed: true, acknowledge_permanent: true,
    });
    expect(JSON.parse(calls[7][1].body as string)).toEqual({ plan_id: "p2", confirmation_token: "tok-2" });
  });

  it("工作区列表只读；切换只发路径，不自行创建目录", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.workspaces();
    await api.openWorkspace("/tmp/另一处工作区");
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["GET", "/api/workspaces"],
      ["POST", "/api/workspaces/open"],
    ]);
    expect(calls[0][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[1][1].body as string)).toEqual({ path: "/tmp/另一处工作区" });
  });

  it("游戏资料只 PATCH 给出字段，游戏名进路径时编码", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.gameMeta("海风/来信");
    await api.updateGameMeta("海风/来信", { title: "海风来信", tags: ["纯爱"], memo: null });
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ["GET", "/api/library/games/%E6%B5%B7%E9%A3%8E%2F%E6%9D%A5%E4%BF%A1/meta"],
      ["PATCH", "/api/library/games/%E6%B5%B7%E9%A3%8E%2F%E6%9D%A5%E4%BF%A1/meta"],
    ]);
    expect(calls[0][1]).not.toHaveProperty("body");
    expect(JSON.parse(calls[1][1].body as string)).toEqual({ title: "海风来信", tags: ["纯爱"], memo: null });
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

  it("读取内核清单只发 GET，取消信号传到 fetch；已取消的请求不发送", async () => {
    const controller = new AbortController();
    const fetchMock = vi.fn(async () => Response.json({ kernels: [], available: false, fallback: null }));
    vi.stubGlobal("fetch", fetchMock);
    await api.agentKernels(controller.signal);
    expect(fetchMock).toHaveBeenCalledWith("/api/agent/kernels", expect.objectContaining({
      method: "GET", signal: controller.signal,
    }));
    controller.abort();
    await expect(api.agentKernels(controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("fetch 和读取 JSON 时的 AbortError 都原样抛出，不误报离线或响应损坏", async () => {
    const aborted = new DOMException("Cancelled", "AbortError");
    const bodyAborted = Object.assign(new Error("Cancelled"), { name: "AbortError" });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(aborted)
      .mockResolvedValueOnce({ json: async () => { throw bodyAborted; } }));
    await expect(api.agentKernels()).rejects.toBe(aborted);
    await expect(api.agentKernels()).rejects.toBe(bodyAborted);
  });

  it("取消后即使 WebView 抛出 TypeError，也不归为侧车离线", async () => {
    const controller = new AbortController();
    vi.stubGlobal("fetch", async () => {
      controller.abort();
      throw new TypeError("Load failed");
    });
    await expect(api.agentKernels(controller.signal)).rejects.toMatchObject({ name: "AbortError" });
  });

  it("连不上和后端报错分开", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("fetch failed"); }));
    await expect(request("GET", "/api/status")).rejects.toBeInstanceOf(SidecarUnreachable);
    vi.stubGlobal("fetch", vi.fn(async () => new Response("nope", { status: 500 })));
    await expect(request("GET", "/api/status")).rejects.toBeInstanceOf(SidecarError);
  });

  it("200 但返回 SPA HTML 时报错，不把 null 当成功响应（Tauri 抢跑防护）", async () => {
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response("<!doctype html><html><body>GGA</body></html>", {
        status: 200, headers: { "Content-Type": "text/html" },
      })));
    await expect(request("GET", "/api/agent/kernels")).rejects.toMatchObject({
      status: 200, code: "invalid_response",
    });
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

  it("存储位置三个业务码给人话下一步，不裸露 [code]、不诱导盲目重试（#148/#93 五桶）", () => {
    const mk = (code: string, message: string) =>
      new SidecarError(422, { code, message, details: {} });
    const bad = storageLocationErrorText(mk("invalid_workspace_path", "必须是绝对路径"));
    expect(bad).toContain("请改填目标盘上已建好的绝对目录");
    const openFail = storageLocationErrorText(mk("open_location_failed", "打不开文件管理器：x"));
    expect(openFail).toContain("复制路径");
    const unknown = storageLocationErrorText(mk("unknown_zone", "只能打开工作区或四区"));
    expect(unknown).toContain("上方列出的分区");
    for (const s of [bad, openFail, unknown]) {
      expect(s).not.toMatch(/\[[a-z_]+\]/);
      expect(s).not.toContain("重试");
    }
    expect(storageLocationErrorText(mk("other_error", "别的问题"))).toBe("[other_error] 别的问题");
  });
});
