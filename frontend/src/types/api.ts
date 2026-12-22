/** 桌面 IPC、侧车 JSON 与 SSE 线协议。时间为 Unix 秒，体积为字节。 */
export interface SidecarInfo {
  base_url: string;
  token: string;
}

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export type ApiErrorResponse = { error: ApiErrorBody };
export type Zone = "downloads" | "extracted" | "games" | "backups";

type Capability = { configured: boolean; detail: string };

export interface SidecarStatus {
  version: string;
  platform: string;
  workspace: string;
  zones: Zone[];
  capabilities: {
    extract_backends: Record<string, boolean>;
    pan_engine: Capability;
    luna_translator: Capability;
    localization_search: Capability;
  };
  user_notice: string;
}

export interface WorkspaceFile {
  path: string | null;
  name: string;
  size: number;
  mtime: number;
}

type GameEntry = {
  name: string;
  path: string;
  size_bytes: number;
  save_path: string | null;
};

/** 游戏资料（issue #58）：只存本机库，null 表示没填。 */
export interface GameMeta {
  maker: string | null;
  title: string | null;
  release_date: string | null;
  tags: string[];
  memo: string | null;
}

/** 封面三档：用户手选 > 游戏目录识别 > 占位信号（前端生成占位图）。
 * data_url 只在单款 meta 接口里有，列表里为 null（不撑爆响应）。 */
export interface GameCover {
  source: "user" | "directory" | "placeholder";
  path: string | null;
  data_url: string | null;
  format: string | null;
  width: number | null;
  height: number | null;
  aspect_ratio: number | null;
  size_bytes: number | null;
}

export interface GameMetaResult {
  name: string;
  path: string;
  exists: boolean;
  meta: GameMeta;
  cover: GameCover;
}

/** PATCH 部分更新：只给要改的字段，null/"" 清除。手选封面二选一：
 * cover_path 是四区相对路径，cover_data_url 是缩小后的图片 data URL。 */
export type GameMetaPatch = Partial<GameMeta> & {
  cover_path?: string | null;
  cover_data_url?: string | null;
};

export type Game = GameEntry & GameMeta & {
  version: string | null;
  exists: boolean;
  cover: GameCover;
};
export type ScannedGame = GameEntry & { executables: string[] };

export interface StorageReport {
  // 隔离区计入总量，但不能作为 /api/files 的 zone。
  zones: Record<Zone | ".quarantine", number>;
  total_bytes: number;
  games: { name: string; size_bytes: number; mtime: number }[];
  ts: number;
}

export type JunkCandidate = { path: string; size: number; reason: string };
export type DeployResult = { path: string | null; operation_id: string };

export interface DownloadTask {
  id: string;
  provider: string;
  source: string;
  dest: string;
  status: "queued" | "downloading" | "done" | "failed";
  detail: string;
  created_at: number;
}

type DownloadInfo = { pan_engine_configured: boolean; user_notice: string };
export type DetectedLinks = DownloadInfo & {
  pan: { url: string; pwd: string }[];
  direct: string[];
};

export type DownloadResult =
  | { route: "direct"; task_id: string; path: string | null; size: number }
  | {
      route: "pan-engine";
      state: "submitted"; // 侧车只完成了提交，文件尚未确认落地。
      engine_task: string;
      provider: string;
      detail: string;
    };

export interface ArchiveEntry {
  name: string;
  size: number;
  is_dir: boolean;
  is_link: boolean;
  encrypted: boolean;
}

export interface ExtractPlan {
  archive: string | null;
  dest: string;
  dest_exists: boolean;
  volumes: {
    base: string;
    present: number[];
    missing: number[];
    kind: string;
    suspect_truncated: boolean;
  } | null;
  volume_repair?: VolumeRepair | null;
  password_supplied: boolean;
  format: string;
  backend: string | null;
  entries: ArchiveEntry[];
  total_bytes: number;
  encrypted: boolean;
  needs_password: boolean;
  password_rejected: boolean;
  degraded: string | null;
  safety_error: string | null;
  diagnosis?: { code: string } | null;
}

export interface VolumeRename {
  from: string;
  to: string;
  volume: number;
  reasons: string[];
}

