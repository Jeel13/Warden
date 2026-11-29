import type { ReactNode } from "react";
import { navigate } from "../../lib/router";

export interface Column<T> {
  header: ReactNode;
  cell: (row: T) => ReactNode;
  className?: string;
}

export function Table<T>({ rows, columns, rowKey, href, label }: {
  rows: T[]; columns: Column<T>[]; rowKey: (row: T) => string; href?: (row: T) => string; label: string;
}) {
  return (
    <div className="overflow-x-auto rounded-lg border border-zinc-800">
      <table className="w-full min-w-[640px] text-left text-sm" aria-label={label}>
        <thead className="bg-zinc-900 text-xs uppercase tracking-wide text-zinc-500">
          <tr>
            {columns.map((c, i) => (
              <th key={i} scope="col" className={`px-3 py-2 font-medium ${c.className ?? ""}`}>{c.header}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-zinc-800/80">
          {rows.map((row) => {
            const to = href?.(row);
            return (
              <tr
                key={rowKey(row)}
                className={to ? "cursor-pointer hover:bg-zinc-800/40" : ""}
                onClick={to ? (e) => { if (!(e.target as HTMLElement).closest("a,button")) navigate(to); } : undefined}
              >
                {columns.map((c, i) => (
                  <td key={i} className={`px-3 py-2 align-top ${c.className ?? ""}`}>{c.cell(row)}</td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Pagination({ offset, size, count, onChange }: { offset: number; size: number; count: number; onChange: (offset: number) => void }) {
  return (
    <div className="mt-3 flex items-center justify-between text-xs text-zinc-500">
      <span>{count === 0 ? "No rows" : `Rows ${offset + 1}–${offset + count}`}</span>
      <div className="flex gap-2">
        <button type="button" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - size))}
          className="rounded border border-zinc-800 px-2 py-1 text-zinc-300 disabled:opacity-40">Previous</button>
        <button type="button" disabled={count < size} onClick={() => onChange(offset + size)}
          className="rounded border border-zinc-800 px-2 py-1 text-zinc-300 disabled:opacity-40">Next</button>
      </div>
    </div>
  );
}
