import { useEffect, useState } from "react";

import { api } from "./api";
import { Approvals } from "./pages/Approvals";
import { Benchmarks } from "./pages/Benchmarks";
import { NewTask } from "./pages/NewTask";
import { Settings } from "./pages/Settings";
import { TaskDetailPage } from "./pages/TaskDetail";
import { Tasks } from "./pages/Tasks";

/** Hash routes: #/tasks, #/tasks/<id>, #/new, #/approvals, #/benchmarks[/<run>], #/settings */
function useRoute(): string[] {
  const read = () => (window.location.hash.replace(/^#\/?/, "") || "tasks").split("/").map(decodeURIComponent);
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const onChange = () => setRoute(read());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

export function go(path: string): void {
  window.location.hash = `#/${path}`;
}

export function App() {
  const route = useRoute();
  const [who, setWho] = useState<string>("");
  const [authVersion, setAuthVersion] = useState(0);

  useEffect(() => {
    api
      .me()
      .then((me) => setWho(`${me.role} (${me.name})`))
      .catch(() => setWho("not signed in — add an API key in Settings"));
  }, [authVersion]);

  const [page, arg] = route;
  const link = (path: string, label: string) => (
    <a href={`#/${path}`} className={page === path ? "active" : ""}>
      {label}
    </a>
  );

  let body;
  if (page === "tasks" && arg) body = <TaskDetailPage taskId={arg} />;
  else if (page === "new") body = <NewTask />;
  else if (page === "approvals") body = <Approvals />;
  else if (page === "benchmarks") body = <Benchmarks runId={arg} />;
  else if (page === "settings") body = <Settings onChange={() => setAuthVersion((v) => v + 1)} />;
  else body = <Tasks />;

  return (
    <>
      <header className="top">
        <span className="brand">Software Engineering Agents</span>
        <nav aria-label="main">
          {link("tasks", "Tasks")}
          {link("new", "New task")}
          {link("approvals", "Approvals")}
          {link("benchmarks", "Benchmarks")}
          {link("settings", "Settings")}
        </nav>
        <span className="who">{who}</span>
      </header>
      <main key={authVersion}>{body}</main>
    </>
  );
}