export interface VolumeRepair {
  kind: string;
  base: string;
  renames: VolumeRename[];
  missing: number[];
  present: number[];
  conflicts: { volume: number; keep: string | null; duplicates?: string[] }[];
  incomplete: string[];
  complete_after_repair: boolean;
}

export type VolumeVerifyRowStatus =
  | "ok"
  | "mismatch"
  | "missing"
  | "ambiguous"
  | "symlink_refused"
  | "not_a_file"
  | "unreadable";

export interface VolumeVerifyEntry {
  name: string | null;
  local_name: string | null;
  volume: number | null;
  algorithm: string;
  expected: string;
  actual: string | null;
  status: VolumeVerifyRowStatus;
  size: number | null;
  note: string | null;
  line: number;
}

export type VolumeVerifyReport = {
  archive: string;
  status: "no_checklist" | "ok" | "problems";
  entries: VolumeVerifyEntry[];
  ok: string[];
  bad_volumes: string[];
  missing: string[];
  extra: { name: string; volume: number | null; size: number | null; symlink: boolean }[];
  ambiguous: { name: string | null; algorithm: string; expected: string; line: number }[];
  unparsed_lines: { line: number; text: string }[];
  issues: string[];
  diagnosis: {
    code: string;
    message: string;
    suggestion: string;
    detail: string;
    recoverable: boolean;
    bad_volumes: string[];
    missing: string[];
    extra: string[];
  };
};

export type VolumeVerifyJob = Job<VolumeVerifyReport> & { kind: "volume-verify" };

export type ExtractResult = {
  archive: string | null;
  dest: string | null;
  files: string[];
  layers: number;
  reports: string[];
  operation_id: string;
  deployed: DeployResult | null;
};

export interface PatchAnnotation {
  patch_type: "human" | "ai_polished" | "machine" | "unknown";
  patch_type_label: string;
  is_ai: boolean;
  editions: ("steam" | "download" | "package")[];
  edition_labels: string[];
  source: "declared" | "inferred" | "manual" | "unknown";
  confidence: number;
  evidence: string;
}

export interface PatchResource {
  name: string;
  urls: string[];
  pwd: string;
  version: string;
  verified: boolean;
  downloads: number;
  source: string;
  annotation: PatchAnnotation;
}

export interface VndbRelease {
  id: string;
  title: string;
  alttitle: string;
  released: string;
  platforms: string[];
  languages: string[];
  producers: string[];
  minage: number | null;
  edition_kind: "steam" | "download" | "package" | "unknown";
  edition_label: string;
  edition_source: "inferred" | "unknown";
  edition_confidence: number;
  vndb_url: string;
}

export interface VndbMatch {
  status: "matched" | "ambiguous" | "not_found" | "degraded" | "rate_limited";
  query: string;
  vn: { id: string; title: string; alttitle: string; confidence: number; vndb_url: string } | null;
  candidates: { id: string; title: string; alttitle: string; confidence: number }[];
  releases: VndbRelease[];
  source: string;
  detail: string;
  retry_after: number | null;
  attribution: string;
}

export interface ParsedShare {
  urls: string[];
  pwd: string;
  resources: PatchResource[];
  detail: string;
}

export type GameEngine = "unity" | "renpy" | "rpgmaker" | "kirikiri" | "unknown";
export interface EnginePreview {
  game: string | null;
  engine: GameEngine;
  luna_config_preview: {
    engine: GameEngine;
    hook: { mode: "embed" | "hook"; special_code: string };
    fanyi_uid: string;
    fanyi_entry: Record<string, unknown>;
    translatorsetting_entry: { args: Record<string, unknown> };
    translate: { backend: string; host: string; model: string; source_lang: string; target_lang: string };
    launch: { start_game: boolean; attach_first: boolean };
  };
  launch_available: false;
  detail: string;
}

export interface CleanupPlan {
  plan_id: string;
  items: { path: string | null; size: number; zone: "downloads" | "extracted" }[];
  total_bytes: number;
  detail: string;
}

export interface UninstallPlan {
  plan_id: string;
  game: string;
  path: string | null;
  size_bytes: number;
  file_count: number;
  saves_kept: string[];
  blocked_by_saves: string[];
  detail: string;
}

