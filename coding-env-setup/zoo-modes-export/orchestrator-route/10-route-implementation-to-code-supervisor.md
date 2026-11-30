# Route: implementation → code-supervisor

Orchestrator only. When delegating normal implementation work (features, fixes, refactors, tests for code changes), use mode `code-supervisor` instead of `code`.

Do not apply this route when:
- User explicitly names a mode (use it).
- Task fits another specialist: `architect`, `ask`, `debug`, or other custom modes.
- Caller is not Orchestrator.

Built-in `code` mode remains available and unchanged.
