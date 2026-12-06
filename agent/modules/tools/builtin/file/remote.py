"""Compatibility imports for the sandbox runtime and transport."""

from agent.modules.tools.runtime.remote import (
    BOOTSTRAP, MAX_INLINE_REQUEST_BYTES, RUNTIME_MODULES, WORKER_CHECK_INTERVAL_SECONDS,
    RemoteWorkspaceRuntime, SandboxClient, build_runtime_bundle, coding_authorization_scope,
)

RemoteCodingRuntime = RemoteWorkspaceRuntime

__all__ = [
    "BOOTSTRAP", "MAX_INLINE_REQUEST_BYTES", "RUNTIME_MODULES", "WORKER_CHECK_INTERVAL_SECONDS",
    "RemoteCodingRuntime", "SandboxClient", "build_runtime_bundle", "coding_authorization_scope",
]