export type ConfirmRequest = { plan_id: string; confirmed: true };
export type PlanConfirmation = { plan_id: string; confirmation_token: string };
export type CleanupResult = { quarantined: string[]; restorable: true };
export type UninstallResult = {
  game: string;
  quarantined_to: string;
  restorable: true;
  files: number;
  size_bytes: number;
};

/** 密码条目的元数据。没有明文、没有长度——后端列表根本不解密。 */
export interface PasswordEntry {
  id: number;
  site_pattern: string;
  source: string;
  note: string;
  created_at: string;
}
export interface VaultState {
  entries: PasswordEntry[];
  backend: { name: string | null; available: boolean; detail: string };
  builtin: { patterns: number; entries: number; path: string; error: string | null; detail: string };
}

export type Severity = "ok" | "info" | "warning" | "error";
/** 启动前体检，只读。`verified=false` 的条目这台机器上查不了，只能提示。 */
export interface PrelaunchReport {
  game: string;
  game_dir: string;
  checked_path: string;
  path_basis: "actual" | "target";
  engine: string;
  main_exe: string | null;
  bits: number | null;
  arch: string | null;
  overall: Severity;
  summary: string;
  counts: Record<Severity, number>;
  blockers: string[];
  checks: {
    id: string;
    title: string;
    severity: Severity;
    message: string;
    suggestion: string;
    evidence: Record<string, unknown>;
    verified: boolean;
  }[];
  manual_checks: { title: string; detail: string }[];
  read_only: true;
}

export type Job<Result extends Record<string, unknown> = Record<string, unknown>> = {
  id: string;
  kind: string;
  label: string;
  status: "queued" | "running" | "done" | "failed";
  progress: number | null;
  message: string;
  result: Result | null;
  error: { code: string; message: string } | null;
  created_at: number;
  updated_at: number;
  task_id?: string; // 仅直链提交响应顶层附带，不保证出现在快照中。
};

export type DownloadJob = Job<DownloadResult> & { kind: "download" };
export type ExtractJob = Job<ExtractResult> & { kind: "extract" };

type ExtractProgress = { job_id: string; archive: string; depth: number } & (
  | { stage: "extracting" }
  | { stage: "layer_done"; files: number; backend: string; format: string }
);

/** ACP Agent 内核（issue #56）：可插拔 codex/claude/gemini，无内核降级本地指令。 */
export type AgentKernel = {
  id: string;
  title: string;
  command: string[];
  available: boolean;
  path: string | null;
  install_hint: string;
};
export type AgentKernels = {
  kernels: AgentKernel[];
  available: boolean;
  fallback: string | null;
};
export type AgentPermission = {
  request_id: string;
  session_id: string;
  tool_call: { title?: string; [key: string]: unknown };
  options: { optionId: string; name?: string; kind?: string }[];
};
export type AgentSessionEvent = {
  seq: number;
  kind: string;
  data: Record<string, unknown>;
  ts: number;
};
export type AgentSession = {
  id: string;
  kernel_id: string;
  kernel_title: string;
  status: "starting" | "idle" | "running" | "failed" | "closed";
  error: string | null;
  seq: number;
  events: AgentSessionEvent[];
  pending_permissions: AgentPermission[];
};
export type AgentStreamData = {
  session_id: string;
  seq: number;
  event_kind: string;
  data: Record<string, unknown>;
};

/** GET /events 的 data 帧；注释与心跳不属于事件。 */
export type SidecarEvent = { ts: number } & (
  | { kind: "agent"; data: AgentStreamData }
  | { kind: "job"; data: Job }
  | { kind: "extract"; data: ExtractProgress }
  | { kind: "pan"; data: Record<string, unknown> }
  | { kind: "library"; data: { stage: "deployed"; game: string } }
  | {
      kind: "cleanup";
      data: { stage: "started"; plan_id: string } | { stage: "done"; quarantined: number };
    }
  | { kind: "uninstall"; data: { stage: "started" | "done"; game: string } }
);

type Endpoint<Request, Response> = { request: Request; response: Response };
type ArchiveInput = { archive: string; password?: string };
type DownloadInput = ({ text: string } | { url: string }) & { expected_sha256?: string };
type ShareInput = {
  text?: string;
  title?: string;
  game_version?: string;
  items?: (Partial<PatchResource> & { text?: string })[];
};

