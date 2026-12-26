import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { CheckCircle2, CircleAlert, LoaderCircle } from "lucide-react";
import {
  getWallpaperJob, listWallpaperJobs, startWallpaperDelete, type WallpaperDeleteJob,
} from "../api";
import { tZh, useT, type T } from "../i18n";
import { Panel } from "./Panels";
import { type Preferences } from "./model";
import { wallpaperAfterRemoval } from "./wallpaper";
import {
  isJobActive, jobHeadline, latestJobByWallpaper, nextPollDelay, progressPercent,
} from "./wallpaperUninstallModel";

export type { WallpaperDeleteJob } from "../api";
import type { CustomWallpaper } from "./Appearance";

const legacyKey = "gga.wallpaper.v1";

function nowSec() { return Date.now() / 1000; }

function placeholderJob(wid: string, name: string, t: T = tZh): WallpaperDeleteJob {
  return {
    id: `local-${wid}`, wallpaper_id: wid, name, status: "queued", progress: 2,
    stage: t("正在关闭壁纸播放、提交卸载任务…"), error: null, error_code: null,
    created_at: nowSec(), updated_at: nowSec(),
  };
}

async function cleanLegacyWallpaper(wid: string) {
  if (wid === "legacy-idb") {
    await new Promise<void>((resolve) => {
      try {
        const req = indexedDB.open("gga-wallpaper", 1);
        req.onsuccess = () => {
          try {
            const tx = req.result.transaction("wall", "readwrite");
            tx.objectStore("wall").delete("custom");
            tx.oncomplete = () => { req.result.close(); resolve(); };
            tx.onerror = () => { req.result.close(); resolve(); };
          } catch { resolve(); }
        };
        req.onerror = () => resolve();
      } catch { resolve(); }
    });
  } else {
    try { localStorage.removeItem(legacyKey); } catch { /* 忽略 */ }
  }
}

type HookArgs = {
  walls: CustomWallpaper[];
  setWalls: Dispatch<SetStateAction<CustomWallpaper[]>>;
  prefs: Preferences;
  change: (patch: Partial<Preferences>) => void;
};

