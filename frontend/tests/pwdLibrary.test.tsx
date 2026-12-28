import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, SidecarError } from "../src/api";
import {
  PWD_OFFER_TTL_MS, askPwdLibraryForPassword, parsePwdLibrary, passwordShareJob, pwdLibraryDefaults,
  pwdLibraryErrorText, pwdLibraryFlags, pwdLibraryKey, readPwdLibrary, setPwdLibrary, usePwdLibrary,
} from "../src/shell/pwdLibrary";
import {
  PasswordShareCard, PasswordShareView, PwdLibraryPromptCard, PwdLibrarySettings, pwdLibraryPromptActions,
  usePasswordShare, usePwdLibrarySettings, type PasswordShareState,
} from "../src/shell/PwdLibraryCards";
import type { ExtractJob, Job, PasswordShare, PwdLibraryStatus } from "../src/types/api";

// 没引 testing-library（见 api.test.ts 开头的说明）：服务端渲染拿不到按钮，这里把钩子返回的
// 处理函数取出来直接调，验证「点了按钮真的打到接口、真的改了开关」。渲染结束后 setState 是空操作，
// 所以断言只看副作用和存储；各种显示状态另用只管画的视图逐个渲染。

function storageStub(initial: Record<string, string> = {}) {
  const map = new Map(Object.entries(initial));
  return {
    map,
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => { map.set(key, value); },
  };
}

function captureHook<R>(useHook: () => R): R {
  let captured: R | undefined;
  function Probe() { captured = useHook(); return null; }
  renderToStaticMarkup(<Probe />);
  return captured as R;
}

const enabled = { enabled: true, shareTyped: false, prompted: true };
const now = 1_800_000_000_000; // 固定的「现在」，不依赖真实时间
const share = (patch: Partial<PasswordShare> = {}): PasswordShare =>
  ({ kind: "public", shared: false, auto: false, offer: true, reason: "library_off", ...patch });
function extract(id: string, password_share: PasswordShare | null, patch: Partial<ExtractJob> = {}): ExtractJob {
  return {
    id, kind: "extract", label: "游戏.zip", status: "done", progress: null, message: "", error: null,
    created_at: now / 1000 - 120, updated_at: now / 1000 - 60,
    result: {
      archive: "downloads/游戏.zip", dest: "extracted/游戏", files: [], layers: 1, reports: [],
      operation_id: "op1", deployed: null, password_share,
    },
    ...patch,
  };
}
const noop = () => undefined;
const view = (state: Partial<PasswordShareState>, ask = false) => renderToStaticMarkup(
  <PasswordShareView state={{ share: share(), busy: "", remembered: false, libraryOn: true, notice: "", error: "", ...state }}
    ask={ask} handlers={{ share: noop, remember: noop, openAndShare: noop, notNow: noop }} />,
);

beforeEach(() => {
  // 开关是模块级的：每条用例从一份空存储、默认值起步
  vi.stubGlobal("localStorage", storageStub());
  setPwdLibrary(pwdLibraryDefaults);
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("社区密码库的本机开关", () => {
  it("默认全关；缺的、不是布尔的、坏掉的存储都回落默认", () => {
    expect(pwdLibraryDefaults).toEqual({ enabled: false, shareTyped: false, prompted: false });
    expect(pwdLibraryKey).toBe("gga.pwd-library.v1");
    for (const raw of [null, "", "{坏", "3", "null", '"文本"']) {
      expect(parsePwdLibrary(raw), String(raw)).toEqual(pwdLibraryDefaults);
    }
    expect(parsePwdLibrary(JSON.stringify({ enabled: "yes", prompted: true, extra: 1 })))
      .toEqual({ enabled: false, shareTyped: false, prompted: true });
    expect(readPwdLibrary({ getItem: () => JSON.stringify({ shareTyped: true }) }))
      .toEqual({ enabled: false, shareTyped: true, prompted: false });
    expect(readPwdLibrary({ getItem: () => { throw new Error("deny"); } })).toEqual(pwdLibraryDefaults);
  });

  it("setPwdLibrary 合并着写、readPwdLibrary 读回同一份；钩子的快照没变时不换引用", () => {
    const storage = storageStub();
    vi.stubGlobal("localStorage", storage);
    const first = captureHook(usePwdLibrary);
    expect(first).toEqual(pwdLibraryDefaults);
    expect(captureHook(usePwdLibrary)).toBe(first);
    setPwdLibrary({ enabled: true, prompted: true });
    expect(JSON.parse(storage.map.get(pwdLibraryKey) ?? "{}")).toEqual(enabled);
    expect(readPwdLibrary()).toEqual(enabled);
    expect(readPwdLibrary()).not.toBe(first);
    setPwdLibrary({ shareTyped: true });
    expect(readPwdLibrary()).toEqual({ ...enabled, shareTyped: true });
    expect(captureHook(usePwdLibrary)).toEqual({ ...enabled, shareTyped: true });
  });

  it("存储写不进去也不抛：本次窗口内按刚设的值走", () => {
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => { throw new Error("deny"); } });
    expect(() => setPwdLibrary({ enabled: true, prompted: true })).not.toThrow();
    expect(captureHook(usePwdLibrary)).toEqual(enabled);
  });
});

