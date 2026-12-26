import { useEffect, useRef, useState } from "react";
import {
  Activity, ArrowUp, Check, ChevronRight, FileArchive, History, Library,
  MessageSquarePlus, Sparkles, Stethoscope, Wrench, X,
} from "lucide-react";
import { api, subscribeEvents } from "../api";
import { PrelaunchReportView, TaskStatusBadge } from "../components";
import type {
  AgentKernel, AgentKernels, AgentModelOption, AgentPermission, Game, Job, PrelaunchReport,
} from "../types/api";
import {
  agentMetaLine, agentPollShouldFinish, agentToolName, agentToolStatusLabel, agentTurnFailure,
  applyAgentUpdate, availableKernels, buildKernelHandoff, emptyAgentStream, kernelConnectionLabel,
  kernelSetupSteps, taskDetail, taskDisplay,
  type AgentStreamState, type KernelHandoff, type Page,
} from "./model";
import { Tasks } from "./Panels";
import { McpPanel } from "./McpPanel";
import { KernelInstallModal } from "./KernelInstallModal";
import {
  inspectPackage, intentOf, isPackage, matchNames, planSteps, prelaunchOnce, submitPlan, titleOf, workflowError,
  type InstallPlan, type PackageFile,
} from "./workflow";
import "./agent.css";

type Answer = {
  text: string;
  thought?: string;
  tools?: AgentStreamState["tools"];
  usage?: AgentStreamState["usage"];
  elapsedMs?: number;
  packages?: PackageFile[];
  games?: Game[];
  plan?: InstallPlan;
  report?: PrelaunchReport;
  job?: Job;
  tasks?: boolean;
  page?: Page;
  permissions?: AgentPermission[];
  handoffTurns?: number;
};
type Turn = { prompt: string; answer: Answer };

const suggestions = [
  { title: "从压缩包入库", prompt: "查看下载区的压缩包", icon: FileArchive },
  { title: "启动前体检", prompt: "帮我做启动前体检", icon: Stethoscope },
  { title: "查看游戏库", prompt: "我的游戏库有哪些游戏？", icon: Library },
];

async function preview(file: PackageFile): Promise<Answer> {
  const plan = await inspectPackage(file);
  return { text: `找到了《${plan.title}》。请核对位置，确认后才会写入。`, plan };
}

async function checkGame(game: Game): Promise<Answer> {
  const report = await api.prelaunch(game.path);
  return { text: `《${game.name}》的体检结果`, report };
}

async function answerLocal(text: string, previous?: Answer): Promise<Answer> {
  const intent = intentOf(text);
  // 追问只接受候选里的确切名称。未命中或重名时不猜，也不自动执行。
  const exact = (name: string) => name.normalize("NFC").toLowerCase() === text.normalize("NFC").toLowerCase();
  const packages = previous?.packages?.filter(file => exact(titleOf(file)) || exact(file.name));
  if (packages?.length === 1) return preview(packages[0]);
  const gamesToCheck = previous?.games?.filter(game => exact(game.name));
  if (gamesToCheck?.length === 1) return checkGame(gamesToCheck[0]);
  if (intent === "unsupported" && (previous?.packages || previous?.games)) {
    return { ...previous, text: "没有找到唯一匹配项，请从下面选择。" };
  }
  if (intent === "link") {
    const links = await api.detect(text);
    const total = links.pan.length + links.direct.length;
    if (!total) return { text: "未识别到可用分享链接，请检查链接格式。" };
    const unavailable = links.pan.length && !links.pan_engine_configured ? "网盘服务尚未配置。" : "";
    return { text: `识别到 ${links.direct.length} 条直链、${links.pan.length} 条网盘分享。${unavailable}尚未下载，请在获取页核对来源。`, page: "获取游戏" };
  }
  if (intent === "jobs") return { text: "这是本次服务运行期间的任务。", tasks: true };
  if (intent === "install") {
    const files = (await api.files("downloads")).files.filter(isPackage);
    if (!files.length) return { text: "下载区暂时没有可识别的压缩包。请先下载，或把包放到 downloads 目录。", page: "获取游戏" };
    const matches = matchNames(text, files, titleOf);
    if (matches.length === 1) return preview(matches[0]);
    return { text: "要添加哪个压缩包？选中后先做只读预检。", packages: matches.length ? matches : files };
  }
  if (intent === "library" || intent === "check") {
    const games = (await api.games()).games.filter(game => game.exists);
    if (!games.length) return { text: "游戏库里还没有可检查的游戏。可以先扫描游戏区。", page: "游戏库" };
    const matches = matchNames(text, games, game => game.name);
    if (intent === "check" && matches.length === 1) return checkGame(matches[0]);
    return { text: `本机已收录 ${games.length} 款。选择一款做启动前体检。`, games: matches.length ? matches : games };
  }
  return { text: "当前使用本地指令，还不能自由对话。可以让我找压缩包、查看游戏库、做启动前体检或查询任务。" };
}

