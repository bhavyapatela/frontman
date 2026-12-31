"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, FolderGit2, Plus, Search, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { AppShell } from "@/components/app-shell";
import { EmptyPanel, ErrorPanel, LoadingBlock } from "@/components/feedback";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { api, formatDate, formatNumber } from "@/lib/api";

const projectSchema = z.object({
  name: z.string().trim().min(1, "Enter a project name").max(255),
  repo_path: z.string().trim().min(1, "Enter a repository path").max(1024),
  token_budget: z.number().int().positive("Budget must be greater than zero"),
});

type ProjectForm = z.infer<typeof projectSchema>;

export default function ProjectsPage() {
  const [search, setSearch] = useState("");
  const [showForm, setShowForm] = useState(false);
  const queryClient = useQueryClient();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects, refetchInterval: 20_000 });
  const form = useForm<ProjectForm>({
    resolver: zodResolver(projectSchema),
    defaultValues: { name: "", repo_path: "", token_budget: 100_000 },
  });
  const createProject = useMutation({
    mutationFn: api.createProject,
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["overview"] }),
      ]);
      form.reset({ name: "", repo_path: "", token_budget: 100_000 });
      setShowForm(false);
    },
  });

  useEffect(() => {
    setShowForm(new URLSearchParams(window.location.search).get("new") === "1");
  }, []);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (projects.data ?? []).filter((project) =>
      `${project.name} ${project.repo_path} ${project.lifecycle_stage}`.toLowerCase().includes(needle),
    );
  }, [projects.data, search]);

  return (
    <AppShell>
      <div className="page-heading">
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />FACTORY WORKSPACE</div>
          <h1>Projects</h1>
          <p className="page-subtitle">Repositories registered with FRONTMAN and their persisted lifecycle state.</p>
        </div>
        <Button variant="primary" onClick={() => { setShowForm((value) => !value); createProject.reset(); }}>
          {showForm ? <X size={16} /> : <Plus size={16} />}{showForm ? "Close form" : "New project"}
        </Button>
      </div>

      {showForm && (
        <section className="surface form-panel">
          <div className="section-header">
            <div><div className="section-kicker"><FolderGit2 size={14} /> REGISTER REPOSITORY</div><h2>Create project</h2></div>
          </div>
          <form className="project-form" onSubmit={form.handleSubmit((values) => createProject.mutate(values))}>
            <label className="form-field"><span>Project name</span><input autoFocus placeholder="e.g. payments-service" {...form.register("name")} />{form.formState.errors.name && <small className="field-error">{form.formState.errors.name.message}</small>}</label>
            <label className="form-field form-field-wide"><span>Repository path</span><input placeholder="C:\\work\\payments-service" {...form.register("repo_path")} />{form.formState.errors.repo_path && <small className="field-error">{form.formState.errors.repo_path.message}</small>}</label>
            <label className="form-field"><span>Token budget</span><input type="number" min="1" step="1" {...form.register("token_budget", { valueAsNumber: true })} />{form.formState.errors.token_budget && <small className="field-error">{form.formState.errors.token_budget.message}</small>}</label>
            <div className="form-submit"><Button type="submit" variant="primary" disabled={createProject.isPending}>{createProject.isPending ? "Registering…" : "Register project"}</Button></div>
          </form>
          {createProject.isError && <div className="inline-error" role="alert">{createProject.error.message}</div>}
          <p className="form-footnote">The repository must already exist on this machine. FRONTMAN stores the resolved path with the project.</p>
        </section>
      )}

      <section className="surface projects-panel">
        <div className="list-toolbar">
          <div className="list-count">{projects.data ? `${formatNumber(projects.data.length)} projects` : "Project registry"}</div>
          <label className="search-box"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search projects" aria-label="Search projects" /></label>
        </div>
        {projects.isLoading && <LoadingBlock />}
        {projects.isError && <ErrorPanel message={projects.error.message} onRetry={() => void projects.refetch()} />}
        {projects.data && projects.data.length === 0 && <EmptyPanel title="No projects registered" detail="Register an existing local repository to start a FRONTMAN workflow." />}
        {projects.data && projects.data.length > 0 && filtered.length === 0 && <EmptyPanel title="No matching projects" detail="Try a different name, repository path, or lifecycle stage." />}
        {filtered.length > 0 && (
          <div className="table-wrap">
            <table className="data-table projects-table">
              <thead><tr><th>Project</th><th>Lifecycle</th><th>Token budget</th><th>Last updated</th><th /></tr></thead>
              <tbody>{filtered.map((project) => (
                <tr key={project.id}>
                  <td><Link className="project-name-cell" href={`/projects/${project.id}`}><span className="project-icon"><FolderGit2 size={15} /></span><span><strong>{project.name}</strong><small>{project.repo_path}</small></span></Link></td>
                  <td><StatusBadge status={project.lifecycle_stage} /></td>
                  <td className="number-cell">{formatNumber(project.token_budget)}</td>
                  <td>{formatDate(project.updated_at)}</td>
                  <td><Link className="row-arrow" href={`/projects/${project.id}`} aria-label={`Open ${project.name}`}><ArrowUpRight size={16} /></Link></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>
    </AppShell>
  );
}
