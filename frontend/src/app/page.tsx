"use client";

import { useQuery } from "@tanstack/react-query";
import { motion } from "motion/react";
import {
  ArrowRight,
  ArrowUpRight,
  CircleDollarSign,
  CirclePlay,
  CircleStop,
  ClipboardCheck,
  FolderKanban,
  GitBranch,
  ListChecks,
  Plus,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Timer,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AppShell } from "@/components/app-shell";
import { EmptyPanel, ErrorPanel, LoadingBlock } from "@/components/feedback";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { api, formatCurrency, formatDate, formatNumber, type LogEntry, type TokenUsage } from "@/lib/api";

export default function DashboardPage() {
  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 15_000 });
  const projectIds = overview.data?.projects.map((project) => project.id) ?? [];
  const activity = useQuery({
    queryKey: ["activity", projectIds],
    enabled: overview.isSuccess,
    queryFn: async () => {
      const entries = await Promise.all(
        projectIds.map(async (id) => {
          const [execution, security] = await Promise.all([
            api.logs(id, false, 8),
            api.logs(id, true, 8),
          ]);
          return [...execution, ...security];
        }),
      );
      return entries.flat().sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at)).slice(0, 8);
    },
    refetchInterval: 15_000,
  });
  const usage = useQuery({
    queryKey: ["usage-history", projectIds],
    enabled: overview.isSuccess,
    queryFn: async () => {
      const records = await Promise.all(projectIds.map((id) => api.usage(id, 500)));
      return records.flat();
    },
    refetchInterval: 30_000,
  });

  return (
    <AppShell>
      <div className="page-heading">
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />FACTORY CONTROL</div>
          <h1>Overview</h1>
          <p className="page-subtitle">A live readout of your local software factory.</p>
        </div>
        <div className="heading-actions">
          <Button onClick={() => { void overview.refetch(); void activity.refetch(); }}>
            <RefreshCw size={15} /> Refresh
          </Button>
          <Link href="/projects?new=1" className="button button-primary"><Plus size={16} /> New project</Link>
        </div>
      </div>

      {overview.isLoading && <LoadingBlock />}
      {overview.isError && <ErrorPanel message={overview.error.message} onRetry={() => void overview.refetch()} />}
      {overview.data && (
        <>
          <section className="metrics-grid" aria-label="Factory metrics">
            <Metric icon={FolderKanban} label="Projects" value={formatNumber(overview.data.totals.projects)} hint={`${formatNumber(overview.data.totals.active_projects)} active`} tone="violet" />
            <Metric icon={Workflow} label="Running workflows" value={formatNumber(overview.data.totals.running_workflows)} hint="Persisted active runs" tone="blue" />
            <Metric icon={ClipboardCheck} label="Pending approvals" value={formatNumber(overview.data.totals.pending_approvals)} hint="Needs your review" tone="amber" />
            <Metric icon={ListChecks} label="Tasks completed" value={formatNumber(overview.data.totals.completed_tasks)} hint={`${formatNumber(overview.data.totals.failed_tasks)} failed`} tone="green" />
            <Metric icon={Sparkles} label="Tokens used" value={formatNumber(overview.data.totals.total_tokens)} hint="Across all projects" tone="cyan" />
            <Metric icon={CircleDollarSign} label="Estimated cost" value={formatCurrency(overview.data.estimated_cost_usd)} hint="Recorded provider usage" tone="rose" />
          </section>

          <div className="dashboard-grid">
            <motion.section className="surface active-runs-panel" initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.25 }}>
              <div className="section-header">
                <div><div className="section-kicker"><CirclePlay size={14} /> EXECUTION</div><h2>Active factory runs</h2></div>
                <Link href="/projects" className="quiet-action">All projects <ArrowRight size={14} /></Link>
              </div>
              {overview.data.active_runs.length === 0 ? (
                <EmptyPanel title="Factory is idle" detail="No workflow runs are currently recorded as running." href="/projects" action="Open projects" />
              ) : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead><tr><th>Project</th><th>Current stage</th><th>State</th><th>Repository</th><th /></tr></thead>
                    <tbody>{overview.data.active_runs.map((run) => (
                      <tr key={run.project.id}>
                        <td><Link className="table-primary" href={`/projects/${run.project.id}`}>{run.project.name}</Link><span className="table-secondary">Updated {formatDate(run.project.updated_at)}</span></td>
                        <td><span className="stage-cell"><span className="pulse-dot" />{run.stage.replaceAll("_", " ")}</span></td>
                        <td><StatusBadge status={run.run_status} /></td>
                        <td className="mono-cell" title={run.project.repo_path}>{run.project.repo_path}</td>
                        <td><Link className="row-arrow" href={`/projects/${run.project.id}`} aria-label={`Open ${run.project.name}`}><ArrowUpRight size={16} /></Link></td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              )}
            </motion.section>

            <section className="surface activity-panel">
              <div className="section-header">
                <div><div className="section-kicker"><Timer size={14} /> OBSERVABILITY</div><h2>Recent activity</h2></div>
                <span className="live-indicator"><span className="pulse-dot" />15s refresh</span>
              </div>
              {activity.isLoading && <LoadingBlock label="Loading persisted events" />}
              {activity.isError && <ErrorPanel message={activity.error.message} onRetry={() => void activity.refetch()} />}
              {activity.data && activity.data.length === 0 && <EmptyPanel title="No activity recorded" detail="Execution and security events will appear here after a workflow runs." />}
              {activity.data && activity.data.length > 0 && <ActivityList entries={activity.data} projects={overview.data.projects} />}
            </section>
          </div>

          <section className="surface usage-panel">
            <div className="section-header">
              <div><div className="section-kicker"><Sparkles size={14} /> RESOURCE USAGE</div><h2>Recorded tokens over time</h2></div>
              {usage.data && <span className="section-total">{formatNumber(usage.data.length)} usage records</span>}
            </div>
            {usage.isLoading && <LoadingBlock label="Loading persisted token usage" />}
            {usage.isError && <ErrorPanel message={usage.error.message} onRetry={() => void usage.refetch()} />}
            {usage.data && usage.data.length === 0 && <EmptyPanel title="No token usage history" detail="Recorded provider usage will appear here after an agent call." />}
            {usage.data && usage.data.length > 0 && <UsageChart records={usage.data} />}
          </section>

          <section className="surface project-overview-panel">
            <div className="section-header">
              <div><div className="section-kicker"><GitBranch size={14} /> WORKSPACE</div><h2>Projects</h2></div>
              <Link href="/projects" className="quiet-action">View projects <ArrowRight size={14} /></Link>
            </div>
            {overview.data.projects.length === 0 ? (
              <EmptyPanel title="Start a factory project" detail="Register an existing repository to begin a real FRONTMAN workflow." href="/projects?new=1" action="Create a project" />
            ) : (
              <div className="project-grid">{overview.data.projects.slice(0, 4).map((project) => (
                <Link className="project-card" href={`/projects/${project.id}`} key={project.id}>
                  <div className="project-card-top"><span className="project-icon"><GitBranch size={16} /></span><StatusBadge status={project.lifecycle_stage} /><ArrowUpRight size={15} className="project-open-icon" /></div>
                  <strong>{project.name}</strong>
                  <span className="project-path">{project.repo_path}</span>
                  <div className="project-card-foot"><span>Budget</span><span>{formatNumber(project.token_budget)} tokens</span></div>
                </Link>
              ))}</div>
            )}
          </section>

          {overview.data.totals.failed_tasks > 0 && (
            <div className="notice-strip"><ShieldAlert size={17} /><span><strong>{formatNumber(overview.data.totals.failed_tasks)} failed tasks</strong> are recorded across your projects.</span><Link href="/projects">Review project state <ArrowRight size={14} /></Link></div>
          )}
        </>
      )}
    </AppShell>
  );
}

