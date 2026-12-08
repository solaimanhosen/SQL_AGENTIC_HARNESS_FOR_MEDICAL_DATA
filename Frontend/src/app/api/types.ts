// The shapes the backend service returns. They mirror the Pydantic models in
// Backend/sql_agent/service.py, and the live OpenAPI document at /docs is the reference.

export type DefinitionStatus = 'confirmed' | 'assumed' | 'unknown';

export interface Finding {
  statement: string;
  query_numbers: number[];
}

export interface DefinitionUsed {
  name: string;
  label: string;
  status: DefinitionStatus;
  summary: string;
}

export interface TimeWindow {
  months: number | null;
  start: string | null;
  end: string | null;
  description: string;
}

/** What an analytics tool computed. Every figure in it was computed by the service. */
export interface AnalysisInfo {
  tool: 'summarize' | 'trend' | 'compare_groups';
  /** A short description, such as "trend by month over 5,571 rows". */
  label: string;
  parameters: Record<string, unknown>;
  /** Rows the SQL returned. The query's own rows are the table computed from them. */
  source_rows: number;
  summary: string[];
}

export interface QueryRecord {
  number: number | null;
  sql: string;
  ok: boolean;
  row_count: number | null;
  elapsed_ms: number | null;
  truncated: boolean;
  error: string | null;
  columns: string[];
  rows: unknown[][];
  /** Set when an analytics tool produced this result. Older stored answers lack it. */
  analysis?: AnalysisInfo | null;
}

export interface ChartSeries {
  name: string;
  /** One value per category, in the order of the chart's x. Null is a gap. */
  values: (number | null)[];
}

/** A chart drawn from one query's rows. Only the title was written by the model. */
export interface Chart {
  kind: 'bar' | 'line';
  title: string;
  query_number: number;
  x_label: string;
  y_label: string;
  x: string[];
  series: ChartSeries[];
}

export interface AnswerIssues {
  any: boolean;
  unknown_definitions: string[];
  missing_query_numbers: number[];
  unsupported_findings: string[];
  window_not_in_sql: string | null;
  /** Charts that could not be drawn from the run. Older stored answers lack it. */
  chart_problems?: string[];
}

export interface Answer {
  conversation_id: string;
  turn: number;
  question: string;
  answer: string;
  structured: boolean;
  headline: string | null;
  findings: Finding[];
  definitions_used: DefinitionUsed[];
  time_window: TimeWindow | null;
  assumptions: string[];
  caveats: string[];
  queries: QueryRecord[];
  issues: AnswerIssues;
  /** Older stored answers lack it. */
  charts?: Chart[];
  as_of: string;
  model: string;
  /** The effort it ran at. Answers stored before effort was recorded lack it. */
  effort?: Effort | null;
  /** The dataset it was answered from. Answers stored before datasets lack it, and are Synthea's. */
  dataset?: string;
  elapsed_s: number;
  input_tokens: number;
  output_tokens: number;
}

export interface Health {
  status: 'ok' | 'degraded';
  database: boolean;
  tables: number;
  model: string;
  as_of: string;
  /** The dataset questions are answered from. Missing from services before datasets. */
  dataset?: string;
  dataset_label?: string;
}

/** The dataset questions are answered from now, which an admin chooses. */
export interface DatasetInfo {
  id: string;
  label: string;
  description: string;
  /** Questions to offer before the first one is asked. */
  examples: string[];
  as_of: string;
}

/**
 * What a step is. `turn` is one model call and what it asked for, `reasoning` a summary of
 * the model's thinking and `note` what it wrote beside its tool calls. The rest are tool
 * calls. `sql_result` and `sql_error` are how a result and a failure were recorded before a
 * step carried its own outcome, and conversations stored then still hold them.
 */
export type StepKind =
  | 'turn'
  | 'reasoning'
  | 'note'
  | 'sql'
  | 'sql_result'
  | 'sql_error'
  | 'analysis'
  | 'describe_table'
  | 'lookup_definition';

/**
 * One thing the agent did. It is sent when it starts and again when it changes, whole each
 * time and with the same `id`, so the latest replaces the last. Only `kind` and `detail`
 * are always there: steps stored before they had ids carry nothing else.
 */
export interface Step {
  kind: StepKind;
  detail: string;
  id?: number;
  status?: 'running' | 'ok' | 'error';
  /** The tool called, and what it was called with. */
  tool?: string;
  input?: Record<string, unknown>;
  /** The whole statement, for a tool that runs one. */
  sql?: string;
  /** The number findings cite, once the statement has succeeded. */
  query_number?: number;
  row_count?: number;
  elapsed_ms?: number;
  truncated?: boolean;
  columns?: string[];
  /** The first rows, with long text cut short. */
  preview?: unknown[][];
  error?: string;
  /** How many attempts in a row had failed when this one started. */
  retry?: number;
  /** What one model call used, on a `turn` step. */
  input_tokens?: number;
  output_tokens?: number;
  /** When the step started, in milliseconds from the start of the question. */
  at_ms?: number;
}

