"""Kubernetes backend: every command is a Job in the sandbox namespace.

The workspace archive travels in a Secret (base64, size-checked) that an init container unpacks into an emptyDir; the
command container runs the sandbox image's entrypoint with ``ENGINEERING_AGENTS_COLLECT_TO_LOG=1`` so report files come back in
the pod log. The namespace carries a deny-all NetworkPolicy, a ResourceQuota and the "restricted" Pod Security level
(infra/kubernetes/base/sandbox); the worker's ServiceAccount may only manage Jobs, Pods/logs and Secrets there.
"""

from __future__ import annotations

import asyncio
import base64
import re
import secrets
import time
from typing import Any

from engineering_agents.sandbox.base import SandboxBackend, SandboxRequest, SandboxResult, SandboxUnavailable, add_files, bound

MAX_ARCHIVE = 900_000
COLLECT = re.compile(r"^@@Software Engineering Agents-COLLECT (\S+) (\S+)$", re.MULTILINE)


def job_manifest(name: str, request: SandboxRequest, image: str, secret_name: str) -> dict[str, Any]:
    limits = request.limits
    security = {
        "runAsNonRoot": True,
        "runAsUser": 1000,
        "runAsGroup": 1000,
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    resources = {
        "limits": {"cpu": str(limits.cpus), "memory": f"{limits.memory_mb}Mi", "ephemeral-storage": "1Gi"},
        "requests": {"cpu": str(min(limits.cpus, 0.5)), "memory": f"{min(limits.memory_mb, 512)}Mi"},
    }
    env = [{"name": k, "value": v} for k, v in {**request.env, "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"}.items()]
    env += [
        {"name": "ENGINEERING_AGENTS_COLLECT_TO_LOG", "value": "1"},
        {"name": "ENGINEERING_AGENTS_COLLECT", "value": ",".join(request.collect)},
    ]
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": {"app.kubernetes.io/part-of": "engineering-agents", "engineering_agents.sandbox": "1"}},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": limits.timeout_s,
            "ttlSecondsAfterFinished": 300,
            "template": {
                "metadata": {"labels": {"engineering_agents.sandbox": "1", "job-name": name}},
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "securityContext": {"fsGroup": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
                    "initContainers": [
                        {
                            "name": "unpack",
                            "image": image,
                            "command": [
                                "python",
                                "-c",
                                "import base64,io,tarfile;"
                                "d=base64.b64decode(open('/input/archive').read());"
                                "tarfile.open(fileobj=io.BytesIO(d)).extractall('/workspace', filter='data')",
                            ],
                            "securityContext": security,
                            "volumeMounts": [
                                {"name": "workspace", "mountPath": "/workspace"},
                                {"name": "input", "mountPath": "/input", "readOnly": True},
                            ],
                            "resources": resources,
                        }
                    ],
                    "containers": [
                        {
                            "name": "run",
                            "image": image,
                            "args": request.argv,
                            "workingDir": "/workspace",
                            "env": env,
                            "securityContext": security,
                            "resources": resources,
                            "volumeMounts": [
                                {"name": "workspace", "mountPath": "/workspace"},
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "workspace", "emptyDir": {"sizeLimit": "512Mi"}},
                        {"name": "tmp", "emptyDir": {"sizeLimit": "512Mi"}},
                        {"name": "input", "secret": {"secretName": secret_name}},
                    ],
                },
            },
        },
    }


class KubernetesBackend(SandboxBackend):
    name = "kubernetes"

    def __init__(
        self,
        *,
        namespace: str = "engineering-agents-sandbox",
        image_prefix: str = "engineering-agents-sandbox",
        registry: str = "",
        concurrency: int = 4,
    ) -> None:
        try:
            from kubernetes import client, config
        except ImportError as exc:  # pragma: no cover
            raise SandboxUnavailable("the kubernetes package is not installed") from exc
        try:
            config.load_incluster_config()
        except Exception:  # noqa: BLE001 - outside a cluster use the kubeconfig
            try:
                config.load_kube_config()
            except Exception as exc:
                raise SandboxUnavailable(f"no Kubernetes configuration: {exc}") from exc
        self.batch = client.BatchV1Api()
        self.core = client.CoreV1Api()
        self.namespace = namespace
        self.image_prefix = f"{registry.rstrip('/')}/{image_prefix}" if registry else image_prefix
        self._slots = asyncio.Semaphore(concurrency)

    async def run(self, request: SandboxRequest) -> SandboxResult:
        if request.network:
            raise SandboxUnavailable("network access is not available in the Kubernetes sandbox")
        async with self._slots:
            return await asyncio.to_thread(self._run, request)

    def _run(self, request: SandboxRequest) -> SandboxResult:
        archive = add_files(request.archive, request.extra_files)
        if len(archive) > MAX_ARCHIVE:
            raise SandboxUnavailable(f"workspace archive too large for the Kubernetes sandbox ({len(archive)} bytes)")
        name = f"engineering-agents-{secrets.token_hex(5)}"
        image = f"{self.image_prefix}-{request.profile}:latest"
        secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "labels": {"engineering_agents.sandbox": "1"}},
            "data": {"archive": base64.b64encode(base64.b64encode(archive)).decode()},
        }
        self.core.create_namespaced_secret(self.namespace, secret)  # type: ignore[arg-type]
        started = time.monotonic()
        try:
            self.batch.create_namespaced_job(self.namespace, job_manifest(name, request, image, name))  # type: ignore[arg-type]
            deadline = started + request.limits.timeout_s + 60
            status = None
            while time.monotonic() < deadline:
                status = self.batch.read_namespaced_job_status(name, self.namespace).status
                if status is not None and (status.succeeded or status.failed):
                    break
                time.sleep(1)
            pods = self.core.list_namespaced_pod(self.namespace, label_selector=f"job-name={name}").items
            log = ""
            exit_code, oom = -1, False
            if pods:
                pod = pods[0]
                log = self.core.read_namespaced_pod_log(str(pod.metadata.name), self.namespace, container="run") or ""  # type: ignore[union-attr]
                for cs in (pod.status.container_statuses if pod.status else None) or []:
                    term = cs.state.terminated if cs.state else None
                    if term is not None:
                        exit_code = term.exit_code
                        oom = term.reason == "OOMKilled"
            timed_out = not (status and (status.succeeded or status.failed)) or exit_code == -1
            collected = {m.group(1): base64.b64decode(m.group(2)) for m in COLLECT.finditer(log)}
            stdout, truncated = bound(COLLECT.sub("", log).encode())
            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr="",
                duration_s=round(time.monotonic() - started, 3),
                timed_out=timed_out,
                oom_killed=oom,
                output_truncated=truncated,
                collected=collected,
                backend=self.name,
                image=image,
                workdir="/workspace",
            )
        finally:
            try:
                self.batch.delete_namespaced_job(name, self.namespace, propagation_policy="Background")
            finally:
                self.core.delete_namespaced_secret(name, self.namespace)
