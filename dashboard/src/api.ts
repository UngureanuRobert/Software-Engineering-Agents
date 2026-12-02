// Typed access to the Software Engineering Agents control API. The API key lives in sessionStorage (per tab, gone when the tab closes) and
// is sent as a header — never in a URL, so it cannot end up in logs or browser history.

export type Json = Record<string, unknown>;

export interface Usage {
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  tool_calls: number;
  sandbox_runs: number;
  sandbox_seconds: number;
  repairs: number;
  review_rounds: number;
  plan_revisions: number;
}

export interface TaskSummary {
  task_id: string;
  repo: string;
  title: string;
  mode: string;
  status: string;
  phase: string | null;
  outcome: string | null;
  outcome_reason: string;
  branch: string | null;
  usage: Partial<Usage>;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
}

export interface Node {
  id: string;
  kind: string;
  agent: string;
  status: string;
  depends_on: string[];
  lane: string;
  attempt: number;
  summary: string;
  error: string;
  instructions: string;
  started_at: string | null;
  finished_at: string | null;
  llm_calls: number;
  tool_calls: number;
}

export interface Finding {
  severity: string;
  file: string;
  line: number;
  category: string;
  message: string;
  route_to: string;
}

export interface Verdict {
  verdict: string;
  summary: string;
  findings: Finding[];
  criteria_met: Record<string, boolean>;
}

export interface Failure {
  fingerprint: string;
  stage: string;
  nodeid: string;
  file: string;
  line: number;
  error_type: string;
  message: string;
  classification: string | null;
  reason: string;
}

export interface ValidationReport {
  tree: string;
  kind: string;
  ok: boolean;
  failures: Failure[];
  failing_tests: string[];
  passed_tests: number;
  new_tests: string[];
  fail_to_pass: string[];
  static_findings: string[];
  diff_flags: string[];
  changed_files: string[];
  sandbox_runs: number;
  sandbox_seconds: number;
}

export interface Approval {
  id: string;
  kind: string;
  subject: string;
  details: string;
  status: string;
  decided_by: string;
  reason: string;
  requested_at: string | null;
}

export interface Candidate {
  lane: string;
  tree: string;
  temperature: number | null;
  validation: { ok: boolean } | null;
  blind_passed: string[];
  repairs: number;
  note: string;
}

export interface TaskState {
  spec: { task_id: string; repo: string; issue: string; title: string; mode: string; base_ref: string; labels: string[] };
  base_sha: string;
  head: string;
  status: string;
  phase: string;
  nodes: Node[];
  intake: {
    summary: string;
    task_kind: string;
    criteria: { id: string; text: string; kind: string }[];
    questions: string[];
    assumptions?: string[];
    needs_clarification: boolean;
  } | null;
  plan: { summary: string; subtasks: { id: string; goal: string; files: string[]; criteria: string[] }[] } | null;
  validation: ValidationReport | null;
  full_validation: ValidationReport | null;
  failures: Failure[];
  review: Verdict | null;
  security: Verdict | null;
  approvals: Approval[];
  usage: Usage;
  delivery: { branch: string; commit: string; pr_title: string; pr_body_artifact: string; files_changed: string[]; insertions: number; deletions: number } | null;
  outcome: string | null;
  outcome_reason: string;
  clarification_answers: string[];
  set_aside_tests?: string[];
  candidates?: Candidate[];
  chosen?: string;
  blind_informative?: string[];
  blind_suspect?: string[];
  started_at: string | null;
  finished_at: string | null;
}

export interface TaskDetail extends TaskSummary {
  state: TaskState | null;
}

export interface TaskEvent {
  seq: number;
  ts: string;
  type: string;
  actor: string;
  payload: Json;
}

export interface Artifact {
  id: string;
  name: string;
  kind: string;
  size: number;
}

export interface Trace {
  nodes: Node[];
  llm_calls: Json[];
  tool_calls: Json[];
}

