# RTK: filter noisy shell output, not evidence

RTK is optional. Install it via the [upstream instructions](https://www.rtk-ai.app/docs/getting-started/installation/) only after approval. Verify `rtk --version` in the same terminal backend as the agent. The project setup does not download RTK or install a rewrite hook.

**Pilot:** on a representative project, compare `git status` with `rtk git status`. For a known noisy test, compare the unfiltered and supported RTK form: both must preserve the failed test, its diagnostic and nonzero exit status. Check `rtk gain` for its estimate, not total cloud billing.

Use RTK for authorized human-readable listings and noisy tests. Use raw `git status --porcelain`, exact diffs, JSON, or original stderr when evidence matters. Never wrap native file tools, grant terminal access to use RTK, or add a global alias. All three supported clients can follow the project rule when they have a terminal. Hermes's optional `rtk init --agent hermes` **installs and enables** a rewrite plugin; evaluate separately and use only one rewrite mechanism. [RTK integrations](https://www.rtk-ai.app/docs/getting-started/supported-agents/).