describe("解压与重试带不带社区密码库标记", () => {
  it("库没开、或在隐私模式下什么都不带；开了才带 pwd_library，手输分享另算", () => {
    expect(pwdLibraryFlags(pwdLibraryDefaults)).toBeUndefined();
    expect(pwdLibraryFlags({ ...enabled, shareTyped: true }, true)).toBeUndefined();
    expect(pwdLibraryFlags(enabled)).toEqual({ pwd_library: true, share_typed_password: false });
    expect(pwdLibraryFlags({ ...enabled, shareTyped: true })).toEqual({ pwd_library: true, share_typed_password: true });
  });

  it("解压请求：不带开关时请求体和以前一样，带了才多出两个字段", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ job: {} }));
    vi.stubGlobal("fetch", fetchMock);
    await api.extractJob("downloads/游戏.zip");
    await api.extractJob("downloads/游戏.zip", "口令", "游戏", pwdLibraryFlags({ ...enabled, shareTyped: true }));
    expect(fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init.body)))).toEqual([
      { archive: "downloads/游戏.zip" },
      { archive: "downloads/游戏.zip", password: "口令", deploy_as: "游戏", pwd_library: true, share_typed_password: true },
    ]);
  });

  it("重试请求：补的密码只进请求体，开关跟在后头；分享与存库两个接口的 id 只走路径", async () => {
    const fetchMock = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ job: {} }));
    vi.stubGlobal("fetch", fetchMock);
    await api.retryJob("a12", { password: "口令", ...pwdLibraryFlags(enabled) });
    await api.retryJob("a12", { password: "口令", ...pwdLibraryFlags(pwdLibraryDefaults) });
    await api.shareJobPassword("a12 b");
    await api.rememberJobPassword("a12");
    expect(fetchMock.mock.calls.map(([path, init]) => [path, init.method, JSON.parse(String(init.body))])).toEqual([
      ["/api/jobs/a12/retry", "POST", { password: "口令", pwd_library: true, share_typed_password: false }],
      ["/api/jobs/a12/retry", "POST", { password: "口令" }],
      ["/api/jobs/a12%20b/share-password", "POST", {}],
      ["/api/jobs/a12/remember-password", "POST", {}],
    ]);
  });

  it("解压页和任务重试都从这个开关取标记；隐私模式下解压页当它没开，任务操作本来就不渲染", () => {
    const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
    expect(app).toContain("api.extractJob(archive, password || undefined, deployAs.trim() || undefined, pwdLibraryFlags(pwdLibrary, privacy))");
    expect(app).toContain("{!privacy && <TaskActions job={j} onChange={onJob} />}");
    expect(app).toContain("const askPassword = askPwdLibraryForPassword(!!needPassword || !!failedForPassword, pwdLibrary, privacy);");
    expect(app).toContain("const askShare = !privacy && !pwdLibrary.prompted && !askPassword;");
    expect(app).toContain("{askPassword && <PwdLibraryPromptCard />}");
    expect(app).toContain("{!privacy && shareJob && (");
    expect(app).toContain("ask={askShare}");
    // 存库接口不发 passwords 事件：结果卡片存完要让同一页的密码库列表重拉
    expect(app).toContain("onRemembered={() => setVaultBump((k) => k + 1)}");
    expect(app).toContain("}, [refreshKey, bump, localRefresh]);");
    expect(app).toContain("<PwdLibrarySettings status={vault?.pwd_library} />");
    const panels = readFileSync(new URL("../src/shell/Panels.tsx", import.meta.url), "utf8");
    expect(panels).toContain("api.retryJob(job.id, { ...(password ? { password } : {}), ...pwdLibraryFlags(library) })");
    expect(panels).toContain("actionable && !privacy && <TaskActions");
  });
});

