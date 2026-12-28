import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, SidecarUnreachable } from "../src/api";
import type { AgentKernel, AgentKernels } from "../src/types/api";
import type { T } from "../src/i18n";
import {
  KERNEL_PROBE_TIMEOUT_MS,
  KERNEL_REFRESH_MS,
  KernelFailure,
  createKernelProbe,
  kernelProbeTimeoutMs,
  kernelFailureNeedsLogin,
  kernelFailureReason,
  kernelFailureText,
  kernelTitleFor,
  sameKernels,
  startKernelRefresh,
} from "../src/shell/model";

// issue #212：内核链路的失败以前被兜底 catch 一把抓，画成带「前往解压」按钮的
// 本地失败卡；装好的内核也不会自动出现。这里盯两件事：失败要说清连的是谁、
// 为什么；重拉的定时和回前台触发都真的会调用，停了就不再调用。

const kernel = (id: string, title: string, available = true): AgentKernel => ({
  id, title, available, command: [], path: null, install_hint: "", install: [],
  login: { kind: "none", command: [], hint: "" },
});
const list = (kernels: AgentKernel[]): AgentKernels => ({ kernels, available: kernels.some(k => k.available), fallback: null });
const two = list([kernel("codex", "Codex"), kernel("dsh", "DeepSeek Harness", false)]);

/** 记下键的翻译器：断言占位符确实传进去了。 */
function recorder(): { t: T; calls: Array<[string, Record<string, unknown>?]> } {
  const calls: Array<[string, Record<string, unknown>?]> = [];
  const t: T = (key, params) => {
    calls.push([key, params as Record<string, unknown> | undefined]);
    const filled = (params && Object.entries(params).reduce(
      (text, [name, value]) => text.replaceAll(`{${name}}`, String(value)), key)) ?? key;
    return filled;
  };
  return { t, calls };
}

describe("内核失败的原因与下一步", () => {
  it("原因取错误消息；没给就说没给；太长截断", () => {
    const { t } = recorder();
    expect(kernelFailureReason(new Error("  Authentication required  "), t)).toBe("Authentication required");
    expect(kernelFailureReason(new Error("   "), t)).toBe("内核没有给出具体原因。");
    expect(kernelFailureReason(undefined, t)).toBe("内核没有给出具体原因。");
    expect(kernelFailureReason("内核没返回 sessionId", t)).toBe("内核没返回 sessionId");
    const long = kernelFailureReason(new Error("x".repeat(500)), t);
    expect(long).toHaveLength(301);
    expect(long.endsWith("…")).toBe(true);
  });

  it("登录类的报错按关键词认，认不出就只报原因", () => {
    for (const reason of ["Authentication required", "Unauthorized", "not logged in", "Invalid API key", "需要登录后使用"]) {
      expect(kernelFailureNeedsLogin(reason)).toBe(true);
    }
    for (const reason of ["ACP 内核进程已退出", "ACP session/new 超时（30s）", "内核没返回 sessionId"]) {
      expect(kernelFailureNeedsLogin(reason)).toBe(false);
    }
  });

  it("连的是哪个内核：选中的优先，没选就是第一个可用的，一个都没有也不崩", () => {
    const { t } = recorder();
    expect(kernelTitleFor(two, "dsh", t)).toBe("DeepSeek Harness");
    expect(kernelTitleFor(two, null, t)).toBe("Codex");
    expect(kernelTitleFor(two, "没这个", t)).toBe("Codex");
    expect(kernelTitleFor(list([kernel("dsh", "DeepSeek Harness", false)]), null, t)).toBe("DeepSeek Harness");
    expect(kernelTitleFor(null, "codex", t)).toBe("Agent 内核");
  });

  it("不是登录问题：一句话说清连的是谁、为什么", () => {
    const { t, calls } = recorder();
    const text = kernelFailureText(new Error("ACP 内核进程已退出"), two, "codex", t);
    expect(text).toBe("连接 Codex 失败：ACP 内核进程已退出");
    expect(calls[0]?.[0]).toBe("连接 {kernel} 失败：{reason}");
    expect(calls[0]?.[1]).toEqual({ kernel: "Codex", reason: "ACP 内核进程已退出" });
  });

  it("登录问题：多一句下一步，告诉人先去终端登录", () => {
    const { t } = recorder();
    const text = kernelFailureText(new Error("Authentication required"), two, null, t);
    const [head, hint] = text.split("\n\n");
    expect(head).toBe("连接 Codex 失败：Authentication required");
    expect(hint).toContain("先在终端登录这个内核");
  });

  it("KernelFailure 是 Error，消息就是原因，原始错误留着", () => {
    const cause = new Error("内核没返回 sessionId");
    const failure = new KernelFailure(cause);
    expect(failure).toBeInstanceOf(Error);
    expect(failure.message).toBe("内核没返回 sessionId");
    expect(failure.cause).toBe(cause);
  });
});