function Metric({ icon: Icon, label, value, hint, tone }: { icon: LucideIcon; label: string; value: string; hint: string; tone: string }) {
  return (
    <div className="metric-card">
      <div className={`metric-icon metric-${tone}`}><Icon size={17} strokeWidth={1.8} /></div>
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      <div className="metric-hint">{hint}</div>
    </div>
  );
}

function ActivityList({ entries, projects }: { entries: LogEntry[]; projects: { id: string; name: string }[] }) {
  const names = new Map(projects.map((project) => [project.id, project.name]));
  return (
    <div className="activity-list">
      {entries.map((entry) => (
        <div className="activity-row" key={entry.id}>
          <span className={`activity-marker ${entry.category === "security" ? "activity-security" : "activity-execution"}`}>
            {entry.category === "security" ? <ShieldAlert size={14} /> : <CircleStop size={13} />}
          </span>
          <div className="activity-copy">
            <strong>{entry.action_or_event.replaceAll("_", " ")}</strong>
            <span><Link href={`/projects/${entry.project_id}`}>{names.get(entry.project_id) ?? "Project"}</Link> · {entry.actor}</span>
          </div>
          <div className="activity-meta"><StatusBadge status={entry.status_or_decision} /><time dateTime={entry.created_at}>{formatDate(entry.created_at)}</time></div>
        </div>
      ))}
    </div>
  );
}

function UsageChart({ records }: { records: TokenUsage[] }) {
  const daily = new Map<string, number>();
  for (const record of records) {
    const day = new Date(record.created_at).toISOString().slice(0, 10);
    daily.set(day, (daily.get(day) ?? 0) + record.total_tokens);
  }
  const data = [...daily.entries()]
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([day, tokens]) => ({ day, tokens }));

  return (
    <div className="usage-chart" role="img" aria-label="Daily token usage from persisted provider records">
      <ResponsiveContainer width="100%" height={210}>
        <AreaChart data={data} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
          <defs>
            <linearGradient id="token-area" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#7daaff" stopOpacity={0.24} />
              <stop offset="100%" stopColor="#7daaff" stopOpacity={0.01} />
            </linearGradient>
          </defs>
          <CartesianGrid stroke="var(--border-soft)" strokeDasharray="3 5" vertical={false} />
          <XAxis dataKey="day" tickFormatter={(day: string) => new Date(`${day}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })} tick={{ fill: "var(--text-muted)", fontSize: 9 }} axisLine={false} tickLine={false} minTickGap={28} />
          <YAxis tickFormatter={(value: number) => formatCompact(value)} tick={{ fill: "var(--text-muted)", fontSize: 9 }} axisLine={false} tickLine={false} width={42} />
          <Tooltip
            labelFormatter={(day) => new Date(`${String(day)}T00:00:00`).toLocaleDateString()}
            formatter={(value) => [formatNumber(Number(value)), "Tokens"]}
            contentStyle={{ background: "var(--surface-raised)", border: "1px solid var(--border)", borderRadius: 7, color: "var(--text)", fontSize: 10 }}
          />
          <Area type="monotone" dataKey="tokens" stroke="#7daaff" strokeWidth={2} fill="url(#token-area)" activeDot={{ r: 3 }} />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

function formatCompact(value: number): string {
  return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(value);
}
