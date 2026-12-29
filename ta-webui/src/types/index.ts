export { ApiError, type FieldError } from "./errors.ts";

export interface HealthResponse {
  status: string;
  service?: string;
  uptimeSeconds?: number;
}

export type DatabaseReadiness = "up" | "down" | "not_configured";

export interface ReadinessResponse {
  status: "ready" | "not_ready";
  checks?: {
    database?: DatabaseReadiness;
  };
}

export type Role = "learner" | "admin";

export interface Credentials {
  readonly username: string;
  readonly password: string;
}

export interface UserPublic {
  id: number;
  username: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  role?: Role;
}

export interface Session {
  id: string;
}

export interface ModelInfo {
  id: string;
  label: string;
  is_default: boolean;
}

export interface SessionInfo {
  id: string;
  title: string;
  course_id: string | null;
  model: string;
  created_at: string;
  updated_at: string;
}

export interface TutorContext {
  courseId: string | null;
  unitId: string | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  created_at?: string;
  // 助教消息关联的运行 id；后端据此把 RunSummary 回挂到消息上。
  run_id?: string | null;
  // 前端回挂的运行统计（不入库，仅展示）。
  run?: RunSummary | null;
}

export interface ToolRun {
  name: string;
  ok: boolean;
  duration_ms: number;
  error?: string | null;
  truncated?: boolean;
}

export interface RunSummary {
  id: string;
  status: string;
  prompt_version: string;
  prompt_hash: string;
  model: string;
  model_calls: number;
  tools: ToolRun[];
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  duration_ms: number;
  error_code?: string | null;
  created_at: string;
}

export interface MessageReply {
  message: ChatMessage;
  teaching_action?: string | null;
}

export type CourseStatus = "draft" | "verified" | "published";

export type TreeNodeKind = "course" | "chapter" | "section" | "unit";

export interface CourseTreeNode {
  id: string;
  title: string;
  kind: TreeNodeKind;
  children: CourseTreeNode[];
}

export interface CourseSummary {
  id: string;
  title: string;
  description: string;
  status: CourseStatus;
  unit_count: number;
  progress: number;
  generation_error?: string | null;
  generation_status?: string | null;
}

export interface CourseDetail {
  id: string;
  title: string;
  description: string;
  status: CourseStatus;
  tree: CourseTreeNode[];
  generation_error?: string | null;
  generation_status?: string | null;
}

export type ResourceType = "ppt" | "video";

export interface ResourceRef {
  resource_id: string;
  title: string;
  type: ResourceType;
  locator?: string | null;
}

export interface UnitDetail {
  id: string;
  title: string;
  content_md: string;
  prerequisites: string[];
  successors: string[];
  resources: ResourceRef[];
}

export type UnitStatus = "not_started" | "in_progress" | "completed";

export interface UnitProgress {
  unit_id: string;
  title: string;
  status: UnitStatus;
  last_activity_at?: string | null;
}

export interface CourseProgress {
  course_id: string;
  title: string;
  percent: number;
  completed_units: number;
  total_units: number;
  last_activity_at?: string | null;
  units: UnitProgress[];
}

export interface MasteryScore {
  label: string;
  score: number;
}

export interface RecentActivity {
  title: string;
  detail: string;
  when: string;
}

export type PracticeVerdict = "correct" | "partial" | "incorrect";

export interface PracticePrerequisite {
  node_id: number;
  title: string;
  level: number;
  reason: string;
}

export interface PracticeRemediation {
  suggestion: string;
  confirmation_needed: boolean;
  weak_prerequisites: PracticePrerequisite[];
}

export interface PracticeQuestion {
  id: string;
  node_id: number;
  course_id: string | null;
  question: string;
  difficulty: number;
  focus: string;
  calibration_reason: string;
}

export interface PracticeDiagnosis {
  node_id: number;
  title: string;
  level: number;
  level_label: string;
  evaluations: number;
  last_verdict: string;
  error_tags: { tag: string; count: number }[];
  last_misconception: string;
  hint_level: number;
  last_answer_at: string | null;
  prerequisites: PracticePrerequisite[];
  pending_question: PracticeQuestion | null;
}

