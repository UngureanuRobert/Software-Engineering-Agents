import { useState } from "react";

import { api } from "../api";
import { Badge, ErrorBox, usd, useLoad, when } from "../components/ui";

const FILTERS = ["", "running", "awaiting_approval", "awaiting_clarification", "finished"];

export function Tasks() {
  const [status, setStatus] = useState("");
  const { data, error } = useLoad(() => api.tasks(status || undefined), [status], 4000);
  return (
    <>
      <div className="row">
        <h1>Tasks</h1>
        <span className="spacer" />
        <select aria-label="filter by status" value={status} onChange={(e) => setStatus(e.target.value)} style={{ width: "auto" }}>
          {FILTERS.map((f) => (
            <option key={f} value={f}>
              {f ? f.replace(/_/g, " ") : "all statuses"}
            </option>
          ))}
        </select>
        <a className="button" href="#/new">
          New task
        </a>
      </div>
      <ErrorBox error={error} />
      <div className="panel table-wrap">
        <table>
          <thead>
            <tr>
              <th>Task</th>
              <th>Repository</th>
              <th>Mode</th>
              <th>Status</th>
              <th>Outcome</th>
              <th>Calls</th>
              <th>Cost</th>
              <th>Created</th>
            </tr>
          </thead>
          <tbody>
            {data?.map((t) => (
              <tr key={t.task_id}>
                <td>
                  <a href={`#/tasks/${encodeURIComponent(t.task_id)}`}>{t.title || t.task_id}</a>
                  <div className="muted small mono">{t.task_id}</div>
                </td>
                <td>{t.repo}</td>
                <td>{t.mode}</td>
                <td>
                  <Badge value={t.status} />
                  {t.phase && t.status !== "finished" ? <div className="muted small">{t.phase}</div> : null}
                </td>
                <td>
                  <Badge value={t.outcome} />
                </td>
                <td>{t.usage?.llm_calls ?? 0}</td>
                <td>{usd(t.usage?.cost_usd)}</td>
                <td className="small">{when(t.created_at)}</td>
              </tr>
            ))}
            {data && !data.length ? (
              <tr>
                <td colSpan={8} className="muted">
                  No tasks yet. Start one from “New task”.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
        {!data && !error ? <p className="muted">Loading…</p> : null}
      </div>
    </>
  );
}
