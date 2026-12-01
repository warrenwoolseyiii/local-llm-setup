# GitHub Copilot Chat workspace instructions

Use targeted searches and small excerpts. Prefer deterministic local checks for counting, filtering, and comparisons. When shell access is already allowed and RTK is installed, use it for noisy human-readable output (e.g. `rtk git status`). Keep raw commands for machine-readable output, exact diffs, full errors and exit codes. Never wrap native editor/file tools or enable a hook just to satisfy this rule.

Report files changed, checks and results, and blockers. Keep exact commands, identifiers, units, assumptions, and safety warnings. Ask before changing workspace scope, sending messages, billing time, purchasing, or releasing a design. Do not broaden approvals, install tools, index a project, or send confidential material to another provider without authorization.

For a self-contained question, offer the verified Ollama model if available in the user’s model picker. Do not claim to switch models, delegate through Zoo/Hermes, or use local inference without evidence. If local inference is required but unavailable, stop and say so rather than silently using a hosted model.
