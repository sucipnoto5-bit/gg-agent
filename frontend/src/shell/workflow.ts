import { api, formatBytes, SidecarError } from "../api";
import type { ExtractPlan, Job, PrelaunchReport, WorkspaceFile } from "../types/api";
import { tZh, type T } from "../i18n";
import { isUserArea } from "./model";

// 按本次提交的回执去重，不能用不断被 SSE 替换的任务快照或游戏名作键。
const checks = new WeakMap<Job, Promise<PrelaunchReport>>();
export function prelaunchOnce(receipt: Job, path: string) {
  let report = checks.get(receipt);
  if (!report) {
    report = api.prelaunch(path);
    checks.set(receipt, report);
  }
  return report;
}

export type PackageFile = WorkspaceFile & { path: string };
export type InstallPlan = {
  file: PackageFile;
  title: string;
  dest: string;
  bytes: number;
  count: number;
  format: string;
};

export function isPackage(file: WorkspaceFile): file is PackageFile {
  return !!file.path && file.path.startsWith("downloads/") && isUserArea(file.path) &&
    !file.path.split("/").some(part => !part || part.startsWith(".")) &&
    /\.(zip|rar|7z|tar|tgz|tar\.gz|tar\.xz|tar\.bz2|7z\.001)$/i.test(file.name) &&
    !/\.part0*(?:[2-9]|[1-9]\d+)\.rar$/i.test(file.name);
}

export function titleOf(file: PackageFile) {
  return file.name.replace(/(?:\.part0*1\.rar|\.7z\.001|\.tar\.(?:gz|xz|bz2)|\.[^.]+)$/i, "");
}

// 规则模式只识别有限意图，绝不从自由文本拼接路径或执行命令。
export function intentOf(text: string) {
  if (/https?:\/\//i.test(text)) return "link";
  if (/删除|卸载|清理|不要|取消|别装|不安装|不解压|移除|覆盖|密码|提取码/.test(text)) return "unsupported";
  if (/体检|启动不了|打不开|无法启动|检查游戏/.test(text)) return "check";
  if (/安装|入库|装进|装好|添加游戏|加入游戏库|解压|压缩包|\.zip$|\.7z$|\.rar$/i.test(text)) return "install";
  if (/任务|进度|下载好了吗/.test(text)) return "jobs";
  if (/游戏库|有哪些游戏|我的游戏/.test(text)) return "library";
  return "unsupported";
}

export function matchNames<T>(text: string, items: T[], name: (item: T) => string) {
  const normalized = text.normalize("NFC").toLowerCase();
  return items.filter(item => {
    const key = name(item).normalize("NFC").toLowerCase();
    return key.length > 0 && normalized.includes(key);
  });
}

export function blockedPlan(plan: ExtractPlan, t: T = tZh) {
  if (plan.safety_error) return t("压缩包未通过安全检查，请在解压页查看原因。");
  if (plan.volumes?.missing.length) return t("还缺分卷 {names}，补齐后再试。", { names: plan.volumes.missing.join(t("、")) });
  if (plan.dest_exists) return t("解压目录已有内容。请在存储页核对，不能覆盖。");
  if (plan.diagnosis?.code === "backend_missing" && plan.degraded) return plan.degraded;
  if (plan.needs_password || plan.encrypted || plan.password_rejected) return t("这个包需要密码。请在解压页使用密码库或密码框，不要把密码发进对话。");
  if (plan.diagnosis?.code === "disk_full") return t("磁盘空间不足，请先检查可用空间。");
  if (plan.degraded || !plan.backend || !plan.entries.length) return t("暂时无法安全解开这个包，请在解压页查看预检结果。");
  return null;
}

export async function inspectPackage(file: PackageFile, t: T = tZh): Promise<InstallPlan> {
  const title = titleOf(file).trim();
  if (!isPackage(file) || !title || /[\\/:*?"<>|]/.test(title) || title.startsWith(".")) {
    throw new WorkflowNotice(t("请在解压页手动指定游戏名。"));
  }
  const [plan, { games }] = await Promise.all([api.extractPlan(file.path), api.games()]);
  if (plan.archive !== file.path) throw new WorkflowNotice(t("压缩包已变化，请重新选择。"));
  const reason = blockedPlan(plan, t);
  if (reason) throw new WorkflowNotice(reason);
  if (games.some(g => g.name.toLowerCase() === title.toLowerCase())) {
    throw new WorkflowNotice(t("库里已有同名游戏。请先核对游戏目录，或到解压页另取名称。"));
  }
  return { file, title, dest: plan.dest, bytes: plan.total_bytes, count: plan.entries.length, format: plan.format };
}

export async function submitPlan(plan: InstallPlan, t: T = tZh) {
  const { files } = await api.files("downloads");
  const current = files.filter(isPackage).find(file => file.path === plan.file.path);
  const changed = t("压缩包或计划已变化，请重新预检。");
  if (!current || current.size !== plan.file.size || current.mtime !== plan.file.mtime) throw new WorkflowNotice(changed);
  const fresh = await inspectPackage(current, t);
  if (fresh.title !== plan.title || fresh.dest !== plan.dest || fresh.bytes !== plan.bytes ||
      fresh.count !== plan.count || fresh.format !== plan.format) throw new WorkflowNotice(changed);
  const { job } = await api.extractJob(current.path, undefined, fresh.title);
  return job;
}

export function planSteps(plan: InstallPlan, t: T = tZh) {
  return [
    t("{path} · {format} · {count} 个条目", { path: plan.file.path, format: plan.format.toUpperCase(), count: plan.count }),
    t("解压到 {dest} · {size}", { dest: plan.dest, size: formatBytes(plan.bytes) }),
    t("加入 games/{title}，保留原压缩包", { title: plan.title }),
    t("只读体检，不启动游戏"),
  ];
}

export function workflowError(error: unknown, t: T = tZh) {
  if (error instanceof SidecarError) {
    if (error.code === "password_required") return t("需要解压密码，请在解压页填写。");
    if (error.status === 409) return t("目标位置发生冲突，请核对后重新预检。");
  }
  // 只展示本地生成的提示，不回显服务端原始错误或分享文案。
  return error instanceof WorkflowNotice ? error.message : t("操作未能完成。请先核对任务和本地服务状态，再决定是否重试。");
}

class WorkflowNotice extends Error {}
