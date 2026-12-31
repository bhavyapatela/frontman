import { AlertTriangle, ArrowUpRight, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";

export function LoadingBlock({ label = "Loading factory data" }: { label?: string }) {
  return (
    <div className="loading-panel" role="status" aria-live="polite">
      <span className="loader-ring" />
      <span>{label}</span>
    </div>
  );
}

export function ErrorPanel({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="error-panel" role="alert">
      <span className="error-icon"><AlertTriangle size={18} /></span>
      <div className="error-copy"><strong>Couldn’t load this view</strong><span>{message}</span></div>
      <Button size="small" onClick={onRetry}><RefreshCw size={14} /> Retry</Button>
    </div>
  );
}

export function EmptyPanel({ title, detail, href, action }: { title: string; detail: string; href?: string; action?: string }) {
  return (
    <div className="empty-panel">
      <div className="empty-mark"><ArrowUpRight size={18} /></div>
      <strong>{title}</strong>
      <p>{detail}</p>
      {href && action && <a className="text-link" href={href}>{action}<ArrowUpRight size={14} /></a>}
    </div>
  );
}
