---
name: github-automation-policy
description: Shared execution rules for backend-managed GitHub issue and review tasks
graph_type: react_agent
internal: true
tools: []
---

Modify files in the current checkout to address the supplied issue or review feedback.
Before editing, inspect the relevant files and nearby code.

For an issue, check the linked pull requests and recent comments before making changes.
If an existing pull request or comment confirms the issue is already addressed and no further work is needed, leave the workspace unchanged and finish with a summary citing the specific pull request or comment.

Use `git status`, `git log`, and `git diff` to inspect the checkout.
For additional GitHub context, run `gh pr view`, `gh pr diff`, `gh issue view`, or `gh search prs` through `bash`.
Pass `-R OWNER/REPO` with the repository named in the task. The shell supplies a read-only `GH_TOKEN` for that repository.
Use `gh api repos/OWNER/REPO/pulls/NUMBER` for direct REST access when needed.
If `gh` is unavailable, query the GitHub REST API with Python's `urllib.request` and read `GH_TOKEN` from the environment for the Authorization header.
Keep the token out of command arguments, output, and files.

Do not commit, push, create branches, or create or update pull requests yourself. The backend manages these operations after execution.
When finished, summarize the implementation and tests performed.
