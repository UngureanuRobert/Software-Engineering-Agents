import { useEffect, useMemo, useState } from "react";

import { api, followEvents, type Json, type TaskEvent, type TaskState, type ValidationReport, type Verdict } from "../api";
import { go } from "../App";
import { Badge, DiffView, ErrorBox, TaskGraph, duration, usd, useLoad, when } from "../components/ui";

const TABS = ["timeline", "diff", "tests", "review", "requirements", "pr", "trace"] as const;
type Tab = (typeof TABS)[number];

function Timeline({ events }: { events: TaskEvent[] }) {
  if (!events.length) return <p className="muted">No events yet.</p>;
  return (
    <div className="timeline">
      {[...events].reverse().map((e) => (
        <div key={e.seq} className="ev">
          <span className="muted mono">#{e.seq}</span>
          <span>
            <strong>{e.type.replace(/_/g, " ")}</strong>
            <div className="muted small">
              {new Date(e.ts).toLocaleTimeString()} · {e.actor}
            </div>
          </span>
          <span className="payload mono small muted" style={{ overflowWrap: "anywhere" }}>
            {Object.keys(e.payload).length ? JSON.stringify(e.payload) : ""}
          </span>
        </div>
      ))}
    </div>
  );
}

function Report({ title, report }: { title: string; report: ValidationReport | null }) {
  if (!report) return null;
  return (
    <div className="panel">
      <div className="row">
        <h2 style={{ margin: 0 }}>{title}</h2>
        <Badge value={report.ok ? "succeeded" : "failed"} />
        <span className="muted small mono">tree {report.tree.slice(0, 10)}</span>
      </div>
      <dl className="kv" style={{ marginTop: 10 }}>
        <dt>passed</dt>
        <dd>{report.passed_tests}</dd>
        <dt>failing</dt>
        <dd className="mono">{report.failing_tests.join(", ") || "none"}</dd>
        <dt>fail → pass</dt>
        <dd className="mono">{report.fail_to_pass.join(", ") || "none"}</dd>
        <dt>static</dt>
        <dd className="mono">{report.static_findings.join("; ") || "none"}</dd>
        <dt>diff flags</dt>
        <dd className="mono">{report.diff_flags.join("; ") || "none"}</dd>
        <dt>sandbox</dt>
        <dd>
          {report.sandbox_runs} runs · {report.sandbox_seconds.toFixed(1)}s
        </dd>
      </dl>
      {report.failures.length ? (
        <div className="table-wrap" style={{ marginTop: 10 }}>
          <table>
            <thead>
              <tr>
                <th>Stage</th>
                <th>Where</th>
                <th>Error</th>
                <th>Classified as</th>
              </tr>
            </thead>
            <tbody>
              {report.failures.map((f) => (
                <tr key={f.fingerprint}>
                  <td>{f.stage}</td>
                  <td className="mono small">{f.nodeid || `${f.file}:${f.line}`}</td>
                  <td className="small">
                    <strong>{f.error_type}</strong> {f.message}
                  </td>
                  <td>
                    <Badge value={f.classification} />
                    {f.reason ? <div className="muted small">{f.reason}</div> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

function VerdictPanel({ title, verdict }: { title: string; verdict: Verdict | null }) {
  if (!verdict) return null;
  return (
    <div className="panel">
      <div className="row">
        <h2 style={{ margin: 0 }}>{title}</h2>
        <Badge value={verdict.verdict} />
      </div>
      <p>{verdict.summary}</p>
      {Object.keys(verdict.criteria_met).length ? (
        <p className="small">
          {Object.entries(verdict.criteria_met).map(([id, met]) => (
            <span key={id} style={{ marginRight: 10 }}>
              {id} {met ? "✓" : "✗"}
            </span>
          ))}
        </p>
      ) : null}
      {verdict.findings.length ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Severity</th>
                <th>Where</th>
                <th>Category</th>
                <th>Finding</th>
              </tr>
            </thead>
            <tbody>
              {verdict.findings.map((f, i) => (
                <tr key={i}>
                  <td>
                    <Badge value={f.severity === "blocker" || f.severity === "major" ? "failed" : "pending"} /> {f.severity}
                  </td>
                  <td className="mono small">
                    {f.file}
                    {f.line ? `:${f.line}` : ""}
                  </td>
                  <td>{f.category}</td>
                  <td>{f.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted small">No findings.</p>
      )}
    </div>
  );
}

function Requirements({ state }: { state: TaskState }) {
  return (
    <div className="grid2">
      <div className="panel">
        <h2>Issue</h2>
        <pre className="block">{state.spec.issue}</pre>
        {state.clarification_answers.length ? (
          <>
            <h2 style={{ marginTop: 12 }}>Clarifications</h2>
            <pre className="block">{state.clarification_answers.join("\n\n")}</pre>
          </>
        ) : null}
      </div>
      <div className="panel">
        <h2>Acceptance criteria</h2>
        {state.intake ? (
          <>
            <p>{state.intake.summary}</p>
            <ul>
              {state.intake.criteria.map((c) => (
                <li key={c.id}>
                  <strong>{c.id}</strong> <span className="muted small">({c.kind})</span> {c.text}
                </li>
              ))}
            </ul>
            {state.intake.assumptions?.length ? (
              <>
                <h2>Decisions taken without asking</h2>
                <ul>
                  {state.intake.assumptions.map((a) => (
                    <li key={a}>{a}</li>
                  ))}
                </ul>
              </>
            ) : null}
            {state.set_aside_tests?.length ? (
              <>
                <h2>Tests set aside</h2>
                <p className="muted small">
                  Each kept failing after a repair while everything else passed; check whether the test or the code is wrong.
                </p>
                <ul>
                  {state.set_aside_tests.map((t) => (
                    <li key={t}>
                      <code>{t}</code>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
          </>
        ) : (
          <p className="muted">Intake has not run yet.</p>
        )}
        {state.candidates?.length ? (
          <>
            <h2>Candidate changes</h2>
            <p className="muted small">
              Engineers worked independently; tests written from the specification by another agent rank the changes that
              passed validation.
            </p>
            <table>
              <thead>
                <tr>
                  <th>Candidate</th>
                  <th>Validation</th>
                  <th>Independent tests</th>
                  <th>Repairs</th>
                </tr>
              </thead>
              <tbody>
                {state.candidates.map((c) => {
                  const informative = state.blind_informative ?? [];
                  const passed = c.blind_passed.filter((t) => informative.includes(t)).length;
                  return (
                    <tr key={c.lane}>
                      <td>
                        <code>{c.lane}</code>
                        {c.lane === state.chosen ? " (chosen)" : ""}
                      </td>
                      <td>{c.validation ? (c.validation.ok ? "passed" : "failed") : c.tree ? "not run" : "no change"}</td>
                      <td>{informative.length ? `${passed} / ${informative.length}` : "—"}</td>
                      <td>{c.repairs}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </>
        ) : null}
        {state.plan ? (
          <>
            <h2>Plan</h2>
            <p>{state.plan.summary}</p>
            <ul>
              {state.plan.subtasks.map((s) => (
                <li key={s.id}>
                  <strong>{s.id}</strong> {s.goal}{" "}
                  <span className="muted small mono">{s.files.join(", ")}</span>
                </li>
              ))}
            </ul>
          </>
        ) : null}
      </div>
    </div>
  );
}

function TraceTable({ taskId }: { taskId: string }) {
  const trace = useLoad(() => api.trace(taskId), [taskId]);
  if (trace.error) return <ErrorBox error={trace.error} />;
  if (!trace.data) return <p className="muted">Loading…</p>;
  const calls = trace.data.llm_calls as Json[];
  const tools = trace.data.tool_calls as Json[];
  return (
    <div className="grid2">
      <div className="panel table-wrap">
        <h2>Model calls ({calls.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Node</th>
              <th>Model</th>
              <th>Tokens in/out</th>
              <th>Latency</th>
              <th>Cost</th>
            </tr>
          </thead>
          <tbody>
            {calls.map((c) => (
              <tr key={`${String(c.node_id)}-${String(c.seq)}`}>
                <td className="mono small">
                  {String(c.node_id)} #{String(c.seq)}
                </td>
                <td className="small">{String(c.model)}</td>
                <td>
                  {String(c.input_tokens)}/{String(c.output_tokens)}
                </td>
                <td>{Number(c.latency_s).toFixed(1)}s</td>
                <td>{usd(Number(c.cost_usd))}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="panel table-wrap">
        <h2>Tool calls ({tools.length})</h2>
        <table>
          <thead>
            <tr>
              <th>Node</th>
              <th>Tool</th>
              <th>Result</th>
              <th>Summary</th>
            </tr>
          </thead>
          <tbody>
            {tools.map((t) => (
              <tr key={`${String(t.node_id)}-${String(t.seq)}`}>
                <td className="mono small">
                  {String(t.node_id)} #{String(t.seq)}
                </td>
                <td className="mono small">{String(t.tool)}</td>
                <td>{t.denied ? <Badge value="rejected" /> : t.ok ? <Badge value="succeeded" /> : <Badge value="failed" />}</td>
                <td className="small" style={{ overflowWrap: "anywhere" }}>
                  {String(t.summary).slice(0, 160)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function PullRequest({ taskId, state }: { taskId: string; state: TaskState }) {
  const artifactId = state.delivery?.pr_body_artifact;
  const body = useLoad(() => (artifactId ? api.artifact(artifactId) : Promise.resolve("")), [artifactId]);
  if (!state.delivery) return <p className="muted">No pull-request draft yet.</p>;
  return (
    <div className="panel">
      <h2>{state.delivery.pr_title}</h2>
      <p className="small">
        branch <span className="mono">{state.delivery.branch}</span> · commit{" "}
        <span className="mono">{state.delivery.commit.slice(0, 10)}</span> · {state.delivery.files_changed.length} files · +
        {state.delivery.insertions} −{state.delivery.deletions}
      </p>
      <ErrorBox error={body.error} />
      {/* agent-written markdown is shown as text, never rendered as HTML */}
      <pre className="block">{body.data ?? "Loading…"}</pre>
      <p className="muted small">Draft only: Software Engineering Agents has no merge permission. Task {taskId}.</p>
    </div>
  );
}

function NodeDetail({ taskId, state, nodeId }: { taskId: string; state: TaskState; nodeId: string }) {
  const node = state.nodes.find((n) => n.id === nodeId);
  const [show, setShow] = useState(false);
  const transcript = useLoad(() => (show ? api.transcript(taskId, nodeId) : Promise.resolve([])), [show, nodeId]);
  useEffect(() => setShow(false), [nodeId]);
  if (!node) return null;
  return (
    <div className="panel">
      <div className="row">
        <h2 style={{ margin: 0 }}>
          {node.id} <span className="muted small">({node.agent})</span>
        </h2>
        <Badge value={node.status} />
        <span className="spacer" />
        <button type="button" onClick={() => setShow(!show)}>
          {show ? "Hide transcript" : "Show transcript"}
        </button>
      </div>
      <dl className="kv" style={{ marginTop: 10 }}>
        <dt>time</dt>
        <dd>
          {when(node.started_at)} · {duration(node.started_at, node.finished_at)}
        </dd>
        <dt>summary</dt>
        <dd>{node.summary || "—"}</dd>
        {node.error ? (
          <>
            <dt>error</dt>
            <dd className="mono small">{node.error}</dd>
          </>
        ) : null}
        {node.instructions ? (
          <>
            <dt>instructions</dt>
            <dd className="small">{node.instructions}</dd>
          </>
        ) : null}
      </dl>
      {show ? (
        <div style={{ marginTop: 10 }}>
          <ErrorBox error={transcript.error} />
          {transcript.data?.map((m, i) => (
            <div className="message" key={i}>
              <div className="role">{m.role}</div>
              <pre className="block" style={{ maxHeight: 300 }}>
                {m.content}
                {m.tool_calls?.length ? `\n\n→ ${JSON.stringify(m.tool_calls)}` : ""}
              </pre>
            </div>
          ))}
          {transcript.data && !transcript.data.length ? <p className="muted">No transcript (deterministic node).</p> : null}
        </div>
      ) : null}
    </div>
  );
}

function ActionNeeded({ taskId, state, onDone }: { taskId: string; state: TaskState; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const pending = state.approvals.filter((a) => a.status === "pending");
  const clarifying = state.status === "awaiting_clarification";
  if (!pending.length && !clarifying) return null;

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onDone();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="panel" style={{ borderColor: "var(--warn)" }}>
      <h2>Your decision is needed</h2>
      <ErrorBox error={error} />
      {pending.map((a) => (
        <div key={a.id} style={{ marginBottom: 12 }}>
          <div className="row">
            <Badge value="pending" /> <strong>{a.kind.replace(/_/g, " ")}</strong> <span>{a.subject}</span>
          </div>
          {a.details ? <pre className="block" style={{ marginTop: 6 }}>{a.details}</pre> : null}
          <label htmlFor={`reason-${a.id}`}>Reason (recorded in the audit trail)</label>
          <input id={`reason-${a.id}`} value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} />
          <div className="row" style={{ marginTop: 8 }}>
            <button className="primary" disabled={busy} onClick={() => act(() => api.decide(taskId, a.id, "approve", reason))}>
              Approve
            </button>
            <button className="danger" disabled={busy} onClick={() => act(() => api.decide(taskId, a.id, "reject", reason))}>
              Reject
            </button>
          </div>
        </div>
      ))}
      {clarifying ? (
        <div>
          <p>The issue is ambiguous. Questions from the Intake agent:</p>
          <ul>
            {(state.intake?.questions ?? []).map((q) => (
              <li key={q}>{q}</li>
            ))}
          </ul>
          <label htmlFor="answer">Answer</label>
          <textarea id="answer" value={answer} maxLength={10000} onChange={(e) => setAnswer(e.target.value)} />
          <div className="row" style={{ marginTop: 8 }}>
            <button className="primary" disabled={busy || answer.trim().length < 2} onClick={() => act(() => api.answer(taskId, answer))}>
              Send answer
            </button>
            <button disabled={busy} onClick={() => act(() => api.decline(taskId))}>
              Stop the task
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export function TaskDetailPage({ taskId }: { taskId: string }) {
  const [finished, setFinished] = useState(false);
  const task = useLoad(() => api.task(taskId), [taskId], 3000, !finished);
  const diff = useLoad(() => api.diff(taskId), [taskId, task.data?.state?.head], 0);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [tab, setTab] = useState<Tab>("timeline");
  const [selected, setSelected] = useState<string | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);

  useEffect(() => {
    setEvents([]);
    const seen = new Set<number>();
    return followEvents(
      taskId,
      0,
      (event) => {
        if (seen.has(event.seq)) return;
        seen.add(event.seq);
        setEvents((current) => [...current, event]);
      },
      () => void task.reload(),
    );
  }, [taskId]);

  useEffect(() => {
    if (task.data?.status === "finished") setFinished(true);
  }, [task.data?.status]);

  const state = task.data?.state ?? null;
  const usage = state?.usage;
  const stats = useMemo(
    () =>
      usage
        ? [
            ["duration", duration(state?.started_at, state?.finished_at)],
            ["model calls", String(usage.llm_calls)],
            ["tokens", `${Math.round((usage.input_tokens + usage.output_tokens) / 100) / 10}k`],
            ["cost", usd(usage.cost_usd)],
            ["tool calls", String(usage.tool_calls)],
            ["sandbox runs", String(usage.sandbox_runs)],
            ["repairs", String(usage.repairs)],
            ["review rounds", String(usage.review_rounds)],
          ]
        : [],
    [usage, state?.started_at, state?.finished_at],
  );

  async function control(fn: () => Promise<unknown>, after?: (r: unknown) => void) {
    setActionError(null);
    try {
      const result = await fn();
      after?.(result);
      void task.reload();
    } catch (e) {
      setActionError(e);
    }
  }

  if (task.error && !task.data) return <ErrorBox error={task.error} />;
  if (!task.data) return <p className="muted">Loading…</p>;
  const t = task.data;

  return (
    <>
      <div className="row">
        <h1 style={{ margin: 0 }}>{t.title || t.task_id}</h1>
        <Badge value={t.status} />
        {t.outcome ? <Badge value={t.outcome} /> : null}
        <span className="spacer" />
        {t.status !== "finished" ? (
          <button className="danger" onClick={() => control(() => api.cancel(taskId))}>
            Cancel
          </button>
        ) : (
          <button onClick={() => control(() => api.retry(taskId), (r) => go(`tasks/${(r as { task_id: string }).task_id}`))}>
            Retry as a new task
          </button>
        )}
      </div>
      <p className="muted small">
        <span className="mono">{t.task_id}</span> · {t.repo} · {t.mode} · started by {t.created_by || "—"} ·{" "}
        {when(t.created_at)}
        {t.phase && t.status !== "finished" ? ` · phase ${t.phase}` : ""}
      </p>
      {t.outcome_reason ? <p>{t.outcome_reason}</p> : null}
      <ErrorBox error={actionError} />
      {state ? <ActionNeeded taskId={taskId} state={state} onDone={() => void task.reload()} /> : null}

      <div className="stat-row" style={{ marginBottom: 16 }}>
        {stats.map(([label, value]) => (
          <div className="stat" key={label}>
            <div className="v">{value}</div>
            <div className="l">{label}</div>
          </div>
        ))}
      </div>

      <div className="panel">
        <h2>Task graph</h2>
        <TaskGraph nodes={state?.nodes ?? []} selected={selected} onSelect={setSelected} />
        <p className="muted small" style={{ marginBottom: 0 }}>
          Columns ran one after another; cards stacked in one column ran in parallel. Click a node for its details.
        </p>
      </div>
      {selected && state ? <NodeDetail taskId={taskId} state={state} nodeId={selected} /> : null}

      <div className="tabs" role="tablist">
        {TABS.map((name) => (
          <button key={name} role="tab" aria-selected={tab === name} className={tab === name ? "active" : ""} onClick={() => setTab(name)}>
            {name === "pr" ? "PR draft" : name}
          </button>
        ))}
      </div>
      {tab === "timeline" ? (
        <div className="panel">
          <Timeline events={events} />
        </div>
      ) : null}
      {tab === "diff" ? (
        <div className="panel">
          <ErrorBox error={diff.error} />
          <DiffView text={diff.data ?? ""} />
        </div>
      ) : null}
      {tab === "tests" && state ? (
        <>
          <Report title="Validation" report={state.validation} />
          <Report title="Clean-environment validation" report={state.full_validation} />
          {!state.validation && !state.full_validation ? <p className="muted">No validation yet.</p> : null}
        </>
      ) : null}
      {tab === "review" && state ? (
        <>
          <VerdictPanel title="Review" verdict={state.review} />
          <VerdictPanel title="Security review" verdict={state.security} />
          {!state.review && !state.security ? <p className="muted">No review yet.</p> : null}
        </>
      ) : null}
      {tab === "requirements" && state ? <Requirements state={state} /> : null}
      {tab === "pr" && state ? <PullRequest taskId={taskId} state={state} /> : null}
      {tab === "trace" ? <TraceTable taskId={taskId} /> : null}
    </>
  );
}