export function useWallpaperUninstall({ walls, setWalls, prefs, change }: HookArgs) {
  const t = useT();
  const [jobs, setJobs] = useState<Record<string, WallpaperDeleteJob>>({});
  const [modalJobId, setModalJobId] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<Record<string, boolean>>({});
  // 同步引用锁：React setState 异步生效前连续点 5 次，也只有第 1 次真正提交
  const inFlightWalls = useRef<Set<string>>(new Set());
  const jobsRef = useRef<Record<string, WallpaperDeleteJob>>({});
  const timers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const latestArgs = useRef({ walls, prefs, change });
  useEffect(() => { latestArgs.current = { walls, prefs, change }; });

  const putJob = useCallback((job: WallpaperDeleteJob) => {
    jobsRef.current = { ...jobsRef.current, [job.id]: job };
    setJobs(jobsRef.current);
  }, []);

  const removeJobLocal = useCallback((jobId: string) => {
    const timer = timers.current.get(jobId);
    if (timer) clearTimeout(timer);
    timers.current.delete(jobId);
    const next = { ...jobsRef.current };
    delete next[jobId];
    jobsRef.current = next;
    setJobs(next);
  }, []);

  const pollJob = useCallback(function poll(jobId: string, errors = 0) {
    const existing = timers.current.get(jobId);
    if (existing) clearTimeout(existing);
    const run = async () => {
      try {
        const { job } = await getWallpaperJob(jobId);
        // 清理本地占位任务，替换为服务端真实任务
        const next = { ...jobsRef.current };
        for (const [k, v] of Object.entries(next)) {
          if (k !== job.id && v.wallpaper_id === job.wallpaper_id) delete next[k];
        }
        next[job.id] = job;
        jobsRef.current = next;
        setJobs(next);
        const placeholderId = `local-${job.wallpaper_id}`;
        setModalJobId(cur => (cur === placeholderId || cur === jobId ? job.id : cur));
        if (isJobActive(job)) {
          timers.current.set(job.id, setTimeout(() => poll(job.id, 0), nextPollDelay(0)));
        } else {
          timers.current.delete(job.id);
          inFlightWalls.current.delete(job.wallpaper_id);
          if (job.status === "done") {
            setWalls(prev => prev.filter(w => w.id !== job.wallpaper_id));
          }
        }
      } catch {
        // 网络抖动/侧车短暂繁忙：后台任务还在跑，继续退避轮询而不是误报失败
        if (errors < 10) {
          timers.current.set(jobId, setTimeout(() => poll(jobId, errors + 1), nextPollDelay(errors + 1)));
        } else {
          const cur = jobsRef.current[jobId];
          if (cur) inFlightWalls.current.delete(cur.wallpaper_id);
          if (cur) putJob({ ...cur, status: "error", error: t("无法连接侧车查询卸载进度，请检查侧车后重试（后台任务可能已完成）。") });
        }
      }
    };
    void run();
  }, [putJob, setWalls, t]);

  // 刷新页面/重新打开窗口后接管仍在后台运行的卸载任务
  useEffect(() => {
    let alive = true;
    const timerMap = timers.current;
    listWallpaperJobs().then(({ jobs: serverJobs }) => {
      if (!alive) return;
      for (const j of serverJobs) {
        if (isJobActive(j)) {
          inFlightWalls.current.add(j.wallpaper_id);
          putJob(j);
          pollJob(j.id);
        }
      }
    }).catch(() => {});
    return () => {
      alive = false;
      for (const t of timerMap.values()) clearTimeout(t);
      timerMap.clear();
    };
  }, [pollJob, putJob]);

  const startRemovalById = useCallback((wid: string, name: string) => {
    if (!wid) return;
    // 已在卸载中：不重复提交，只把进度弹窗打开给用户看
    if (inFlightWalls.current.has(wid)) {
      const activeJob = Object.values(jobsRef.current).find(j => j.wallpaper_id === wid && isJobActive(j));
      if (activeJob) setModalJobId(activeJob.id);
      return;
    }
    inFlightWalls.current.add(wid);

    const { walls: curWalls, prefs: curPrefs, change: curChange } = latestArgs.current;
    const remaining = curWalls.filter(w => (w.id ?? "") !== wid);
    // 立刻把当前背景切走，让全局 <video> 卸载（pause + 释放 src），不再持有 mp4 句柄
    if (curPrefs.wallpaper === "local" && (curPrefs.customWallpaperId || "") === wid) {
      curChange(wallpaperAfterRemoval(curPrefs, remaining) as Partial<Preferences>);
    }

    const localId = `local-${wid}`;
    const initial = placeholderJob(wid, name, t);
    putJob(initial);
    setDismissed(prev => { const n = { ...prev }; delete n[localId]; return n; });
    setModalJobId(localId);

    if (!/^[0-9a-f]{16}$/.test(wid)) {
      cleanLegacyWallpaper(wid).then(() => {
        setWalls(prev => prev.filter(w => w.id !== wid));
        inFlightWalls.current.delete(wid);
        putJob({ ...initial, status: "done", progress: 100, stage: t("已从壁纸仓库移除"), updated_at: nowSec() });
      }).catch(() => inFlightWalls.current.delete(wid));
      return;
    }

    startWallpaperDelete(wid).then(({ job }) => {
      // 用服务端 job 替换本地占位；若弹窗还指向占位 id，切到真实 id
      const next = { ...jobsRef.current };
      delete next[localId];
      next[job.id] = job;
      jobsRef.current = next;
      setJobs(next);
      setModalJobId(cur => (cur === localId ? job.id : cur));
      pollJob(job.id);
    }).catch(e => {
      inFlightWalls.current.delete(wid);
      const message = e instanceof Error && e.message ? e.message : t("提交卸载任务失败，请稍后再试。");
      putJob({ ...initial, status: "error", error: message, error_code: "submit_failed", updated_at: nowSec() });
      setModalJobId(localId);
    });
  }, [pollJob, putJob, setWalls, t]);

  const startRemoval = useCallback((target: CustomWallpaper) => {
    startRemovalById(target.id ?? "", target.name);
  }, [startRemovalById]);

  const dismissJob = useCallback((jobId: string) => {
    removeJobLocal(jobId);
    setModalJobId(cur => (cur === jobId ? null : cur));
  }, [removeJobLocal]);

  const closeModal = useCallback(() => setModalJobId(null), []);
  const openModalForWallpaper = useCallback((wid: string) => {
    const job = latestJobByWallpaper(jobsRef.current)[wid];
    if (job) {
      setDismissed(prev => { const n = { ...prev }; delete n[job.id]; return n; });
      setModalJobId(job.id);
    }
  }, []);

  const byWall = useMemo(() => latestJobByWallpaper(jobs), [jobs]);
  const deletingIds = useMemo(
    () => Object.values(jobs).filter(j => isJobActive(j)).map(j => j.wallpaper_id),
    [jobs],
  );
  const visibleJobs = useMemo(
    () => Object.values(jobs)
      .filter(j => !dismissed[j.id])
      .sort((a, b) => a.created_at - b.created_at),
    [jobs, dismissed],
  );
  const modalJob = modalJobId ? jobs[modalJobId] ?? null : null;

  // 完成态的自动收起：弹窗打开时 1.4s 后自动关掉，底部卡片 6s 后自动消失
  useEffect(() => {
    const doneJobs = visibleJobs.filter(j => j.status === "done");
    const timersList = doneJobs.map(j => {
      const delay = modalJobId === j.id ? 1400 : 4500;
      return setTimeout(() => dismissJob(j.id), delay);
    });
    return () => timersList.forEach(t => clearTimeout(t));
  }, [visibleJobs, modalJobId, dismissJob]);

  const retryJob = useCallback((job: WallpaperDeleteJob) => {
    removeJobLocal(job.id);
    inFlightWalls.current.delete(job.wallpaper_id);
    startRemovalById(job.wallpaper_id, job.name);
  }, [removeJobLocal, startRemovalById]);

  return {
    byWall, deletingIds, modalJob, visibleJobs,
    startRemoval, dismissJob, closeModal, openModalForWallpaper, retryJob,
    openModalById: (jobId: string) => setModalJobId(jobId),
  };
}

