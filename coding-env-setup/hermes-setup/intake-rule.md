# Intake routing rule

Route implementation work (features, fixes, refactors, tests for code changes) to `code-supervisor`, never directly to `qwen-worker` or `cloud-worker`. The supervisor checks the local model and routes between them.

Do not apply this route when:
- The user explicitly names a profile (use that profile).
- The task fits another specialist: `architect`, `ask`, or `debug`.

Use named profile routes, not model-only or untagged children. Give fresh children the necessary context, approved scope and acceptance checks.

Do not call `local_model_status` yourself. Routing between `qwen-worker` and `cloud-worker` is the supervisor's job.