export interface BenchmarkRun {
  run_id: string;
  config: Json;
  summary: Json;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  results?: Json[];
  kind?: string;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

const KEY = "engineering_agents.apiKey";

export function getApiKey(): string {
  try {
    return sessionStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

export function setApiKey(value: string): void {
  try {
    if (value) sessionStorage.setItem(KEY, value);
    else sessionStorage.removeItem(KEY);
  } catch {
    /* storage unavailable: the key lasts until reload */
  }
}

function headers(extra: Record<string, string> = {}): Record<string, string> {
  const key = getApiKey();
  return key ? { "X-API-Key": key, ...extra } : extra;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: headers(body === undefined ? {} : { "Content-Type": "application/json" }),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok) {
    let message = text;
    try {
      const parsed = JSON.parse(text) as { detail?: unknown };
      message = typeof parsed.detail === "string" ? parsed.detail : JSON.stringify(parsed.detail ?? parsed);
    } catch {
      /* not JSON */
    }
    throw new ApiError(response.status, message || response.statusText);
  }
  const type = response.headers.get("content-type") ?? "";
  return (type.includes("application/json") ? JSON.parse(text) : text) as T;
}

export const api = {
  me: () => request<{ name: string; role: string }>("GET", "/api/v1/me"),
  info: () => request<Json>("GET", "/api/v1/info"),
  repositories: () => request<{ name: string; head: string | null }[]>("GET", "/api/v1/repositories"),
  tasks: (status?: string) =>
    request<TaskSummary[]>("GET", `/api/v1/tasks?limit=100${status ? `&status=${encodeURIComponent(status)}` : ""}`),
  task: (id: string) => request<TaskDetail>("GET", `/api/v1/tasks/${encodeURIComponent(id)}`),
  createTask: (body: Json) => request<{ task_id: string }>("POST", "/api/v1/tasks", body),
  events: (id: string, after = 0) =>
    request<TaskEvent[]>("GET", `/api/v1/tasks/${encodeURIComponent(id)}/events?after=${after}`),
  diff: (id: string) => request<string>("GET", `/api/v1/tasks/${encodeURIComponent(id)}/diff`),
  artifacts: (id: string) => request<Artifact[]>("GET", `/api/v1/tasks/${encodeURIComponent(id)}/artifacts`),
  artifact: (artifactId: string) =>
    request<string>("GET", `/api/v1/artifacts/${artifactId.split("/").map(encodeURIComponent).join("/")}`),
  trace: (id: string) => request<Trace>("GET", `/api/v1/tasks/${encodeURIComponent(id)}/trace`),
  transcript: (id: string, node: string) =>
    request<{ role: string; content: string; tool_calls?: Json[] }[]>(
      "GET",
      `/api/v1/tasks/${encodeURIComponent(id)}/nodes/${encodeURIComponent(node)}/transcript`,
    ),
  approvals: () => request<(Approval & { task_id: string; approval_id: string })[]>("GET", "/api/v1/approvals"),
  decide: (id: string, approvalId: string, decision: "approve" | "reject", reason: string) =>
    request<Json>(
      "POST",
      `/api/v1/tasks/${encodeURIComponent(id)}/approvals/${encodeURIComponent(approvalId)}`,
      { decision, reason },
    ),
  answer: (id: string, answer: string) =>
    request<Json>("POST", `/api/v1/tasks/${encodeURIComponent(id)}/clarification`, { answer }),
  decline: (id: string) =>
    request<Json>("POST", `/api/v1/tasks/${encodeURIComponent(id)}/clarification`, { decline: true }),
  cancel: (id: string) => request<Json>("POST", `/api/v1/tasks/${encodeURIComponent(id)}/cancel`),
  retry: (id: string) => request<{ task_id: string }>("POST", `/api/v1/tasks/${encodeURIComponent(id)}/retry`),
  benchmarks: () => request<BenchmarkRun[]>("GET", "/api/v1/benchmarks"),
  benchmark: (runId: string) => request<BenchmarkRun>("GET", `/api/v1/benchmarks/${encodeURIComponent(runId)}`),
};

/** Follow a task's server-sent events with fetch (EventSource cannot send the API key header). */
export function followEvents(
  taskId: string,
  after: number,
  onEvent: (event: TaskEvent) => void,
  onEnd: () => void,
): () => void {
  const controller = new AbortController();
  (async () => {
    try {
      const response = await fetch(`/api/v1/tasks/${encodeURIComponent(taskId)}/stream?after=${after}`, {
        headers: headers({ Accept: "text/event-stream" }),
        signal: controller.signal,
      });
      if (!response.ok || !response.body) return;
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let split = buffer.indexOf("\n\n");
        while (split >= 0) {
          const block = buffer.slice(0, split);
          buffer = buffer.slice(split + 2);
          const lines = block.split("\n");
          if (lines.some((l) => l === "event: end")) {
            onEnd();
            return;
          }
          const data = lines.filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
          if (data) onEvent(JSON.parse(data) as TaskEvent);
          split = buffer.indexOf("\n\n");
        }
      }
    } catch {
      /* aborted or connection lost: the page falls back to polling */
    }
  })();
  return () => controller.abort();
}