// ACP 内核（issue #56）：有内核走真会话（流式+权限卡片），
// 没内核明说并降级本地指令。对话只留当前窗口，不落 localStorage。
export function useAgentSession() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [share, setShare] = useState("");
  const [busy, setBusy] = useState(false);
  const [kernels, setKernels] = useState<AgentKernels | null>(null);
  const [kernelChoice, setKernelChoice] = useState<string | null>(null);
  const [modelChoice, setModelChoice] = useState<string | null>(null);
  const [sessionModels, setSessionModels] = useState<AgentModelOption[]>([]);
  const [currentModel, setCurrentModel] = useState<string | null>(null);
  const [modelHint, setModelHint] = useState("");
  const pending = useRef(false);
  const generation = useRef(0);
  const sessionId = useRef<string | null>(null);
  const lastSeq = useRef(0);
  // 换内核时从现有 turns 整理出的交接摘要，下一轮 prompt 随 handoff 注入一次；
  // 首轮成功完成后清空，避免后续每轮重复带背景。「新对话」直接丢弃。
  const handoffRef = useRef<KernelHandoff | null>(null);
  const [handoffHint, setHandoffHint] = useState("");
  const last = turns[turns.length - 1]?.answer;

  useEffect(() => {
    let active = true;
    api.agentKernels().then(k => { if (active) setKernels(k); }).catch(() => {
      if (active) setKernels({ kernels: [], available: false, fallback: "侧车未连接，当前使用本地指令。" });
    });
    return () => { active = false; };
  }, []);

  function clear() {
    generation.current++;
    pending.current = false;
    setBusy(false);
    setTurns([]);
    setDraft("");
    setShare("");
    const sid = sessionId.current;
    sessionId.current = null;
    lastSeq.current = 0;
    setSessionModels([]);
    setCurrentModel(null);
    setModelHint("");
    handoffRef.current = null;
    setHandoffHint("");
    if (sid) void api.agentClose(sid).catch(() => undefined);
  }
  async function run(prompt: string, action: () => Promise<Answer>, source = "") {
    if (pending.current) return;
    const current = generation.current;
    pending.current = true;
    setBusy(true);
    setShare(source);
    setDraft("");
    setTurns(old => [...old.slice(-29), { prompt, answer: { text: "正在核对工作区…" } }]);
    const startedAt = Date.now();
    let answer: Answer;
    try { answer = await action(); }
    catch (error) { answer = { text: workflowError(error), page: "解压" }; }
    if (generation.current !== current) return;
    pending.current = false;
    setBusy(false);
    answer = { ...answer, elapsedMs: answer.elapsedMs ?? Date.now() - startedAt };
    setTurns(old => [...old.slice(0, -1), { prompt, answer }]);
  }

  // ACP 一轮：建会话（复用）→ 发 prompt → SSE 流式拼文本/收权限卡片，
  // turn_done/turn_failed 收尾；SSE 断了靠轮询 session 事件补齐。
  async function runAcp(text: string): Promise<Answer> {
    const activeHandoff = handoffRef.current;
    if (!sessionId.current) {
      const created = await api.agentSessionCreate(kernelChoice ?? undefined, modelChoice ?? undefined);
      sessionId.current = created.session.id;
      lastSeq.current = created.session.seq;
      setSessionModels(created.session.models ?? []);
      setCurrentModel(created.session.model_id ?? null);
    }
    const sid = sessionId.current;
    const wallStart = Date.now();
    let stream: AgentStreamState = emptyAgentStream();
    let permissions: AgentPermission[] = [];
    let failure: string | null = null;
    let promptAcknowledged = false;
    let startedAt: number | null = null;
    let finishedAt: number | null = null;
    const currentText = () =>
      stream.text
        ? (failure ? `${stream.text}\n\n${failure}` : stream.text)
        : (failure ?? "Agent 正在工作…");
    const applyEvent = (kind: string, data: Record<string, unknown>, ts?: number) => {
      if (kind === "user" && typeof ts === "number") startedAt = ts;
      if ((kind === "turn_done" || kind === "turn_failed") && typeof ts === "number") finishedAt = ts;
      if (kind === "update") {
        const update = data.update;
        if (update && typeof update === "object") {
          stream = applyAgentUpdate(stream, update as Record<string, unknown>);
        }
      } else if (kind === "permission_request") {
        permissions = [...permissions, data as unknown as AgentPermission];
      } else if (kind === "permission_resolved") {
        permissions = permissions.filter(p => p.request_id !== data.request_id);
      } else if (kind === "model_changed" && typeof data.model_id === "string") {
        setCurrentModel(data.model_id);
      }
      const failMsg = agentTurnFailure(kind, data);
      if (failMsg) failure = failMsg;
      setTurns(old => [...old.slice(0, -1), {
        ...old[old.length - 1],
        answer: {
          text: currentText(),
          thought: stream.thought || undefined,
          tools: stream.tools,
          usage: stream.usage,
          permissions,
          handoffTurns: activeHandoff && !failure ? activeHandoff.turns : undefined,
        },
      }]);
    };
    let cancelWatch = () => {};
    const finished = new Promise<void>((resolve) => {
      let timer: ReturnType<typeof setInterval> | undefined;
      let stop = () => {};
      const finish = () => {
        if (timer) clearInterval(timer);
        stop();
        resolve();
      };
      cancelWatch = () => {
        if (timer) clearInterval(timer);
        stop();
      };
      stop = subscribeEvents(evt => {
        if (evt.kind !== "agent" || evt.data.session_id !== sid) return;
        if (evt.data.seq <= lastSeq.current) return;
        lastSeq.current = evt.data.seq;
        applyEvent(evt.data.event_kind, evt.data.data, evt.data.ts);
        if (evt.data.event_kind === "turn_done" || evt.data.event_kind === "turn_failed") {
          finish();
        }
      }, () => undefined);
      // 兜底轮询：SSE 不通时按 seq 补事件；须等 prompt 已下发且离开 running/starting 再收尾
      timer = setInterval(() => {
        void api.agentSession(sid, lastSeq.current).then(({ session }) => {
          if (session.models) setSessionModels(session.models);
          if (session.model_id) setCurrentModel(session.model_id);
          for (const e of session.events) {
            if (e.seq > lastSeq.current) { lastSeq.current = e.seq; applyEvent(e.kind, e.data, e.ts); }
          }
          permissions = session.pending_permissions;
          if (!failure && session.status === "failed" && session.error) failure = session.error;
          if (agentPollShouldFinish(session.status, promptAcknowledged)) finish();
        }).catch(() => undefined);
      }, 1500);
    });
    try {
      await api.agentPrompt(sid, text, activeHandoff?.text);
      promptAcknowledged = true;
    } catch (err) {
      cancelWatch();
      throw err;
    }
    await finished;
    if (!failure && activeHandoff && handoffRef.current === activeHandoff) {
      // 首轮交接完成后背景已进入新会话上下文，后续轮次不再重复携带；失败则保留供重试。
      handoffRef.current = null;
      setHandoffHint("");
    }
    const elapsedMs = startedAt != null && finishedAt != null && finishedAt >= startedAt
      ? Math.round((finishedAt - startedAt) * 1000)
      : Date.now() - wallStart;
    return {
      text: stream.text ? (failure ? `${stream.text}\n\n${failure}` : stream.text) : (failure ?? "Agent 已完成，但没有返回文本。"),
      thought: stream.thought || undefined,
      tools: stream.tools,
      usage: stream.usage,
      permissions,
      handoffTurns: activeHandoff && !failure ? activeHandoff.turns : undefined,
      elapsedMs,
    };
  }

  function send(value: string) {
    const text = value.trim();
    if (!text || pending.current) return;
    const safe = /https?:|密码|提取码|密钥|token|password|secret|[a-z]+:\/\//i.test(text) ? "已隐藏输入内容" : text;
    if (kernels?.available) {
      void run(safe, () => runAcp(text));
    } else {
      void run(safe, () => answerLocal(text, last), intentOf(text) === "link" ? text : "");
    }
  }
  function cancel() {
    const sid = sessionId.current;
    if (sid && busy) { void api.agentCancel(sid).catch(() => undefined); return; }
    setTurns(old => [...old.slice(0, -1), { ...old[old.length - 1], answer: { text: "已取消计划，没有提交入库任务。" } }]);
  }
  function resolvePermission(requestId: string, optionId: string | null) {
    const sid = sessionId.current;
    if (!sid) return;
    void api.agentPermission(sid, requestId, optionId).catch(() => undefined);
    setTurns(old => [...old.slice(0, -1), {
      ...old[old.length - 1],
      answer: {
        ...old[old.length - 1].answer,
        permissions: (old[old.length - 1].answer.permissions ?? [])
          .filter(p => p.request_id !== requestId),
      },
    }]);
  }
  function confirm(plan: InstallPlan) {
    if (plan !== last?.plan) return;
    void run(`确认入库 · ${plan.title}`, async () => {
      const job = await submitPlan(plan);
      return { text: `《${plan.title}》的入库任务`, job };
    });
  }
  // 换内核：关掉当前 ACP 会话，下一条消息用新内核建会话并注入 handoff 继承上下文；
  // 历史气泡保留。「新对话」（clear）才会清空交接。
  function chooseKernel(id: string, kernelsOverride?: AgentKernels) {
    const list = kernelsOverride ?? kernels;
    const targetKernel = availableKernels(list).find(k => k.id === id);
    if (busy || !targetKernel || id === (kernelChoice ?? availableKernels(list)[0]?.id)) return;
    if (turns.length) {
      const h = buildKernelHandoff(turns);
      handoffRef.current = h.text ? h : null;
      setHandoffHint(
        h.text
          ? `换内核交接已就绪：下条消息携带 ${h.turns} 轮上下文（${h.chars} 字）给新内核`
          : "暂无可交接的已完成对话，新内核将从空白上下文开始",
      );
    }
    const sid = sessionId.current;
    sessionId.current = null;
    lastSeq.current = 0;
    setModelChoice(null);
    setSessionModels([]);
    setCurrentModel(null);
    setModelHint("");
    if (sid) void api.agentClose(sid).catch(() => undefined);
    setKernelChoice(id);
  }
  // 换模型：有会话立刻下发 session/set_model，无会话则记住选择在建会话时带上。
  function chooseModel(id: string) {
    if (busy || !id) return;
    setModelChoice(id);
    setCurrentModel(id);
    setModelHint("");
    const sid = sessionId.current;
    if (!sid) return;
    void api.agentSessionModel(sid, id).then(({ session: s }) => {
      setSessionModels(s.models ?? []);
      setCurrentModel(s.model_id ?? id);
    }).catch((err: unknown) => {
      setModelHint(workflowError(err));
    });
  }
  async function refreshKernels(): Promise<AgentKernels> {
    const fresh = await api.agentKernels();
    setKernels(fresh);
    return fresh;
  }
  return { draft, setDraft, share, setShare, turns, busy, clear, send, confirm, cancel,
    kernels, kernelChoice, chooseKernel, resolvePermission, refreshKernels,
    sessionModels, currentModel, modelHint, chooseModel, handoffHint,
    choosePackage: (file: PackageFile) => void run(file.name, () => preview(file)),
    chooseGame: (game: Game) => void run(`体检 · ${game.name}`, () => checkGame(game)),
  };
}

