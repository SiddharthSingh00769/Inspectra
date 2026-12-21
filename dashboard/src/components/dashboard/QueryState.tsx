import { AlertCircle, Inbox, type LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** Placeholder rows while data loads. */
export function Loading({ label = "Loading...", rows = 3 }: { label?: string; rows?: number }) {
  return (
    <div className="space-y-2.5 py-2" role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton
          key={index}
          className="h-9"
          style={{ opacity: 1 - index * 0.22 }}
        />
      ))}
      <span className="sr-only">{label}</span>
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry?: () => void;
}) {
  const message =
    error instanceof Error ? error.message : "Something went wrong.";

  return (
    <div className="flex flex-col items-start gap-3 rounded-xl border border-decision-fail/25 bg-decision-fail/10 p-4 text-sm text-decision-fail sm:flex-row sm:items-center">
      <AlertCircle className="h-5 w-5 shrink-0" />
      <p className="flex-1 break-words">{message}</p>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

export function EmptyState({
  icon: Icon = Inbox,
  title,
  description,
  children,
}: {
  icon?: LucideIcon;
  title: string;
  description?: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-foreground/10 bg-foreground/2 px-6 py-10 text-center">
      <div className="mb-1 flex size-11 items-center justify-center rounded-xl bg-foreground/5 ring-1 ring-foreground/10">
        <Icon className="size-5 text-muted-foreground" />
      </div>
      <p className="text-sm font-medium">{title}</p>
      {description && (
        <p className="max-w-sm text-xs text-muted-foreground">{description}</p>
      )}
      {children}
    </div>
  );
}

export function PageHeader({
  title,
  description,
  icon: Icon,
  actions,
}: {
  title: string;
  description: string;
  icon?: LucideIcon;
  actions?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
      <div className="flex min-w-0 items-start gap-3.5">
        {Icon && (
          <div className="hidden size-11 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-primary/25 to-chart-2/20 ring-1 ring-foreground/10 sm:flex">
            <Icon className="size-5 text-primary" />
          </div>
        )}
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold sm:text-3xl">{title}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{description}</p>
        </div>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function formatLabel(value: string) {
  return value.replaceAll("_", " ");
}

export function formatDate(value: string) {
  return new Date(value).toLocaleString();
}

/** "3 min ago", "2 h ago", or the date for older times. */
export function formatRelative(value: string, now = Date.now()) {
  const seconds = Math.round((now - Date.parse(value)) / 1000);
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 45) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.round(seconds / 3600)} h ago`;
  return new Date(value).toLocaleDateString();
}
