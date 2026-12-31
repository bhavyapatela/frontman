"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowLeft,
  ArrowUpRight,
  Box,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CirclePlay,
  FileCheck2,
  GitBranch,
  GitCompare,
  History,
  RotateCcw,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { AppShell } from "@/components/app-shell";
import { EmptyPanel, ErrorPanel, LoadingBlock } from "@/components/feedback";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { api, formatCurrency, formatDate, formatNumber } from "@/lib/api";

export default function ProjectDetailPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const queryClient = useQueryClient();
  const inspection = useQuery({ queryKey: ["project", projectId], queryFn: () => api.inspect(projectId), enabled: Boolean(projectId), refetchInterval: 10_000 });
  const tasks = useQuery({ queryKey: ["tasks", projectId], queryFn: () => api.tasks(projectId), enabled: Boolean(projectId), refetchInterval: 10_000 });
  const artifacts = useQuery({ queryKey: ["artifacts", projectId], queryFn: () => api.artifacts(projectId, true), enabled: Boolean(projectId), refetchInterval: 20_000 });
  const checkpoints = useQuery({ queryKey: ["checkpoints", projectId], queryFn: () => api.checkpoints(projectId, 100), enabled: Boolean(projectId), refetchInterval: 10_000 });
  const verification = useQuery({ queryKey: ["verification", projectId], queryFn: () => api.verification(projectId), enabled: Boolean(projectId), refetchInterval: 15_000 });
  const logs = useQuery({ queryKey: ["logs", projectId], queryFn: () => api.logs(projectId, false, 12), enabled: Boolean(projectId), refetchInterval: 10_000 });
  const securityLogs = useQuery({ queryKey: ["security-logs", projectId], queryFn: () => api.logs(projectId, true, 12), enabled: Boolean(projectId), refetchInterval: 15_000 });

  const [idea, setIdea] = useState("");
  const [selectedArtifactId, setSelectedArtifactId] = useState<string | null>(null);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);

  const artifactDetail = useQuery({
    queryKey: ["artifact-detail", projectId, selectedArtifactId],
    queryFn: () => api.artifactDetail(projectId, selectedArtifactId!, true),
    enabled: Boolean(projectId && selectedArtifactId),
  });

  const taskDiff = useQuery({
    queryKey: ["task-diff", projectId, selectedTaskId],
    queryFn: () => api.taskDiff(projectId, selectedTaskId!),
    enabled: Boolean(projectId && selectedTaskId),
  });

  const refreshProject = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["project", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["tasks", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["artifacts", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["checkpoints", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["verification", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["artifact-detail", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["task-diff", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["logs", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["security-logs", projectId] }),
      queryClient.invalidateQueries({ queryKey: ["overview"] }),
      queryClient.invalidateQueries({ queryKey: ["pending-approvals"] }),
    ]);
  };
  const run = useMutation({ mutationFn: () => api.run(projectId), onSuccess: refreshProject });
  const recover = useMutation({ mutationFn: () => api.recover(projectId), onSuccess: refreshProject });
  const deliver = useMutation({ mutationFn: () => api.deliver(projectId), onSuccess: refreshProject });
  const submitIdea = useMutation({
    mutationFn: () => api.submitIdea(projectId, idea.trim()),
    onSuccess: async () => {
      setIdea("");
      await refreshProject();
    },
  });

  return (
    <AppShell>
      {inspection.isLoading && <LoadingBlock label="Loading persisted project state" />}
      {inspection.isError && <ErrorPanel message={inspection.error.message} onRetry={() => void inspection.refetch()} />}
      {inspection.data && (
        <>
          <Link href="/projects" className="back-link"><ArrowLeft size={14} /> Projects</Link>
          <div className="project-detail-heading">
            <div>
              <div className="eyebrow"><span className="eyebrow-line" />PROJECT WORKSPACE</div>
              <div className="project-title-row"><h1>{inspection.data.project.name}</h1><StatusBadge status={inspection.data.run_status ?? inspection.data.current_stage} /></div>
              <div className="project-repo-line"><GitBranch size={14} /><code>{inspection.data.project.repo_path}</code><span>·</span><span>Updated {formatDate(inspection.data.project.updated_at)}</span></div>
            </div>
            <div className="project-controls">
              <Button onClick={() => recover.mutate()} disabled={recover.isPending}><RotateCcw size={15} />{recover.isPending ? "Recovering…" : "Recover"}</Button>
              <Button onClick={() => run.mutate()} disabled={run.isPending || deliver.isPending}><CirclePlay size={15} />{run.isPending ? "Running…" : "Advance workflow"}</Button>
              <Button variant="primary" onClick={() => deliver.mutate()} disabled={deliver.isPending || inspection.data.current_stage !== "gate_delivery"}><CheckCircle2 size={15} />{deliver.isPending ? "Delivering…" : "Deliver"}</Button>
            </div>
          </div>

          {(run.isError || recover.isError || deliver.isError) && <ErrorPanel message={(run.error ?? recover.error ?? deliver.error)?.message ?? "Action failed"} onRetry={() => { run.reset(); recover.reset(); deliver.reset(); }} />}

          {inspection.data.current_stage === "init" && (
            <section className="surface idea-panel">
              <div className="section-header"><div><div className="section-kicker"><CirclePlay size={14} /> START WORKFLOW</div><h2>Submit an idea</h2></div></div>
              <form onSubmit={(event) => { event.preventDefault(); submitIdea.mutate(); }}>
                <label className="form-field"><span>What should FRONTMAN build?</span><textarea rows={3} value={idea} onChange={(event) => setIdea(event.target.value)} placeholder="Describe the software change you want this repository to make…" /></label>
                <div className="idea-submit-row"><span>Submission creates persisted requirements and approval state.</span><Button type="submit" variant="primary" disabled={!idea.trim() || submitIdea.isPending}>{submitIdea.isPending ? "Submitting…" : "Submit idea"}</Button></div>
              </form>
              {submitIdea.isError && <div className="inline-error" role="alert">{submitIdea.error.message}</div>}
            </section>
          )}

          <section className="project-summary-grid">
            <SummaryCell label="Current stage" value={inspection.data.current_stage.replaceAll("_", " ")} icon={Activity} />
            <SummaryCell label="Tasks completed" value={`${formatNumber(inspection.data.completed_tasks)} / ${formatNumber(inspection.data.total_tasks)}`} icon={CheckCircle2} />
            <SummaryCell label="Pending gates" value={formatNumber(inspection.data.pending_gates.length)} icon={ShieldCheck} />
            <SummaryCell label="Token usage" value={formatNumber(inspection.data.total_tokens)} icon={Box} detail={formatCurrency(inspection.data.cost_usd)} />
          </section>

          {inspection.data.pending_gates.length > 0 && (
            <div className="gate-banner"><ShieldCheck size={18} /><div><strong>Workflow is waiting for a decision</strong><span>{inspection.data.pending_gates.length} approval gate(s) are pending for this project.</span></div><Link href="/approvals">Review approvals <ArrowUpRight size={14} /></Link></div>
          )}
          {inspection.data.last_error && <div className="project-error"><strong>Last workflow error</strong><span>{inspection.data.last_error}</span></div>}

          <section className="surface pipeline-panel">
            <div className="section-header"><div><div className="section-kicker"><History size={14} /> PIPELINE STATE</div><h2>Persisted workflow position &amp; checkpoint history</h2></div><StatusBadge status={inspection.data.run_status ?? "not started"} /></div>
            <div className="pipeline-current"><span className="pipeline-index">CURRENT RECORD</span><div className="pipeline-current-marker"><span className="pulse-dot" /></div><div><strong>{inspection.data.current_stage.replaceAll("_", " ")}</strong><span>{inspection.data.run_status ? `Run ${inspection.data.run_status}` : "No workflow run recorded yet"}</span></div></div>

            {checkpoints.isLoading && <LoadingBlock label="Loading persisted checkpoints" />}
            {checkpoints.isError && <ErrorPanel message={checkpoints.error.message} onRetry={() => void checkpoints.refetch()} />}
            {checkpoints.data && checkpoints.data.length === 0 && (
              <p className="pipeline-note">No workflow checkpoints recorded yet.</p>
            )}
            {checkpoints.data && checkpoints.data.length > 0 && (
              <div className="log-table-wrap mt-3">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Step</th>
                      <th>Stage</th>
                      <th>Checksum</th>
                      <th>Recorded</th>
                    </tr>
                  </thead>
                  <tbody>
                    {checkpoints.data.map((cp) => (
                      <tr key={cp.id}>
                        <td className="number-cell">#{cp.step_index}</td>
                        <td className="log-event">{cp.stage.replaceAll("_", " ")}</td>
                        <td className="mono-cell" title={cp.checksum}>{cp.checksum.slice(0, 20)}</td>
                        <td>{formatDate(cp.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <div className="project-detail-grid">
            <section className="surface detail-section">
              <div className="section-header"><div><div className="section-kicker"><CheckCircle2 size={14} /> TASK EXECUTION</div><h2>Tasks</h2></div><span className="section-total">{tasks.data?.length ?? "—"}</span></div>
              {tasks.isLoading && <LoadingBlock label="Loading tasks" />}
              {tasks.isError && <ErrorPanel message={tasks.error.message} onRetry={() => void tasks.refetch()} />}
              {tasks.data && tasks.data.length === 0 && <EmptyPanel title="No tasks recorded" detail="Tasks will appear here after FRONTMAN plans this project." />}
              {tasks.data && tasks.data.length > 0 && (
                <div className="task-list">
                  {tasks.data.map((task) => {
                    const isSelected = selectedTaskId === task.id;
                    const canInspectDiff = Boolean(task.branch_name);
                    return (
                      <div key={task.id}>
                        <div className="task-row">
                          <span className="task-status-mark"><span className="status-dot" /></span>
                          <div className="task-copy">
                            <strong>{task.title}</strong>
                            <span>{task.branch_name ?? "No branch assigned"}{task.retry_count > 0 ? ` · ${task.retry_count} retries` : ""}</span>
                          </div>
                          <StatusBadge status={task.status} />
                          {canInspectDiff && (
                            <Button
                              size="small"
                              onClick={() => setSelectedTaskId(isSelected ? null : task.id)}
                              aria-expanded={isSelected}
                            >
                              <GitCompare size={13} />
                              {isSelected ? "Hide diff" : "Diff"}
                            </Button>
                          )}
                        </div>
                        {isSelected && (
                          <div className="rounded border border-[var(--border)] bg-[var(--surface-raised)] p-3 my-2 text-xs">
                            {taskDiff.isLoading && <LoadingBlock label="Loading task diff" />}
                            {taskDiff.isError && <ErrorPanel message={taskDiff.error.message} onRetry={() => void taskDiff.refetch()} />}
                            {taskDiff.data && (
                              <div className="space-y-2">
                                <div className="flex flex-wrap items-center justify-between gap-2 text-[var(--text-secondary)]">
                                  <span><code>{taskDiff.data.branch_name}</code> → <code>{taskDiff.data.base_branch}</code></span>
                                  <span>{taskDiff.data.changed_files.length} changed file(s)</span>
                                </div>
                                {taskDiff.data.changed_files.length > 0 && (
                                  <ul className="list-disc pl-4 text-[var(--text-muted)] font-mono">
                                    {taskDiff.data.changed_files.map((file) => (
                                      <li key={file}>{file}</li>
                                    ))}
                                  </ul>
                                )}
                                {taskDiff.data.diff_stat && (
                                  <pre className="overflow-x-auto rounded border border-[var(--border-soft)] bg-[var(--canvas)] p-2 font-mono text-[11px] text-[var(--text-secondary)]">{taskDiff.data.diff_stat}</pre>
                                )}
                                {taskDiff.data.patch && (
                                  <pre className="max-h-72 overflow-auto rounded border border-[var(--border-soft)] bg-[var(--canvas)] p-2 font-mono text-[11px] text-[var(--text)]">{taskDiff.data.patch}</pre>
                                )}
                                {taskDiff.data.truncated && (
                                  <div className="text-[11px] text-[var(--amber)]">Diff patch truncated to configured limit.</div>
                                )}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>

            <section className="surface detail-section">
              <div className="section-header"><div><div className="section-kicker"><FileCheck2 size={14} /> FACTORY OUTPUT</div><h2>Artifacts</h2></div><span className="section-total">{artifacts.data?.length ?? "—"}</span></div>
              {artifacts.isLoading && <LoadingBlock label="Checking artifact records" />}
              {artifacts.isError && <ErrorPanel message={artifacts.error.message} onRetry={() => void artifacts.refetch()} />}
              {artifacts.data && artifacts.data.length === 0 && <EmptyPanel title="No artifacts recorded" detail="Generated specifications and reports will appear here." />}
              {artifacts.data && artifacts.data.length > 0 && (
                <div className="artifact-list">
                  {artifacts.data.map((artifact) => {
                    const isOpen = selectedArtifactId === artifact.id;
                    return (
                      <div key={artifact.id}>
                        <div className="artifact-row">
                          <span className="artifact-icon"><FileCheck2 size={15} /></span>
                          <div className="artifact-copy">
                            <strong>{artifact.type.replaceAll("_", " ")} <small>v{artifact.version}</small></strong>
                            <span className="artifact-checksum">{artifact.checksum}</span>
                          </div>
                          <span className={`integrity-tag ${artifact.integrity_valid ? "integrity-good" : "integrity-bad"}`}>
                            {artifact.integrity_valid ? "verified" : "invalid"}
                          </span>
                          <Button
                            size="small"
                            onClick={() => setSelectedArtifactId(isOpen ? null : artifact.id)}
                            aria-expanded={isOpen}
                          >
                            {isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                            {isOpen ? "Hide" : "View"}
                          </Button>
                        </div>
                        {isOpen && (
                          <div className="rounded border border-[var(--border)] bg-[var(--surface-raised)] p-3 my-2 text-xs">
                            {artifactDetail.isLoading && <LoadingBlock label="Loading persisted artifact content" />}
                            {artifactDetail.isError && <ErrorPanel message={artifactDetail.error.message} onRetry={() => void artifactDetail.refetch()} />}
                            {artifactDetail.data && (
                              <div className="space-y-2">
                                <div className="flex flex-wrap items-center justify-between gap-2 text-[var(--text-muted)]">
                                  <span>Recorded {formatDate(artifactDetail.data.created_at)}</span>
                                  <span>Approved: {artifactDetail.data.is_approved ? "yes" : "no"}</span>
                                </div>
                                <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded border border-[var(--border-soft)] bg-[var(--canvas)] p-3 font-mono text-[11px] text-[var(--text)]">{artifactDetail.data.content}</pre>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>

          <section className="surface detail-section project-activity-section">
            <div className="section-header">
              <div><div className="section-kicker"><CheckCircle2 size={14} /> QUALITY GATES</div><h2>Verification evidence</h2></div>
              <span className="section-total">{verification.data?.length ?? "—"}</span>
            </div>
            {verification.isLoading && <LoadingBlock label="Loading persisted verification evidence" />}
            {verification.isError && <ErrorPanel message={verification.error.message} onRetry={() => void verification.refetch()} />}
            {verification.data && verification.data.length === 0 && (
              <EmptyPanel title="No verification evidence recorded" detail="Persisted pytest, ruff, and mypy check evidence will appear here after task verification." />
            )}
            {verification.data && verification.data.length > 0 && (
              <div className="space-y-3">
                {verification.data.map((item) => (
                  <div key={item.artifact_id} className="rounded border border-[var(--border-soft)] bg-[var(--surface-raised)] p-3 text-xs space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <StatusBadge status={item.decision} />
                        <strong>Evidence v{item.version}</strong>
                        <span className={`integrity-tag ${item.integrity_valid ? "integrity-good" : "integrity-bad"}`}>
                          {item.integrity_valid ? "verified" : "invalid"}
                        </span>
                      </div>
                      <span className="text-[var(--text-muted)]">{formatDate(item.created_at)}</span>
                    </div>
                    {item.summary && <p className="text-[var(--text-secondary)] m-0">{item.summary}</p>}
                    {item.checks.length > 0 && (
                      <div className="flex flex-wrap gap-2">
                        {item.checks.map((check, idx) => (
                          <span key={`${check.name}-${idx}`} className="inline-flex items-center gap-1.5 rounded border border-[var(--border)] bg-[var(--canvas)] px-2 py-1 font-mono text-[11px]">
                            <span>{check.name}:</span>
                            <StatusBadge status={check.status} />
                            {check.returncode !== undefined && check.returncode !== null && (
                              <span className="text-[var(--text-muted)]">(rc={check.returncode})</span>
                            )}
                          </span>
                        ))}
                      </div>
                    )}
                    {item.missing_capabilities.length > 0 && (
                      <div className="text-[11px] text-[var(--amber)]">
                        Missing capabilities: {item.missing_capabilities.join(", ")}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="surface detail-section project-activity-section">
            <div className="section-header"><div><div className="section-kicker"><Activity size={14} /> RECORDED EVENTS</div><h2>Execution log</h2></div><Link href="/approvals" className="quiet-action">Approval queue <ArrowUpRight size={14} /></Link></div>
            {logs.isLoading && <LoadingBlock label="Loading execution events" />}
            {logs.isError && <ErrorPanel message={logs.error.message} onRetry={() => void logs.refetch()} />}
            {logs.data && logs.data.length === 0 && <EmptyPanel title="No execution events" detail="Persisted workflow activity will be listed here." />}
            {logs.data && logs.data.length > 0 && <div className="log-table-wrap"><table className="data-table"><thead><tr><th>Event</th><th>Actor</th><th>State</th><th>Time</th></tr></thead><tbody>{logs.data.map((entry) => <tr key={entry.id}><td className="log-event">{entry.action_or_event.replaceAll("_", " ")}</td><td>{entry.actor}</td><td><StatusBadge status={entry.status_or_decision} /></td><td>{formatDate(entry.created_at)}</td></tr>)}</tbody></table></div>}
          </section>

          <section className="surface detail-section project-activity-section">
            <div className="section-header"><div><div className="section-kicker"><ShieldCheck size={14} /> SECURITY AUDIT</div><h2>Security findings</h2></div><span className="section-total">{securityLogs.data?.length ?? "—"}</span></div>
            {securityLogs.isLoading && <LoadingBlock label="Loading security audit records" />}
            {securityLogs.isError && <ErrorPanel message={securityLogs.error.message} onRetry={() => void securityLogs.refetch()} />}
            {securityLogs.data && securityLogs.data.length === 0 && <EmptyPanel title="No security audit records" detail="Recorded security review findings will be shown here." />}
            {securityLogs.data && securityLogs.data.length > 0 && <div className="log-table-wrap"><table className="data-table"><thead><tr><th>Finding</th><th>Actor</th><th>Severity</th><th>Decision</th><th>Time</th></tr></thead><tbody>{securityLogs.data.map((entry) => <tr key={entry.id}><td className="log-event">{entry.action_or_event.replaceAll("_", " ")}</td><td>{entry.actor}</td><td><StatusBadge status={entry.severity} /></td><td><StatusBadge status={entry.status_or_decision} /></td><td>{formatDate(entry.created_at)}</td></tr>)}</tbody></table></div>}
          </section>
        </>
      )}
    </AppShell>
  );
}

function SummaryCell({ label, value, icon: Icon, detail }: { label: string; value: string; icon: LucideIcon; detail?: string }) {
  return <div className="summary-cell"><span className="summary-icon"><Icon size={16} /></span><div><span className="summary-label">{label}</span><strong>{value}</strong>{detail && <small>{detail} estimated</small>}</div></div>;
}