function JobIcon({ job }: { job: WallpaperDeleteJob }) {
  if (isJobActive(job)) return <LoaderCircle className="wall-spin" size={22} aria-hidden="true" />;
  if (job.status === "done") return <CheckCircle2 size={22} aria-hidden="true" className="wall-ok-icon" />;
  return <CircleAlert size={22} aria-hidden="true" className="wall-err-icon" />;
}

export function WallpaperUninstallLayer({ ctrl }: { ctrl: ReturnType<typeof useWallpaperUninstall> }) {
  const t = useT();
  const { modalJob, visibleJobs } = ctrl;
  const dockJobs = modalJob ? visibleJobs.filter(j => j.id !== modalJob.id) : visibleJobs;

  return <>
    {modalJob && <Panel center title={jobHeadline(modalJob, t)} onClose={ctrl.closeModal}>
      <div className={`wall-job-modal is-${modalJob.status}`} role="status" aria-live="polite">
        <div className="wall-job-top">
          <JobIcon job={modalJob} />
          <strong>{modalJob.name}</strong>
          <b>{progressPercent(modalJob)}%</b>
        </div>
        <div className={`wall-progress-track${modalJob.status === "error" ? " is-error" : modalJob.status === "done" ? " is-done" : ""}`}>
          <div className="wall-progress-fill" style={{ width: `${progressPercent(modalJob)}%` }} />
        </div>
        <p className="wall-job-stage">{modalJob.error || modalJob.stage}</p>
        {isJobActive(modalJob)
          ? <>
            <div className="wall-job-actions">
              <button className="primary" onClick={ctrl.closeModal}>{t("转到后台继续（关闭窗口）")}</button>
            </div>
            <p className="muted">{t("关闭此窗口不会中断卸载，后台会继续处理。右下角底部进度卡片与壁纸缩略图上的进度条会同步更新，可随时点开查看。")}</p>
          </>
          : modalJob.status === "done"
            ? <div className="wall-job-actions"><button className="primary" onClick={() => ctrl.dismissJob(modalJob.id)}>{t("完成")}</button></div>
            : <div className="wall-job-actions">
              <button className="primary" onClick={() => ctrl.retryJob(modalJob)}>{t("重试卸载")}</button>
              <button onClick={() => ctrl.dismissJob(modalJob.id)}>{t("关闭")}</button>
            </div>}
      </div>
    </Panel>}

    {dockJobs.length > 0 && <aside className="wall-uninstall-dock" aria-label={t("壁纸卸载进度")} aria-live="polite">
      {dockJobs.map(job => <div key={job.id} className={`wall-dock-item is-${job.status}`}>
        <div className="wall-job-top">
          <JobIcon job={job} />
          <strong title={job.name}>{job.name}</strong>
          <b>{progressPercent(job)}%</b>
        </div>
        <div className={`wall-progress-track${job.status === "error" ? " is-error" : job.status === "done" ? " is-done" : ""}`}>
          <div className="wall-progress-fill" style={{ width: `${progressPercent(job)}%` }} />
        </div>
        <p className="wall-job-stage">{job.error || job.stage}</p>
        <div className="wall-dock-actions">
          {isJobActive(job) && <button onClick={() => ctrl.openModalById(job.id)}>{t("查看弹窗进度")}</button>}
          {job.status === "error" && <>
            <button onClick={() => ctrl.retryJob(job)}>{t("重试")}</button>
            <button onClick={() => ctrl.dismissJob(job.id)}>{t("关闭")}</button>
          </>}
        </div>
      </div>)}
    </aside>}
  </>;
}