describe("内核探测的截止时间与结果归属", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("默认 10 秒；有效值限制在 5–15 秒，空值和无效值回退", () => {
    for (const raw of [undefined, "", "  ", "abc", "Infinity"]) expect(kernelProbeTimeoutMs(raw)).toBe(10_000);
    expect(kernelProbeTimeoutMs("1")).toBe(5_000);
    expect(kernelProbeTimeoutMs("7500")).toBe(7_500);
    expect(kernelProbeTimeoutMs("60000")).toBe(15_000);
  });

  it("桌面壳一直未就绪也会超时；稍后就绪不会补发旧请求", async () => {
    vi.resetModules();
    vi.stubGlobal("__TAURI_INTERNALS__", {});
    const desktop = await import("../src/api");
    const fetchMock = vi.fn(async () => Response.json(two));
    vi.stubGlobal("fetch", fetchMock);
    const update = vi.fn();
    const probe = createKernelProbe(desktop.api.agentKernels, update);
    const first = probe.refresh();
    await vi.advanceTimersByTimeAsync(KERNEL_PROBE_TIMEOUT_MS);
    await expect(first).resolves.toBeNull();
    expect(update).toHaveBeenLastCalledWith({ kernels: null, checking: false, error: "timeout" });
    vi.stubGlobal("__TAURI_INTERNALS__", undefined);
    await desktop.initSidecar();
    await expect(probe.refresh()).resolves.toEqual(two);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenLastCalledWith({ kernels: two, checking: false, error: null });
  });

  it("fetch 已花掉的时间不重置，响应体挂起时也会按原截止时间中止", async () => {
    const json = vi.fn(() => new Promise(() => {}));
    const fetchMock = vi.fn((_url: string, _init: RequestInit) => new Promise(resolve => {
      setTimeout(() => resolve({ json }), 3000);
    }));
    vi.stubGlobal("fetch", fetchMock);
    const update = vi.fn();
    const probe = createKernelProbe(api.agentKernels, update);
    const first = probe.refresh();
    await vi.advanceTimersByTimeAsync(KERNEL_PROBE_TIMEOUT_MS - 1);
    expect(json).toHaveBeenCalledOnce();
    const signal = fetchMock.mock.calls[0][1].signal;
    expect(signal?.aborted).toBe(false);
    expect(update).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await expect(first).resolves.toBeNull();
    expect(signal?.aborted).toBe(true);
    expect(update).toHaveBeenLastCalledWith({ kernels: null, checking: false, error: "timeout" });
  });

  it("同一轮只请求一次；超时即使底层不响应取消也可重试，迟到的旧清单不能覆盖新结果", async () => {
    let deliver!: (data: AgentKernels) => void;
    const load = vi.fn().mockReturnValueOnce(new Promise<AgentKernels>(resolve => { deliver = resolve; }))
      .mockResolvedValueOnce(two);
    const update = vi.fn();
    const probe = createKernelProbe(load, update);
    const first = probe.refresh();
    expect(probe.refresh()).toBe(first);
    expect(load).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(KERNEL_PROBE_TIMEOUT_MS);
    expect(load.mock.calls[0][0].aborted).toBe(true);
    expect(update).toHaveBeenLastCalledWith({ kernels: null, error: "timeout", checking: false });
    const retry = probe.refresh();
    expect(update).toHaveBeenLastCalledWith({ kernels: null, error: "timeout", checking: true });
    await expect(retry).resolves.toBe(two);
    deliver(list([]));
    await vi.advanceTimersByTimeAsync(0);
    expect(update).toHaveBeenCalledTimes(4);
    expect(update).toHaveBeenLastCalledWith({ kernels: two, error: null, checking: false });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("窗口挂起导致定时器延迟时仍丢弃过期响应", async () => {
    const update = vi.fn();
    const probe = createKernelProbe(async () => two, update);
    const first = probe.refresh();
    vi.setSystemTime(Date.now() + KERNEL_PROBE_TIMEOUT_MS + 1);
    await expect(first).resolves.toBeNull();
    expect(update).toHaveBeenLastCalledWith({ kernels: null, error: "timeout", checking: false });
  });

  it("超时、离线、无效响应都保留可用清单；仅成功空结果表示没有可用内核", async () => {
    const empty = list([]);
    const load = vi.fn().mockResolvedValueOnce(two).mockReturnValueOnce(new Promise(() => {}))
      .mockRejectedValueOnce(new SidecarUnreachable("offline")).mockResolvedValueOnce({})
      .mockResolvedValueOnce(empty);
    const update = vi.fn();
    const probe = createKernelProbe(load, update);
    await probe.refresh();
    void probe.refresh();
    await vi.advanceTimersByTimeAsync(KERNEL_PROBE_TIMEOUT_MS);
    expect(update).toHaveBeenLastCalledWith({ kernels: two, checking: false, error: "timeout" });
    await probe.refresh();
    expect(update).toHaveBeenLastCalledWith({ kernels: two, checking: false, error: "offline" });
    await probe.refresh();
    expect(update).toHaveBeenLastCalledWith({ kernels: two, checking: false, error: "failed" });
    await probe.refresh();
    expect(update).toHaveBeenLastCalledWith({ kernels: empty, checking: false, error: null });
  });

  it("卸载中止并释放等待者，迟到结果和旧回调都不再更新状态", async () => {
    let deliver!: (data: AgentKernels) => void;
    const load = vi.fn((_signal: AbortSignal) => new Promise<AgentKernels>(resolve => { deliver = resolve; }));
    const update = vi.fn();
    const probe = createKernelProbe(load, update);
    const pending = probe.refresh();
    probe.stop();
    expect(load.mock.calls[0][0].aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    await expect(pending).resolves.toBeNull();
    deliver(two);
    await probe.refresh();
    await vi.advanceTimersByTimeAsync(KERNEL_PROBE_TIMEOUT_MS);
    expect(load).toHaveBeenCalledOnce();
    expect(update).toHaveBeenCalledTimes(1);
  });
});

describe("内核列表重拉", () => {
  it("到点就拉一次；窗口不可见时不拉", () => {
    vi.useFakeTimers();
    try {
      const refresh = vi.fn();
      let visible = true;
      const stop = startKernelRefresh(refresh, new EventTarget(), () => visible);
      vi.advanceTimersByTime(KERNEL_REFRESH_MS - 1);
      expect(refresh).not.toHaveBeenCalled();
      vi.advanceTimersByTime(1);
      expect(refresh).toHaveBeenCalledTimes(1);
      visible = false;
      vi.advanceTimersByTime(KERNEL_REFRESH_MS);
      expect(refresh).toHaveBeenCalledTimes(1);
      stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it("窗口回到前台就拉；停止后定时和事件都不再触发", () => {
    vi.useFakeTimers();
    try {
      const target = new EventTarget();
      const refresh = vi.fn();
      const stop = startKernelRefresh(refresh, target, () => true);
      target.dispatchEvent(new Event("focus"));
      expect(refresh).toHaveBeenCalledTimes(1);
      stop();
      target.dispatchEvent(new Event("focus"));
      target.dispatchEvent(new Event("visibilitychange"));
      vi.advanceTimersByTime(KERNEL_REFRESH_MS * 3);
      expect(refresh).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("间隔可以指定；默认一分钟", () => {
    expect(KERNEL_REFRESH_MS).toBe(60_000);
    vi.useFakeTimers();
    try {
      const refresh = vi.fn();
      const stop = startKernelRefresh(refresh, new EventTarget(), () => true, 5_000);
      vi.advanceTimersByTime(15_000);
      stop();
      expect(refresh).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("两次检测结果一样就沿用旧对象，下拉不必白重绘", () => {
    const a = list([kernel("codex", "Codex")]);
    const same = list([kernel("codex", "Codex")]);
    expect(sameKernels(a, same)).toBe(true);
    expect(sameKernels(a, a)).toBe(true);
    expect(sameKernels(a, two)).toBe(false);
    expect(sameKernels(null, a)).toBe(false);
    expect(sameKernels(null, null)).toBe(true);
  });
});
