"""Git status and explicit Git operations in a live workspace checkout."""

from __future__ import annotations

from base64 import b64encode
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
import hashlib
import logging
import os
from pathlib import Path
import posixpath
import re
import shlex
import subprocess
from urllib.parse import urlsplit
from uuid import uuid4

import anyio

from agent.modules.workspaces.backends import CommandResult
from agent.modules.workspaces.constants import GIT_TIMEOUT_SECONDS
from agent.modules.workspaces.git_utils import WORKSPACE_STORAGE_EXCLUDE_COMMAND
from agent.modules.workspaces.refs import WorkspaceRef
from agent.shared.infrastructure.subprocess_utils import hidden_subprocess_kwargs


_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")
_REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_SCP_REMOTE = re.compile(r"(?:[A-Za-z0-9_.-]+@)?(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\]):[^:]+\Z")
_ACTIVE_OPERATIONS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer", "BISECT_START")
logger = logging.getLogger(__name__)


class WorkspaceGitError(ValueError):
    def __init__(self, message: str, code: str = "git_operation_failed", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def github_repository(url: str) -> str:
    """Identify a GitHub.com repository from an effective Git remote URL."""
    if url.startswith("git@github.com:"):
        path = url.removeprefix("git@github.com:")
    else:
        try:
            parts = urlsplit(url)
            if parts.hostname != "github.com" or parts.scheme not in {"https", "ssh"} or parts.query or parts.fragment:
                return ""
            if parts.port not in {None, 443 if parts.scheme == "https" else 22}:
                return ""
            path = parts.path.removeprefix("/")
        except ValueError:
            return ""
    name = path.rstrip("/").removesuffix(".git")
    return name if _REPO_NAME.fullmatch(name) and not {".", ".."}.intersection(name.split("/")) else ""


def validate_remote_url(url: str) -> None:
    if url and not any(ch.isspace() or ord(ch) < 32 or ch in "\\?#" for ch in url):
        if "://" not in url and _SCP_REMOTE.fullmatch(url) and not re.match(r"^[a-zA-Z]:", url):
            return
        try:
            parts = urlsplit(url)
            valid_port = parts.port is None or parts.port > 0
            if (parts.scheme in {"https", "ssh"} and parts.hostname and valid_port and parts.path.strip("/")
                    and parts.password is None and (parts.scheme == "ssh" or parts.username is None)):
                return
        except ValueError:
            pass
    raise WorkspaceGitError("Enter an HTTPS or SSH repository URL without embedded credentials.", "invalid_git_remote")


@dataclass(frozen=True)
class GitChange:
    index: str
    worktree: str
    old_path: str = ""

    @property
    def staged(self) -> bool:
        return self.index not in ".?"

    @property
    def unstaged(self) -> bool:
        return self.worktree != "."


@dataclass
class GitState:
    raw: str
    root: str
    branch: str = ""
    head: str = ""
    upstream: str = ""
    changes: dict[str, GitChange] = field(default_factory=dict)
    conflicted: bool = False
    remote_names: list[str] = field(default_factory=list)
    remote: str = ""
    remote_url: str = ""
    fetch_url: str = ""
    local_heads: dict[str, str] = field(default_factory=dict)
    tracking_heads: dict[str, str] = field(default_factory=dict)
    upstream_remote: str = ""
    upstream_ref: str = ""
    default_branch: str = ""
    remote_branches: list[str] = field(default_factory=list)
    ahead: int | None = None
    behind: int | None = None
    pending_push: bool = False
    pr_candidate: bool = False
    author_configured: bool = True
    read_only_reason: str = ""

    @property
    def tracking_prefix(self) -> str:
        return f"refs/remotes/{self.remote}/"

    @property
    def same_destination(self) -> bool:
        if not self.fetch_url or not self.remote_url:
            return False
        repository = github_repository(self.remote_url)
        return self.remote_url == self.fetch_url or bool(
            repository and repository.casefold() == github_repository(self.fetch_url).casefold()
        )

    @property
    def can_pull(self) -> bool:
        return bool(self.branch and self.head and self.fetch_url and self.upstream_remote == self.remote
                    and self.upstream_ref.startswith(self.tracking_prefix))

    def revision(self, identity: str) -> str:
        values = [identity, self.root, self.raw, self.remote, self.remote_url, self.fetch_url, self.default_branch,
                  self.upstream_remote, self.upstream_ref, *self.remote_names]
        values.extend(f"local:{name}:{oid}" for name, oid in sorted(self.local_heads.items()))
        values.extend(f"remote:{name}:{oid}" for name, oid in sorted(self.tracking_heads.items()))
        return hashlib.sha256("\0".join(values).encode()).hexdigest()


def parse_status(raw: str, root: str) -> GitState:
    state = GitState(raw, root)
    records = iter(raw.split("\0"))
    for record in records:
        if record.startswith("# branch."):
            key, _, value = record[9:].partition(" ")
            if key == "head" and value != "(detached)":
                state.branch = value
            elif key == "oid" and value != "(initial)":
                state.head = value
            elif key == "upstream":
                state.upstream = value
        elif record.startswith("1 "):
            fields = record.split(" ", 8)
            state.changes[fields[-1]] = GitChange(*fields[1])
        elif record.startswith("2 "):
            fields = record.split(" ", 9)
            state.changes[fields[-1]] = GitChange(*fields[1], next(records))
        elif record.startswith("u "):
            fields = record.split(" ", 10)
            state.changes[fields[-1]] = GitChange(*fields[1])
            state.conflicted = True
        elif record.startswith("? "):
            state.changes[record[2:]] = GitChange("?", "?")
    return state


@dataclass(frozen=True)
class GitRemoteState:
    default_branch: str
    heads: dict[str, str]


class WorkspaceGit:
    def __init__(self, workspace: WorkspaceRef, sandbox=None):
        self.workspace = workspace
        self.sandbox = sandbox
        self.cwd = sandbox.root if sandbox is not None else str(Path(workspace.locator).resolve())

    @classmethod
    async def open(cls, workspace: WorkspaceRef) -> WorkspaceGit:
        if workspace.backend == "local":
            return cls(workspace)
        from agent.modules.workspaces import create_workspace_runtime_backend
        ref = workspace.model_copy(deep=True)
        ref.metadata["_require_running"] = True
        return cls(ref, await create_workspace_runtime_backend(ref))

    async def run(self, *args: str, check: bool = True, timeout: int = GIT_TIMEOUT_SECONDS,
                  cwd: str | None = None, auth: tuple[str, str] | None = None) -> CommandResult:
        directory = cwd or self.cwd
        try:
            if self.sandbox is None:
                result = await anyio.to_thread.run_sync(partial(self._run_local, directory, args, timeout, auth))
            else:
                result = await self._run_sandbox(directory, args, timeout, auth)
        except FileNotFoundError as exc:
            raise WorkspaceGitError("Git or the workspace directory is unavailable.", "git_unavailable", 410) from exc
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise WorkspaceGitError("The Git operation timed out. Refresh Git status before retrying.", "git_timeout", 504) from exc
        except Exception:
            if not auth:
                raise
            raise WorkspaceGitError("The authenticated GitHub operation could not run in this workspace.", "git_remote_failed", 502) from None
        if result.truncated or result.exit_code is None or (check and result.exit_code != 0):
            # Git and credential helpers can include raw URLs or arbitrary configuration in errors.
            # Surface operation-specific messages at the call site without returning those values.
            raise WorkspaceGitError("Git could not complete the operation. Refresh Git status and try again.")
        return result

    def _run_local(self, directory, args, timeout, auth) -> CommandResult:
        environment = {key: value for key, value in os.environ.items() if key not in _REPO_ENV}
        environment.update(_GIT_ENV)
        if auth:
            environment.update(_auth_env(auth[0]), GIT_CONFIG_VALUE_1=auth[1])
            environment = {key: value for key, value in environment.items() if not key.startswith("GIT_TRACE")}
        completed = subprocess.run(["git", *args], cwd=directory, env=environment, stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=timeout,
                                   **hidden_subprocess_kwargs())
        output = completed.stdout if completed.returncode == 0 else completed.stdout + completed.stderr
        return CommandResult(output.decode("utf-8", errors="replace"), completed.returncode)

    @asynccontextmanager
    async def _sandbox_credential(self, header: str):
        result = await self.sandbox.execute_coding_command("umask 077; mktemp -d /tmp/k41-workspace-git.XXXXXXXX")
        directory = result.output.strip()
        if result.exit_code != 0 or not re.fullmatch(r"/tmp/k41-workspace-git\.[a-zA-Z0-9]{8}", directory):
            raise WorkspaceGitError("Could not prepare GitHub credentials in the sandbox.")
        file_path = f"{directory}/header"
        try:
            if posixpath.commonpath((self.cwd, directory)) == self.cwd:
                raise WorkspaceGitError("The sandbox cannot store the GitHub credential outside this workspace.")
            await self.sandbox.upload_coding_file(header.encode(), file_path)
            yield file_path
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    cleanup = await self.sandbox.execute_coding_command(
                        f"rm -f -- {shlex.quote(file_path)} && rmdir -- {shlex.quote(directory)}"
                    )
                    if cleanup.exit_code != 0:
                        logger.warning("Could not clean up sandbox Git credential directory.")
                except Exception:
                    logger.warning("Could not clean up sandbox Git credential directory.")

    async def _run_sandbox(self, directory, args, timeout, auth) -> CommandResult:
        command = shlex.join(["git", "-C", directory, *args])
        environment = dict(_GIT_ENV)
        clean = "unset " + " ".join(_REPO_ENV) + "; "
        if auth:
            environment.update(_auth_env(auth[0]))
            async with self._sandbox_credential(auth[1]) as path:
                clean += 'for key in $(env | cut -d= -f1 | grep "^GIT_TRACE[A-Z0-9_]*$"); do unset "$key"; done; '
                prefix = shlex.join(["env", *(f"{key}={value}" for key, value in environment.items())])
                return await self.sandbox.execute_coding_command(
                    clean + f'GIT_CONFIG_VALUE_1="$(cat -- {shlex.quote(path)})" || exit; export GIT_CONFIG_VALUE_1; '
                    + prefix + " " + command,
                    timeout=timeout,
                )
        prefix = shlex.join(["env", *(f"{key}={value}" for key, value in environment.items())])
        return await self.sandbox.execute_coding_command(clean + prefix + " " + command, timeout=timeout)

    async def status(self, requested_remote: str | None = None) -> GitState | None:
        top = await self.run("rev-parse", "--show-toplevel", check=False)
        if top.exit_code != 0:
            if "not a git repository" in top.output and not await self._has_git_marker():
                return None
            raise WorkspaceGitError("The workspace does not have an accessible Git working tree.", "git_read_only", 409)
        root = top.output.rstrip("\r\n")
        result = await self.run("status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all", "--", ".")
        state = parse_status(result.output, root)
        if not self._at_root(root):
            state.read_only_reason = "Open the Git repository root as the workspace to make Git changes."
            return state
        if state.conflicted or await self._operation_in_progress():
            state.read_only_reason = "Finish the current merge, rebase or other Git operation before making Git changes."
        author = await self.run("-c", "user.useConfigOnly=true", "var", "GIT_AUTHOR_IDENT", check=False)
        committer = await self.run("-c", "user.useConfigOnly=true", "var", "GIT_COMMITTER_IDENT", check=False)
        state.author_configured = author.exit_code == committer.exit_code == 0
        await self._local_branches(state)
        state.remote_names = (await self.run("remote")).output.splitlines()
        state.remote = _select_remote(state.remote_names, state.upstream_remote, requested_remote)
        if state.remote:
            await self._cached_remote_status(state)
        return state

    async def _has_git_marker(self) -> bool:
        if self.sandbox is None:
            return await anyio.to_thread.run_sync(os.path.lexists, Path(self.cwd) / ".git")
        path = shlex.quote(posixpath.join(self.cwd, ".git"))
        result = await self.sandbox.execute_coding_command(f"test -e {path} || test -L {path}")
        if result.exit_code not in (0, 1):
            raise WorkspaceGitError("Could not verify that the workspace can be initialized.")
        return result.exit_code == 0

    async def initialize(self) -> None:
        await self.run("init", "--initial-branch=main")
        if self.sandbox is not None:
            result = await self.sandbox.execute_coding_command(WORKSPACE_STORAGE_EXCLUDE_COMMAND)
            if result.exit_code != 0:
                raise WorkspaceGitError("Git was initialized, but the workspace storage could not be excluded.")
            return
        exclude = await self.run("rev-parse", "--git-path", "info/exclude")
        path = Path(self.cwd) / exclude.output.rstrip("\r\n")

        def exclude_workspace_storage() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("ab+") as file:
                file.seek(0)
                content = file.read()
                if b".k41-agent/" not in content.splitlines():
                    prefix = b"\n" if content and not content.endswith(b"\n") else b""
                    file.write(prefix + b".k41-agent/\n")

        await anyio.to_thread.run_sync(exclude_workspace_storage)

    def _at_root(self, root: str) -> bool:
        if self.sandbox is None:
            return Path(root).resolve() == Path(self.cwd)
        return root == posixpath.normpath(self.cwd) or self.cwd == "."

    async def _operation_in_progress(self) -> bool:
        result = await self.run("rev-parse", "--absolute-git-dir")
        directory = result.output.rstrip("\r\n")
        if self.sandbox is None:
            return any((Path(directory) / name).exists() for name in _ACTIVE_OPERATIONS)
        tests = " || ".join(shlex.join(["test", "-e", posixpath.join(directory, name)]) for name in _ACTIVE_OPERATIONS)
        response = await self.sandbox.execute_coding_command(tests)
        if response.exit_code not in (0, 1):
            raise WorkspaceGitError("Could not verify that the checkout is ready for Git changes.")
        return response.exit_code == 0

    async def _local_branches(self, state: GitState) -> None:
        result = await self.run(
            "for-each-ref", "--format=%(refname)%09%(objectname)%09%(upstream)%09%(upstream:remotename)", "refs/heads/",
        )
        for line in result.output.splitlines():
            ref, oid, upstream, remote = line.split("\t")
            branch = ref.removeprefix("refs/heads/")
            state.local_heads[branch] = oid
            if branch == state.branch:
                state.upstream_remote, state.upstream_ref = remote, upstream

    async def _cached_remote_status(self, state: GitState) -> None:
        urls = await self.run("remote", "get-url", "--push", "--all", "--", state.remote, check=False)
        if urls.exit_code == 0 and len(urls.output.splitlines()) == 1:
            state.remote_url = urls.output.rstrip("\r\n")
        fetch = await self.run("remote", "get-url", "--", state.remote, check=False)
        if fetch.exit_code == 0:
            state.fetch_url = fetch.output.rstrip("\r\n")
        prefix = state.tracking_prefix
        result = await self.run("for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)", prefix)
        tracked_default = ""
        refs = state.tracking_heads
        for line in result.output.splitlines():
            if not line.startswith(prefix):
                continue
            ref, oid, symref = line.split("\t")
            if ref == prefix + "HEAD" and symref.startswith(prefix):
                tracked_default = symref.removeprefix(prefix)
            elif not symref:
                refs[ref.removeprefix(prefix)] = oid
        if state.can_pull and (upstream_head := refs.get(state.upstream_ref.removeprefix(prefix))):
            state.ahead, state.behind = await self.compare(upstream_head, state.head)
        if not state.same_destination:
            return  # Tracking refs describe the fetch repository, which may be a different destination.
        state.remote_branches = sorted(refs)
        if tracked_default in refs:
            state.default_branch = tracked_default
        repository = github_repository(state.remote_url)
        metadata = self.workspace.metadata
        default_hint = str(metadata.get("default_branch") or "")
        if (not state.default_branch and default_hint in refs and repository
                and repository.casefold() == str(metadata.get("repository_full_name") or "").casefold()):
            state.default_branch = default_hint
        if not state.head or not state.branch or not state.remote_url:
            return
        tracking_head = refs.get(state.branch)
        base_head = refs.get(state.default_branch)
        if tracking_head:
            if tracking_head == refs.get(state.upstream_ref.removeprefix(prefix)) and state.ahead is not None:
                push_ahead = state.ahead
            else:
                push_ahead, push_behind = await self.compare(tracking_head, state.head)
                if state.ahead is None:
                    state.ahead, state.behind = push_ahead, push_behind
            state.pending_push = bool(push_ahead)
        else:
            result = await self.run("rev-list", "--max-count=1", state.head, "--not", f"--remotes={state.remote}")
            state.pending_push = bool(result.output.strip())
        if state.branch != state.default_branch and base_head and repository:
            ahead, _ = await self.compare(base_head, state.head)
            state.pr_candidate = bool(ahead)

    async def compare(self, base: str, head: str) -> tuple[int, int]:
        result = await self.run("rev-list", "--left-right", "--count", f"{base}...{head}")
        behind, ahead = result.output.split()
        return int(ahead), int(behind)

    async def stage(self, state: GitState, paths: list[str] | None, *, unstage: bool) -> None:
        if paths is None:
            if not any(change.staged if unstage else change.unstaged for change in state.changes.values()):
                return
            selected = {".": None}
        else:
            selected = {}
            for path in paths:
                change = state.changes.get(path)
                if not change or not (change.staged if unstage else change.unstaged):
                    raise WorkspaceGitError("The selected changes are out of date. Reload Git status.", "stale_git_status", 409)
                selected[path] = None
                if change.old_path and "R" in (change.index, change.worktree):
                    # A staged rename needs both sides when unstaging. The old side may already be staged for deletion.
                    if unstage or change.index == ".":
                        selected[change.old_path] = None
        if unstage:
            args = ("restore", "--staged") if state.head else ("rm", "--cached", "-f", "-r", "--ignore-unmatch")
        else:
            args = ("add", "-A")
        result = await self.run("--literal-pathspecs", *args, "--", *selected, check=False, timeout=30)
        if result.exit_code != 0:
            raise WorkspaceGitError("Git could not update the selected files in the index.")

    async def create_branch(self, branch: str) -> None:
        valid = await self.run("check-ref-format", f"refs/heads/{branch}", check=False)
        if branch.startswith("-") or valid.exit_code != 0:
            raise WorkspaceGitError("Enter a valid branch name.")
        result = await self.run("switch", "--no-overwrite-ignore", "-c", branch, check=False)
        if result.exit_code != 0:
            raise WorkspaceGitError("Git could not create that branch. Check whether the name is already in use.")

    async def switch_branch(self, state: GitState, branch: str, *, track: bool) -> None:
        if track:
            if branch not in state.tracking_heads or branch in state.local_heads:
                raise WorkspaceGitError("Reload Git status and select a remote branch without a local branch of the same name.", "stale_git_status", 409)
            args = ("-c", branch, "--track", "--", state.tracking_prefix + branch)
        else:
            if branch not in state.local_heads:
                raise WorkspaceGitError("The local branch no longer exists. Reload Git status.", "stale_git_status", 409)
            args = ("--", branch)
        result = await self.run("switch", "--no-guess", "--no-overwrite-ignore", "--no-recurse-submodules", *args, check=False)
        if result.exit_code != 0:
            raise WorkspaceGitError("Could not switch branches. Check for local changes or a branch in use by another checkout.", "git_switch_failed", 409)

    async def add_origin(self, state: GitState, url: str) -> None:
        validate_remote_url(url)
        repository = github_repository(url).casefold()
        if state.remote_names:
            configured = await self.run("config", "--get-all", "remote.origin.url", check=False)
            urls = configured.output.splitlines() if configured.exit_code == 0 else []
            if state.remote_names == ["origin"] and len(urls) == 1:
                if repository:
                    if (github_repository(urls[0]).casefold() == repository
                            and github_repository(state.fetch_url).casefold() == github_repository(state.remote_url).casefold() == repository):
                        return
                elif urls[0] == url:
                    return
            raise WorkspaceGitError("This workspace already has a Git remote.", "git_remote_exists", 409)
        if repository:
            name = f"k41-git-{uuid4().hex[:12]}"
            listing = await self.run("-c", f"remote.{name}.url={url}", "remote", "-v")
            targets = [line.split("\t", 1)[1].rsplit(" ", 1)[0] for line in listing.output.splitlines() if line.startswith(name + "\t")]
            if len(targets) != 2 or any(github_repository(target).casefold() != repository for target in targets):
                raise WorkspaceGitError("Git URL rewriting changes the GitHub repository for this remote.", "invalid_git_remote")
        await self.run("remote", "add", "--", "origin", url)

    async def pull(self, state: GitState, destination: GitDestination) -> str:
        if not state.can_pull:
            raise WorkspaceGitError("Select the remote that tracks this branch before pulling.", "git_no_upstream", 409)
        if state.changes:
            raise WorkspaceGitError("Commit or set aside local changes before pulling.", "git_dirty_worktree", 409)
        await destination.fetch(state)
        current = await self.status(state.remote)
        if (not current or current.head != state.head or current.branch != state.branch or current.changes or current.read_only_reason
                or current.upstream_ref != state.upstream_ref or current.fetch_url != state.fetch_url):
            raise WorkspaceGitError("The checkout changed while fetching. Reload Git status.", "stale_git_status", 409)
        upstream_head = current.tracking_heads.get(state.upstream_ref.removeprefix(state.tracking_prefix))
        if not upstream_head:
            raise WorkspaceGitError("The upstream branch no longer exists.", "git_no_upstream", 409)
        result = await self.run(
            "-c", f"branch.{state.branch}.mergeOptions=", "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore",
            "--", upstream_head, check=False, timeout=60,
        )
        if result.exit_code != 0:
            if "fast-forward" in result.output:
                raise WorkspaceGitError("The local and upstream branches have diverged. Pull requires a fast-forward update.", "git_non_fast_forward", 409)
            raise WorkspaceGitError("Git could not update the branch. Check for files that would be overwritten.", "git_pull_failed", 409)
        return (await self.run("rev-parse", "HEAD")).output.strip()

    async def commit(self, state: GitState, message: str, author_name: str, author_email: str, *, bot_coauthor: str = "") -> str:
        if not state.branch or (state.remote and state.branch == state.default_branch):
            raise WorkspaceGitError("Create a branch before committing from the default branch or detached HEAD.")
        if not any(change.staged for change in state.changes.values()):
            raise WorkspaceGitError("Stage at least one file before committing.")
        if not state.author_configured and not (author_name and author_email):
            raise WorkspaceGitError("Enter a Git author name and email for this commit.")
        config = ["-c", "user.useConfigOnly=true"]
        if author_name and author_email:
            config.extend(("-c", f"user.name={author_name}", "-c", f"user.email={author_email}"))
        args = ["commit", "-m", message]
        if bot_coauthor:
            config.extend(("-c", "trailer.co-authored-by.ifexists=addIfDifferent", "-c", "trailer.co-authored-by.ifmissing=add"))
            args.extend(("--trailer", f"Co-authored-by: {bot_coauthor}"))
        result = await self.run(*config, *args, check=False, timeout=60)
        if result.exit_code != 0:
            raise WorkspaceGitError("Git rejected the commit. Check the Git author, signing configuration and commit hooks.")
        return (await self.run("rev-parse", "HEAD")).output.strip()

    async def destination(self, state: GitState, app_token: str = "", *, fetch: bool = False) -> GitDestination:
        url = state.fetch_url if fetch else state.remote_url
        if not url:
            raise WorkspaceGitError("Select a configured Git remote for this operation.")
        # Read the effective push URL, even when pushurl differs from the fetch URL.
        # For the App, HTTPS is required and credentials go only to the verified repository.
        name = f"k41-git-{uuid4().hex[:12]}"
        auth = None
        if app_token:
            repository = github_repository(url)
            if not repository:
                raise WorkspaceGitError("The GitHub authentication requires a verified GitHub repository.")
            url = f"https://github.com/{repository}.git"
            header = "Authorization: Basic " + b64encode(f"x-access-token:{app_token}".encode()).decode()
            auth = (url, header)
        config = ("-c", f"remote.{name}.url={url}", "-c", f"remote.{name}.pushurl={url}")
        # `remote get-url` rejects a remote defined only for this invocation. The
        # verbose listing includes both effective URLs, including URL rewrites.
        listed = (await self.run(*config, "remote", "-v")).output.splitlines()
        effective = [line for line in listed if line.startswith(f"{name}\t")]
        if set(effective) != {f"{name}\t{url} (fetch)", f"{name}\t{url} (push)"}:
            raise WorkspaceGitError("Git URL rewriting changes the verified remote destination.")
        return GitDestination(self, name, config, auth, state.remote if not app_token else "")

    async def record_push(self, state: GitState, default_branch: str) -> None:
        if not state.same_destination:
            return
        tracking_ref = state.tracking_prefix + state.branch
        tracked = await self.run("rev-parse", "--verify", tracking_ref, check=False)
        previous = state.tracking_heads.get(state.branch, "0" * len(state.head))
        if tracked.exit_code != 0 or tracked.output.strip() != state.head:
            await self.run("update-ref", tracking_ref, state.head, previous)
        if not state.upstream_ref:
            await self.run("branch", f"--set-upstream-to={tracking_ref}", "--", state.branch)
        if default_branch:
            ref = state.tracking_prefix + default_branch
            if (await self.run("show-ref", "--verify", "--quiet", ref, check=False)).exit_code == 0:
                await self.run("remote", "set-head", "--", state.remote, default_branch)


def _select_remote(names: list[str], upstream: str, requested: str | None) -> str:
    if requested:
        return requested if requested in names else ""
    return upstream if upstream in names else ("origin" if "origin" in names else names[0] if len(names) == 1 else "")


def _auth_env(url: str) -> dict[str, str]:
    return {
        "GIT_CONFIG_COUNT": "4",
        "GIT_CONFIG_KEY_0": f"http.{url}.extraHeader", "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": f"http.{url}.extraHeader",
        "GIT_CONFIG_KEY_2": "http.followRedirects", "GIT_CONFIG_VALUE_2": "false",
        "GIT_CONFIG_KEY_3": "credential.helper", "GIT_CONFIG_VALUE_3": "",
    }


@dataclass(frozen=True)
class GitDestination:
    git: WorkspaceGit
    name: str
    config: tuple[str, ...]
    auth: tuple[str, str] | None
    configured_remote: str

    async def refs(self) -> GitRemoteState:
        result = await self.git.run(*self.config, "ls-remote", "--symref", "--", self.name, "HEAD", "refs/heads/*",
                                    check=False, timeout=30, auth=self.auth)
        if result.exit_code != 0:
            raise WorkspaceGitError("Could not read the remote branches. Check connectivity and the Git credentials in this workspace.", "git_remote_failed", 502)
        default_branch = ""
        heads = {}
        for line in result.output.splitlines():
            value, _, ref = line.partition("\t")
            if ref == "HEAD" and value.startswith("ref: refs/heads/"):
                default_branch = value.removeprefix("ref: refs/heads/")
            elif ref.startswith("refs/heads/"):
                heads[ref.removeprefix("refs/heads/")] = value
        return GitRemoteState(default_branch, heads)

    async def fetch(self, state: GitState) -> None:
        remote = await self.refs()
        name = self.configured_remote or self.name
        if self.configured_remote:
            current = await self.git.run("remote", "get-url", "--", name)
            if current.output.rstrip("\r\n") != state.fetch_url:
                raise WorkspaceGitError("The Git fetch destination changed. Reload Git status.", "stale_git_status", 409)
        result = await self.git.run(
            *self.config, "fetch", "--atomic", "--prune", "--no-tags", "--no-prune-tags", "--no-recurse-submodules", "--refmap=",
            "--", name, f"+refs/heads/*:{state.tracking_prefix}*", check=False, timeout=120, auth=self.auth,
        )
        if result.exit_code != 0:
            raise WorkspaceGitError("Git could not fetch the selected remote. Check connectivity and repository access.", "git_fetch_failed", 502)
        if remote.default_branch and (await self.git.run(
            "show-ref", "--verify", "--quiet", state.tracking_prefix + remote.default_branch, check=False,
        )).exit_code == 0:
            await self.git.run("remote", "set-head", "--", state.remote, remote.default_branch)

    async def push(self, state: GitState, remote: GitRemoteState) -> None:
        if not state.branch or not state.head:
            raise WorkspaceGitError("Create a branch and at least one commit before pushing.")
        if remote.heads and state.branch == remote.default_branch:
            raise WorkspaceGitError("Create a feature branch before pushing to this remote.")
        if remote.heads and not remote.default_branch:
            raise WorkspaceGitError("Could not identify the remote's default branch. Check the remote configuration before pushing.")
        if remote.heads.get(state.branch) == state.head:
            return
        name = self.configured_remote or self.name
        if self.configured_remote:
            current = await self.git.run("remote", "get-url", "--push", "--all", "--", name)
            if current.output.rstrip("\r\n") != state.remote_url:
                raise WorkspaceGitError("The Git push destination changed. Reload Git status.", "stale_git_status", 409)
        options = ("-c", f"remote.{name}.mirror=false", "-c", "push.followTags=false")
        hooks = ("--no-verify",) if self.auth else ()
        ref = f"refs/heads/{state.branch}"
        initial = () if remote.heads else (f"--force-with-lease={ref}:",)
        # Git enforces fast-forward updates for the single explicit destination ref.
        result = await self.git.run(
            *self.config, *options, "push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no", *hooks, *initial,
            "--", name, f"{state.head}:{ref}",
            check=False, timeout=120, auth=self.auth,
        )
        if result.exit_code != 0:
            if any(reason in result.output for reason in ("non-fast-forward", "(fetch first)", "(stale info)")):
                raise WorkspaceGitError("The remote branch has newer or different commits. Update your branch before pushing.", "git_non_fast_forward", 409)
            if self.auth and "workflow" in result.output.lower() and "permission" in result.output.lower():
                raise WorkspaceGitError("The GitHub App needs Workflows write permission to push workflow changes.", "git_workflow_permission", 403)
            raise WorkspaceGitError("Git could not push the branch. Check remote access, authentication and branch rules.", "git_push_failed", 502)
