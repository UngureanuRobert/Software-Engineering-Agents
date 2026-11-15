"""Behavioural probes, run INSIDE the sandbox: start the application with uvicorn on loopback and send the declared
HTTP requests. Copied into the workspace archive as .engineering-agents-reports/probe_runner.py; reads probes from argv[1] and
writes results to argv[2]. Standard library only (plus the application's own dependencies)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

PORT = 8765


def request(method, path, body):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}{path}", data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:  # noqa: S310 - loopback only
            return response.status, dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers)


def main():
    probes = json.loads(open(sys.argv[1], encoding="utf-8").read())
    tmp = tempfile.mkdtemp(prefix="engineering-agents-probe-")
    env = {
        **os.environ,
        "SHOP_DATABASE_URL": "sqlite:///" + os.path.join(tmp, "probe.db").replace(os.sep, "/"),
        "SHOP_INVOICE_DIR": os.path.join(tmp, "invoices"),
        "SHOP_PASSWORD_ITERATIONS": "1000",
    }
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    results = []
    try:
        for _ in range(100):
            try:
                if request("GET", "/health", None)[0] == 200:
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise SystemExit("the application did not start")
        for probe in probes:
            status, headers = 0, {}
            for _ in range(int(probe.get("repeat", 1))):
                status, headers = request(probe.get("method", "GET"), probe["path"], probe.get("json_body"))
            lowered = {k.lower() for k in headers}
            expected_header = (probe.get("expect_header") or "").lower()
            ok = status == probe["expect_status"] and (not expected_header or expected_header in lowered)
            results.append({"name": probe.get("name", probe["path"]), "status": status, "ok": ok})
    finally:
        server.terminate()
        server.wait(timeout=10)
    with open(sys.argv[2], "w", encoding="utf-8") as fh:
        json.dump(results, fh)
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
