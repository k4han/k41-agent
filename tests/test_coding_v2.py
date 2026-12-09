"""Behavioral contracts for local coding execution, permissions and settlement."""

import asyncio
import base64
import hashlib
import os
import stat
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.messages.utils import convert_to_openai_messages
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command

from agent.modules.tools.builtin.file.adapter import SCHEMAS, make_coding_tool
from agent.modules.tools.builtin.file.models import CodingError, InvocationContext, PermissionRule, ToolDefinition
from agent.modules.tools.builtin.file.service import CodingService
from agent.modules.tools.builtin.file.storage import MAX_CAPTURE_BYTES, MAX_MODEL_BYTES, MAX_MODEL_LINES, bounded_text


@pytest.fixture
def coding(tmp_path, isolated_container):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = CodingService(tmp_path / "output")
    isolated_container._coding_service = service
    isolated_container._tool_runtime = service.runtime
    context = InvocationContext("default", str(workspace), "thread-1")
    return service, context, workspace


async def invoke(service, context, name, **args):
    async def execute(parsed, ctx, runtime):
        return await runtime.execute(name, parsed.model_dump(), ctx)
    definition = ToolDefinition(name, name, SCHEMAS[name], execute)
    return await service.invoke(definition, args, context)


def python_command(source):
    encoded = base64.b64encode(source.encode()).decode()
    argument = f"import base64;exec(base64.b64decode('{encoded}'))"
    if os.name == "nt":
        return f'& "{sys.executable}" -c "{argument}"'
    import shlex
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(argument)}"


def test_windows_shell_detection_skips_unavailable_app_execution_alias(tmp_path, monkeypatch):
    from agent.modules.tools.builtin.file import processes

    powershell = tmp_path / "powershell.exe"
    powershell.touch()
    commands = {"pwsh": str(tmp_path / "pwsh.exe"), "powershell": str(powershell)}
    monkeypatch.setattr(processes.platform, "system", lambda: "Windows")
    monkeypatch.setattr(processes.shutil, "which", commands.get)
    monkeypatch.delenv("K41_SHELL", raising=False)

    assert processes.resolve_shell() == str(powershell)
    assert processes.resolve_shell(commands["pwsh"]) == commands["pwsh"]


@pytest.mark.parametrize("alias_available", [True, False])
def test_windows_shell_detection_checks_powershell_store_alias(tmp_path, monkeypatch, alias_available):
    from agent.modules.tools.builtin.file import processes

    alias = tmp_path / "pwsh.exe"
    powershell = tmp_path / "powershell.exe"
    powershell.touch()
    commands = {"pwsh": str(alias), "powershell": str(powershell)}
    lstat = Path.lstat

    def alias_lstat(path):
        if path == alias:
            return SimpleNamespace(st_reparse_tag=stat.IO_REPARSE_TAG_APPEXECLINK)
        return lstat(path)

    def launch_probe(argv, **kwargs):
        assert argv == [str(alias), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "exit 0"]
        assert "K41_TEST_SERVER_SECRET" not in kwargs["env"]
        if not alias_available:
            raise OSError("The file cannot be accessed by the system")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(processes.platform, "system", lambda: "Windows")
    monkeypatch.setattr(processes.shutil, "which", commands.get)
    monkeypatch.setattr(Path, "lstat", alias_lstat)
    monkeypatch.setattr(processes.subprocess, "run", launch_probe)
    monkeypatch.delenv("K41_SHELL", raising=False)
    monkeypatch.setenv("K41_TEST_SERVER_SECRET", "not-for-the-probe")

    assert processes.resolve_shell() == str(alias if alias_available else powershell)


@pytest.mark.asyncio
async def test_read_pages_version_and_edit_after_external_change(coding):
    service, context, workspace = coding
    path = workspace / "source.txt"
    path.write_text("one\ntwo\nthree\n", encoding="utf-8")
    page = await invoke(service, context, "read", path="source.txt", limit=2)
    assert page.content.startswith("1: one\n2: two\n[version=")
    assert "next_offset=3" in page.content
    assert page.data["version"] == hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text("one\nchanged\nthree\n", encoding="utf-8")
    result = await invoke(service, context, "edit", path="source.txt", old_string="one", new_string="next")
    assert result.status == "success"
    assert path.read_text() == "next\nchanged\nthree\n"
    assert result.data["version"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", ["edit", "write"])
@pytest.mark.parametrize("targeted", [False, True])
def test_mutation_tool_schema_omits_expected_version(name, targeted):
    tool = make_coding_tool(name, targeted=targeted)
    schema = tool.tool_call_schema.model_json_schema()
    assert "expected_version" not in schema["properties"]
    assert "expected_version" not in tool.description
    assert ("target" in schema["properties"]) is targeted


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args"), [
    ("edit", {"old_string": "original", "new_string": "updated"}),
    ("write", {"content": "updated"}),
])
@pytest.mark.parametrize("expected_version", [None, "stale"])
async def test_mutation_rejects_removed_expected_version(coding, name, args, expected_version):
    service, context, workspace = coding
    path = workspace / "source.txt"
    path.write_text("original", encoding="utf-8")
    result = await invoke(service, context, name, path="source.txt", expected_version=expected_version, **args)
    assert result.error.code == "invalid_input"
    assert path.read_text() == "original"


