"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ShieldAlert, Workflow, X } from "lucide-react";
import { useMemo, useState } from "react";
import { AppShell } from "@/components/app-shell";
import { EmptyPanel, ErrorPanel, LoadingBlock } from "@/components/feedback";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { api, formatDate, type Gate } from "@/lib/api";

type ApprovalRow = Gate & { projectName: string };

export default function ApprovalsPage() {
  const queryClient = useQueryClient();
  const [feedback, setFeedback] = useState<Record<string, string>>({});
  const [validation, setValidation] = useState<Record<string, string>>({});
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects, refetchInterval: 15_000 });
  const approvals = useQuery({
    queryKey: ["pending-approvals", projects.data?.map((project) => project.id)],
    enabled: projects.isSuccess,
    queryFn: async () => {
      const rows = await Promise.all((projects.data ?? []).map(async (project) => {
        const gates = await api.approvals(project.id, true);
        return gates.map((gate) => ({ ...gate, projectName: project.name }));
      }));
      return rows.flat().sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
    },
    refetchInterval: 15_000,
  });
  const decision = useMutation({
    mutationFn: ({ id, approved, note }: { id: string; approved: boolean; note: string }) => api.decide(id, approved, note || undefined),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["pending-approvals"] }),
        queryClient.invalidateQueries({ queryKey: ["overview"] }),
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
      ]);
    },
  });

  const pending = useMemo(() => approvals.data ?? [], [approvals.data]);

  function resolve(gate: ApprovalRow, approved: boolean) {
    const note = feedback[gate.id]?.trim() ?? "";
    if (!approved && !note) {
      setValidation((current) => ({ ...current, [gate.id]: "Add a reason before rejecting this gate." }));
      return;
    }
    setValidation((current) => ({ ...current, [gate.id]: "" }));
    decision.mutate({ id: gate.id, approved, note });
  }

  return (
    <AppShell>
      <div className="page-heading">
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />HUMAN CONTROL</div>
          <h1>Approvals</h1>
          <p className="page-subtitle">Review persisted gates before FRONTMAN continues a workflow.</p>
        </div>
        {approvals.data && <div className="approval-counter"><strong>{approvals.data.length}</strong><span>pending review</span></div>}
      </div>

      {projects.isLoading && <LoadingBlock label="Loading project registry" />}
      {projects.isError && <ErrorPanel message={projects.error.message} onRetry={() => void projects.refetch()} />}
      {projects.data && approvals.isLoading && <LoadingBlock label="Loading persisted approval gates" />}
      {approvals.isError && <ErrorPanel message={approvals.error.message} onRetry={() => void approvals.refetch()} />}
      {approvals.data && pending.length === 0 && <EmptyPanel title="No pending approvals" detail="FRONTMAN has no approval gates waiting on a decision." />}
      {pending.length > 0 && (
        <div className="approval-list">
          {pending.map((gate) => (
            <section className="surface approval-card" key={gate.id}>
              <div className="approval-card-head">
                <div className={`approval-glyph ${gate.gate_type === "high_risk" ? "approval-glyph-risk" : ""}`}>
                  {gate.gate_type === "high_risk" ? <ShieldAlert size={18} /> : <Workflow size={18} />}
                </div>
                <div className="approval-title"><span className="approval-project">{gate.projectName}</span><h2>{gate.gate_type.replaceAll("_", " ")}</h2><span className="approval-meta">Requested {formatDate(gate.created_at)}</span></div>
                <StatusBadge status={gate.status} />
              </div>
              <div className="approval-context">
                <div><span>Gate ID</span><code>{gate.id}</code></div>
                <div><span>Scope</span><strong>{gate.task_id ? "Task-level approval" : "Project workflow"}</strong></div>
              </div>
              <label className="form-field approval-feedback"><span>Review note {gate.gate_type === "high_risk" && <em>High-risk operation</em>}</span><textarea rows={2} value={feedback[gate.id] ?? ""} onChange={(event) => setFeedback((current) => ({ ...current, [gate.id]: event.target.value }))} placeholder="Add context for this decision…" /></label>
              {validation[gate.id] && <small className="field-error">{validation[gate.id]}</small>}
              {decision.isError && decision.variables?.id === gate.id && <div className="inline-error">{decision.error.message}</div>}
              <div className="approval-actions">
                <span className="approval-help">Your decision is stored in the project approval record.</span>
                <div><Button variant="danger" onClick={() => resolve(gate, false)} disabled={decision.isPending}><X size={14} /> Reject</Button><Button variant="primary" onClick={() => resolve(gate, true)} disabled={decision.isPending}><Check size={15} /> Approve</Button></div>
              </div>
            </section>
          ))}
        </div>
      )}
    </AppShell>
  );
}