/** 键与客户端方法同名。GET 取路径/查询参数，POST 取 JSON 对象；void 表示无需参数。 */
export interface ApiEndpoints {
  health: Endpoint<void, { ok: true; version: string }>;
  version: Endpoint<void, { version: string }>;
  status: Endpoint<void, SidecarStatus>;
  files: Endpoint<{ zone?: Zone }, { files: WorkspaceFile[] }>;
  games: Endpoint<void, { games: Game[] }>;
  scan: Endpoint<void, { games: ScannedGame[] }>;
  gameMeta: Endpoint<{ name: string }, GameMetaResult>;
  updateGameMeta: Endpoint<{ name: string; patch: GameMetaPatch }, GameMetaResult>;
  storage: Endpoint<void, StorageReport>;
  junk: Endpoint<void, { junk: JunkCandidate[] }>;
  deploy: Endpoint<{ extracted: string; game_name: string }, DeployResult>;
  prelaunch: Endpoint<{ game: string; target_path?: string }, PrelaunchReport>;
  extractPlan: Endpoint<ArchiveInput, ExtractPlan>;
  extractJob: Endpoint<ArchiveInput & { deploy_as?: string }, { job: ExtractJob }>;
  repairVolumes: Endpoint<
    { archive: string; renames: { from: string; to: string }[] },
    {
      renamed: { from: string; to: string }[];
      volume_repair: VolumeRepair | null;
      plan: ExtractPlan;
    }
  >;
  verifyVolumes: Endpoint<
    { archive: string; checklist?: string | null },
    { job: VolumeVerifyJob }
  >;
  jobs: Endpoint<void, { jobs: Job[] }>;
  job: Endpoint<{ id: string }, { job: Job }>;
  detect: Endpoint<{ text: string }, DetectedLinks>;
  download: Endpoint<DownloadInput, { job: DownloadJob }>;
  downloads: Endpoint<void, DownloadInfo & { tasks: DownloadTask[] }>;
  qrStart: Endpoint<{ provider: string }, { id: string; image: string; hint: string }>;
  qrStatus: Endpoint<void, { pending: Array<Record<string, unknown>> }>;
  cleanupPlan: Endpoint<{ paths?: string[] }, CleanupPlan>;
  cleanupConfirm: Endpoint<ConfirmRequest, PlanConfirmation>;
  cleanupExecute: Endpoint<PlanConfirmation, CleanupResult>;
  uninstallPlan: Endpoint<{ game: string }, UninstallPlan>;
  uninstallConfirm: Endpoint<ConfirmRequest, PlanConfirmation>;
  uninstallExecute: Endpoint<PlanConfirmation, UninstallResult>;
  parseShare: Endpoint<ShareInput, ParsedShare>;
  engine: Endpoint<{ game: string }, EnginePreview>;
  search: Endpoint<Record<string, unknown>, never>; // POST /api/translate/search 固定返回 501。
  // 密码库：列表不解密，明文只从 reveal 出，且只走 POST 请求体。
  passwords: Endpoint<void, VaultState>;
  addPassword: Endpoint<{ site_pattern: string; password: string; note?: string }, { entry: PasswordEntry }>;
  revealPassword: Endpoint<{ id: number }, { id: number; password: string }>;
  deletePassword: Endpoint<{ id: number }, { deleted: number; keyring_cleared: boolean; detail: string }>;
  checkPasswords: Endpoint<void, { total: number; readable: number; unreadable_ids: number[] }>;
  agentKernels: Endpoint<void, AgentKernels>;
  agentSessionCreate: Endpoint<{ kernel_id?: string }, { session: AgentSession }>;
  agentSession: Endpoint<{ id: string; after_seq?: number }, { session: AgentSession }>;
  agentPrompt: Endpoint<{ id: string; text: string }, { session: AgentSession }>;
  agentPermission: Endpoint<
    { id: string; request_id: string; option_id: string | null },
    { session: AgentSession }
  >;
  agentCancel: Endpoint<{ id: string }, { session: AgentSession }>;
  agentClose: Endpoint<{ id: string }, { session: AgentSession }>;
}

export type ApiRequest<K extends keyof ApiEndpoints> = ApiEndpoints[K]["request"];
export type ApiResponse<K extends keyof ApiEndpoints> = ApiEndpoints[K]["response"];