describe("解压结果卡片", () => {
  it("取最近一条带密码回执的已完成解压任务；别的类型、没跑完、没回执的不算", () => {
    const jobs = [
      extract("new", share()),
      extract("older", share()),
      extract("none", null),
      extract("running", share(), { status: "running" }),
      extract("failed", share(), { status: "failed" }),
      { ...extract("download", share()), kind: "download" } as unknown as Job,
    ];
    expect(passwordShareJob(jobs, now)?.id).toBe("new");
    expect(passwordShareJob(jobs.slice(2), now)).toBeUndefined();
  });

  it("侧车留的短期凭据过期（30 分钟）后不再认这个回执", () => {
    expect(PWD_OFFER_TTL_MS).toBe(30 * 60 * 1000);
    const fresh = extract("fresh", share(), { updated_at: now / 1000 - 1799 });
    const stale = extract("stale", share(), { updated_at: now / 1000 - 1800 });
    expect(passwordShareJob([stale, fresh], now)?.id).toBe("fresh");
    expect(passwordShareJob([stale], now)).toBeUndefined();
  });

  it("已分享只给一行，自动分享的和手点的分开说；没有可操作的就什么都不画", () => {
    const manual = view({ share: share({ shared: true }) });
    expect(manual).toContain("密码已分享到社区密码库。");
    expect(manual).not.toContain("自动");
    expect(manual).not.toContain("<button");
    expect(view({ share: share({ shared: true, auto: true }) })).toContain("密码已自动分享到社区密码库。");
    expect(view({ share: null })).toBe("");
    expect(view({ share: null }, true)).toBe("");
    expect(view({ share: share({ offer: false }) })).toBe("");
  });

  it("没分享但还能操作：给「分享密码」「存进本机密码库」两个按钮；手输没开、没配端点各有一句说明", () => {
    const html = view({});
    expect(html).toContain("这次解压用的密码可以分享到社区密码库，或存进本机密码库。");
    expect(html).toContain(">分享密码</button>");
    expect(html).toContain(">存进本机密码库</button>");
    expect(html).not.toContain("disabled");
    expect(html).not.toContain('role="alert"');
    expect(html).not.toContain("没有自动分享");
    const typed = view({ share: share({ kind: "typed", reason: "typed_off" }) });
    expect(typed).toContain(">分享密码</button>");
    expect(typed).toContain("这是你手输的密码，没有自动分享；要自动分享手输的密码，得在密码库里打开「我手输的密码也自动分享」。");
    expect(view({ share: share({ reason: "no_endpoint" }) }))
      .toContain("社区密码库还没有配置端点，分享不了；配置好以后再试。");
  });

  it("社区密码库关着：不画「分享密码」，只留存本机那一个按钮，说明改成不会发出去", () => {
    const off = view({ libraryOn: false });
    expect(off).not.toContain(">分享密码</button>");
    expect(off).toContain(">存进本机密码库</button>");
    expect(off.match(/<button/g)).toHaveLength(1);
    expect(off).toContain("社区密码库没打开，这个密码不会发出去；可以先存进本机密码库。");
    expect(off).not.toContain("可以分享到社区密码库");
    // 自动分享没跑的原因是开关关着，这时不再叠「手输没开」「没配端点」那两句
    expect(view({ libraryOn: false, share: share({ kind: "typed", reason: "typed_off" }) }))
      .not.toContain("没有自动分享");
    expect(view({ libraryOn: false, share: share({ reason: "no_endpoint" }) }))
      .not.toContain("还没有配置端点");
  });

  it("忙的时候两个按钮都点不了并改口；存过库就收起那个按钮；失败走受控说明", () => {
    const sharing = view({ busy: "share" });
    expect(sharing).toContain(">分享中…</button>");
    expect(sharing.match(/<button[^>]*disabled=""[^>]*>/g)).toHaveLength(2);
    expect(view({ busy: "remember" })).toContain(">保存中…</button>");
    const remembered = view({ remembered: true, notice: "已存进本机密码库" });
    expect(remembered).toContain("已存进本机密码库");
    expect(remembered).not.toContain(">存进本机密码库</button>");
    expect(remembered).toContain(">分享密码</button>");
    // 库关着又存过库：一个按钮都不剩，整块操作区也不画，只留存库那句说明
    const offAndRemembered = view({ libraryOn: false, remembered: true, notice: "已存进本机密码库" });
    expect(offAndRemembered).not.toContain("<button");
    expect(offAndRemembered).not.toContain("task-actions");
    expect(offAndRemembered).toContain("已存进本机密码库");
    expect(offAndRemembered).not.toContain("社区密码库没打开");
    const failed = view({ error: "[share_failed] 社区密码库没收下" });
    expect(failed).toContain('role="alert"');
    expect(failed).toContain("[share_failed] 社区密码库没收下");
  });

  it("存过库再分享成功：两句说明都留着，不因为分享把「已存进本机」冲掉", () => {
    const both = view({ share: share({ shared: true }), remembered: true, notice: "密码已存进本机密码库（#9）" });
    expect(both).toContain("密码已存进本机密码库（#9）");
    expect(both).toContain("密码已分享到社区密码库。");
    expect(both).not.toContain("<button");
  });

  it("「分享密码」画不画跟本机开关走：默认关；开关打开才跟出来；分享不清存库说明", async () => {
    vi.spyOn(api, "shareJobPassword").mockResolvedValue({ shared: true, entry_id: 3 });
    const card = captureHook(() => usePasswordShare(extract("job6", share())));
    expect(card.libraryOn).toBe(false);
    setPwdLibrary({ enabled: true });
    expect(captureHook(() => usePasswordShare(extract("job6", share()))).libraryOn).toBe(true);
    expect(renderToStaticMarkup(<PasswordShareCard job={extract("job6", share())} ask={false} />))
      .toContain(">分享密码</button>");
    // 分享动的是 error，不是 notice：notice 是存库那句，留给分享成功后一起显示
    const probe = captureHook(() => usePasswordShare(extract("job6", share())));
    await probe.shareNow();
    expect(api.shareJobPassword).toHaveBeenCalledWith("job6");
  });

  it("两个按钮各打各的接口；回执从任务结果起步；存完库通知密码库列表重拉", async () => {
    const shareSpy = vi.spyOn(api, "shareJobPassword").mockResolvedValue({ shared: true, entry_id: 3 });
    const rememberSpy = vi.spyOn(api, "rememberJobPassword").mockResolvedValue({ entry_id: 9, site_pattern: "游戏" });
    const onRemembered = vi.fn();
    const card = captureHook(() => usePasswordShare(extract("job1", share()), onRemembered));
    expect(card.share).toEqual(share());
    expect(card.busy).toBe("");
    expect(card.remembered).toBe(false);
    await card.shareNow();
    expect(shareSpy).toHaveBeenCalledWith("job1");
    expect(onRemembered).not.toHaveBeenCalled();
    await card.rememberNow();
    expect(rememberSpy).toHaveBeenCalledWith("job1");
    expect(onRemembered).toHaveBeenCalledTimes(1);
    rememberSpy.mockRejectedValue(new SidecarError(503, { code: "crypto_unavailable", message: "本机没有凭证后端" }));
    await expect(card.rememberNow()).resolves.toBeUndefined();
    expect(onRemembered).toHaveBeenCalledTimes(1);
    // 整张卡跟本机开关走：默认关着不画「分享密码」，打开后才画
    expect(renderToStaticMarkup(<PasswordShareCard job={extract("job1", share())} ask={false} />))
      .not.toContain(">分享密码</button>");
    setPwdLibrary({ enabled: true });
    expect(renderToStaticMarkup(<PasswordShareCard job={extract("job1", share())} ask={false} />))
      .toContain(">分享密码</button>");
  });

  it("接口失败不抛到按钮外，说明交给卡片显示", async () => {
    vi.spyOn(api, "shareJobPassword").mockRejectedValue(
      new SidecarError(503, { code: "not_configured", message: "社区密码库还没配置端点，分享不了" }));
    const card = captureHook(() => usePasswordShare(extract("job2", share())));
    await expect(card.shareNow()).resolves.toBeUndefined();
  });
});