@pytest.mark.asyncio
@pytest.mark.parametrize("append", [False, True])
async def test_write_uses_current_content_after_read(coding, append):
    service, context, workspace = coding
    path = workspace / "source.txt"
    path.write_text("original\n", encoding="utf-8")
    assert (await invoke(service, context, "read", path="source.txt")).status == "success"
    path.write_text("changed\n", encoding="utf-8")
    result = await invoke(service, context, "write", path="source.txt", content="replacement\n", append=append)
    assert result.status == "success"
    assert path.read_text() == ("changed\nreplacement\n" if append else "replacement\n")
    assert result.data["version"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_edit_preserves_bom_crlf_and_mode(coding):
    service, context, workspace = coding
    path = workspace / "source.txt"
    path.write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\n")
    path.chmod(0o640)
    before_mode = path.stat().st_mode
    result = await invoke(service, context, "edit", path="source.txt", old_string="one\ntwo", new_string="first\nsecond")
    assert result.status == "success"
    assert path.read_bytes() == b"\xef\xbb\xbffirst\r\nsecond\r\n"
    assert path.stat().st_mode == before_mode
    assert result.data["additions"] == 2 and result.data["deletions"] == 2


@pytest.mark.asyncio
async def test_concurrent_edits_do_not_overwrite_the_same_match(coding):
    service, context, workspace = coding
    path = workspace / "source.txt"
    path.write_text("original", encoding="utf-8")
    results = await asyncio.gather(*(invoke(service, replace(context, tool_call_id=f"call-{index}"), "edit",
        path="source.txt", old_string="original", new_string=str(index)) for index in range(2)))
    assert sorted(result.status for result in results) == ["error", "success"]
    assert next(result.error.code for result in results if result.error) == "not_found"
    assert path.read_text() in {"0", "1"}


@pytest.mark.asyncio
async def test_write_append_and_no_op(coding):
    service, context, workspace = coding
    assert (await invoke(service, context, "write", path="new.txt", content="one\n")).status == "success"
    assert (await invoke(service, context, "write", path="new.txt", content="two\n", append=True)).status == "success"
    assert (workspace / "new.txt").read_text() == "one\ntwo\n"
    result = await invoke(service, context, "edit", path="new.txt", old_string="one", new_string="one")
    assert result.error.code == "invalid_input"


@pytest.mark.asyncio
async def test_large_line_and_many_lines_are_bounded(coding):
    service, context, workspace = coding
    path = workspace / "large.txt"
    path.write_text("x" * (3 * MAX_MODEL_BYTES) + "\n" + "next\n" * 3000, encoding="utf-8")
    first = await invoke(service, context, "read", path="large.txt", limit=1)
    assert len(first.content.encode()) <= MAX_MODEL_BYTES
    assert first.data["next_offset"] == 2
    second = await invoke(service, context, "read", path="large.txt", offset=2)
    assert second.content.startswith("2: next")
    assert len(second.content.splitlines()) <= MAX_MODEL_LINES


@pytest.mark.asyncio
async def test_search_regex_fixed_text_and_engine(coding, monkeypatch):
    service, context, workspace = coding
    (workspace / "a.py").write_text("literal [\nmatch\n", encoding="utf-8")
    invalid = await invoke(service, context, "grep", pattern="[")
    assert invalid.error.code == "invalid_input"
    literal = await invoke(service, context, "grep", pattern="[", fixed_strings=True)
    assert literal.data["matches"][0]["line"] == 1
    assert literal.data["engine"] in {"python", "ripgrep"}
    single = await invoke(service, context, "grep", pattern="match", path="a.py")
    assert single.status == "success" and single.data["engine"] == literal.data["engine"]
    monkeypatch.setattr("agent.modules.tools.builtin.file.files.shutil.which", lambda name: None)
    fallback = await invoke(service, context, "grep", pattern="match")
    assert fallback.data["engine"] == "python"
    assert "a.py:2: match" in fallback.content


@pytest.mark.asyncio
async def test_external_symlink_is_not_searched(coding, tmp_path):
    service, context, workspace = coding
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        (workspace / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("Symlink privilege is unavailable.")
    read = await invoke(service, context, "read", path="link.txt")
    assert read.error.code == "permission_denied"
    search = await invoke(service, context, "grep", pattern="secret")
    assert not search.data["matches"]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["python", "ripgrep"])
@pytest.mark.parametrize(("name", "args"), [
    ("glob", {"pattern": "**/*.{py,md}"}),
    ("grep", {"pattern": "needle", "include": "*.{py,md}"}),
])
async def test_search_filters_names_before_resolving_or_authorizing(coding, monkeypatch, engine, name, args):
    import shutil

    service, context, workspace = coding
    if engine == "ripgrep" and not shutil.which("rg"):
        pytest.skip("ripgrep is unavailable.")
    if engine == "python":
        monkeypatch.setattr("agent.modules.tools.builtin.file.files.shutil.which", lambda name: None)
    source = workspace / "source.py"
    source.write_text("needle\n", encoding="utf-8")
    unrelated = [workspace / f"unrelated-{index}.txt" for index in range(256)]
    for path in unrelated:
        path.write_text("needle\n", encoding="utf-8")
    context = replace(context, permission_rules=(PermissionRule(action="read", resource="*unrelated-*", effect="deny"),))
    resolve = Path.resolve
    resolved_paths = []

    def record_resolution(path, *args, **kwargs):
        resolved_paths.append(path)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", record_resolution)
    result = await invoke(service, context, name, **args)

    assert result.status == "success", result.content
    assert result.data["engine"] == engine
    assert "source.py" in result.content
    assert not set(unrelated).intersection(resolved_paths)
    assert resolved_paths.count(source) == 2


@pytest.mark.asyncio
async def test_glob_resolves_only_enough_matches_for_limit(coding, monkeypatch):
    service, context, workspace = coding
    paths = [workspace / f"source-{index:03}.py" for index in range(128)]
    for path in paths:
        path.touch()
    resolve = Path.resolve
    resolved_paths = []

    def record_resolution(path, *args, **kwargs):
        resolved_paths.append(path)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", record_resolution)
    result = await invoke(service, context, "glob", pattern="**/*.py", limit=2)

    assert result.status == "success", result.content
    assert result.data["matches"] == ["source-000.py", "source-001.py"]
    assert result.output_truncated and result.data["truncated"]
    assert set(paths).intersection(resolved_paths) == set(paths[:3])


@pytest.mark.asyncio
async def test_search_preparation_resolves_files_off_event_loop_and_yields(coding, monkeypatch):
    service, context, workspace = coding
    paths = [workspace / f"source-{index:03}.py" for index in range(130)]
    for path in paths:
        path.touch()
    paths = set(paths)
    resolve = Path.resolve
    assert_allowed = service.permissions.assert_allowed
    resolution_threads = []
    authorization_threads = []
    checkpoints = []
    authorized = []
    loop = asyncio.get_running_loop()

    def record_resolution(path, *args, **kwargs):
        if path in paths:
            resolution_threads.append(threading.get_ident())
        return resolve(path, *args, **kwargs)

    def record_authorization(ctx, action, resource, **kwargs):
        if action == "read" and Path(resource) in paths:
            authorization_threads.append(threading.get_ident())
            authorized.append(resource)
            if len(authorized) == 1:
                loop.call_soon(lambda: checkpoints.append(len(authorized)))
        return assert_allowed(ctx, action, resource, **kwargs)

    monkeypatch.setattr(Path, "resolve", record_resolution)
    monkeypatch.setattr(service.permissions, "assert_allowed", record_authorization)
    values = SCHEMAS["grep"].model_validate({"pattern": "needle"}).model_dump()
    await service.prepare("grep", values, context)

    assert len(resolution_threads) == len(paths)
    assert threading.get_ident() not in resolution_threads
    assert authorization_threads == [threading.get_ident()] * len(paths)
    assert checkpoints and 0 < checkpoints[0] < len(paths)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["python", "ripgrep"])
