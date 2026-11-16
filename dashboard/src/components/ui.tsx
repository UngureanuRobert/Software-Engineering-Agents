import { useCallback, useEffect, useRef, useState } from "react";

import type { Node } from "../api";

const TONE: Record<string, string> = {
  delivered: "b-ok",
  succeeded: "b-ok",
  approved: "b-ok",
  approve: "b-ok",
  finished: "b-idle",
  running: "b-info",
  created: "b-idle",
  pending: "b-warn",
  awaiting_approval: "b-warn",
  awaiting_clarification: "b-warn",
  needs_clarification: "b-warn",
  request_changes: "b-warn",
  skipped: "b-warn",
  escalated: "b-bad",
  failed: "b-bad",
  rejected: "b-bad",
  reject: "b-bad",
  cancelled: "b-idle",
  expired: "b-idle",
};

export function Badge({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="muted">—</span>;
  return <span className={`badge ${TONE[value] ?? "b-idle"}`}>{value.replace(/_/g, " ")}</span>;
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className="error">{error instanceof Error ? error.message : String(error)}</div>;
}

export function when(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

export function duration(start: string | null | undefined, end: string | null | undefined): string {
  if (!start) return "—";
  const ms = (end ? new Date(end) : new Date()).getTime() - new Date(start).getTime();
  if (ms < 0 || Number.isNaN(ms)) return "—";
  const s = Math.round(ms / 1000);
  return s < 90 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function usd(value: number | undefined): string {
  return value === undefined ? "—" : `$${value.toFixed(value < 1 ? 4 : 2)}`;
}

/** Load data, refresh on an interval while ``live`` is true. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[], refreshMs = 0, live = true) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const loadRef = useRef(load);
  loadRef.current = load;
  const reload = useCallback(async () => {
    try {
      setData(await loadRef.current());
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, []);
  useEffect(() => {
    setData(null);
    void reload();
  }, deps);
  useEffect(() => {
    if (!refreshMs || !live) return;
    const timer = window.setInterval(() => void reload(), refreshMs);
    return () => window.clearInterval(timer);
  }, [refreshMs, live, reload]);
  return { data, error, reload };
}

/** Columns are steps that ran one after another; nodes stacked in a column overlapped in time (parallel). */
export function layers(nodes: Node[]): Node[][] {
  const started = nodes.filter((n) => n.started_at).sort((a, b) => a.started_at!.localeCompare(b.started_at!));
  const out: Node[][] = [];
  let current: Node[] = [];
  let currentEnd = "";
  for (const node of started) {
    if (current.length && node.started_at! < currentEnd) {
      current.push(node);
      if ((node.finished_at ?? "9999") > currentEnd) currentEnd = node.finished_at ?? "9999";
    } else {
      if (current.length) out.push(current);
      current = [node];
      currentEnd = node.finished_at ?? "9999";
    }
  }
  if (current.length) out.push(current);
  const waiting = nodes.filter((n) => !n.started_at);
  if (waiting.length) out.push(waiting);
  return out;
}

export function TaskGraph({
  nodes,
  selected,
  onSelect,
}: {
  nodes: Node[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  if (!nodes.length) return <p className="muted">No nodes yet.</p>;
  const columns = layers(nodes);
  return (
    <div className="graph" role="list" aria-label="task graph">
      {columns.map((column, i) => (
        <div key={column.map((n) => n.id).join()} style={{ display: "contents" }}>
          {i > 0 && <span className="arrow" aria-hidden="true">→</span>}
          <div className="col">
            {column.map((node) => (
              <button
                key={node.id}
                type="button"
                role="listitem"
                className={`node s-${node.status} ${selected === node.id ? "selected" : ""}`}
                onClick={() => onSelect(node.id)}
                title={node.error || node.summary}
              >
                <div className="kind">
                  {node.kind.replace(/_/g, " ")}
                  {node.attempt > 1 ? ` #${node.attempt}` : ""}
                </div>
                <div className="meta">
                  {node.agent} · {node.status}
                  {node.lane !== "main" ? ` · ${node.lane}` : ""}
                </div>
                <div className="meta">
                  {duration(node.started_at, node.finished_at)}
                  {node.llm_calls ? ` · ${node.llm_calls} calls` : ""}
                  {node.tool_calls ? ` · ${node.tool_calls} tools` : ""}
                </div>
              </button>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

export function DiffView({ text }: { text: string }) {
  if (!text.trim()) return <p className="muted">No changes yet.</p>;
  const lines = text.split("\n");
  return (
    <div className="diff mono">
      {lines.map((line, i) => {
        let cls = "";
        if (line.startsWith("diff --git")) cls = "file";
        else if (line.startsWith("@@")) cls = "hunk";
        else if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
        else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
        return (
          <div key={i} className={cls}>
            {line || " "}
          </div>
        );
      })}
    </div>
  );
}