describe("首次提示", () => {
  it("缺密码的提示：隐私模式下、问过一次之后都不再弹", () => {
    expect(askPwdLibraryForPassword(true, pwdLibraryDefaults, true)).toBe(false);
    expect(askPwdLibraryForPassword(true, { ...pwdLibraryDefaults, prompted: true }, false)).toBe(false);
    expect(askPwdLibraryForPassword(false, pwdLibraryDefaults, false)).toBe(false);
    expect(askPwdLibraryForPassword(true, pwdLibraryDefaults, false)).toBe(true);
  });

  it("缺密码的卡请人打开社区密码库；「打开」算问过，「暂不」只算问过", () => {
    const html = renderToStaticMarkup(<PwdLibraryPromptCard />);
    expect(html).toContain("这个包需要密码，本机没有找到。");
    expect(html).toContain("打开社区密码库后，解压时会先试其他玩家分享的密码。打开后重新点「开始解压」，或者点下面任务的「重试」。");
    expect(html).toContain(">打开</button>");
    expect(html).toContain(">暂不</button>");
    expect(html).not.toContain("打开并分享");
    const prompt = pwdLibraryPromptActions();
    prompt.notNow();
    expect(readPwdLibrary()).toEqual({ enabled: false, shareTyped: false, prompted: true });
    prompt.open();
    expect(readPwdLibrary()).toEqual(enabled);
  });

  it("结果卡片没问过时先问一句要不要分享，问过就只剩两个按钮", () => {
    const asking = view({}, true);
    expect(asking).toContain("要把这个包的密码分享给其他玩家吗？");
    expect(asking).toContain("资源站写在分享文案、压缩包注释里的公开密码会在解压成功后自动分享");
    expect(asking).toContain(">打开并分享</button>");
    expect(asking).toContain(">暂不</button>");
    expect(asking).not.toContain(">分享密码</button>");
    expect(asking).not.toContain("存进本机密码库</button>");
    const asked = view({});
    expect(asked).not.toContain("打开并分享");
    expect(asked).toContain(">分享密码</button>");
    expect(view({ busy: "share" }, true)).toContain(">分享中…</button>");
    expect(view({ error: "[no_offer] 凭据过期" }, true)).toContain('role="alert"');
  });

  it("「打开并分享」先把开关打开（提示就此算问过），再把这一个任务的密码分享出去；「暂不」只算问过", async () => {
    const shareSpy = vi.spyOn(api, "shareJobPassword").mockImplementation(async () => {
      expect(readPwdLibrary()).toEqual(enabled);
      return { shared: true, entry_id: 1 };
    });
    const job = extract("job4", share({ kind: "typed" }));
    const card = captureHook(() => usePasswordShare(job));
    await card.openAndShare();
    expect(shareSpy).toHaveBeenCalledWith("job4");
    setPwdLibrary(pwdLibraryDefaults);
    card.notNow();
    expect(readPwdLibrary()).toEqual({ enabled: false, shareTyped: false, prompted: true });
    expect(shareSpy).toHaveBeenCalledTimes(1);
  });

  it("分享失败时开关照样算打开过；说明没配端点给下一步，侧车已写成人话的码用原话，其余沿用统一错误文本", async () => {
    vi.spyOn(api, "shareJobPassword").mockRejectedValue(
      new SidecarError(503, { code: "not_configured", message: "社区密码库还没配置端点，分享不了" }));
    await expect(captureHook(() => usePasswordShare(extract("job5", share()))).openAndShare()).resolves.toBeUndefined();
    expect(readPwdLibrary()).toEqual(enabled);
    expect(pwdLibraryErrorText(new SidecarError(503, { code: "not_configured", message: "社区密码库还没配置端点，分享不了" })))
      .toBe("社区密码库还没有配置端点，分享不了；配置好以后再试。");
    // 侧车给限速、冷静期、过期这几种都带了下一步：直接显示，不套 [code]
    expect(pwdLibraryErrorText(new SidecarError(502, { code: "share_failed", message: "社区密码库限速了，约 120 秒后再试" })))
      .toBe("社区密码库限速了，约 120 秒后再试");
    expect(pwdLibraryErrorText(new SidecarError(503, { code: "cooldown", message: "社区密码库刚才连不上，10 分钟内不再重试" })))
      .toBe("社区密码库刚才连不上，10 分钟内不再重试");
    expect(pwdLibraryErrorText(new SidecarError(409, { code: "no_offer", message: "这个任务没有可用的密码记录" })))
      .toBe("这个任务没有可用的密码记录");
    // 没预料到的码照旧带上 code，方便报问题时定位
    expect(pwdLibraryErrorText(new SidecarError(500, { code: "internal", message: "侧车出错了" })))
      .toBe("[internal] 侧车出错了");
    expect(pwdLibraryErrorText(new Error("炸了"))).toBe("炸了");
  });
});