async def test_search_canonical_targets_preserve_alias_paths(coding, monkeypatch, engine):
    import shutil

    from agent.modules.tools.builtin.file.files import SearchEntry

    service, context, workspace = coding
    if engine == "ripgrep" and not shutil.which("rg"):
        pytest.skip("ripgrep is unavailable.")
    source = workspace / "source.py"
    source.write_text("needle\nsecond needle\n", encoding="utf-8")
    entries = [SearchEntry(workspace / name, source, False) for name in ("alias.py", "source.py")]
    monkeypatch.setattr(service.files, "search_entries", lambda *args: (entries, engine))
    result = await invoke(service, context, "grep", pattern="needle")

    assert result.status == "success", result.content
    assert [(match["path"], match["line"]) for match in result.data["matches"]] == [
        ("alias.py", 1), ("alias.py", 2), ("source.py", 1), ("source.py", 2),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "pattern"), [("grep", "secret"), ("glob", "**/*.py")])
async def test_search_rejects_resolved_targets_outside_root(coding, tmp_path, monkeypatch, name, pattern):
    service, context, workspace = coding
    outside = tmp_path / "secret.py"
    outside.write_text("secret\n", encoding="utf-8")
    link = workspace / "link.py"
    resolve = Path.resolve

    def resolve_link(path, *args, **kwargs):
        return outside if path == link else resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_link)
    monkeypatch.setattr(service.files, "search_candidates", lambda *args: ([link], "python"))
    result = await invoke(service, context, name, pattern=pattern)

    assert result.status == "success", result.content
    assert result.data["matches"] == []


@pytest.mark.asyncio
async def test_search_read_approval_resumes_on_original_task(coding):
    service, context, workspace = coding
    (workspace / "source.py").write_text("needle\n", encoding="utf-8")
    context = replace(context, tool_call_id="search-approval", approval_supported=True,
                      permission_rules=(PermissionRule(action="read", resource="*source.py", effect="ask"),))
    graph = StateGraph(dict)

    async def search(state):
        result = await invoke(service, context, "grep", pattern="needle")
        return {"status": result.status, "content": result.content}

    graph.add_node("search", search)
    graph.add_edge(START, "search")
    graph.add_edge("search", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "search-approval"}}
    first = await compiled.ainvoke({}, config)
    request = first["__interrupt__"][0].value
    assert request["action"] == "read" and request["resource"].endswith("source.py")
    resumed = await compiled.ainvoke(Command(resume={"action": "permission", "request_id": request["request_id"],
                                                    "decision": "allow_once"}), config)
    assert resumed["status"] == "success"
    assert "source.py:1: needle" in resumed["content"]


@pytest.mark.skipif(os.name != "nt", reason="Windows device prefixes only.")
def test_search_scope_checks_skill_cache_with_device_prefix(tmp_path):
    from agent.modules.tools.builtin.file.paths import PathScope

    context = InvocationContext("default", str(tmp_path), "thread")
    scope = PathScope.from_context(context)
    target = Path("\\\\?\\" + str(tmp_path / ".k41-agent" / "s" / "inactive" / "guide.md"))
    with pytest.raises(CodingError) as exc:
        scope.check_skill_access(target, "read")
    assert exc.value.code == "not_found"


