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
    pwd_library: PwdLibraryStatus;
  };
  user_notice: string;
}

/** 工作区路径提示（issue #60）：非 ASCII 等警告由后端给，前端只展示。 */
export interface PathWarning {
  id: string; title: string; severity: string; message: string; suggestion: string;
  evidence: { segments: string[] };
}

export interface RecentWorkspace {
  path: string;
  name: string;
  last_opened_at: number | null;
  exists: boolean;
  is_current: boolean;
  warnings: PathWarning[];
}

export interface WorkspacesInfo {
  current: string;
  zones: Zone[];
  recent: RecentWorkspace[];
  config_path: string | null;
  persisted: boolean;
  config_error: string | null;
  source: string;
  warnings: PathWarning[];
}

export interface WorkspaceOpenResult extends WorkspacesInfo {
  previous: string;
  switched: boolean;
  invalidated_plans: { cleanup: number; uninstall: number };
  detail: string;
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
  // 时长记账（issue #184）：playtime_sessions 的累计秒；旧侧车无此字段
  playtime_seconds?: number;
  cover: GameCover;
};
export type ScannedGame = GameEntry & { executables: string[] };

export interface StorageReport {
  // 隔离区计入总量，但不能作为 /api/files 的 zone。
  workspace: string;
  zones: Record<Zone | ".quarantine", number>;
  // 各区实际路径（#148：文件存在哪要看得见），与 zones 同键。
  zone_paths: Record<Zone | ".quarantine", string>;
  disk: { total_bytes: number; free_bytes: number } | null;
  total_bytes: number;
  games: { name: string; size_bytes: number; mtime: number }[];
  ts: number;
}

