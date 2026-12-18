# Notes for AI coding assistants

This is **amy-common**, the Python package the Amy-WorkspAIce apps share (accounts, sharing,
scopes, backups, MCP, files). Apps pin it by release tag, so a change ships with a version bump
and a tag, then each app moves its pin.

- Checks: `ruff check . && ruff format --check . && python scripts/no_comments.py && pytest -q`.
- **No comments in code** (ADR-0018). Explain with clear names and docstrings. A workaround,
  to-do or known limit goes on a card in the AMY backlog, never in a comment. Linter directives
  (`# noqa`, `# type: ignore`) are fine. CI runs `python scripts/no_comments.py`.
