from __future__ import annotations

from engineering_agents.config import Settings
from engineering_agents.sandbox.base import SandboxBackend


def make_backend(settings: Settings) -> SandboxBackend:
    if settings.sandbox_backend == "docker":
        from engineering_agents.sandbox.docker_backend import DockerBackend

        return DockerBackend(
            image_prefix=settings.sandbox_image_prefix,
            concurrency=settings.sandbox_concurrency,
            read_only_root=settings.sandbox_read_only_root,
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
        )
    from engineering_agents.sandbox.local import LocalBackend

    return LocalBackend()