export interface WorkspaceCheck {
  path: string;
  exists: boolean;
  is_dir: boolean;
  is_current: boolean;
  disk: { total_bytes: number; free_bytes: number } | null;
  current_workspace_bytes: number;
  enough_for_current: boolean;
  will_move_existing_files: boolean;
  warnings: PathWarning[];
  detail: string;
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

/** 解压成功后关于「这次用的密码分不分享」的回执（里面没有密码）。 */
export type PasswordShare = {
  /** typed：用户手输的；public：分享文案、压缩包注释、说明文件里公开写的。 */
  kind: "typed" | "public";
  /** 已经分享到社区密码库。 */
  shared: boolean;
  /** 是自动分享的，不是用户点的。 */
  auto: boolean;
  /** 还能手动分享 / 存进本机密码库（侧车留着短期凭据，过期就没了）。 */
  offer: boolean;
  /** 没分享的原因；分享成功时为 null。 */
  reason: string | null;
};

export type ExtractResult = {
  archive: string | null;
  dest: string | null;
  files: string[];
  layers: number;
  reports: string[];
  operation_id: string;
  deployed: DeployResult | null;
  // 解压时没用密码，或密码来自本机密码库、内置字典、社区库时不带：那些另有来路，说不清能不能公开。
  password_share?: PasswordShare | null;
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
  edition_evidence: string;
  patch: boolean | null;
  official: boolean | null;
  mtl_languages: string[];
  rtype: string;
  extlinks: { name: string; id: string; label: string; url: string }[];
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

/** 补丁兼容检查（issue #38）：按文案/字段标注类型与发行版，再对照本体版本和发行版。 */
export type PatchEdition = "steam" | "download" | "package" | "unknown";
export interface PatchCompatibility {
  ok: boolean;
  reasons: string[];
  warnings: string[];
}
export interface PatchCheckPatch {
  name?: string;
  version?: string;
  text?: string;
  patch_type?: PatchAnnotation["patch_type"];
  editions?: PatchAnnotation["editions"];
  annotation?: PatchAnnotation;
  manual?: boolean;
}
export interface PatchCheckRequest {
  game_version?: string;
  game_edition?: PatchEdition;
  patch: PatchCheckPatch;
}
export interface PatchCheckResponse {
  annotation: PatchAnnotation;
  compatibility: PatchCompatibility;
}

/** 翻译工坊（issue #36）：Luna 原文消费端、内置翻译层与剪贴板来源。 */
export interface LunaHookAssessment {
  state: "service_off" | "hook_ok" | "hook_silent" | "waiting";
  fallback: string | null;
  detail: string;
}
export interface LunaWsStatus {
  running: boolean;
  connected: boolean;
  url: string;
  port?: number;
  reconnects?: number;
  received?: number;
  dropped_empty?: number;
  dropped_duplicate?: number;
  last_error?: string | null;
  recent?: string[];
  hook?: LunaHookAssessment;
  detail?: string;
}
export interface LunaWsProbe {
  reachable: boolean;
  ws_ok: boolean;
  port: number;
  path: string;
  detail: string;
}
export type TranslateBackendKind = "openai_compatible" | "ollama" | "microsoft_free" | "google_free";
export interface TranslateBackend {
  kind: TranslateBackendKind;
  enabled: boolean;
  base_url: string;
  model: string;
  priority: number;
  has_key: boolean;
  unofficial: boolean;
}
export interface ClipboardStatus {
  available: boolean;
  running: boolean;
  queued: number;
  dropped_total: number;
  skipped_total: number;
  last_skip_reason: string | null;
  backend_scope: "none" | "local" | "cloud";
  detail: string;
}
export interface TranslateBackendsInfo {
  backends: TranslateBackend[];
  glossary: Record<string, string>;
  clipboard: ClipboardStatus;
  ocr: { available: false; running: false; detail: string };
  note: string;
}
export interface TranslateResult {
  text: string;
  translation: string;
  backend: string;
  cached: boolean;
  /** 降级链逐环：每环试了哪个后端、成没成、是否缓存。 */
  attempts: { backend: string; ok: boolean; cached: boolean }[];
  source: string;
}
export interface TranslateTextRequest {
  text: string;
  source_lang?: string;
  target_lang?: string;
  backend?: TranslateBackendKind;
}
export interface TranslateBackendSaveItem {
  kind: TranslateBackendKind;
  enabled: boolean;
  base_url?: string;
  model?: string;
  priority?: number;
  api_key?: string;
}
/** 推荐翻译模型（#238/#240：不自带模型，用户确认安装）。 */
export interface RecommendedModel {
  id: string;
  label: string;
  vram: string;
  size_mb: number;
  quality: string;
  license: string;
  recommended: boolean;
  note: string;
  installed: boolean;
}
export interface ModelsRecommended {
  models: RecommendedModel[];
  ollama_reachable: boolean;
  note: string;
}
export interface ModelPullPlan {
  plan_id: string;
  model: string;
  label: string;
  size_mb: number;
  vram: string;
  quality: string;
  license: string;
  warnings: string[];
  summary: string;
  fields: { label: string; value: string }[];
  detail: string;
}
export interface ModelPullResult {
  ok: boolean;
  model: string;
  detail: string;
}
export interface ModelTestResult {
  model: string;
  sample: string;
  translation: string;
  ok: boolean;
  quality_note?: string;
  detail: string;
}
export interface TranslateStartupCheck {
  ready: boolean;
  ollama_reachable: boolean;
  installed_models: string[];
  active_model: string | null;
  recommended: RecommendedModel[];
  detail: string;
}
export interface TranslateSaveRequest {
  backends: TranslateBackendSaveItem[];
  glossary?: Record<string, string>;
}

export interface ParsedShare {
  urls: string[];
  pwd: string;
  resources: PatchResource[];
  detail: string;
}

export type GameEngine =
  | "unity"
  | "renpy"
  | "rpgmaker"
  | "kirikiri"
  | "tyranoscript"
  | "wolf_rpg"
  | "nscripter"
  | "artemis"
  | "catsystem"
  | "majiro"
  | "yuris"
  | "livemaker"
  | "bgi"
  | "qlie"
  | "siglus"
  | "advhd"
  | "unknown";
/** Unity 自动装 XUnity 判定/选包计划（issue #36）：只读计划，下载安装待真机。 */
export interface UnityXunityPlan {
  status: "ready" | "already_installed" | "blocked" | "not_unity";
  inspection: {
    is_unity: boolean;
    backend: "mono" | "il2cpp" | "conflict" | "unknown";
    arch: string;
    bits: number | null;
    main_exe: string;
    evidence: string[];
  };
  packages: { name: string; asset_pattern: string; source_url: string; license: string }[];
  config_path: string;
  steps: string[];
  blockers: string[];
  warnings: string[];
  detail: string;
}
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
  unity_xunity: UnityXunityPlan | null;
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

/** #179 写操作计划卡：不含 token，确认后才发放一次性凭证。 */
export interface ActionPlan {
  plan_id: string;
  action: "download" | "extract" | "deploy" | "localize_apply" | "unity_localize_apply";
  params: Record<string, unknown>;
  summary: string;
  created: number;
}

export type ConfirmRequest = { plan_id: string; confirmed: true };
export type PlanConfirmation = { plan_id: string; confirmation_token: string };

/** 隔离区条目（issue #59）：id 即工作区相对路径，恢复/清理都拿它做计划输入。 */
export interface QuarantineEntry {
  id: string;
  path: string;
  name: string;
  disk_name: string;
  zone: string;
  quarantine: string;
  original: string | null;
  original_exists: boolean;
  conflict: boolean;
  reason: string;
  ts: number;
  expires_at: number;
  expired: boolean;
  size: number;
  meta_size: number;
  is_dir: boolean;
  is_link: boolean;
  orphan_meta: boolean;
  restorable: boolean;
  restore_blocked_reason: string | null;
}

export interface QuarantineList {
  entries: QuarantineEntry[];
  total_bytes: number;
  expired_count: number;
  expired_bytes: number;
  orphan_meta: { count: number; bytes: number };
  retain_days: number;
  warnings: string[];
  detail: string;
}

export interface QuarantineRestorePlan {
  plan_id: string;
  entry: QuarantineEntry;
  conflict: boolean;
  detail: string;
}

export interface QuarantinePurgePlan {
  plan_id: string;
  items: QuarantineEntry[];
  total_bytes: number;
  retain_days: number;
  warnings: string[];
  detail: string;
}

export type QuarantinePlanToken = { plan_id: string; confirmation_token: string; expires_at: number; detail: string };
export type QuarantineExecute = { plan_id: string; confirmation_token: string };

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
/** 社区密码库指向哪里。开关本身在界面上（不落侧车），这里只报端点和它的来路。 */
export type PwdLibraryStatus = { endpoint: string | null; source: "env" | "config" | "none"; detail: string };
export interface VaultState {
  entries: PasswordEntry[];
  backend: { name: string | null; available: boolean; detail: string };
  builtin: { patterns: number; entries: number; path: string; error: string | null; detail: string };
  pwd_library: PwdLibraryStatus;
}

export type Severity = "ok" | "info" | "warning" | "error";

/** 一键启动（issue #35 二期）：转区启动 LE/LR/Ntleas 降级链。 */
export type LaunchToolId = "le" | "lr" | "ntleas" | "direct";
export type LaunchMode = "auto" | "direct" | "locale";
export type LaunchVariant = "raw" | "patched_cht" | "patched_chs" | "patched" | "unknown";
export type LaunchRegion = "ja-JP" | "zh-TW" | "zh-CN" | "ko-KR";

export interface LaunchAttempt {
  tool: LaunchToolId;
  status: "ready" | "skipped";
  reason_code: string;
  message: string;
  command: string[] | null;
  profile: {
    guid: string;
    name: string;
    location: string;
    timezone: string;
    parameter: string;
    run_as_admin: boolean;
    codepage: string;
    lcid: string;
  } | null;
  warnings: string[];
}

export interface LaunchProfile {
  game_key?: string;
  mode: LaunchMode | null;
  variant: LaunchVariant | null;
  region: LaunchRegion | null;
  timezone: string | null;
  tool: Exclude<LaunchToolId, "direct"> | null;
  profile_guid: string | null;
  args: string[] | null;
  run_as_admin: boolean | null;
  exe: string | null;
  last_tool: string | null;
  last_outcome: "success" | "failure" | null;
  updated_at: string | null;
}

export type LaunchProfileFields = Partial<
  Pick<
    LaunchProfile,
    "mode" | "variant" | "region" | "timezone" | "tool" | "profile_guid" | "args" | "run_as_admin" | "exe"
  >
>;

export interface LaunchPlanRequest {
  game: string;
  exe?: string;
  variant?: LaunchVariant;
  args?: string[];
  exclude_tools?: string[];
  tool?: LaunchToolId;
  run_as_admin?: boolean;
  mode?: LaunchMode;
  region?: LaunchRegion;
  timezone?: string;
  profile_guid?: string;
}

export interface LaunchPrelaunchSummary {
  overall: Severity;
  blockers: string[];
  warnings: string[];
}

export interface LaunchPlan {
  mode: LaunchMode;
  mode_reason: string;
  variant: LaunchVariant;
  region: LaunchRegion;
  region_label: string;
  timezone: string;
  bits: number | null;
  exe: string;
  args: string[];
  run_as_admin: boolean;
  attempts: LaunchAttempt[];
  selected_tool: LaunchToolId | null;
  command: string[] | null;
  warnings: string[];
  system_locale_hint: string | null;
  garbled_hints: string[];
  game: string;
  main_exe: string;
  mixed_chain: boolean;
  saved_profile: LaunchProfile | null;
  prelaunch: LaunchPrelaunchSummary;
}

export interface LaunchAttemptResult {
  tool: LaunchToolId;
  status: "launched_admin" | "launched_running" | "launched_exited_zero" | "spawn_failed" | "failed";
  exit_code: number | null;
  pid: number | null;
  classification?: LaunchFailureClassification;
}

export interface LaunchExecutionResult {
  launched: boolean;
  tool: LaunchToolId | null;
  pid: number | null;
  command: string[] | null;
  tried: LaunchAttemptResult[];
}

export type LaunchResult = LaunchPlan & { result: LaunchExecutionResult };

export interface LaunchProfileResponse {
  game: string;
  profile: LaunchProfile | null;
}

export type LaunchFailureKind =
  | "profile_parse_error"
  | "runtime_missing"
  | "timezone_invalid"
  | "antivirus_blocked"
  | "bits_mismatch"
  | "permission_denied"
  | "unknown";

export interface LaunchFailureClassification {
  kind: LaunchFailureKind;
  message: string;
  suggestion: string;
}

export type LaunchFeedbackRequest = {
  game: string;
  outcome: "success" | "failure";
  tool?: LaunchToolId | null;
  error_text?: string;
  exit_code?: number | null;
};

export type LaunchFeedbackResponse = {
  game: string;
  profile: LaunchProfile | null;
  outcome: "success" | "failure";
  classification?: LaunchFailureClassification;
  next_plan?: LaunchPlan;
};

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

// submitted：已交棒网盘引擎（终态，不等于下载完成；进度看引擎，不能取消/重试）。
export type JobStatus = "queued" | "running" | "done" | "failed" | "cancelled" | "submitted";

export type Job<Result extends Record<string, unknown> = Record<string, unknown>> = {
  id: string;
  kind: string;
  label: string;
  status: JobStatus;
  progress: number | null;
  message: string;
  result: Result | null;
  error: { code: string; message: string } | null;
  // 任务历史落库后才有：重试是新建任务，retry_of 指回原任务；运行中
  // 取消先置 cancel_requested，等检查点停下才变成 cancelled。提交接口
  // 顶层回执不带这两个字段，所以可选。
  retry_of?: string | null;
  cancel_requested?: boolean;
  /** 任务路线（后端只透出 params.route 这一项）：direct / magnet / torrent / pan-engine。 */
  route?: string | null;
  created_at: number;
  updated_at: number;
  task_id?: string; // 仅直链提交响应顶层附带，不保证出现在快照中。
};

/** GET /api/jobs 的筛选：历史落库后按条件分页，默认最近 100 条。kind 只认后端登记的三种。 */
export type JobsQuery = {
  status?: JobStatus;
  kind?: "extract" | "download";
  since?: number;
  until?: number;
  limit?: number;
  offset?: number;
};
export type JobsPage = { jobs: Job[]; total: number; limit: number; offset: number };

export type DownloadJob = Job<DownloadResult> & { kind: "download" };
export type ExtractJob = Job<ExtractResult> & { kind: "extract" };

type ExtractProgress = { job_id: string; archive: string; depth: number } & (
  | { stage: "extracting" }
  | { stage: "layer_done"; files: number; backend: string; format: string }
);

/** ACP Agent 内核（issue #56）：可插拔 codex/claude/gemini，无内核降级本地指令。 */
export type AgentKernelLogin = {
  kind: "none" | "browser" | "manual" | "api_key" | string;
  command: string[];
  hint: string;
};
export type AgentKernel = {
  id: string;
  title: string;
  command: string[];
  available: boolean;
  path: string | null;
  install_hint: string;
  install: string[][];
  login: AgentKernelLogin;
};
/** 内核安装/登录引导的 SSE 事件（agent_kernel）：逐行日志 + 阶段状态 + 最终结果。 */
export type KernelSetupEvent = {
  kernel: string;
  stage: "install" | "test" | "login" | "done";
  status?: "started" | "running" | "line" | "done" | "failed" | "login_required";
  line?: string;
  message?: string;
  ok?: boolean;
  login_required?: boolean;
  commands?: string[][];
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
export type AgentModelOption = {
  id: string;
  name: string;
  description?: string | null;
};
export type AgentSession = {
  id: string;
  kernel_id: string;
  kernel_title: string;
  status: "starting" | "idle" | "running" | "failed" | "closed";
  error: string | null;
  model_id?: string | null;
  models?: AgentModelOption[];
  seq: number;
  events: AgentSessionEvent[];
  pending_permissions: AgentPermission[];
};
export type AgentStreamData = {
  session_id: string;
  seq: number;
  event_kind: string;
  data: Record<string, unknown>;
  ts?: number;
};

/** MCP 计划确认卡（issue #179）：Agent 破坏性动作先出卡请人核对，凭一次性确认码执行。 */
export type McpPlanCard = {
  plan_id: string;
  kind: "download" | "extract" | "deploy" | string;
  summary: string;
  fields: { label: string; value: string }[];
  warnings: string[];
  needs_password?: boolean;
  created: number;
  expires: number;
  confirmed: boolean;
};
export type AgentMcpPlans = { plans: McpPlanCard[] };
export type McpPlanConfirm = { plan_id: string; confirmation_code: string };
export type McpPlanCancel = { plan_id: string; cancelled: boolean };

/** GET /events 的 data 帧；注释与心跳不属于事件。 */
export type SidecarEvent = { ts: number } & (
  | { kind: "agent"; data: AgentStreamData }
  | { kind: "agent_kernel"; data: KernelSetupEvent }
  | { kind: "job"; data: Job }
  | { kind: "extract"; data: ExtractProgress }
  | { kind: "pan"; data: Record<string, unknown> }
  | { kind: "library"; data: { stage: "deployed"; game: string } }
  | {
      kind: "cleanup";
      data: { stage: "started"; plan_id: string } | { stage: "done"; quarantined: number };
    }
  | { kind: "uninstall"; data: { stage: "started" | "done"; game: string } }
  | { kind: "workspace"; data: { workspace: string; previous: string; zones: string[]; warnings: PathWarning[] } }
);

type Endpoint<Request, Response> = { request: Request; response: Response };
type ArchiveInput = { archive: string; password?: string };
/** 解压/重试请求随带的社区密码库开关。不带的调用方（Agent、CLI）一律不联网。 */
export type PwdLibraryFlags = { pwd_library?: boolean; share_typed_password?: boolean };
type DownloadInput = ({ text: string } | { url: string }) & { expected_sha256?: string };
type ShareInput = {
  text?: string;
  title?: string;
  game_version?: string;
  items?: (Partial<PatchResource> & { text?: string })[];
};

/** 键与客户端方法同名。GET 取路径/查询参数，POST 取 JSON 对象；void 表示无需参数。 */

// ---- 多网盘统一登录 / 校验 / 下载源 / 转存（/api/pan/*） --------------------

export interface PanLoginField {
  name: string;
  label: string;
  type: string; // text | password | textarea
  required: boolean;
  placeholder?: string;
  help?: string;
}

export interface PanLoginMode {
  kind: "qr" | "token" | "form" | "telegram";
  label: string;
  hint?: string;
  placeholder?: string;
  help?: string;
  driver?: string;
  oauth_url?: string;
  oauth_label?: string;
  auto_open?: boolean;
  fields?: PanLoginField[];
}

export interface PanCapabilities {
  login: boolean;
  check: boolean;
  download: boolean;
  transfer: boolean;
}

export interface PanProviderInfo {
  id: string;
  name: string;
  channel: "engine" | "openlist" | "telegram";
  login: string;
  driver: string;
  ready: boolean;
  note: string;
  login_modes: PanLoginMode[];
  capabilities: PanCapabilities;
  transfer_hint: string;
  webLogin?: {
    label: string;
    hint: string;
    needsClient?: boolean;
    needsSecret?: boolean;
    clientHelp?: string;
  } | null;
}

export interface PanWebLoginStartResult {
  session: string;
  provider: string;
  url: string;
  label: string;
  state: string;
  redirectUri?: string;
}

export interface PanWebLoginPollResult {
  session: string;
  provider: string;
  state: string;
  message?: string;
  account?: Record<string, unknown>;
}

export interface PanAccountView {
  provider: string;
  name: string;
  channel: string;
  ready: boolean;
  loginType: string;
  loggedIn: boolean;
  expired: boolean;
  checked: boolean;
  nickname: string;
  vip?: string;
  isVip?: boolean;
  note: string;
  tg?: Record<string, unknown>;
  capabilities: PanCapabilities;
}

export interface PanQrStartResult {
  id: string;
  image?: string;
  hint?: string;
  link?: string;
  link2?: string;
}

export interface PanQrPollResult {
  state: string;
  message?: string;
  account?: { nickname?: string; provider?: string } | Record<string, unknown> | null;
}

export interface PanEntry {
  id: string;
  name: string;
  isDir: boolean;
  size: number;
  path: string;
  relPath?: string;
}

export interface PanShareOpenResult {
  sessionKey: string;
  route: string;
  provider: string;
  providerName: string;
  title: string;
  entries: PanEntry[];
  needPassword?: boolean;
  wrongPassword?: boolean;
  passwordLabel?: string;
  needLogin?: boolean;
  canDownload: boolean;
  canTransfer: boolean;
  downloadNote?: string;
  transferNote?: string;
}

export interface PanSaveResult {
  route: string;
  provider: string;
  dir: string;
  count: number;
  saved: Array<{ name: string; path?: string }>;
  errors: string[];
  message: string;
}

export interface PanDownloadResult {
  route: string;
  state?: string;
  detail?: string;
  engineTasks?: Array<Record<string, unknown>>;
  job?: Job;
}

export interface EngineTaskView {
  id: string;
  provider?: string;
  name?: string;
  size?: number;
  downloaded?: number;
  status?: string;
  error?: string;
  code?: string;
}

export interface PanDriveListResult {
  provider: string;
  path: string;
  entries: PanEntry[];
}

export interface PanTgOpenResult {
  opened: { sessionId?: string; title?: string; counts?: Record<string, number> };
  scan: { items?: Array<{ id: string | number; name?: string; title?: string; size?: number }>; total?: number };
}

export interface ApiEndpoints {
  health: Endpoint<void, { ok: true; version: string }>;
  version: Endpoint<void, { version: string }>;
  status: Endpoint<void, SidecarStatus>;
  workspaces: Endpoint<void, WorkspacesInfo>;
  openWorkspace: Endpoint<{ path: string }, WorkspaceOpenResult>;
  checkWorkspace: Endpoint<{ path: string }, WorkspaceCheck>;
  openLocation: Endpoint<
    { zone: Zone | ".quarantine" | "workspace" },
    { zone: string; path: string; opened: boolean }
  >;
  files: Endpoint<{ zone?: Zone }, { files: WorkspaceFile[] }>;
  games: Endpoint<void, { games: Game[] }>;
  scan: Endpoint<void, { games: ScannedGame[] }>;
  gameMeta: Endpoint<{ name: string }, GameMetaResult>;
  updateGameMeta: Endpoint<{ name: string; patch: GameMetaPatch }, GameMetaResult>;
  storage: Endpoint<void, StorageReport>;
  junk: Endpoint<void, { junk: JunkCandidate[] }>;
  deploy: Endpoint<{ extracted: string; game_name: string }, DeployResult>;
  prelaunch: Endpoint<{ game: string; target_path?: string }, PrelaunchReport>;
  launchPlan: Endpoint<LaunchPlanRequest, LaunchPlan>;
  launch: Endpoint<LaunchPlanRequest & { wait_seconds?: number }, LaunchResult>;
  launchProfileGet: Endpoint<{ game: string }, LaunchProfileResponse>;
  launchProfileSave: Endpoint<LaunchPlanRequest, LaunchProfileResponse>;
  launchFeedback: Endpoint<LaunchFeedbackRequest, LaunchFeedbackResponse>;
  extractPlan: Endpoint<ArchiveInput, ExtractPlan>;
  extractJob: Endpoint<ArchiveInput & { deploy_as?: string } & PwdLibraryFlags, { job: ExtractJob }>;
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
  jobs: Endpoint<JobsQuery | void, JobsPage>;
  job: Endpoint<{ id: string }, { job: Job }>;
  // 取消与重试的 id 只走路径。重试按原参数新建任务：password 用于补
  // 解压密码，text/url 用于重新贴网盘文案；不给就只带原参数。社区密码库的
  // 开关不落库，重试时由界面重新带上，没带就不联网。
  cancelJob: Endpoint<void, { job: Job }>;
  retryJob: Endpoint<{ password?: string; text?: string; url?: string } & PwdLibraryFlags, { job: Job }>;
  detect: Endpoint<{ text: string }, DetectedLinks>;
  download: Endpoint<DownloadInput, { job: DownloadJob }>;
  downloads: Endpoint<void, DownloadInfo & { tasks: DownloadTask[] }>;
  qrStart: Endpoint<{ provider: string }, { id: string; image: string; hint: string }>;
  qrStatus: Endpoint<void, { pending: Array<Record<string, unknown>> }>;
  // 扫码进度只能问 qrPoll（state 分支）；qrStatus 是验证码挂起列表，
  // 二维码 id 不在里面，拿它当进度第一次轮询就误报登录已了结。
  qrPoll: Endpoint<{ provider: string; qr_id: string }, { state: string; account?: string; hint?: string }>;
  panProviders: Endpoint<void, { providers: PanProviderInfo[] }>;
  panAccounts: Endpoint<void, { accounts: PanAccountView[] }>;
  panQrStart: Endpoint<{ provider: string }, PanQrStartResult>;
  panQrPoll: Endpoint<{ provider: string; qr_id: string }, PanQrPollResult>;
  panLoginToken: Endpoint<{ provider: string; token: string }, { ok: boolean; account: Record<string, unknown> }>;
  panWebLoginStart: Endpoint<
    { provider: string; clientId?: string; clientSecret?: string },
    PanWebLoginStartResult
  >;
  panWebLoginPoll: Endpoint<{ session: string }, PanWebLoginPollResult>;
  panWebLoginCancel: Endpoint<{ session: string }, { ok: boolean }>;
  panLoginForm: Endpoint<{ provider: string; fields: Record<string, string> }, { ok: boolean; account: Record<string, unknown> }>;
  panLogout: Endpoint<{ provider: string }, { ok: boolean }>;
  panOpenExternal: Endpoint<{ url: string }, { ok: boolean }>;
  panShareOpen: Endpoint<{ text: string; pwd?: string }, PanShareOpenResult>;
  panShareListDir: Endpoint<{ sessionKey: string; dirId: string; name?: string }, { entries: PanEntry[] }>;
  panShareDownload: Endpoint<{ sessionKey: string; entries: PanEntry[]; expected_sha256?: string }, PanDownloadResult>;
  panShareSave: Endpoint<{ sessionKey: string; entries: PanEntry[]; targetDir?: string }, PanSaveResult>;
  panEngineTasks: Endpoint<void, { tasks: EngineTaskView[]; available: boolean }>;
  panDriveList: Endpoint<{ provider: string; path?: string; refresh?: boolean }, PanDriveListResult>;
  panDriveDownload: Endpoint<{ provider: string; entries: PanEntry[] }, PanDownloadResult>;
  panTg: Endpoint<{ action: string; [key: string]: unknown }, Record<string, unknown>>;
  cleanupPlan: Endpoint<{ paths?: string[] }, CleanupPlan>;
  cleanupConfirm: Endpoint<ConfirmRequest, PlanConfirmation>;
  cleanupExecute: Endpoint<PlanConfirmation, CleanupResult>;
  actionPlan: Endpoint<{ action: ActionPlan["action"]; params: Record<string, unknown> }, { plan: ActionPlan }>;
  actionConfirm: Endpoint<ConfirmRequest, PlanConfirmation>;
  actionExecute: Endpoint<PlanConfirmation, { action: string; result: Record<string, unknown> }>;
  actionPlans: Endpoint<void, { plans: ActionPlan[] }>;
  // 隔离区（issue #59）：恢复和过期清理都走 计划→确认→执行；确认发一次性
  // token（绑计划），执行时计划内容变了就 422 safety_error，得重新走一遍。
  quarantine: Endpoint<void, QuarantineList>;
  quarantineRestorePlan: Endpoint<{ path: string }, QuarantineRestorePlan>;
  quarantineRestoreConfirm: Endpoint<{ plan_id: string; confirmed: true }, QuarantinePlanToken>;
  quarantineRestore: Endpoint<QuarantineExecute, { restored: string; entry: string; operation_id: string }>;
  quarantinePurgePlan: Endpoint<{ paths?: string[]; all?: boolean }, QuarantinePurgePlan>;
  quarantinePurgeConfirm: Endpoint<{ plan_id: string; confirmed: true; acknowledge_permanent: true }, QuarantinePlanToken>;
  quarantinePurge: Endpoint<QuarantineExecute, { purged: string[]; purged_bytes: number; skipped: { path: string; reason: string }[]; failed: { path: string; error: string }[]; operation_id: string }>;
  uninstallPlan: Endpoint<{ game: string }, UninstallPlan>;
  uninstallConfirm: Endpoint<ConfirmRequest, PlanConfirmation>;
  uninstallExecute: Endpoint<PlanConfirmation, UninstallResult>;
  parseShare: Endpoint<ShareInput, ParsedShare>;
  engine: Endpoint<{ game: string }, EnginePreview>;
  // VNDB 匹配（issue #38）：查不到/限流/断网都回 200 + status，不抛错。
  vndbMatch: Endpoint<{ title: string }, VndbMatch>;
  patchCheck: Endpoint<PatchCheckRequest, PatchCheckResponse>;
  // 翻译工坊（issue #36）：来源启停受控，云后端剪贴板要显式 confirm。
  lunaWsStatus: Endpoint<void, LunaWsStatus>;
  lunaWsProbe: Endpoint<{ port?: number }, LunaWsProbe>;
  lunaWsStart: Endpoint<{ port?: number }, LunaWsStatus>;
  lunaWsStop: Endpoint<void, LunaWsStatus>;
  translateInfo: Endpoint<void, TranslateBackendsInfo>;
  translateSave: Endpoint<TranslateSaveRequest, TranslateBackendsInfo>;
  translateTest: Endpoint<{ kind: TranslateBackendKind }, TranslateResult>;
  translateText: Endpoint<TranslateTextRequest, TranslateResult>;
  clipboardStatus: Endpoint<void, ClipboardStatus>;
  clipboardStart: Endpoint<{ confirm?: boolean }, ClipboardStatus>;
  clipboardStop: Endpoint<void, ClipboardStatus>;
  search: Endpoint<Record<string, unknown>, never>; // POST /api/translate/search 固定返回 501。
  // 翻译模型安装（#238/#240）：不自带模型，用户确认安装。
  modelsRecommended: Endpoint<void, ModelsRecommended>;
  modelPullPlan: Endpoint<{ model: string }, ModelPullPlan>;
  modelPullExecute: Endpoint<{ plan_id: string; confirmed: true }, ModelPullResult>;
  modelTest: Endpoint<{ model?: string; sample?: string }, ModelTestResult>;
  translateStartupCheck: Endpoint<void, TranslateStartupCheck>;
  // 密码库：列表不解密，明文只从 reveal 出，且只走 POST 请求体。
  passwords: Endpoint<void, VaultState>;
  addPassword: Endpoint<{ site_pattern: string; password: string; note?: string }, { entry: PasswordEntry }>;
  revealPassword: Endpoint<{ id: number }, { id: number; password: string }>;
  deletePassword: Endpoint<{ id: number }, { deleted: number; keyring_cleared: boolean; detail: string }>;
  checkPasswords: Endpoint<void, { total: number; readable: number; unreadable_ids: number[] }>;
  // 社区密码库：把这次解压用的密码分享出去 / 存进本机密码库。密码取自侧车在
  // 解压成功后留的短期凭据，界面只发指令、拿不到明文；id 只走路径。
  shareJobPassword: Endpoint<void, { shared: true; entry_id: number }>;
  rememberJobPassword: Endpoint<void, { entry_id: number; site_pattern: string }>;
  agentKernels: Endpoint<void, AgentKernels>;
  agentKernelInstall: Endpoint<{ id: string }, { kernel: string; started: boolean; running?: string }>;
  agentKernelLogin: Endpoint<
    { id: string },
    { kernel: string; started: boolean; manual?: boolean; hint?: string; running?: string }
  >;
  agentKernelTest: Endpoint<{ id: string }, { ok: boolean; login_required: boolean; message: string }>;
  agentSessionCreate: Endpoint<{ kernel_id?: string; model_id?: string }, { session: AgentSession }>;
  agentSessionModel: Endpoint<{ id: string; model_id: string }, { session: AgentSession }>;
  agentSession: Endpoint<{ id: string; after_seq?: number }, { session: AgentSession }>;
  agentPrompt: Endpoint<{ id: string; text: string; handoff?: string }, { session: AgentSession }>;
  agentPermission: Endpoint<
    { id: string; request_id: string; option_id: string | null },
    { session: AgentSession }
  >;
  agentCancel: Endpoint<{ id: string }, { session: AgentSession }>;
  agentClose: Endpoint<{ id: string }, { session: AgentSession }>;
  // MCP 计划卡（issue #179）：前端只负责展示与发放确认码，执行由 Agent 带码完成。
  agentMcpPlans: Endpoint<void, AgentMcpPlans>;
  agentMcpPlanConfirm: Endpoint<{ plan_id: string }, McpPlanConfirm>;
  agentMcpPlanCancel: Endpoint<{ plan_id: string }, McpPlanCancel>;
}

export type ApiRequest<K extends keyof ApiEndpoints> = ApiEndpoints[K]["request"];
export type ApiResponse<K extends keyof ApiEndpoints> = ApiEndpoints[K]["response"];