/** A stored conversation as the sidebar lists it. */
export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  /** Questions answered in it so far. */
  turns: number;
  /** When it was pinned, or null. Missing from services before pinning existed. */
  pinned_at?: string | null;
  /** The model and effort of its latest answer, so a reopened conversation continues with them. */
  last_model?: string | null;
  last_effort?: Effort | null;
  /** The dataset it was started on. Missing from services before datasets. */
  dataset?: string;
}

export type Effort = 'low' | 'medium' | 'high' | 'xhigh' | 'max';

/** The signed-in person, as /api/auth/me returns them. */
export interface AuthUser {
  id: string;
  email: string;
  name: string;
  role: 'user' | 'admin';
  has_password: boolean;
  google_linked: boolean;
  /** Confirmed by Google, by an admin, or by opening a link sent to it. */
  email_verified: boolean;
  default_model: string | null;
  default_effort: Effort | null;
  /**
   * Whether answers show their assumptions and caveats, and with them the definitions used and
   * the SQL panel: this person's own choice, or their role's default until they make one
   * (shown to an admin, not to a user).
   */
  show_caveats: boolean;
}

/** What the account page may change. Fields left out stay as they are. */
export interface AccountChanges {
  name?: string;
  /** null clears the default, so new chats start on the service's. */
  default_model?: string | null;
  default_effort?: Effort | null;
  /** null hands the choice back to the role's default. */
  show_caveats?: boolean | null;
}

/** One signed-in browser or device. */
export interface SessionInfo {
  id: string;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  user_agent: string;
  /** The session this page is using. */
  current: boolean;
}

export interface ModelUsage {
  model: string;
  label: string;
  questions: number;
  input_tokens: number;
  output_tokens: number;
  /** At list prices; null for a model no longer offered. */
  estimated_cost_usd: number | null;
}

/** What the signed-in person has spent: today against their budget, this month by model. */
export type LimitUnit = 'usd' | 'tokens';
export type LimitPeriod = 'day' | 'week' | 'month';

/** An amount of US dollars or model tokens per calendar day, week (from Monday) or month, in UTC. */
export interface UsageLimit {
  unit: LimitUnit;
  amount: number;
  period: LimitPeriod;
}

/** Where a person stands against their limit in the period that is running. */
export interface UsageStanding {
  limit: UsageLimit;
  /** True when the limit is their own, false when they follow the default. */
  personal_limit: boolean;
  period_start: string;
  resets_at: string;
  /** What finished model calls used, questions that failed or were stopped included. */
  used_tokens: number;
  used_cost_usd: number;
  /** Held for questions still running, on top of the calls they have finished. */
  held_tokens: number;
  held_cost_usd: number;
  /** Used with what is held, and what is left, both in the limit's unit. */
  used: number;
  remaining: number;
}

export interface MyUsage extends UsageStanding {
  month_start: string;
  questions: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number;
  by_model: ModelUsage[];
}

/** What the sign-in pages should offer. */
export interface AuthConfig {
  registration_open: boolean;
  google_enabled: boolean;
  /** Whether reset and confirmation links can be sent by email. */
  email_enabled: boolean;
}

/** One model the agent may run on, as /api/models describes it. */
export interface ModelInfo {
  id: string;
  label: string;
  description: string;
  /** USD per million tokens, at the base rate. */
  input_price: number;
  output_price: number;
  efforts: Effort[];
  default_effort: Effort;
  /** The evaluation result on this model, or null if it has not been evaluated. */
  evaluated: string | null;
  /** Runs on our own GPU server, with no per-token charge. Absent from older services. */
  self_hosted?: boolean;
}

export interface ModelCatalog {
  default_model: string;
  default_effort: Effort;
  models: ModelInfo[];
}

/** What a question should run on. */
export interface ModelChoice {
  model: string;
  effort: Effort;
}

/** What a PATCH may change. Fields left out stay as they are. */
export interface ConversationChanges {
  title?: string;
  pinned?: boolean;
}

/** One answered question of a stored conversation, as it was sent when it was asked. */
export interface StoredTurn {
  turn: number;
  question: string;
  created_at: string;
  answer: Answer;
  steps: Step[];
}

export interface ConversationDetail extends ConversationSummary {
  /** True while a question is being answered, so its turn is not in `history` yet. */
  busy: boolean;
  history: StoredTurn[];
}

/**
 * The answer while the model is still writing it. It is unchecked text, with no citations,
 * definitions or dates: those arrive only with the complete answer.
 */
export interface Draft {
  headline: string;
  findings: string[];
}

/** One event from /api/ask/stream, in the order the service sends them. */
export type StreamEvent =
  | { type: 'conversation'; conversationId: string; turn: number }
  | { type: 'step'; step: Step }
  | { type: 'draft'; draft: Draft }
  | { type: 'answer'; answer: Answer };
