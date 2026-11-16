import { api, type Json } from "../api";
import { Badge, ErrorBox, usd, useLoad, when } from "../components/ui";

function pct(value: unknown): string {
  return typeof value === "number" ? `${Math.round(value * 1000) / 10}%` : "—";
}

function Summary({ summary }: { summary: Json }) {
  const flat = Object.entries(summary).filter(([, v]) => typeof v !== "object" || v === null);
  const nested = Object.entries(summary).filter(([, v]) => typeof v === "object" && v !== null);
  return (
    <>
      <dl className="kv">
        {flat.map(([k, v]) => (
          <div key={k} style={{ display: "contents" }}>
            <dt>{k.replace(/_/g, " ")}</dt>
            <dd className="mono">{typeof v === "number" && v > 0 && v <= 1 && !Number.isInteger(v) ? pct(v) : String(v)}</dd>
          </div>
        ))}
      </dl>
      {nested.map(([k, v]) => (
        <div key={k} style={{ marginTop: 10 }}>
          <h2>{k.replace(/_/g, " ")}</h2>
          <pre className="block">{JSON.stringify(v, null, 2)}</pre>
        </div>
      ))}
    </>
  );
}

function TaskResults({ results }: { results: Json[] }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Task</th>
          <th>Category</th>
          <th>Outcome</th>
          <th>Resolved</th>
          <th>Hidden tests</th>
          <th>Repairs</th>
          <th>Cost</th>
        </tr>
      </thead>
      <tbody>
        {results.map((r, i) => (
          <tr key={`${String(r.task_id)}-${String(r.run ?? i)}`}>
            <td className="mono">{String(r.task_id)}</td>
            <td>{String(r.category ?? "")}</td>
            <td>
              <Badge value={r.outcome as string} />
            </td>
            <td>{r.resolved ? <Badge value="succeeded" /> : <Badge value="failed" />}</td>
            <td>
              {String(r.hidden_passed ?? 0)}/{String(r.hidden_total ?? 0)}
            </td>
            <td>{String(r.repairs ?? 0)}</td>
            <td>{usd(r.cost_usd as number | undefined)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ReviewResults({ results }: { results: Json[] }) {
  const judges = Object.keys((results[0]?.judgements as Json) ?? {});
  return (
    <table>
      <thead>
        <tr>
          <th>Case</th>
          <th>Kind</th>
          {judges.map((j) => (
            <th key={j}>{j}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {results.map((r) => {
          const js = r.judgements as Record<string, { verdict: string | null; correct: boolean; located: boolean }>;
          return (
            <tr key={String(r.case_id)}>
              <td className="mono">{String(r.case_id)}</td>
              <td>{String(r.kind)}</td>
              {judges.map((j) => (
                <td key={j}>
                  <Badge value={js[j]?.verdict ?? "—"} /> {js[j]?.correct ? "✓" : "✗"}
                  {js[j]?.located ? " located" : ""}
                </td>
              ))}
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function Benchmarks({ runId }: { runId?: string }) {
  const list = useLoad(() => api.benchmarks(), []);
  const run = useLoad(() => (runId ? api.benchmark(runId) : Promise.resolve(null)), [runId]);
  if (runId) {
    const data = run.data;
    const results = (data?.results ?? []) as Json[];
    const isReview = data?.kind === "review" || String(data?.run_id ?? "").startsWith("review-");
    return (
      <>
        <div className="row">
          <h1 className="mono">{runId}</h1>
          <span className="spacer" />
          <a href="#/benchmarks">All runs</a>
        </div>
        <ErrorBox error={run.error} />
        {data ? (
          <>
            <div className="grid2">
              <div className="panel">
                <h2>Summary</h2>
                <Summary summary={(data.summary ?? {}) as Json} />
              </div>
              <div className="panel">
                <h2>Configuration</h2>
                <pre className="block">{JSON.stringify(data.config, null, 2)}</pre>
                <p className="muted small">
                  {when(data.started_at)} → {when(data.finished_at)}
                </p>
              </div>
            </div>
            <div className="panel table-wrap">
              <h2>Results</h2>
              {isReview ? <ReviewResults results={results} /> : <TaskResults results={results} />}
            </div>
          </>
        ) : null}
      </>
    );
  }
  return (
    <>
      <h1>Benchmark runs</h1>
      <ErrorBox error={list.error} />
      <div className="panel table-wrap">
        <table>
          <thead>
            <tr>
              <th>Run</th>
              <th>Mode / judges</th>
              <th>Headline</th>
              <th>Status</th>
              <th>Started</th>
            </tr>
          </thead>
          <tbody>
            {list.data?.map((r) => {
              const s = r.summary as Json;
              const c = r.config as Json;
              const headline =
                s.task_success_rate !== undefined
                  ? `success ${pct(s.task_success_rate)}`
                  : s.combined
                    ? `review recall ${pct((s.combined as Json).defect_recall)}`
                    : s.deterministic
                      ? `deterministic recall ${pct((s.deterministic as Json).verdict_recall)}`
                      : "";
              return (
                <tr key={r.run_id}>
                  <td>
                    <a href={`#/benchmarks/${encodeURIComponent(r.run_id)}`} className="mono">
                      {r.run_id}
                    </a>
                  </td>
                  <td>{String(c.mode ?? (Array.isArray(c.judges) ? (c.judges as string[]).join(", ") : ""))}</td>
                  <td>{headline}</td>
                  <td>
                    <Badge value={r.status} />
                  </td>
                  <td className="small">{when(r.started_at)}</td>
                </tr>
              );
            })}
            {list.data && !list.data.length ? (
              <tr>
                <td colSpan={5} className="muted">
                  No runs yet: engineering-agents bench run / engineering-agents bench review.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </>
  );
}
