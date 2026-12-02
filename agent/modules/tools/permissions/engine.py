"""Operation-level authorization and thread-bound approval grants."""

from __future__ import annotations

import fnmatch
import json
import logging
import os
from typing import Any

from agent.modules.tools.permissions.models import PermissionDecision, PermissionResume, offered_decision
from agent.modules.tools.runtime.contracts import CodingError, InvocationContext
from agent.modules.tools.runtime.paths import PathPermissions
from agent.modules.tools.runtime.storage import OutputStore, atomic_json, digest

from .risk import ALWAYS_CONFIRM, RiskLevel, classify, decide
from .scopes import ReusableGrant, command_family

logger = logging.getLogger(__name__)


def evaluate(context: InvocationContext, action: str, resource: str,
             *, risk: RiskLevel | str | None = None) -> str:
    """Evaluate policy without consulting grants, storage or interrupts."""
    return operation_policy(context, action, resource, risk=risk)[0]


def operation_policy(context: InvocationContext, action: str, resource: str,
                     *, risk: RiskLevel | str | None = None) -> tuple[str, bool]:
    """Return the policy effect and whether it permits a broader grant."""
    classified = classify(action, resource)
    if classified == RiskLevel.BLOCKED or risk == RiskLevel.BLOCKED:
        return "deny", False
    path_action = action in {"read", "edit", "external_directory"}
    subject = Permissions.normalize_resource(context, resource) if path_action else resource
    matched = None
    for rule in context.permission_rules:
        pattern = Permissions.normalize_resource(context, rule.resource) if path_action else rule.resource
        if fnmatch.fnmatchcase(action, rule.action) and fnmatch.fnmatchcase(subject, pattern):
            if rule.effect == "deny":
                return "deny", False
            matched = rule
    effective_risk = risk or classified
    always_confirm = action in ALWAYS_CONFIRM
    reusable = (effective_risk in (RiskLevel.SAFE, RiskLevel.MUTATING) and not always_confirm
                and not (matched and matched.effect == "ask" and matched.resource != "*"))
    return decide(context.permission_mode, effective_risk, matched.effect if matched else None,
                  always_confirm=always_confirm), reusable


