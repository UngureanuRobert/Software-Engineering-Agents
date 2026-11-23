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

from engineering_agents.sandbox.base import (
    Limits,
    SandboxBackend,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailable,
    add_files,
    bound,
)

MAX_ARCHIVE = 1_000_000  # a Secret holds at most 1 MiB; the archive is stored raw (base64 only in transit)
# one marker per line; a trailing \r is tolerated (logs read through a Windows console)
COLLECT = re.compile(r"^@@Software Engineering Agents-COLLECT (\S+) ([A-Za-z0-9+/=]+)\s*$", re.MULTILINE)
STREAM = re.compile(r"^@@Software Engineering Agents-STREAM (stdout|stderr) ([A-Za-z0-9+/=]*)\s*$", re.MULTILINE)


def job_manifest(
    name: str, request: SandboxRequest, image: str, secret_name: str, *, pull_policy: str = "IfNotPresent"
) -> dict[str, Any]:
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
                            "imagePullPolicy": pull_policy,
                            "command": [
                                "python",
                                "-c",
                                "import tarfile;tarfile.open('/input/archive').extractall('/workspace', filter='data')",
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
                            "imagePullPolicy": pull_policy,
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


def _ignore_missing(delete: Any) -> None:
    try:
        delete()
    except Exception as exc:
        if getattr(exc, "status", None) != 404:
            raise


class KubernetesBackend(SandboxBackend):
    name = "kubernetes"
    limits: Limits | None = None

    def __init__(
        self,
        *,
        namespace: str = "engineering-agents-sandbox",
        image_prefix: str = "engineering-agents-sandbox",
        registry: str = "",
        concurrency: int = 4,
        image_tag: str = "latest",
        pull_policy: str = "IfNotPresent",
        limits: Limits | None = None,
    ) -> None:
        self.limits = limits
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
        self.image_tag = image_tag
        self.pull_policy = pull_policy
        self._slots = asyncio.Semaphore(concurrency)

    async def run(self, request: SandboxRequest) -> SandboxResult:
        if request.network:
            raise SandboxUnavailable("network access is not available in the Kubernetes sandbox")
        async with self._slots:
            return await asyncio.to_thread(self._run, request)

    def _run(self, request: SandboxRequest) -> SandboxResult:
        if self.limits is not None:  # CPU, memory and processes are the deployment's; the timeout is the command's
            limits = self.limits.model_copy(update={"timeout_s": request.limits.timeout_s})
            request = request.model_copy(update={"limits": limits})
        archive = add_files(request.archive, request.extra_files)
        if len(archive) > MAX_ARCHIVE:
            raise SandboxUnavailable(f"workspace archive too large for the Kubernetes sandbox ({len(archive)} bytes)")
        name = f"engineering-agents-{secrets.token_hex(5)}"
        image = f"{self.image_prefix}-{request.profile}:{self.image_tag}"
        started = time.monotonic()
        # The Job first, then its Secret owned by the Job: whatever happens to this worker afterwards, the Job's TTL
        # (or its deletion) removes the Secret too. The pod waits for the Secret volume, which follows immediately.
        job = self.batch.create_namespaced_job(
            self.namespace,
            job_manifest(name, request, image, name, pull_policy=self.pull_policy),  # type: ignore[arg-type]
        )
        owner = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "name": name,
            "uid": job.metadata.uid,  # type: ignore[union-attr]
            "controller": False,
            "blockOwnerDeletion": False,
        }
        secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "labels": {"engineering_agents.sandbox": "1"}, "ownerReferences": [owner]},
            "data": {"archive": base64.b64encode(archive).decode()},  # the mounted file is the raw archive
        }
        try:
            self.core.create_namespaced_secret(self.namespace, secret)  # type: ignore[arg-type]
        except Exception:
            _ignore_missing(
                lambda: self.batch.delete_namespaced_job(name, self.namespace, propagation_policy="Background")
            )
            raise
        try:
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
                pod_name = str(pod.metadata.name)  # type: ignore[union-attr]
                try:
                    log = self.core.read_namespaced_pod_log(pod_name, self.namespace, container="run") or ""
                except Exception:  # noqa: BLE001 - "run" never started (e.g. unpacking failed): report the init log
                    try:
                        log = self.core.read_namespaced_pod_log(pod_name, self.namespace, container="unpack") or ""
                    except Exception:  # noqa: BLE001
                        log = ""
                for cs in (pod.status.container_statuses if pod.status else None) or []:
                    term = cs.state.terminated if cs.state else None
                    if term is not None:
                        exit_code = term.exit_code
                        oom = term.reason == "OOMKilled"
            deadline_exceeded = any(
                c.reason == "DeadlineExceeded" for c in ((status.conditions if status else None) or [])
            )
            timed_out = deadline_exceeded or not (status and (status.succeeded or status.failed)) or exit_code == -1
            collected = {m.group(1): base64.b64decode(m.group(2)) for m in COLLECT.finditer(log)}
            streams = {m.group(1): base64.b64decode(m.group(2)) for m in STREAM.finditer(log)}
            if streams:  # the entrypoint reported the command's stdout and stderr separately
                stdout, t1 = bound(streams.get("stdout", b""))
                stderr, t2 = bound(streams.get("stderr", b""))
                truncated = t1 or t2
            else:  # the container died before reporting: the raw log is all there is
                stdout, truncated = bound(COLLECT.sub("", log).encode())
                stderr = ""
            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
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
            # The Secret belongs to the Job, so deleting the Job removes it too: whichever deletion comes second may
            # find nothing (404), which is the state we want, never an error that would hide the command's result.
            _ignore_missing(
                lambda: self.batch.delete_namespaced_job(name, self.namespace, propagation_policy="Background")
            )
            _ignore_missing(lambda: self.core.delete_namespaced_secret(name, self.namespace))