describe("密码库卡片里的设置", () => {
  const settingsHtml = (status?: PwdLibraryStatus) => renderToStaticMarkup(<PwdLibrarySettings status={status} />);
  const boxes = (html: string) => html.match(/<input[^>]*type="checkbox"[^>]*>/g) ?? [];

  it("默认两个开关都关，社区密码库没开时「手输也分享」不可点", () => {
    const html = settingsHtml();
    expect(html).toContain("<fieldset");
    expect(html).toContain("<legend>社区密码库</legend>");
    expect(html).toContain("打开社区密码库");
    expect(html).toContain("我手输的密码也自动分享");
    expect(html).toContain("发出去的只有压缩包指纹和密码，不带文件名。");
    expect(html).toContain("自己的私密压缩包请保持关闭。");
    expect(boxes(html)).toHaveLength(2);
    expect(boxes(html)[0]).not.toContain("checked");
    expect(boxes(html)[0]).not.toContain("disabled");
    expect(boxes(html)[1]).toContain("disabled");
    expect(html).not.toContain("端点");
  });

  it("开关跟着本机存储走：开了「手输也分享」才点得动，各记各的", () => {
    setPwdLibrary({ enabled: true, prompted: true });
    expect(boxes(settingsHtml()).map(box => /checked|disabled/.exec(box)?.[0])).toEqual(["checked", undefined]);
    setPwdLibrary({ shareTyped: true });
    expect(boxes(settingsHtml()).map(box => /checked|disabled/.exec(box)?.[0])).toEqual(["checked", "checked"]);
  });

  it("端点状态如实显示：有端点写出来路，没配就直说不会联网", () => {
    const env = settingsHtml({ endpoint: "https://pwd.example.org", source: "env", detail: "" });
    expect(env).toContain("<code>https://pwd.example.org</code>");
    expect(env).toContain("环境变量");
    expect(settingsHtml({ endpoint: "https://pwd.example.org", source: "config", detail: "" })).toContain("配置文件");
    expect(settingsHtml({ endpoint: null, source: "none", detail: "" })).toContain("还没配置端点，不会有任何东西联网。");
  });

  it("动「打开社区密码库」算问过首次提示；动「手输也分享」只改它自己", () => {
    const card = captureHook(() => usePwdLibrarySettings(undefined));
    card.toggleShareTyped(true);
    expect(readPwdLibrary()).toEqual({ enabled: false, shareTyped: true, prompted: false });
    card.toggleEnabled(true);
    expect(readPwdLibrary()).toEqual({ enabled: true, shareTyped: true, prompted: true });
    card.toggleEnabled(false);
    expect(readPwdLibrary()).toEqual({ enabled: false, shareTyped: true, prompted: true });
  });
});
