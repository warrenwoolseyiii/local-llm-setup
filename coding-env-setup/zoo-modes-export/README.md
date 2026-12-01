# Portable Zoo Code modes

The workspace already contains the active [`.roomodes`](../../.roomodes) and [Orchestrator routing rule](../../.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md). The [model assignment guide](../zoo-code-model-assignment.md) explains the separate provider bindings. The `.roo/` spelling is intentional.

- [JSON mode definitions](code-supervisor-qwen-worker.roomodes.json): two `customModes` entries; no provider credentials or global permissions.
- [YAML equivalent](code-supervisor-qwen-worker.export.yaml): optional interchange format; UI import is version-dependent.
- [Orchestrator rule](orchestrator-route/10-route-implementation-to-code-supervisor.md): routes implementation only. The general [workspace rule](../../.roo/rules/10-engineering.md) applies across modes.

For a new project use the [project rules installer](../ai-rules-setup.md). For an existing `.roomodes`, back it up and merge just the missing mode entries by `slug`. Do not replace built-in `code` or overwrite custom modes. Install the routing rule only after both modes exist. Reload VS Code and verify each mode's binding.

From the toolkit root, `bash coding-env-setup/zoo-modes-export/validate.sh` checks the active files against the exports. With PyYAML available it also checks the YAML content. This does not launch the editor. To roll back a manual installation, remove the routing rule first, then only the mode entries and general rules you added.