type Session = ReturnType<typeof useAgentSession>;

function JobOutcome({ receipt, job }: { receipt: Job; job: Job }) {
  const path = (job.result?.deployed as { path?: unknown } | null)?.path;
  const target = job.status === "done" && typeof path === "string" && path.startsWith("games/") ? path : null;
  const [report, setReport] = useState<PrelaunchReport | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!target) return;
    let active = true;
    prelaunchOnce(receipt, target).then(result => { if (active) setReport(result); })
      .catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [receipt, target]);
  return <div className="agent-outcome">
    <TaskStatusBadge {...taskDisplay(job)} /> {taskDetail(job)}
    {job.status === "running" && <progress aria-label="入库进度" max={1} value={job.progress ?? undefined} />}
    {target && (report ? <details><summary>启动前体检 · {report.summary}</summary><PrelaunchReportView report={report} /></details>
      : <p>{failed ? "已入库，体检未完成。可以从游戏详情重新检查。" : "正在做启动前体检…"}</p>)}
  </div>;
}

function Reply({ answer, current, session, jobs, onJob, navigate }: {
  answer: Answer; current: boolean; session: Session; jobs: Job[]; onJob: (job: Job) => void;
  navigate?: (page: Page) => void;
}) {
  const { plan, job, page } = answer;
  return <div className="agent-reply">
    <span className="agent-sigil"><Sparkles size={17} /></span>
    <div>
      <strong>GGA</strong>
      {answer.thought && <details className="agent-thought">
        <summary>思考过程</summary><p>{answer.thought}</p>
      </details>}
      {answer.tools && answer.tools.length > 0 && <ul className="agent-tools" aria-label="工具调用">
        {answer.tools.map(tool => <li key={tool.id} data-status={tool.status}>
          <Wrench size={13} /><span>{agentToolName(tool.title)}</span>
          <span className="muted">{agentToolStatusLabel(tool.status)}</span>
        </li>)}
      </ul>}
      <p>{answer.text}</p>
      {answer.handoffTurns ? <p className="muted agent-usage" aria-label="上下文交接">已继承上一内核上下文（交接 {answer.handoffTurns} 轮对话）</p> : null}
      {agentMetaLine(answer.elapsedMs, answer.usage) && <p className="muted agent-usage">{agentMetaLine(answer.elapsedMs, answer.usage)}</p>}
      {current && (answer.packages || answer.games) && <div className="agent-options">
        {answer.packages?.map(file => <button key={file.path} onClick={() => session.choosePackage(file)}><FileArchive size={16} />{file.path}<ChevronRight size={15} /></button>)}
        {answer.games?.map(game => <button key={game.path} onClick={() => session.chooseGame(game)}><Stethoscope size={16} />{game.name}<ChevronRight size={15} /></button>)}
      </div>}
      {current && page && navigate && <button onClick={() => navigate(page)}>前往{page}<ChevronRight size={15} /></button>}
      {answer.permissions?.map(perm => <div className="agent-plan" key={perm.request_id}>
        <strong>Agent 请求确认</strong>
        <p>{perm.tool_call.title ?? "执行一个操作"}</p>
        <div className="choices">
          {perm.options.map(opt => <button key={opt.optionId}
            className={opt.kind?.startsWith("allow") ? "primary" : undefined}
            onClick={() => session.resolvePermission(
              perm.request_id, opt.kind?.startsWith("reject") ? null : opt.optionId)}>
            {opt.name ?? opt.optionId}</button>)}
        </div>
      </div>)}
      {plan && <div className="agent-plan">
        <strong>入库计划</strong>
        <ol>{planSteps(plan).map(step => <li key={step}>{step}</li>)}</ol>
        {current && <div className="choices"><button className="primary" onClick={() => session.confirm(plan)}><Check size={16} />确认入库</button>
          <button onClick={session.cancel}>取消计划</button></div>}
      </div>}
      {answer.report && <PrelaunchReportView report={answer.report} />}
      {job && <JobOutcome key={job.id} receipt={job} job={jobs.find(item => item.id === job.id) ?? job} />}
      {current && answer.tasks && <Tasks jobs={jobs} privacy={false} onChange={onJob} />}
    </div>
  </div>;
}

