# Route: implementation → code-supervisor

Implementation routing: when delegating normal implementation work (features, fixes, refactors, tests for code changes), use mode `code-supervisor` instead of `code`. Never delegate implementation straight to `qwen-worker` or `cloud-worker`; `code-supervisor` checks the local model and routes between them.

Do not apply this route when:
- User explicitly names a mode (use it).
- Task fits another specialist: `architect`, `ask`, `debug`, or other custom modes.
- Caller is not Orchestrator.

Built-in `code` mode remains available and unchanged.

<!-- Install: paste the "Implementation routing" paragraph above into the global Orchestrator's custom instructions (Zoo → Modes → Orchestrator), or copy this file to <project>/.roo/rules-orchestrator/ for one project only. The global route applies in every project. -->
