import { useState } from "react";

import { api, getApiKey, setApiKey } from "../api";
import { ErrorBox, useLoad } from "../components/ui";

export function Settings({ onChange }: { onChange: () => void }) {
  const [key, setKey] = useState(getApiKey());
  const info = useLoad(() => api.info(), []);
  return (
    <>
      <h1>Settings</h1>
      <form
        className="panel"
        onSubmit={(e) => {
          e.preventDefault();
          setApiKey(key.trim());
          onChange();
        }}
      >
        <label htmlFor="key">API key</label>
        <input
          id="key"
          type="password"
          autoComplete="off"
          value={key}
          onChange={(e) => setKey(e.target.value)}
          placeholder="viewer, operator or admin key"
        />
        <p className="muted small">Kept in this tab's session storage only and sent as a header.</p>
        <div className="row">
          <button className="primary" type="submit">
            Save
          </button>
          <button
            type="button"
            onClick={() => {
              setKey("");
              setApiKey("");
              onChange();
            }}
          >
            Forget key
          </button>
        </div>
      </form>
      <div className="panel">
        <h2>Deployment</h2>
        <ErrorBox error={info.error} />
        {info.data ? (
          <dl className="kv">
            {Object.entries(info.data).map(([k, v]) => (
              <div key={k} style={{ display: "contents" }}>
                <dt>{k.replace(/_/g, " ")}</dt>
                <dd className="mono">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
              </div>
            ))}
          </dl>
        ) : null}
      </div>
    </>
  );
}