export function AgentWorkspace({ session, jobs, onJob, navigate, visible, privacy = false }: {
  session: Session; jobs: Job[]; onJob: (job: Job) => void;
  navigate?: (page: Page) => void; visible: boolean; privacy?: boolean;
}) {
  const { turns, draft, setDraft, busy, send, clear } = session;
  const input = useRef<HTMLTextAreaElement>(null);
  const thread = useRef<HTMLDivElement>(null);
  const [showTasks, setShowTasks] = useState(false);
  const [showMcp, setShowMcp] = useState(false);
  const [installTarget, setInstallTarget] = useState<AgentKernel | null>(null);
  const empty = !turns.length;
  const active = jobs.filter(j => j.status === "queued" || j.status === "running").length;
  const avail = availableKernels(session.kernels);
  const activeKernel = avail.find(k => k.id === session.kernelChoice) ?? avail[0];
  useEffect(() => {
    if (!visible || showTasks || !thread.current) return;
    const messages = thread.current;
    // 滚到底：长回复的末尾有用时与 Token 用量，停在回复顶部会把它们截掉
    messages.scrollTop = messages.scrollHeight;
  }, [visible, showTasks, turns]);
  return <section className="agent-space" aria-label="Agent 工作区" hidden={!visible}>
    <div className="agent-toolbar">
      <h1><Sparkles size={19} />GGA Agent</h1>
      <button title="新对话" aria-label="新对话" disabled={busy} onClick={() => { clear(); setShowTasks(false); input.current?.focus(); }}><MessageSquarePlus size={17} /></button>
      <button title="后台任务" aria-label="后台任务" aria-pressed={showTasks} onClick={() => setShowTasks(v => !v)}>
        {showTasks ? <X size={17} /> : <History size={17} />}{active > 0 && active}
      </button>
      <button title="内置 MCP" aria-label="内置 MCP" aria-pressed={showMcp} onClick={() => setShowMcp(v => !v)}>MCP</button>
    </div>
    <div className={`agent-body ${empty ? "agent-start" : ""}`} hidden={showTasks}>
      {empty ? <div className="agent-welcome">
        <div className="eyebrow"><span /> GG-AGENT　/　WORKSPACE</div>
        <h2>今天想玩什么？</h2>
        <p>告诉我游戏名，或粘贴分享链接。写入前会先请你核对。</p>
      </div> : <div className="agent-thread" ref={thread} role="log" aria-label="当前对话">
        {turns.map((turn, i) => <article key={i}>
          <p className="agent-prompt">{turn.prompt}</p>
          <Reply answer={turn.answer} session={session} current={i === turns.length - 1 && !busy} jobs={jobs} onJob={onJob} navigate={navigate} />
        </article>)}
      </div>}
      <div className="agent-entry">
        {session.kernels && !session.kernels.available && <div className="agent-kernel-help" role="note" aria-label="接入 Agent 内核">
          <p><strong>还没接入 AI 模型</strong>：现在只能用这些固定指令——找压缩包、查看游戏库、做启动前体检、查询任务。装任意一个内核后就能自由对话：在下面的内核下拉里选一个，标「未安装」的会弹出安装引导（能自动安装的直接装，要登录的按提示操作）；也可以照下面的命令自己装：</p>
          <ul>{kernelSetupSteps(session.kernels).map(s => (
            <li key={s.id}><strong>{s.title}</strong>：{s.line}</li>
          ))}</ul>
          <p className="muted">自己装的：装好后点「新对话」或刷新页面；也可用环境变量 GG_AGENT_ACP_CMD 指定其他 ACP 命令。</p>
        </div>}
        <form className="agent-composer" onSubmit={e => { e.preventDefault(); send(draft); }}>
          <textarea ref={input} rows={2} aria-label="给 Agent 的指令" placeholder="例如：把海风来信装进游戏库" maxLength={4096}
            value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={e => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(draft); }
            }} />
          <div><span title={session.kernels?.available
            ? `当前内核：${activeKernel?.title}，工具经 MCP 调用，破坏性操作需你确认`
            : session.kernels?.fallback ?? "正在检测 Agent 内核…"}>
            <Activity size={15} />{kernelConnectionLabel(session.kernels, session.kernelChoice)}</span>
            {(session.kernels?.kernels.length ?? 0) > 0 && <select aria-label="选择 Agent 内核"
              title="切换 ACP 内核：保留当前聊天并交接上下文到新内核；未安装的内核点击后弹出安装引导"
              disabled={busy} value={activeKernel?.id ?? ""}
              onChange={e => {
                const id = e.target.value;
                const picked = session.kernels?.kernels.find(k => k.id === id);
                if (picked && !picked.available) { setInstallTarget(picked); return; }
                session.chooseKernel(id);
              }}>
              {!activeKernel && <option value="" disabled>未连接模型</option>}
              {(session.kernels?.kernels ?? []).map(k => (
                <option key={k.id} value={k.id}
                  title={k.available ? `切换到 ${k.title}` : k.install_hint}>
                  {k.title}{k.available ? "" : "（未安装）"}
                </option>
              ))}
            </select>}
            {session.sessionModels.length > 0 && <select aria-label="选择模型" title={session.modelHint || "切换当前会话使用的模型"}
              disabled={busy} value={session.currentModel ?? ""} onChange={e => session.chooseModel(e.target.value)}>
              {session.sessionModels.map(m => (
                <option key={m.id} value={m.id} title={m.description ?? undefined}>
                  {m.name}{m.description ? ` · ${m.description}` : ""}
                </option>
              ))}
            </select>}
            <button className="primary" aria-label="发送指令" type="submit" disabled={!draft.trim() || busy}><ArrowUp size={19} /></button>
          </div>
        </form>
        {session.handoffHint && <p className="muted agent-usage" role="status">{session.handoffHint}</p>}
        {empty && <div className="agent-suggestions">{suggestions.map(({ title, prompt, icon: Icon }) =>
          <button key={title} onClick={() => send(prompt)}><Icon size={16} />{title}</button>)}</div>}
        <div className="agent-foot">对话仅在当前窗口保留 · 后台任务可跨窗口查看</div>
      </div>
    </div>
    {showTasks && <div className="agent-thread"><h2>后台任务</h2><Tasks jobs={jobs} privacy={privacy} onChange={onJob} /></div>}
    {showMcp && <div className="agent-thread"><McpPanel /></div>}
    {installTarget && <KernelInstallModal
      kernel={installTarget}
      onClose={() => setInstallTarget(null)}
      onConnected={async id => { const fresh = await session.refreshKernels(); session.chooseKernel(id, fresh); }}
    />}
  </section>;
}