@pytest.mark.asyncio
async def test_permission_denial_and_unavailable_channel(coding):
    service, context, workspace = coding
    denied = replace(context, permission_rules=(PermissionRule(action="edit", effect="deny"),))
    result = await invoke(service, denied, "write", path="new.txt", content="new")
    assert result.error.code == "permission_denied"
    assert not (workspace / "new.txt").exists()
    asked = replace(context, permission_rules=(PermissionRule(action="edit", effect="ask"),))
    result = await invoke(service, asked, "write", path="new.txt", content="new")
    assert result.error.code == "approval_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args", "initial"), [
    ("write", {"path": "source.txt", "content": "submitted-content\n"}, None),
    ("write", {"path": "source.txt", "content": "submitted-content\n"}, "previous-content\n"),
    ("write", {"path": "source.txt", "content": "submitted-content\n", "append": True}, "previous-content\n"),
    ("edit", {"path": "source.txt", "old_string": "previous-content", "new_string": "submitted-content"}, "previous-content\n"),
])
async def test_mutation_diffs_are_ui_only_in_tool_node_and_history(coding, monkeypatch, name, args, initial):
    from agent.modules.conversations.history import _serialize_thread_messages
    from agent.shared.infrastructure.parsing import extract_tool_display_content

    service, context, workspace = coding
    if initial is not None:
        (workspace / "source.txt").write_text(initial, encoding="utf-8")
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: SimpleNamespace(get_agent=lambda name: None))
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([make_coding_tool(name)]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": context.thread_id}}
    result = await compiled.ainvoke({"messages": [AIMessage(content="", tool_calls=[
        {"name": name, "args": args, "id": "mutation-call"},
    ])]}, config, context={"working_dir": str(workspace)})
    message = result["messages"][-1]
    assert message.status == "success"
    assert "submitted-content" not in message.content
    assert "previous-content" not in message.content
    assert "version=" in message.content
    expected_diff = "+submitted-content"
    assert expected_diff in message.artifact["display_content"]
    assert expected_diff in extract_tool_display_content(message)
    assert _serialize_thread_messages([message])[0]["content"] == message.artifact["display_content"]
    assert convert_to_openai_messages([message])[0]["content"] == message.content
    saved = await compiled.aget_state(config)
    assert saved.values["messages"][-1].artifact == message.artifact


@pytest.mark.asyncio
async def test_large_mutation_diff_bounds_ui_without_inflating_model_content(coding):
    service, context, workspace = coding
    called = replace(context, tool_call_id="large-write")
    args = {"path": "large.txt", "content": "submitted-content\n" * 8000}
    result = await invoke(service, called, "write", **args)
    assert result.status == "success"
    assert "submitted-content" not in result.content and len(result.content.encode()) < 1024
    assert not result.output_truncated and result.display_truncated
    assert len(result.display_content.encode()) <= MAX_MODEL_BYTES
    assert len(result.display_content.splitlines()) <= MAX_MODEL_LINES
    assert result.data["diff_truncated"] and result.data["diff_output_refs"] == result.output_refs
    retained = await invoke(service, context, "read", path=result.output_paths[0])
    assert "+submitted-content" in retained.content
    assert (await invoke(service, called, "write", **args)) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("as_tool_call", [False, True])
async def test_direct_tool_invocation_without_runtime_call_id_excludes_diff(coding, monkeypatch, as_tool_call):
    service, context, workspace = coding
    monkeypatch.setattr("agent.modules.tools.runtime.invocation.invocation_context", lambda runtime: context)
    args = {"path": "direct.txt", "content": "submitted-content\n", "runtime": SimpleNamespace(tool_call_id=None)}
    tool = make_coding_tool("write")
    payload = {"type": "tool_call", "name": tool.name, "id": "direct-call", "args": args} if as_tool_call else args
    result = await tool.ainvoke(payload)
    content = result.content if isinstance(result, ToolMessage) else result
    assert isinstance(content, str)
    assert "submitted-content" not in content
    assert "diff" not in content and "display_content" not in content
    assert "version=" in content
    assert (workspace / "direct.txt").read_text() == "submitted-content\n"


@pytest.mark.asyncio
async def test_legacy_journal_replay_removes_diff_without_repeating_mutation(coding):
    import json

    service, context, workspace = coding
    called = replace(context, tool_call_id="legacy-write")
    args = {"path": "old.txt", "content": "submitted-content\n", "append": True}
    first = await invoke(service, called, "write", **args)
    legacy = first.model_copy(update={"content": first.display_content, "display_content": None})
    fingerprint = json.loads(service.storage.journal_path(called).read_text(encoding="utf-8"))["fingerprint"]
    service.storage.complete(called, fingerprint, legacy)
    replay = await invoke(service, called, "write", **args)
    assert "submitted-content" not in replay.content
    assert "+submitted-content" in replay.display_content
    assert (workspace / "old.txt").read_text() == "submitted-content\n"


@pytest.mark.asyncio
async def test_journal_prevents_reexecution_and_unknown_outcomes(coding):
    service, context, workspace = coding
    called = replace(context, tool_call_id="write-1")
    first = await invoke(service, called, "write", path="a.txt", content="once", append=True)
    second = await invoke(service, called, "write", path="a.txt", content="once", append=True)
    assert first == second and (workspace / "a.txt").read_text() == "once"
    changed = await invoke(service, called, "write", path="a.txt", content="different")
    assert changed.error.code == "invalid_input"
    uncertain = replace(context, tool_call_id="unknown")
    import json
    from agent.modules.tools.builtin.file.storage import digest
    args = {"path": "a.txt", "content": "must not append", "append": True}
    values = SCHEMAS["write"].model_validate(args).model_dump()
    fingerprint = digest(json.dumps(["write", values], sort_keys=True, ensure_ascii=True))
    service.storage.begin(uncertain, fingerprint)
    result = await invoke(service, uncertain, "write", **args)
    assert result.error.code == "unknown_outcome"
    assert (workspace / "a.txt").read_text() == "once"


@pytest.mark.asyncio
async def test_journal_with_removed_version_field_prevents_reexecution(coding):
    service, context, workspace = coding
    called = replace(context, tool_call_id="legacy-versioned-write")
    args = {"path": "legacy.txt", "content": "once", "append": True}
    applied = await invoke(service, called, "write", **args)
    assert applied.status == "success"
    legacy_values = {**SCHEMAS["write"].model_validate(args).model_dump(), "expected_version": None}
    service.storage.complete(called, service.fingerprint("write", legacy_values), applied)
    result = await invoke(service, called, "write", **args)
    assert result.error.code == "invalid_input"
    assert (workspace / "legacy.txt").read_text() == "once"


@pytest.mark.asyncio
async def test_process_stdin_cursor_exit_and_thread_isolation(coding):
    service, context, workspace = coding
    result = await invoke(service, context, "bash", command=python_command("import sys; print('ready', flush=True); value=sys.stdin.readline(); print(value, end='', flush=True); sys.exit(7)"), yield_time_ms=100)
    assert result.status == "running"
    job = service.processes.get(context, result.data["process_id"])
    foreign = replace(context, thread_id="thread-2")
    with pytest.raises(CodingError):
        service.processes.get(foreign, job.id)
    await service.processes.send(job, "hello\n")
    await asyncio.wait_for(job.finished.wait(), 8)
    observed = await service.processes.observe(job)
    assert "hello" in observed.content and observed.data["exit_code"] == 7
    repeated = await service.processes.observe(job)
    assert repeated.data["cursor"] == observed.data["cursor"]
    empty = await service.processes.observe(job, cursor=observed.data["cursor"])
    assert "hello" not in empty.content


@pytest.mark.asyncio
@pytest.mark.parametrize("tty", [False, True], ids=["pipe", "pty"])
async def test_agent_bash_terminal_uses_existing_process_and_stdin(coding, monkeypatch, tty):
    service, context, workspace = coding
    terminal = SimpleNamespace(output=[], state=None)

    def observe_terminal(job, **options):
        terminal.id = job.id
        terminal.options = options
        return SimpleNamespace(append=terminal.output.append, publish=lambda: None, finish=finish)

    def finish(status, exit_code):
        terminal.state = status, exit_code

    service.processes.terminal_observer = observe_terminal
    command = python_command(
        "import sys; print(f'parent tty={sys.stdin.isatty()}', flush=True); "
        "first = input(); second = input(); print(f'answer={first},{second}', flush=True); sys.exit(7)"
    )
    result = await service.invoke(make_coding_tool("bash").coding_definition,
                                  {"command": command, "tty": tty, "yield_time_ms": 0}, context)
    assert result.status == "running"
    job = service.processes.get(context, result.data["process_id"])
    assert terminal.id == job.id and terminal.options["cwd"] == str(workspace)
    assert terminal.options["command"] == command
    assert terminal.options["tty"] is tty and not terminal.options["has_secrets"]
    assert bool(terminal.options["resize"]) is tty
    if tty:
        await terminal.options["resize"](100, 30)
    newline = b"\r" if tty else b"\n"
    sending = asyncio.Event()
    release = asyncio.Event()
    original_send = service.processes._send

    async def send_after_disconnect(job, data):
        sending.set()
        await release.wait()
        await original_send(job, data)

    monkeypatch.setattr(service.processes, "_send", send_after_disconnect)
    viewer_input = asyncio.create_task(terminal.options["send"](b"human" + newline))
    await sending.wait()
    viewer_input.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await viewer_input
    await service.processes.send(job, (b"agent" + newline).decode())
    await asyncio.wait_for(job.finished.wait(), 15)

    output = "".join(terminal.output)
    assert f"parent tty={tty}" in output and "answer=human,agent" in output
    assert terminal.state == ("completed", 7)
    result = await service.processes.observe(job)
    assert result.error.code == "nonzero_exit" and result.data["exit_code"] == 7
    assert "answer=human,agent" in result.content

    terminal.id = None
    values = SCHEMAS["bash"].model_validate({"command": "echo internal", "yield_time_ms": 1000}).model_dump()
    internal = await service.execute("bash", values, context)
    await service.processes.get(context, internal.data["process_id"]).finished.wait()
    assert terminal.id is None


@pytest.mark.asyncio
async def test_agent_terminal_masks_execution_secrets_and_rejects_secret_pty(coding, monkeypatch):
    service, context, _ = coding
    command = python_command("import os; print(os.environ['TEST_AGENT_SECRET'])")
    secret_value = "private-value-for-agent-terminal"
    captured = []
    observed = []

    async def secrets(context, *, command):
        return {"TEST_AGENT_SECRET": secret_value}

    def observe_terminal(job, **options):
        observed.append(options)
        return SimpleNamespace(append=captured.append, publish=lambda: None, finish=lambda *_: None)

    monkeypatch.setattr(service, "resolve_process_secrets", secrets)
    service.processes.terminal_observer = observe_terminal
    bash = make_coding_tool("bash").coding_definition
    blocked = await service.invoke(bash, {"command": command, "tty": True}, context)
    assert blocked.error.code == "unsupported_terminal" and not observed

    result = await service.invoke(bash, {"command": f"{command} # {secret_value}", "yield_time_ms": 0}, context)
    job = service.processes.get(context, result.data["process_id"])
    await asyncio.wait_for(job.finished.wait(), 10)
    assert len(observed) == 1 and observed[0]["has_secrets"]
    assert observed[0]["command"] == f"{command} # [REDACTED]"
    assert "".join(captured).strip() == "[REDACTED]"
    assert secret_value not in job.retained_plain()


@pytest.mark.asyncio
async def test_agent_terminal_appears_after_five_seconds_independently_of_shell_yield(isolated_container, tmp_path, monkeypatch):
    from agent.modules.tools import get_coding_service
    from agent.modules.tools.runtime.services import WorkspaceToolRuntime
    from agent.modules.workspaces import TerminalTarget, WorkspaceRef, get_terminal_service

    context = InvocationContext("Example agent", str(tmp_path), "terminal-thread")
    isolated_container._tool_runtime = WorkspaceToolRuntime(tmp_path / "coding-output")
    coding = get_coding_service(isolated_container)
    service = get_terminal_service(isolated_container)
    bash = make_coding_tool("bash").coding_definition
    target = TerminalTarget(WorkspaceRef(locator=str(tmp_path)), context.thread_id)
    published = asyncio.Event()
    notify = service._changed

    def on_change():
        notify()
        published.set()

    monkeypatch.setattr(service, "_changed", on_change)
    try:
        quick = await coding.invoke(bash, {"command": "echo quick", "yield_time_ms": 0}, context)
        assert quick.status == "running"
        quick_job = coding.processes.get(context, quick.data["process_id"])
        await asyncio.wait_for(quick_job.finished.wait(), 10)
        assert service.list(target, "admin") == []
        assert quick_job.id not in service.sessions
        assert not published.is_set()

        command = python_command("print('live-view'); answer = input(); print(answer)")
        result = await coding.invoke(bash, {"command": command}, context)
        assert result.status == "running"
        job = coding.processes.get(context, result.data["process_id"])
        assert service.list(target, "admin") == []
        assert not published.is_set()

        await asyncio.wait_for(published.wait(), 10)
        assert time.monotonic() - job.started >= 5
        session = service.get(job.id, target, "admin")
        assert session.command == command
        assert session.summary()["source"] == "agent"
        assert service.list(target, "admin") == [session.summary()]
        assert session.summary()["status"] == "running"
        await session.write(b"done\n")

        await asyncio.wait_for(job.finished.wait(), 10)
        listed, = service.list(target, "admin")
        assert listed["id"] == session.id and listed["status"] == "completed" and listed["exit_code"] == 0
        output, _, _ = session.snapshot()
        assert b"live-view" in output and b"done" in output
    finally:
        await coding.processes.close()
        await service.close()


@pytest.mark.asyncio
async def test_shell_terminal_default_replays_pre_terminal_journal(coding):
    service, context, _ = coding
    called = replace(context, tool_call_id="pre-terminal-shell")
    command = "echo legacy"
    first = await invoke(service, called, "bash", command=command)
    legacy_values = {"command": command, "workdir": None, "timeout_seconds": 120, "yield_time_ms": 1000}
    service.storage.complete(called, service.fingerprint("bash", legacy_values), first)
    replay = await invoke(service, called, "bash", command=command, tty=False)
    assert replay.error is None and replay.data["process_id"] == first.data["process_id"]
    assert len(service.processes.jobs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [False, True], ids=["timeout", "thread-stop"])
async def test_agent_tty_timeout_and_thread_cleanup(coding, stop):
    service, context, _ = coding
    command = python_command("import time; time.sleep(30)")
    result = await invoke(service, context, "bash", command=command, tty=True,
                          timeout_seconds=30 if stop else 1, yield_time_ms=0)
    assert result.status == "running"
    job = service.processes.get(context, result.data["process_id"])
    if stop:
        assert service.processes.stop_thread_now(context.thread_id) == 1
    await asyncio.wait_for(job.finished.wait(), 10)

    assert job.exit_code() is not None
    assert (await service.processes.observe(job)).error.code == ("cancelled" if stop else "timeout")
    assert not service.processes.retiring_jobs


@pytest.mark.asyncio
async def test_process_timeout_and_stop(coding):
    import time
    service, context, workspace = coding
    result = await invoke(service, context, "bash", command=python_command("import time; time.sleep(30)"), timeout_seconds=1, yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    await asyncio.wait_for(job.finished.wait(), 8)
    assert (await service.processes.observe(job)).error.code == "timeout"
    result = await invoke(service, context, "bash", command=python_command("import time; time.sleep(30)"), yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    started = time.monotonic()
    stopped = await asyncio.wait_for(invoke(service, context, "stop_process", process_id=job.id), 8)
    assert time.monotonic() - started < 8
    assert job.process.poll() is not None
    assert stopped.status == "success" and stopped.error is None
    assert stopped.data["state"] == "cancelled"
    assert stopped.content.endswith("\n\nCommand was cancelled.")
    repeated = await invoke(service, context, "stop_process", process_id=job.id)
    assert repeated.status == "success" and repeated.error is None
    observed = await invoke(service, context, "read_process_output", process_id=job.id)
    assert observed.status == "error" and observed.error.code == "cancelled"


@pytest.mark.asyncio
async def test_stop_process_reports_real_errors(coding, monkeypatch):
    service, context, workspace = coding
    missing = await invoke(service, context, "stop_process", process_id="missing")
    assert missing.status == "error" and missing.error.code == "not_found"
    started = await invoke(service, context, "bash", command=python_command("import time; time.sleep(30)"), yield_time_ms=0)
    process_id = started.data["process_id"]
    try:
        foreign = await invoke(service, replace(context, thread_id="foreign"), "stop_process", process_id=process_id)
        assert foreign.status == "error" and foreign.error.code == "not_found"
        denied_context = replace(context, permission_rules=(PermissionRule(action="stop_process", effect="deny"),))
        denied = await invoke(service, denied_context, "stop_process", process_id=process_id)
        assert denied.status == "error" and denied.error.code == "permission_denied"

        def fail_stop(process):
            raise OSError("Could not terminate process.")

        with monkeypatch.context() as patch:
            patch.setattr("agent.modules.tools.builtin.file.processes.kill_tree", fail_stop)
            failed = await invoke(service, context, "stop_process", process_id=process_id)
        assert failed.status == "error" and failed.error.code == "execution_error"
    finally:
        await service.processes.close()


@pytest.mark.asyncio
async def test_process_large_output_has_bounded_capture_and_shared_artifact(coding, monkeypatch):
    service, context, workspace = coding
    monkeypatch.setattr("agent.modules.tools.builtin.file.processes.MAX_STORED_BYTES", 128 * 1024)
    result = await invoke(service, context, "bash", command=python_command("import sys; sys.stdout.write('x' * (3 * 1024 * 1024))"), yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    await asyncio.wait_for(job.finished.wait(), 10)
    observed = await service.processes.observe(job)
    assert job.stored_bytes <= 128 * 1024
    assert len(job.head) + len(job.tail) <= MAX_CAPTURE_BYTES
    assert observed.capture_truncated and observed.output_truncated
    assert len(observed.content.encode()) <= MAX_MODEL_BYTES
    read = await invoke(service, replace(context, thread_id="foreign"), "read", path=observed.output_paths[0])
    assert read.status == "success"
    assert read.content


@pytest.mark.asyncio
async def test_real_tool_node_permission_resume_and_error_status(coding, monkeypatch):
    service, context, workspace = coding
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: SimpleNamespace(get_agent=lambda name:
        SimpleNamespace(tool_permissions=[{"action": "edit", "effect": "ask"}])))
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([make_coding_tool("write")]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "graph-thread", "approval_supported": True}}
    raw_context = {"working_dir": str(workspace)}
    message = AIMessage(content="", tool_calls=[{"name": "write", "args": {"path": "approved.txt", "content": "once", "append": True}, "id": "approved-call"}])
    first = await compiled.ainvoke({"messages": [message]}, config, context=raw_context)
    assert "__interrupt__" in first, first["messages"][-1].content
    request = first["__interrupt__"][0].value
    assert request["type"] == "permission_request" and not (workspace / "approved.txt").exists()
    resumed = await compiled.ainvoke(Command(resume={"action": "permission", "request_id": request["request_id"], "decision": "allow_once"}), config, context=raw_context)
    assert resumed["messages"][-1].status == "success"
    assert resumed["messages"][-1].artifact["data"]["version"]
    assert (workspace / "approved.txt").read_text() == "once"


def test_bounding_is_utf8_safe_and_limits_lines():
    content, truncated = bounded_text("unicode: \U0001f600\n" * 20000, tail=True)
    assert truncated and len(content.encode()) <= MAX_MODEL_BYTES
    assert len(content.splitlines()) <= MAX_MODEL_LINES


@pytest.mark.asyncio
async def test_image_limit_and_binary_detection(coding):
    service, context, workspace = coding
    (workspace / "large.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024))
    assert (await invoke(service, context, "read", path="large.png")).error.code == "invalid_input"
    (workspace / "binary.bin").write_bytes(b"abc\0def")
    assert (await invoke(service, context, "read", path="binary.bin")).error.code == "invalid_input"
    (workspace / "small.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"small")
    result = await invoke(service, context, "read", path="small.png")
    assert result.content[1]["type"] == "image"


@pytest.mark.asyncio
async def test_search_checks_each_file_and_excludes_output_store(coding):
    service, context, workspace = coding
    (workspace / "secret.txt").write_text("secret", encoding="utf-8")
    denied = replace(context, permission_rules=(PermissionRule(action="read", resource="*secret.txt", effect="deny"),))
    result = await invoke(service, denied, "grep", pattern="secret")
    assert result.error.code == "permission_denied"
    internal = CodingService(workspace / "artifacts")
    ref, path = internal.storage.create_output(context)
    path.write_text("private-output", encoding="utf-8")
    result = await invoke(internal, context, "grep", pattern="private-output")
    assert result.data["matches"] == []


@pytest.mark.asyncio
async def test_permission_deny_precedence_and_agent_override(coding, monkeypatch, isolated_container):
    service, context, workspace = coding
    allowed = replace(context, permission_rules=(PermissionRule(action="edit", effect="deny"),
                      PermissionRule(action="edit", resource="*allowed.txt", effect="allow")))
    assert (await invoke(service, allowed, "write", path="allowed.txt", content="allowed")).error.code == "permission_denied"
    assert (await invoke(service, allowed, "write", path="denied.txt", content="denied")).error.code == "permission_denied"
    original_get = isolated_container.config_service.get
    monkeypatch.setattr(isolated_container.config_service, "get", lambda key, default=None:
        [{"action": "edit", "effect": "deny"}] if key == "tools.permissions" else original_get(key, default))
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: SimpleNamespace(get_agent=lambda name:
        SimpleNamespace(tool_permissions=[])))
    from agent.modules.tools.builtin.file.adapter import invocation_context
    runtime = SimpleNamespace(context={"working_dir": str(workspace)}, config={"configurable": {"thread_id": "t"}}, tool_call_id="id")
    assert invocation_context(runtime).permission_rules == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["allow_thread", "allow_tool", "deny"])
async def test_permission_thread_grant_and_denial(coding, decision):
    service, context, workspace = coding
    context = replace(context, tool_call_id="approval", approval_supported=True,
                      permission_rules=(PermissionRule(action="edit", effect="ask"),))
    graph = StateGraph(dict)
    async def node(state):
        result = await invoke(service, context, "write", path="approved.txt", content="approved")
        return {"status": result.status}
    graph.add_node("write", node)
    graph.add_edge(START, "write")
    graph.add_edge("write", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "approval-test"}}
    first = await compiled.ainvoke({}, config)
    request = first["__interrupt__"][0].value
    assert request["reusable_option"]["id"] == "allow_tool"
    resumed = await compiled.ainvoke(Command(resume={"action": "permission", "request_id": request["request_id"], "decision": decision}), config)
    assert resumed["status"] == ("error" if decision == "deny" else "success")
    assert (workspace / "approved.txt").exists() == (decision != "deny")
    if decision == "allow_thread":
        granted = replace(context, tool_call_id="next-call")
        assert (await invoke(service, granted, "write", path="approved.txt", content="next")).status == "success"
        other_thread = replace(granted, thread_id="other", approval_supported=False)
        assert (await invoke(service, other_thread, "write", path="approved.txt", content="forbidden")).error.code == "approval_unavailable"
        service.storage.clear_thread_grants(context.thread_id)
        assert (await invoke(service, replace(granted, tool_call_id="after-cleanup", approval_supported=False), "write", path="approved.txt", content="forbidden")).error.code == "approval_unavailable"
    if decision == "allow_tool":
        granted = replace(context, tool_call_id="next-call", approval_supported=False)
        assert (await invoke(service, granted, "write", path="second.txt", content="allowed")).status == "success"
        edit = await invoke(service, replace(granted, tool_call_id="edit-call"), "edit",
                            path="second.txt", old_string="allowed", new_string="changed")
        assert edit.error.code == "approval_unavailable"
        restricted = replace(granted, tool_call_id="restricted", permission_rules=(
            *context.permission_rules, PermissionRule(action="edit", resource="*/restricted.txt", effect="deny"),
        ))
        assert (await invoke(service, restricted, "write", path="restricted.txt", content="forbidden")).error.code == "permission_denied"


@pytest.mark.asyncio
async def test_batch_approval_before_any_effect_and_multiple_resumes(coding, monkeypatch):
    service, context, workspace = coding
    from agent.modules.tools import ToolResolver
    from agent.modules.workflows.nodes.tool import tool_node
    async def resolve(self, *args, **kwargs):
        return [make_coding_tool("write")]
    monkeypatch.setattr(ToolResolver, "aresolve_for_agent", resolve)
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: SimpleNamespace(get_agent=lambda name:
        SimpleNamespace(tool_permissions=[{"action": "edit", "effect": "ask"}])))
    graph = StateGraph(MessagesState)
    graph.add_node("tools", tool_node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    compiled = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "batch", "approval_supported": True}}
    raw_context = {"working_dir": str(workspace)}
    message = AIMessage(content="", tool_calls=[{"name": "write", "args": {"path": f"{index}.txt", "content": "once", "append": True}, "id": f"batch-{index}"} for index in range(2)])
    result = await compiled.ainvoke({"messages": [message]}, config, context=raw_context)
    for index in range(2):
        assert not list(workspace.glob("*.txt"))
        request = result["__interrupt__"][0].value
        result = await compiled.ainvoke(Command(resume={"action": "permission", "request_id": request["request_id"], "decision": "allow_once"}), config, context=raw_context)
    assert "__interrupt__" not in result
    assert len(result["messages"]) == 3
    assert all((workspace / f"{index}.txt").read_text() == "once" for index in range(2))


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args"), [
    ("edit", {"old_string": "original", "new_string": "updated"}),
    ("write", {"content": "updated"}),
])
@pytest.mark.parametrize("stage", ["before_commit", "before_replace"])
async def test_existing_file_changes_during_mutation_are_not_overwritten(coding, monkeypatch, name, args, stage):
    service, context, workspace = coding
    target = workspace / "source.txt"
    target.write_text("original", encoding="utf-8")
    if stage == "before_commit":
        commit = service.files.commit

        def change_before_commit(path, expected, content, ctx):
            target.write_text("concurrent", encoding="utf-8")
            return commit(path, expected, content, ctx)

        monkeypatch.setattr(service.files, "commit", change_before_commit)
    else:
        write_bytes = Path.write_bytes

        def change_after_temporary_write(path, content):
            written = write_bytes(path, content)
            if path.parent == target.parent and path.name.startswith(".tmp-"):
                target.write_text("concurrent", encoding="utf-8")
            return written

        monkeypatch.setattr(Path, "write_bytes", change_after_temporary_write)
    result = await invoke(service, context, name, path="source.txt", **args)
    assert result.error.code == "stale_content"
    assert target.read_text() == "concurrent"
    assert not list(workspace.glob(".tmp-*"))