/** 作答评估返回：模型只给判定、评语与错因，掌握等级与回溯建议由后端确定性规则算出。 */
export interface PracticeEvaluateResult {
  node_id: number;
  verdict: PracticeVerdict;
  feedback: string;
  level: number;
  level_label: string;
  evaluations: number;
  misconception?: string;
  error_tags?: { tag: string; count: number }[];
  hint_level?: number;
  remediation?: PracticeRemediation;
}

export type ResourceStatus = "imported" | "parsing" | "ready" | "failed";

export type Genre = "讲解" | "例题" | "习题" | "参考" | "其他";

export interface Fragment {
  id: string;
  text: string;
  locator?: string | null;
  genre: Genre;
}

/** 人工修正片段：只传要改的字段。 */
export interface FragmentUpdate {
  locator?: string;
  text?: string;
  genre?: Genre;
}

export interface ResourceSummary {
  id: string;
  title: string;
  /** 原始文件名 / 后缀：用于「打开原件」判断预览还是下载。 */
  filename?: string;
  file_ext?: string;
  type: ResourceType;
  status: ResourceStatus;
  size_bytes: number;
  created_at: string;
}

export interface ResourceDetail extends ResourceSummary {
  fragments: Fragment[];
  parse_error?: string | null;
}

export type ToolSideEffect = "read" | "external" | "paid";

export interface ToolInfo {
  name: string;
  description: string;
  side_effect: ToolSideEffect;
  timeout_ms: number;
}

export interface PromptInfo {
  version: string;
  description: string;
}

export type SpeechFormat = "wav" | "mp3" | "opus" | "pcm";

export interface TranscriptSegment {
  start: number;
  end: number;
  text: string;
}

export interface Transcript {
  text: string;
  language?: string | null;
  duration?: number | null;
  segments?: TranscriptSegment[];
}

export interface ServiceHealth {
  ok: boolean;
  detail: string;
}

export interface SpeechHealth {
  tts: ServiceHealth;
  asr: ServiceHealth;
}

/** 已注册的参考音色（对应后端 GET /speech/voices） */
export interface VoiceInfo {
  id: string;
  is_default: boolean;
  /** 默认音色 / 内置音色：不允许删除 */
  protected: boolean;
}

export interface VoiceList {
  voices: VoiceInfo[];
  default_id?: string | null;
}

export interface VoiceDeleted {
  deleted: boolean;
}

/* ── 课程管理 / 审阅（对应后端 course module 的写接口） ─────────────── */

export interface CoursePublic {
  id: string;
  title: string;
  description: string;
  status: CourseStatus;
  generation_error?: string | null;
  generation_status?: string | null;
}

export interface CourseCreate {
  title: string;
  description?: string;
  status?: CourseStatus;
}

/** 修改课程基本信息；只传要改的字段。 */
export interface CourseUpdate {
  title?: string;
  description?: string;
}

export type ReviewStatus = "draft" | "approved";

/** 大纲节点：L1/L2 轻量出参，不含正文。 */
export interface NodeSummary {
  id: string;
  parent_id?: string | null;
  order_index: number;
  title: string;
  summary: string;
  difficulty: number;
  review_status: ReviewStatus;
  source_resource_id?: string | null;
  children: NodeSummary[];
}

/** 节点完整出参：含正文与先修。 */
export interface NodeDetail extends NodeSummary {
  content_md: string;
  prerequisites: string;
}

export interface NodeCreate {
  parent_id?: string | null;
  order_index?: number;
  title: string;
  summary?: string;
  content_md?: string;
  prerequisites?: string;
  difficulty?: number;
  source_resource_id?: string | null;
}

/** 审阅时修正节点：只传要改的字段。 */
export interface NodeUpdate {
  title?: string;
  summary?: string;
  content_md?: string;
  difficulty?: number;
  prerequisites?: string;
  order_index?: number;
  source_resource_id?: string | null;
}

export interface DeleteResult {
  deleted: boolean;
}

export interface BindResult {
  bound: boolean;
}

export interface ReviewAllResult {
  approved: number;
}

export interface ResourceContent {
  id: string;
  title: string;
  status: ResourceStatus;
  parsed_markdown: string;
}