class Permissions(PathPermissions):
    def __init__(self, storage: OutputStore) -> None:
        self.storage = storage

    def assert_allowed(self, context: InvocationContext, action: str, resource: str,
                       *, risk: RiskLevel | str | None = None, allow_interrupt: bool = True, details: dict[str, Any] | None = None,
                       grant_tool: str | None = None, **metadata: Any) -> None:
        """Apply rules and ask the user when needed.

        ``metadata`` is part of what an "allow for this conversation" grant
        covers; ``details`` is only shown in the approval request, so values
        such as click coordinates do not make every call ask again.
        """
        effect, reusable = operation_policy(context, action, resource, risk=risk)
        logger.info("Coding permission call=%s action=%s effect=%s resource_fingerprint=%s",
                    context.tool_call_id, action, effect, digest(resource), extra={"tool_call_id": context.tool_call_id,
                    "permission_action": action, "permission_effect": effect,
                    "resource_fingerprint": digest(resource)})
        if effect == "deny":
            raise CodingError("permission_denied", f"Policy denies {action}: {resource}")
        replies = self._recorded_replies(context)
        if effect == "allow" and not replies:
            return
        grant_key = self.grant_key(context, action, resource, metadata)
        legacy_id = digest(f"{context.tool_call_id}\0{grant_key}")
        request_id = digest(json.dumps([context.owner, context.message_id, legacy_id]))
        scope = self.reusable_scope(action, resource, metadata, grant_tool) if reusable else None
        reply = replies.get(request_id) or replies.get(legacy_id)
        if reply is not None:
            self._apply_reply(context, action, resource, grant_key, scope, reply)
            return
        if "deny" in replies.values():
            raise CodingError("permission_denied", f"User denied a required permission for {action}: {resource}")
        if effect == "allow" or self.grant_path(context, grant_key).is_file():
            return
        if context.tool_call_id and self._once_path(context, grant_key).is_file():
            return
        if scope and self.grant_path(context, self.reusable_key(context, action, scope)).is_file():
            return
        if not allow_interrupt:
            raise CodingError("permission_denied", "The resource requires approval after preparation; no operation was performed.")
        if not context.approval_supported or not context.thread_id or not context.tool_call_id:
            raise CodingError("approval_unavailable", "This channel does not support tool permission approval. Use the dashboard or configure an explicit allow/deny rule.")
        from langgraph.types import interrupt

        request = {
            "type": "permission_request", "request_id": request_id,
            "tool_call_id": context.tool_call_id, "message_id": context.message_id,
            "action": action, "resource": resource, "metadata": {**(details or {}), **metadata},
        }
        if scope:
            request["reusable_option"] = {"id": scope.decision, "label": scope.label}
        while True:
            approval = PermissionResume.model_validate(interrupt(request))
            if approval.request_id == request_id:
                break
            # A replayed node may contain resume values for a previously
            # settled permission. They never authorize this new operation.
        self._apply_reply(context, action, resource, grant_key, scope, approval.decision)

    def _apply_reply(self, context: InvocationContext, action: str, resource: str, grant_key: str,
                     scope: ReusableGrant | None, decision: PermissionDecision) -> None:
        if decision == "deny":
            logger.info("Coding approval call=%s decision=deny resource_fingerprint=%s",
                        context.tool_call_id, digest(resource), extra={"tool_call_id": context.tool_call_id,
                        "permission_decision": "deny", "resource_fingerprint": digest(resource)})
            raise CodingError("permission_denied", f"User denied {action}: {resource}")
        logger.info("Coding approval call=%s decision=%s resource_fingerprint=%s",
                    context.tool_call_id, decision, digest(resource), extra={"tool_call_id": context.tool_call_id,
                    "permission_decision": decision, "resource_fingerprint": digest(resource)})
        if decision == "allow_once":
            path = self._once_path(context, grant_key)
        elif decision == "allow_thread":
            path = self.grant_path(context, grant_key)
        elif scope is not None and decision == scope.decision:
            path = self.grant_path(context, self.reusable_key(context, action, scope))
            resource = scope.subject
        else:
            raise CodingError("permission_denied", "The operation is no longer eligible for the selected approval scope.")
        if not path.is_file():
            atomic_json(path, {"action": action, "resource": resource})

    @staticmethod
    def reusable_scope(action: str, resource: str, metadata: dict[str, Any],
                       grant_tool: str | None = None) -> ReusableGrant | None:
        if action == "shell":
            shell, workdir = metadata.get("shell"), metadata.get("workdir")
            if isinstance(shell, str) and isinstance(workdir, str) and workdir and (family := command_family(resource, shell=shell)):
                return ReusableGrant("allow_command_family", family, metadata)
        elif grant_tool:
            return ReusableGrant("allow_tool", grant_tool, {})
        return None

    @classmethod
    def reusable_key(cls, context, action, scope):
        return cls.grant_key(context, action, scope.subject, scope.binding, scope=scope.decision)

    def _once_path(self, context, grant_key):
        name = digest(context.message_id + context.tool_call_id + grant_key)[:32]
        return self.storage.owner_dir(context) / f"{name}.once"

    def _recorded_replies(self, context):
        if not context.thread_id or not context.tool_call_id:
            return {}
        path = self.storage.permission_reply_path(context.thread_id, context.tool_call_id)
        try:
            replies = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {request_id: reply["decision"] for request_id, reply in replies.items()
                if reply["message_id"] in (None, context.message_id)}

    def record_reply(self, thread_id: str, request: dict[str, Any], approval: PermissionResume,
                     *, message_id: str | None = None) -> None:
        """Keep an accepted reply available when earlier checks replay first."""
        if request.get("request_id") != approval.request_id:
            raise ValueError("The response does not match the pending permission request.")
        if not offered_decision(request, approval.decision):
            raise ValueError("The approval scope was not offered for this permission request.")
        tool_call_id = request.get("tool_call_id")
        if not tool_call_id:
            return
        path = self.storage.permission_reply_path(thread_id, tool_call_id)
        try:
            replies = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            replies = {}
        receipt = {"decision": approval.decision, "message_id": request.get("message_id", message_id)}
        previous = replies.get(approval.request_id)
        if previous is not None:
            if previous != receipt:
                raise ValueError("This permission request has already been answered.")
            return
        replies[approval.request_id] = receipt
        atomic_json(path, replies)


    @staticmethod
    def grant_key(context, action, resource, metadata, *, scope=None):
        identity = [context.agent_name, action, resource, metadata,
                    [rule.model_dump() for rule in context.permission_rules]]
        if scope is not None:
            identity.insert(0, scope)
        return digest(json.dumps(identity, sort_keys=True))

    def grant_path(self, context: InvocationContext, key: str):
        return self.storage.owner_dir(context) / f"{key[:32]}.grant"

    def granted_keys(self, context: InvocationContext) -> frozenset[str]:
        return frozenset(path.stem for path in self.storage.owner_dir(context).glob("*.grant"))

    @staticmethod
    def normalize_resource(context: InvocationContext, resource: str) -> str:
        return (os.path.normcase(resource) if context.backend == "local" else resource).replace("\\", "/")


def get_permissions(container=None) -> Permissions:
    from agent.modules.tools.runtime.services import get_tool_runtime

    return get_tool_runtime(container).permissions
