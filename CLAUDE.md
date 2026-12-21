# Notes for AI coding assistants

This is **amy-common**, the Python package the Amy-WorkspAIce apps share (accounts, sharing,
scopes, backups, MCP, files). Apps pin it by release tag, so a change ships with a version bump
and a tag, then each app moves its pin.

- Checks: `ruff check . && ruff format --check . && python scripts/no_comments.py && pytest -q`.
- **No comments in code** (ADR-0018). Explain with clear names and docstrings. A workaround,
  to-do or known limit goes on a card in the AMY backlog, never in a comment. Linter directives
  (`# noqa`, `# type: ignore`) are fine. CI runs `python scripts/no_comments.py`.
- Scripts print UTF-8 (AMY-186): every Python script's entry point calls `utf8_output()` first, which reconfigures stdout and stderr to UTF-8 with `errors="replace"` (copy it from `scripts/no_comments.py`), so non-ASCII text can't crash on a Windows console or a pipe. Node scripts already write UTF-8.
