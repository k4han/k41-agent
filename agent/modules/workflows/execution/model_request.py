"""Prepare run inputs once and commit only the successful model attempt."""

from langchain_core.messages import AIMessage, RemoveMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from agent.modules.workflows.decision_context import restore_legacy_decision_context
from agent.modules.workflows.execution.response_validation import complete_tool_history


class ModelHistory:
    """Keep pending notifications, inserted messages and skill receipts together."""

    def __init__(self, state, notifications, context, thread_id, agent_name, skill_tools):
        self.notifications = notifications
        self.context = context
        self.thread_id = thread_id
        self.agent_name = agent_name
        self.skill_tools = skill_tools
        self.insertions = []
        self.state = state
        self.history = None
        self.active_skills = state.get("active_skills", {})
        self.processed = state.get("processed_skill_messages", [])
        self.decision_updates = {}
        self.rebuilt = False

    async def prepare(self):
        from agent.modules.skills import active_context, skill_commands

        queue = getattr(self.context, "chat_queue_turn", None)
        workspace = self.context.get_workspace()
        added = await queue.take_insertions(self.thread_id, workspace) if queue is not None else []
        if self.history is not None and not added:
            return None
        self.insertions.extend(added)
        original = self.state["messages"]
        pending = [*self.notifications.get("messages", []), *self.insertions]
        messages = [*original, *pending] if pending else original
        history = complete_tool_history(messages)
        model_state = {**self.state, **self.notifications, "messages": history}
        self.history = history
        self.rebuilt = history is not messages
        try:
            groups = [skill_commands(original)]
            groups.extend(skill_commands((message,)) for message in self.insertions)
            if self.state.get("active_skills") or any(commands for commands, _ in groups):
                history, self.active_skills, self.processed = await active_context(
                    model_state, workspace=workspace, thread_id=self.thread_id or "", agent_name=self.agent_name,
                    names=self.context.get_allowed_skill_names(), tools=self.skill_tools, command_groups=groups,
                )
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            self.active_skills = self.state.get("active_skills", {}) if any(
                tool.name == "skill" for tool in self.skill_tools
            ) else {}
            self.processed = self.state.get("processed_skill_messages", [])
            updates = self.commit(AIMessage(content=f"Unable to use the requested skill: {exc}"))
            updates["active_skills"] = self.active_skills
            return updates
        self.history, self.decision_updates = await restore_legacy_decision_context(
            model_state, history, self.context.get_working_dir(),
        )
        self.rebuilt = self.history is not messages
        return None

    def commit(self, response, history_updates=None):
        messages = history_updates
        if not messages:
            if self.rebuilt:
                messages = [RemoveMessage(id=REMOVE_ALL_MESSAGES), *self.history]
            else:
                messages = [*self.notifications.get("messages", []), *self.insertions]
        updates = {**self.notifications, **self.decision_updates, "messages": [*messages, response]}
        if self.active_skills or self.state.get("active_skills") or self.processed:
            updates.update(active_skills=self.active_skills, processed_skill_messages=self.processed)
        return updates
