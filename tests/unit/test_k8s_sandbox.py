"""Kubernetes sandbox without a cluster: the Job manifest passes Pod Security "restricted" and never pulls on every
command; the entrypoint reports stdout and stderr separately through the pod log (the log merges them, which broke
JSON tool output — found on a real cluster); the backend turns a Job into a SandboxResult, timeouts included."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

from engineering_agents.config import ROOT
from engineering_agents.sandbox.base import Limits, SandboxRequest
from engineering_agents.sandbox.k8s_backend import STREAM, KubernetesBackend, job_manifest

ENTRY = ROOT / "sandbox" / "images" / "entry.py"


def request(**extra: Any) -> SandboxRequest:
    return SandboxRequest(
        profile="shopapi", argv=["ruff", "check", "--output-format", "json", "."], archive=b"", **extra
    )


def test_job_manifest_is_restricted_and_does_not_pull_every_time() -> None:
    job = job_manifest(
        "engineering-agents-abc",
        request(limits=Limits(timeout_s=90)),
        "reg/engineering-agents-sandbox-shopapi:1.0",
        "engineering-agents-abc",
    )
    spec = job["spec"]["template"]["spec"]
    assert job["spec"]["activeDeadlineSeconds"] == 90 and job["spec"]["backoffLimit"] == 0
    assert spec["automountServiceAccountToken"] is False and spec["restartPolicy"] == "Never"
    assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    for container in [*spec["initContainers"], *spec["containers"]]:
        assert container["imagePullPolicy"] == "IfNotPresent"
        sc = container["securityContext"]
        assert sc["runAsNonRoot"] and sc["runAsUser"] == 1000
        assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True
        assert sc["capabilities"] == {"drop": ["ALL"]}
        assert "limits" in container["resources"]
    assert {v["name"] for v in spec["volumes"]} == {"workspace", "tmp", "input"}


def test_entrypoint_reports_both_streams_separately() -> None:
    script = "import sys; print('[]'); print('warning: noise', file=sys.stderr); sys.exit(3)"
    env = {**os.environ, "ENGINEERING_AGENTS_COLLECT_TO_LOG": "1", "ENGINEERING_AGENTS_COLLECT": ""}
    proc = subprocess.run([sys.executable, str(ENTRY), sys.executable, "-c", script], env=env, capture_output=True)
    assert proc.returncode == 3
    log = proc.stdout.decode() + proc.stderr.decode()  # what a pod log looks like
    streams = {m.group(1): base64.b64decode(m.group(2)).decode() for m in STREAM.finditer(log)}
    assert streams["stdout"].strip() == "[]"
    assert streams["stderr"].strip() == "warning: noise"


class FakeApi:
    def __init__(self, log: str, *, succeeded: int = 1, failed: int = 0, reason: str = "", exit_code: int = 0) -> None:
        self.log, self.created, self.deleted = log, [], []
        condition = SimpleNamespace(reason=reason) if reason else None
        self.status = SimpleNamespace(succeeded=succeeded, failed=failed, conditions=[condition] if condition else [])
        terminated = SimpleNamespace(exit_code=exit_code, reason="Error" if exit_code else "Completed")
        self.pod = SimpleNamespace(
            metadata=SimpleNamespace(name="engineering-agents-x-pod"),
            status=SimpleNamespace(container_statuses=[SimpleNamespace(state=SimpleNamespace(terminated=terminated))]),
        )

    # BatchV1Api
    def create_namespaced_job(self, namespace: str, body: dict[str, Any]) -> Any:
        self.created.append(("job", body))
        return SimpleNamespace(metadata=SimpleNamespace(uid="job-uid-1"))

    def read_namespaced_job_status(self, name: str, namespace: str) -> Any:
        return SimpleNamespace(status=self.status)

    def delete_namespaced_job(self, name: str, namespace: str, propagation_policy: str = "") -> None:
        self.deleted.append(("job", name))

    # CoreV1Api
    def create_namespaced_secret(self, namespace: str, body: dict[str, Any]) -> None:
        self.created.append(("secret", body))

    def delete_namespaced_secret(self, name: str, namespace: str) -> None:
        self.deleted.append(("secret", name))

    def list_namespaced_pod(self, namespace: str, label_selector: str) -> Any:
        return SimpleNamespace(items=[self.pod])

    def read_namespaced_pod_log(self, name: str, namespace: str, container: str) -> str:
        return self.log


def backend(api: FakeApi) -> KubernetesBackend:
    b = KubernetesBackend.__new__(KubernetesBackend)
    b.batch = b.core = api  # type: ignore[assignment]
    b.namespace, b.image_prefix, b.image_tag, b.pull_policy = (
        "engineering-agents-sandbox",
        "engineering-agents-sandbox",
        "1.0",
        "IfNotPresent",
    )
    return b


def marker(stream: str, text: str) -> str:
    return f"\n@@AGENTS-STREAM {stream} {base64.b64encode(text.encode()).decode()}\n"


def test_backend_result_from_a_job() -> None:
    report = base64.b64encode(b"<testsuite/>").decode()
    log = marker("stdout", "[]") + marker("stderr", "installing ledgerfmt") + f"@@AGENTS-COLLECT r.xml {report}\n"
    api = FakeApi(log, exit_code=1, succeeded=0, failed=1)
    result = backend(api)._run(request(collect=["r.xml"]))
    assert (result.stdout, result.stderr, result.exit_code) == ("[]", "installing ledgerfmt", 1)
    assert result.collected == {"r.xml": b"<testsuite/>"} and not result.timed_out
    assert [kind for kind, _ in api.created] == ["job", "secret"]
    assert {kind for kind, _ in api.deleted} == {"secret", "job"}  # nothing is left behind
    job = api.created[0][1]
    assert job["spec"]["template"]["spec"]["containers"][0]["image"] == "engineering-agents-sandbox-shopapi:1.0"
    # found on the cluster: a worker stopped mid-command left its Secret behind; now the Job owns it, so the Job's
    # TTL removes it even if no worker is left to clean up
    owner = api.created[1][1]["metadata"]["ownerReferences"][0]
    assert (owner["kind"], owner["name"], owner["uid"]) == ("Job", job["metadata"]["name"], "job-uid-1")


def test_deadline_exceeded_is_a_timeout() -> None:
    api = FakeApi("", succeeded=0, failed=1, reason="DeadlineExceeded", exit_code=137)
    result = backend(api)._run(request(limits=Limits(timeout_s=5)))
    assert result.timed_out and not result.ok


def test_the_secret_holds_the_raw_archive_within_the_size_limit() -> None:
    import io
    import tarfile

    import pytest

    from engineering_agents.sandbox.base import SandboxUnavailable, add_files
    from engineering_agents.sandbox.k8s_backend import MAX_ARCHIVE

    api = FakeApi(marker("stdout", "") + marker("stderr", ""))
    backend(api)._run(request(extra_files={"app/x.py": b"X = 1\n"}))
    secret = next(body for kind, body in api.created if kind == "secret")
    raw = base64.b64decode(secret["data"]["archive"])  # what the init container finds at /input/archive
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        assert "app/x.py" in tar.getnames()
    init = api.created[0][1]["spec"]["template"]["spec"]["initContainers"][0]
    assert "tarfile.open('/input/archive')" in init["command"][-1]
    # a Secret holds at most 1 MiB: larger workspaces are refused up front, not failed by the API server
    assert MAX_ARCHIVE < 1024 * 1024
    big = add_files(b"", {"blob.bin": bytes(MAX_ARCHIVE)})
    with pytest.raises(SandboxUnavailable, match="too large"):
        backend(FakeApi(""))._run(request().model_copy(update={"archive": big}))


class Gone(Exception):
    status = 404


def test_cleanup_tolerates_objects_already_removed_by_the_garbage_collector() -> None:
    # found on the cluster: deleting the Job also deletes its Secret, the explicit Secret deletion then got a 404
    # and the exception replaced the command's result
    api = FakeApi(marker("stdout", "ok") + marker("stderr", ""))

    def secret_already_gone(name: str, namespace: str) -> None:
        raise Gone()

    api.delete_namespaced_secret = secret_already_gone  # type: ignore[method-assign]
    result = backend(api)._run(request())
    assert result.ok and result.stdout == "ok"


def test_cleanup_still_reports_real_api_errors() -> None:
    import pytest

    class Forbidden(Exception):
        status = 403

    api = FakeApi(marker("stdout", "ok") + marker("stderr", ""))

    def forbidden(name: str, namespace: str) -> None:
        raise Forbidden()

    api.delete_namespaced_secret = forbidden  # type: ignore[method-assign]
    with pytest.raises(Forbidden):
        backend(api)._run(request())
