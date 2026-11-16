import { api } from "../api";
import { Badge, ErrorBox, useLoad, when } from "../components/ui";

export function Approvals() {
  const { data, error } = useLoad(() => api.approvals(), [], 4000);
  return (
    <>
      <h1>Pending approvals</h1>
      <ErrorBox error={error} />
      <div className="panel table-wrap">
        <table>
          <thead>
            <tr>
              <th>Task</th>
              <th>Kind</th>
              <th>Subject</th>
              <th>Status</th>
              <th>Requested</th>
            </tr>
          </thead>
          <tbody>
            {data?.map((a) => (
              <tr key={`${a.task_id}/${a.approval_id}`}>
                <td>
                  <a href={`#/tasks/${encodeURIComponent(a.task_id)}`}>{a.task_id}</a>
                </td>
                <td>{a.kind.replace(/_/g, " ")}</td>
                <td>{a.subject}</td>
                <td>
                  <Badge value={a.status} />
                </td>
                <td className="small">{when(a.requested_at)}</td>
              </tr>
            ))}
            {data && !data.length ? (
              <tr>
                <td colSpan={5} className="muted">
                  Nothing is waiting for a decision.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      <p className="muted small">Open a task to approve or reject: the decision is recorded with your key's identity.</p>
    </>
  );
}