@pytest.mark.asyncio
async def test_new_file_race_and_replaced_symlink_refuse_commit(coding, monkeypatch):
    service, context, workspace = coding
    target = workspace / "created.txt"
    original_link = os.link
    def create_before_link(source, destination):
        Path(destination).write_text("concurrent", encoding="utf-8")
        return original_link(source, destination)
    monkeypatch.setattr(os, "link", create_before_link)
    result = await invoke(service, context, "write", path="created.txt", content="overwrite")
    assert result.error.code == "stale_content" and target.read_text() == "concurrent"


@pytest.mark.asyncio
async def test_process_unicode_long_command_and_no_newline(coding):
    service, context, workspace = coding
    command = python_command("import sys; sys.stdout.write('unicode: \U0001f600'); sys.stdout.flush()") + "\n#" + "x" * 9000
    result = await invoke(service, context, "bash", command=command, yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    await asyncio.wait_for(job.finished.wait(), 10)
    assert "unicode: \U0001f600" in (await service.processes.observe(job)).content
    assert not list(service.storage.owner_dir(context).glob("*.ps1"))


@pytest.mark.asyncio
async def test_output_cursors_preserve_utf8_and_all_retained_lines(coding):
    service, context, workspace = coding
    result = await invoke(service, context, "bash", command=python_command("import sys; sys.stdout.write('line\U0001f600\\n' * 10000)"), yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    await asyncio.wait_for(job.finished.wait(), 10)
    cursor = 0
    pieces = []
    while cursor < job.stored_bytes:
        page = await service.processes.observe(job, cursor=cursor)
        assert page.data["cursor"] > cursor
        assert len(page.content.splitlines()) <= MAX_MODEL_LINES
        pieces.append(page.content.split("\n\nCommand exited with code ", 1)[0])
        cursor = page.data["cursor"]
    assert "".join(pieces).count("\U0001f600") == 10000
    preview = await service.processes.observe(job, preview=True)
    assert preview.data["tail_preview"] and "tail preview" in preview.content


@pytest.mark.asyncio
async def test_bash_nonzero_exit_sets_tool_message_error(coding, monkeypatch):
    service, context, _ = coding
    monkeypatch.setattr("agent.modules.tools.runtime.invocation.invocation_context", lambda runtime: context)
    runtime = SimpleNamespace(tool_call_id="failed-command")
    message = await make_coding_tool("bash").coroutine(
        runtime=runtime, command=python_command("import sys; print('failure detail'); sys.exit(2)"),
        yield_time_ms=30000,
    )
    assert message.status == "error"
    assert message.artifact["error"]["code"] == "nonzero_exit"
    assert message.artifact["data"]["exit_code"] == 2
    assert "failure detail" in message.content
    assert message.content.endswith("Command exited with code 2.")


@pytest.mark.asyncio
@pytest.mark.parametrize("orphan", [False, True])
async def test_process_tree_cleanup_including_exited_parent(coding, orphan):
    import time
    import psutil
    service, context, workspace = coding
    source = "import subprocess,sys,time; from pathlib import Path; child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],stdout=sys.stdout,stderr=sys.stderr); Path('child.pid').write_text(str(child.pid)); print('child-ready',flush=True)"
    if not orphan:
        source += "; time.sleep(60)"
    result = await invoke(service, context, "bash", command=python_command(source), yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    try:
        started = time.monotonic()
        for _ in range(100):
            if (workspace / "child.pid").exists():
                break
            await asyncio.sleep(0.05)
        pid = int((workspace / "child.pid").read_text())
        if not orphan:
            await service.processes.stop(job)
        await asyncio.wait_for(job.finished.wait(), 10)
        assert time.monotonic() - started < 10
        def is_dead(proc_pid: int) -> bool:
            try:
                proc = psutil.Process(proc_pid)
                return not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                return True

        for _ in range(50):
            if is_dead(pid):
                break
            await asyncio.sleep(0.05)
        assert is_dead(pid)
    finally:
        await service.processes.stop(job)


@pytest.mark.asyncio
async def test_thread_cleanup_and_output_retention(coding):
    import time
    service, context, workspace = coding
    result = await invoke(service, context, "bash", command=python_command("import time; time.sleep(30)"), yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    assert service.processes.stop_thread_now(context.thread_id) == 1
    await asyncio.wait_for(job.finished.wait(), 8)
    with pytest.raises(CodingError):
        service.processes.get(context, job.id)
    ref, path = service.storage.create_output(context)
    path.write_text("old output", encoding="utf-8")
    os.utime(path, (time.time() - 8 * 86400,) * 2)
    service.storage.cleanup()
    assert not path.exists()
    with pytest.raises(CodingError):
        service.storage.output_path(context, "../escape")


def test_all_workspace_backends_use_one_coding_toolset(coding):
    _, _, workspace = coding
    from agent.modules.tools import ToolResolver
    resolver = ToolResolver()
    tools = [make_coding_tool(name) for name in ("read", "write", "edit", "bash")]
    for backend in ("local", "daytona", "modal"):
        resolved = ToolResolver().for_workspace(tools, {"backend": backend, "locator": str(coding[1].workspace)})
        assert {tool.name for tool in resolved} == {"read", "write", "edit", "bash"}
        assert all(getattr(tool, "coding_definition", None) for tool in resolved)


@pytest.mark.asyncio
async def test_windows_powershell_fallback_preserves_unicode_and_native_exit(coding):
    import shutil
    if os.name != "nt" or not (shell := shutil.which("powershell.exe")):
        pytest.skip("Windows PowerShell fallback is unavailable.")
    service, context, workspace = coding
    service.shell = shell
    result = await invoke(service, context, "bash", command=python_command("import sys; print('emoji\U0001f600',flush=True); sys.exit(9)"), yield_time_ms=0)
    job = service.processes.get(context, result.data["process_id"])
    await asyncio.wait_for(job.finished.wait(), 10)
    output = await service.processes.observe(job)
    assert "emoji\U0001f600" in output.content and output.data["exit_code"] == 9
