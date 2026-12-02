import { useState } from "react";

import { api } from "../api";
import { go } from "../App";
import { ErrorBox, useLoad } from "../components/ui";

export function NewTask() {
  const repos = useLoad(() => api.repositories(), []);
  const [repo, setRepo] = useState("");
  const [title, setTitle] = useState("");
  const [issue, setIssue] = useState("");
  const [baseRef, setBaseRef] = useState("main");
  const [mode, setMode] = useState("graph");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const chosen = repo || repos.data?.[0]?.name || "";

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await api.createTask({ repo: chosen, title, issue, base_ref: baseRef, mode });
      go(`tasks/${created.task_id}`);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>New task</h1>
      <ErrorBox error={error || repos.error} />
      <form className="panel" onSubmit={submit}>
        <label htmlFor="repo">Repository</label>
        <select id="repo" value={chosen} onChange={(e) => setRepo(e.target.value)} required>
          {repos.data?.map((r) => (
            <option key={r.name} value={r.name}>
              {r.name}
            </option>
          ))}
        </select>
        {repos.data && !repos.data.length ? (
          <p className="muted small">No repositories yet: an admin registers one with POST /api/v1/repositories.</p>
        ) : null}
        <label htmlFor="title">Title</label>
        <input id="title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
        <label htmlFor="issue">Issue</label>
        <textarea
          id="issue"
          value={issue}
          minLength={10}
          maxLength={20000}
          required
          placeholder="What is wrong or what is needed, with the expected behaviour."
          onChange={(e) => setIssue(e.target.value)}
        />
        <div className="grid2">
          <div>
            <label htmlFor="base">Base ref</label>
            <input id="base" value={baseRef} onChange={(e) => setBaseRef(e.target.value)} />
          </div>
          <div>
            <label htmlFor="mode">Orchestration</label>
            <select id="mode" value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="graph">graph — full team, parallel, routed repairs</option>
              <option value="ensemble">ensemble — independent engineers, chosen by independent tests</option>
              <option value="linear">linear — fixed pipeline baseline</option>
              <option value="single">single — one agent baseline</option>
            </select>
          </div>
        </div>
        <div className="row" style={{ marginTop: 14 }}>
          <button className="primary" type="submit" disabled={busy || !chosen || issue.trim().length < 10}>
            {busy ? "Starting…" : "Start task"}
          </button>
          <span className="muted small">The result is a draft branch and PR description; nothing is merged.</span>
        </div>
      </form>
    </>
  );
}
