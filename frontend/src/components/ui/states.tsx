import { AlertTriangle, Inbox, Loader2 } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError, describe } from "../../api/client";
import { Button } from "./primitives";

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 py-8 text-sm text-zinc-400">
      <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> {label}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-zinc-800 py-10 text-center">
      <Inbox className="h-6 w-6 text-zinc-600" aria-hidden />
      <p className="text-sm font-medium text-zinc-300">{title}</p>
      {children && <div className="max-w-md text-sm text-zinc-500">{children}</div>}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const requestId = error instanceof ApiError ? error.requestId : null;
  const code = error instanceof ApiError ? error.code : null;
  return (
    <div role="alert" className="flex flex-col gap-2 rounded-lg border border-rose-500/30 bg-rose-500/5 p-4 text-sm text-rose-200">
      <div className="flex items-center gap-2 font-medium">
        <AlertTriangle className="h-4 w-4" aria-hidden /> {describe(error)}
      </div>
      {(code || requestId) && (
        <div className="font-mono text-xs text-rose-300/80">
          {code && <>code {code}</>} {requestId && <>· request {requestId}</>}
        </div>
      )}
      {onRetry && (
        <div>
          <Button onClick={onRetry}>Retry</Button>
        </div>
      )}
    </div>
  );
}

/** Render loading, error and empty states consistently, then the content. */
export function Async<T>({ resource, empty, children }: {
  resource: { data: T | null; error: unknown; loading: boolean; reload: () => void };
  empty?: (data: T) => ReactNode | null;
  children: (data: T) => ReactNode;
}) {
  if (resource.error && !resource.data) return <ErrorState error={resource.error} onRetry={resource.reload} />;
  if (resource.data === null) return <Loading />;
  const e = empty?.(resource.data);
  return <>{e ?? children(resource.data)}</>;
}
