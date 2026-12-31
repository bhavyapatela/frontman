export function StatusBadge({ status }: { status: string | null | undefined }) {
  const normalized = (status ?? "unknown").toLowerCase().replaceAll("_", " ");
  const tone = normalized.includes("fail") || normalized.includes("blocked") || normalized.includes("reject") || normalized.includes("critical") || normalized.includes("high")
    ? "status-red"
    : normalized.includes("pending") || normalized.includes("wait")
      ? "status-amber"
      : normalized.includes("complete") || normalized.includes("approved") || normalized === "delivered"
        ? "status-green"
        : normalized.includes("running") || normalized.includes("implement") || normalized.includes("verify")
          ? "status-blue"
          : "status-neutral";

  return <span className={`status-badge ${tone}`}><span className="status-dot" />{normalized}</span>;
}
