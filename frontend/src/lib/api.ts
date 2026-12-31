export type Project = {
  id: string;
  name: string;
  repo_path: string;
  lifecycle_stage: string;
  token_budget: number;
  created_at: string;
  updated_at: string;
};

export type Gate = {
  id: string;
  project_id: string;
  task_id: string | null;
  gate_type: string;
  status: string;
  feedback: string | null;
  created_at: string;
  resolved_at: string | null;
};

export type Task = {
  id: string;
  project_id: string;
  title: string;
  status: string;
  branch_name: string | null;
  worktree_path: string | null;
  retry_count: number;
  depends_on: string[];
};

export type Artifact = {
  id: string;
  project_id: string;
  type: string;
  version: number;
  checksum: string;
  is_approved: boolean;
  integrity_valid: boolean | null;
  created_at: string;
};

export type ArtifactDetail = Artifact & {
  content: string;
};

export type Checkpoint = {
  id: string;
  run_id: string;
  project_id: string;
  step_index: number;
  stage: string;
  checksum: string;
  created_at: string;
};

export type VerificationCheck = {
  name: string;
  status: string;
  returncode?: number | null;
  output?: string;
  command?: string[];
};

export type VerificationEvidence = {
  artifact_id: string;
  version: number;
  checksum: string;
  integrity_valid: boolean | null;
  decision: string;
  summary: string;
  checks: VerificationCheck[];
  missing_capabilities: string[];
  created_at: string;
};

export type TaskDiff = {
  task_id: string;
  project_id: string;
  branch_name: string;
  worktree_path: string;
  base_branch: string;
  changed_files: string[];
  diff_stat: string;
  patch: string;
  truncated: boolean;
};

export type LogEntry = {
  id: string;
  project_id: string;
  task_id: string | null;
  category: string;
  actor: string;
  action_or_event: string;
  status_or_decision: string;
  severity: string | null;
  details: Record<string, unknown>;
  created_at: string;
};

export type TokenUsage = {
  id: string;
  project_id: string;
  task_id: string | null;
  agent_role: string;
  provider: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd: string | number | null;
  status: string;
  created_at: string;
};

export type Inspection = {
  project: Project;
  run_id: string | null;
  current_stage: string;
  run_status: string | null;
  pending_gate_id: string | null;
  pending_gates: Gate[];
  task_counts: Record<string, number>;
  total_tasks: number;
  completed_tasks: number;
  artifacts: Artifact[];
  total_tokens: number;
  cost_usd: string;
  last_error: string | null;
};

export type Overview = {
  totals: {
    projects: number;
    active_projects: number;
    running_workflows: number;
    pending_approvals: number;
    completed_tasks: number;
    failed_tasks: number;
    total_tokens: number;
  };
  estimated_cost_usd: string;
  active_runs: { project: Project; stage: string; run_status: string }[];
  projects: Project[];
};

const baseUrl = process.env.NEXT_PUBLIC_FRONTMAN_API_URL ?? "http://127.0.0.1:8000";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  try {
    response = await fetch(`${baseUrl}${path}`, {
      ...init,
      cache: "no-store",
      headers,
    });
  } catch {
    throw new Error("FRONTMAN API is unreachable. Start it with `frontman serve`.");
  }

  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string") message = payload.detail;
      else if (payload.detail && typeof payload.detail === "object" && "message" in payload.detail) {
        message = String((payload.detail as { message: unknown }).message);
      }
    } catch {
      // Keep the status message when the server does not return JSON.
    }
    throw new Error(message);
  }

  return (await response.json()) as T;
}

export const api = {
  health: () => request<{ status: string }>("/api/health"),
  overview: () => request<Overview>("/api/overview"),
  projects: () => request<Project[]>("/api/projects"),
  createProject: (payload: { name: string; repo_path: string; token_budget: number }) =>
    request<Project>("/api/projects", { method: "POST", body: JSON.stringify(payload) }),
  inspect: (id: string) => request<Inspection>(`/api/projects/${id}`),
  tasks: (id: string) => request<Task[]>(`/api/projects/${id}/tasks`),
  approvals: (id: string, pendingOnly = true) =>
    request<Gate[]>(`/api/projects/${id}/approvals?pending_only=${pendingOnly}`),
  decide: (id: string, approved: boolean, feedback?: string) =>
    request<Gate>(`/api/approvals/${id}/decision`, {
      method: "POST",
      body: JSON.stringify({ approved, feedback }),
    }),
  artifacts: (id: string, verify = false) =>
    request<Artifact[]>(`/api/projects/${id}/artifacts?verify_checksums=${verify}`),
  artifactDetail: (projectId: string, artifactId: string, verify = true) =>
    request<ArtifactDetail>(
      `/api/projects/${projectId}/artifacts/${artifactId}?verify_checksum=${verify}`,
    ),
  checkpoints: (projectId: string, limit = 100) =>
    request<Checkpoint[]>(`/api/projects/${projectId}/checkpoints?limit=${limit}`),
  verification: (projectId: string) =>
    request<VerificationEvidence[]>(`/api/projects/${projectId}/verification`),
  taskDiff: (projectId: string, taskId: string, baseBranch = "frontman/integration") =>
    request<TaskDiff>(
      `/api/projects/${projectId}/tasks/${taskId}/diff?base_branch=${encodeURIComponent(baseBranch)}`,
    ),
  logs: (id: string, security = false, limit = 50) =>
    request<LogEntry[]>(`/api/projects/${id}/logs?security=${security}&limit=${limit}`),
  usage: (id: string, limit = 500) => request<TokenUsage[]>(`/api/projects/${id}/usage?limit=${limit}`),
  submitIdea: (id: string, idea: string) =>
    request<unknown>(`/api/projects/${id}/ideas`, {
      method: "POST",
      body: JSON.stringify({ idea }),
    }),
  run: (id: string) => request<unknown>(`/api/projects/${id}/run`, { method: "POST" }),
  recover: (id: string) =>
    request<unknown>(`/api/projects/${id}/recovery`, { method: "POST" }),
  deliver: (id: string) =>
    request<unknown>(`/api/projects/${id}/delivery`, { method: "POST" }),
};

export function formatDate(value: string): string {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export function formatNumber(value: number): string {
  return new Intl.NumberFormat().format(value);
}

export function formatCurrency(value: string | number): string {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 4,
  }).format(Number(value));
}
