from __future__ import annotations

from engineering_agents.config import Settings
from engineering_agents.sandbox.base import Limits, SandboxBackend


def make_backend(settings: Settings) -> SandboxBackend:
    limits = Limits(cpus=settings.sandbox_cpus, memory_mb=settings.sandbox_memory_mb, pids=settings.sandbox_pids)
    if settings.sandbox_backend == "docker":
        from engineering_agents.sandbox.docker_backend import DockerBackend

        return DockerBackend(
            image_prefix=settings.sandbox_image_prefix,
            concurrency=settings.sandbox_concurrency,
            read_only_root=settings.sandbox_read_only_root,
            limits=limits,
        )
    if settings.sandbox_backend == "kubernetes":
        from engineering_agents.sandbox.k8s_backend import KubernetesBackend

        return KubernetesBackend(
            namespace=settings.sandbox_namespace,
            image_prefix=settings.sandbox_image_prefix,
            registry=settings.sandbox_registry,
            concurrency=settings.sandbox_concurrency,
            image_tag=settings.sandbox_image_tag,
            pull_policy=settings.sandbox_pull_policy,
            limits=limits,
        )
    from engineering_agents.sandbox.local import LocalBackend

    return LocalBackend()
