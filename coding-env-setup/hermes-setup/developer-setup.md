# Developer setup: Hermes profile delegation

Use the read-only baseline for initial setup. The blended workflow in step 3 adds named routing and command verification, not permission to change arbitrary files or devices. Commands use Bash (Git Bash on Windows). Start in `coding-env-setup/hermes-setup`. See the [roles](README.md) and [model assignments](model-manifest.json) for `default` and the seven specialists.

## 1. Check what is already installed

First check the supported version. Stop if the command exits nonzero; do not continue on an older or unrecognized version.

```bash
python verify_hermes_version.py
```

This setup targets Hermes `v1.0.0` only. If the CLI reports a local source revision, its 12–40 digit lowercase hexadecimal prefix must match `2e0157dd930767521e3f9ed1a7f59a0576d`. A version-only success leaves the revision **unverified**; it is not proof of an identical build. Unrecognized report formats fail closed. The checker invokes `hermes --version`; Hermes itself may perform a passive update check and update its cache. A gateway already running may serve a different build, so check the serving process separately before testing routes.

```bash
hermes profile list
hermes -p default config get model.provider
hermes -p default config get model.default
hermes -p default plugins show advanced-delegation
# Only if advanced-delegation is installed and enabled in default:
hermes -p default delegation config --show
# On a shared-host client, ask the owner for the base URL; localhost is this client.
# Set OLLAMA_BASE to that origin (without /v1); the default below is for a local host.
OLLAMA_BASE=${OLLAMA_BASE:-http://localhost:11434}
OLLAMA_BASE=${OLLAMA_BASE%/}
curl --fail --silent --show-error "$OLLAMA_BASE/v1/models"
```

Keep existing profiles, credentials, and routes. Use the approved host where the local weights are installed. For `local-coding-worker`, compare the manifest's exact tag with the installed catalog; the wizard never silently selects it. If the tag is absent, stop rather than substituting or downloading another model. Confirm each hosted binding against its provider's catalog for your account as well. A model listing is not an inference test.

On a fresh install, `plugins show` may report `Plugin 'advanced-delegation' not found` and `hermes delegation` may be an unknown command: the plugin supplies the command. `hermes plugins search advanced-delegation` checks the catalog without installing it. If the owner approves, run `hermes -p default plugins install advanced-delegation --enable`, then repeat `plugins show` and `delegation config --show` in `default`. Do not change existing routes during inventory; review step 3 before switching the intake backend. If a required model or plugin is missing, stop for owner approval; don't substitute a model, download a plugin without approval, or print an auth file. Selecting Copilot on a new profile can trigger Hermes's automatic plugin migration; check policy **before** selecting it.

For cross-project use, merge [intake-rule.md](intake-rule.md) into the default `SOUL.md` (beside `hermes -p default config path`), replacing obsolete orchestration guidance, **not** the identity or monitor block. Merge the `designer` and updated `code-supervisor` souls from [roles.json](roles.json) into the matching profiles. Protected instruction edits require approval; writing a repo copy does not update a live persona.

## 2. Create and seed the specialists

If the profiles already exist, skip this block and go directly to [Bind models from the manifest](#bind-models-from-the-manifest). Keep the existing per-profile tool grants and approvals. Repeat the block only for each **new** profile, setting `p` to a name from [roles.json](roles.json). The `description` is what the coordinator should see; `soul` is the specialist's `SOUL.md`. This example leaves API keys and aliases alone. Run in a subshell so failure stops that profile's setup.

```bash
(
  set -e
  p=code-supervisor  # change for the next new profile
  desc=$(python -c 'import json,sys; print(json.load(open("roles.json", encoding="utf-8"))[sys.argv[1]]["description"])' "$p")
  hermes profile create "$p" --no-alias --no-skills --no-credentials --description "$desc"
  # Only reached after a successful create. Never overwrite an existing profile's SOUL.md.
  cfg=$(hermes -p "$p" config path)
  python -c 'import json,sys; from pathlib import Path; c=Path(sys.argv[2].strip()); assert c.is_file() and c.parent.name==sys.argv[1]; (c.parent/"SOUL.md").write_text(json.load(open("roles.json",encoding="utf-8"))[sys.argv[1]]["soul"],encoding="utf-8")' "$p" "$cfg"
  hermes -p "$p" config set approvals.mode manual
  tools='["web"]'
  deny=(file terminal code_execution browser computer_use coding skills cronjob kanban messaging connectors catalog memory project desktop_ui)
  if [ "$p" = code-supervisor ]; then
    tools='["web","delegation"]'
  else
    deny+=(delegation)
    hermes -p "$p" config set delegation.orchestrator_enabled false
  fi
  hermes -p "$p" config set platform_toolsets.cli "$tools"
  hermes -p "$p" config set agent.disabled_toolsets "$(python -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${deny[@]}")"
)
```

### Bind models from the manifest

Run these commands from `coding-env-setup/hermes-setup`. The manifest is a **setup reference**, not a file Hermes loads at runtime. Reading or editing it does not switch a running profile.

```bash
python profile_models.py                    # all profiles, no network or credentials
python profile_models.py code-supervisor    # show one profile's assignment
```

`profiles` maps a profile name to an entry in `bindings`. Each binding specifies the service (where the model is accessed), the exact Hermes `model.provider`, `model.default` (the `model` field), and `model.api_mode`. On the reference device, `default` and `code-supervisor` use the `github-copilot` provider alias; the design profiles use `copilot` for the same service. `custom` on the local binding means your approved Ollama server, not a hosted fallback. Credentials and private host addresses do not belong in this file.

To switch several profiles together, edit their shared binding. To change just one, copy the binding under a new name, change its values, and point only that profile to it. For a machine-specific blend, keep a separate file outside the repo and pass `--manifest PATH` to `profile_models.py` throughout setup. `roles.json`, delegation routes, and tool permissions are independent of these assignments.

1. **Existing installation:** skip profile creation and the fresh-install permissions block. Compare `default` too, but do not change it unless the owner requests that change. Never copy a `.env` or `auth.json` from another profile.
2. **Hosted specialist:** set `p` to the profile name. Run `python profile_models.py "$p"`, then `hermes -p "$p" model`. Select the indicated service/provider and exact model in that profile only. Use the provider's approved sign-in and endpoint; if switching services, do not reuse the previous provider's URL or key. Stop if the model, plugin or required approval is missing.
3. **Local worker:** follow the wizard below; select the manifest's exact installed tag. The monitor and local launcher require a locally backed Ollama model with no cloud fallback; editing the manifest does not change those safeguards.
4. **Read back the effective binding** after configuration: `python profile_models.py --check "$p"` for one profile, or omit `"$p"` for all. This compares the three model settings without running inference. Then use a fresh, scoped smoke test for the profile you changed.

**Check sign-in from the named profile:** `hermes -p default auth status copilot` can say `logged in` while `hermes -p code-supervisor auth status copilot` says `logged out`. `--no-credentials` does not copy the default profile’s `.env`. A Copilot token supplied only there is not a shared login. In an interactive terminal, run `hermes -p default auth add copilot` and complete the GitHub device sign-in yourself. Recheck each named Copilot profile and run a one-turn prompt there. If a profile still cannot sign in through the shared login, use `hermes -p NAME auth add copilot` for that profile. Do not copy tokens or auth files, or use a successful prompt from `default` as evidence that a specialist works.

A successful direct login is necessary but does not prove a **routed** Copilot child can authenticate. In a fresh intake session, test `designer` and `code-supervisor` separately with a harmless named, text-only handoff. Inspect the returned route and child result, not just the parent exit code. If a delegated call reports missing credentials although the direct profile works, report a routed-auth failure; do not copy credentials, add a cloud fallback, count it as a local-worker failure, or pretend the handoff succeeded. A directly launched supervisor can still verify authorized commands while the intake route is being repaired.

### Approval policy, alias checks, and workflow verification

The new-profile example above starts with `approvals.mode manual`. Keep the operator's explicit policy: **off is an opt-in**, not a universal default. It disables approval checks profile-wide, affects other sessions and may skip prompts for untrusted MCP writes. It is not a filesystem sandbox or consent for unrelated side effects. The reference operator requested `off` for the unattended test. On an explicit request to make the same profile-wide change, the following commands set and read back the seven named profiles; they do not change `default`:

```bash
(
  set -e
  for p in code-supervisor designer local-coding-worker mechanical-fea pcb-specialist project-ops systems-architect; do
    hermes -p "$p" config set approvals.mode off
    mode=$(hermes -p "$p" config get approvals.mode --json)
    if [ "$mode" != '"off"' ]; then
      printf '%s: approval setting not verified\n' "$p" >&2
      exit 1
    fi
    printf '%s: off\n' "$p"
  done
)
```

`python profile_models.py --check` compares provider, model and API mode as **exact strings**. The manifest uses the provider aliases observed on the reference installation. The installed GitHub Copilot API plugin documents `copilot` and `github-copilot` as aliases; `copilot-acp` is a different CLI/ACP integration. An exact-string mismatch can therefore coexist with a working route, but neither an alias nor a configuration check proves authentication or inference. Do not silently change a profile or the manifest merely to hide a warning.

For current-version verification, establish the serving build, then compare a direct specialist control with actual `default` → `designer` and `default` → `code-supervisor` handoffs. Verify the child profile, model, status and result. For the full coding route, run a bounded scratch task through `default` → `code-supervisor` → `local-coding-worker`, match the worker's parent ID to the supervisor session, and require the supervisor's own test command, a nonzero test count and exit code 0. Verify the artifact independently. A direct worker chat, a text-only handoff or the retired legacy fixture does not prove that full chain.

On the reference workstation, Hermes `v1.0.0` at source revision `2e0157dd9307` completed both named first-hop checks, a scratch coding task for which the supervisor independently ran five passing acceptance tests, and a second read-only worker handoff. The earlier missing-credentials failure did not recur; its root cause remains unknown. These results are evidence for that build and setup, not a guarantee for another installation or a device test.

Docker as a **terminal backend** leaves the Hermes gateway, agents and model connections on the host while configured terminal and file operations run in containers. Host-side web and MCP tools are not isolated by that container, and a writable bind-mounted scratch directory persists on the host. On Windows, a drive-letter host cwd can be mounted even when automatic cwd mounting is disabled; an explicit in-container `/workspace` cwd may be needed. Inspect the actual mounts, UID, network and privileges, and check for unintended credential or cache exposure before trusting the boundary. Read-only mounts can still expose data, and file-edit tools may not require shell approval. Test only operator-approved disposable canaries; a sandbox is not proof of safe hardware access.

Before an actual local-worker dispatch from Desktop, the outer coordinator opens or reuses the visible [worker monitor](worker-monitor.md) and passes `monitor owned by caller`. When using the `run_local_task.py` CLI launcher, the launcher owns the monitor. Do not start a second monitor, invent progress percentages, or show transcript excerpts by default.

### Choose the worker model and enable its monitor

From this directory, with `local-coding-worker` already created and restricted:

```bash
python configure_worker.py
```

The wizard asks for the **native Ollama origin**, lists the locally backed models installed there, then asks **which model Hermes should use**. From `python profile_models.py local-coding-worker`, enter the exact `model` tag (or its matching menu number), including any namespace and quantization suffix. Even a one-model catalog requires a choice. Confirm to set and read back only the worker’s provider, `/v1` endpoint, tag and API mode. It never pulls a model or runs inference. Re-run to switch; use `--preview` to try the picker without writing anything. Declining or an invalid choice leaves the worker unchanged.

A separate prompt offers to append the [auto-monitor rule](monitor-rule.md) to the **default coordinator’s** `SOUL.md`. Accept for cross-project Desktop monitoring, then start a fresh chat. The rule contains this checkout’s absolute path: keep the checkout available. An identical block is reused; a moved checkout or edited block needs a manual merge. To inspect/render it without writing: `python configure_worker.py --print-monitor-rule`. To undo, remove only the marked `local-llm-setup:worker-monitor` block; for a single task simply ask for no monitor. Existing named profiles are not reseeded. Merge the monitor guidance from [roles.json](roles.json) into existing supervisor/worker personas if needed; do not replace their instructions or grant shell tools.

From the repo root, `bash coding-env-setup/setup-coding-env.sh --hermes-worker` or `.\coding-env-setup\setup-coding-env.ps1 --hermes-worker` enters the same wizard. Without that switch the entry points remain project-rule-only. Requires Python 3.9+ and the installed `hermes` CLI for apply.

**Developer machine using a shared host?** Verify the model list and inference from that device using the [Windows host/client guide](../../llm-server-setup/windows-ollama-setup.md). Use the tested origin and Serve port in `OLLAMA_BASE` for the **worker profile only**. Do not change the default Copilot endpoint. A direct worker smoke test checks connectivity, not nested delegation. Workspace rules are separate: see [project setup](../ai-rules-setup.md).

## 3. Configure the coordinator, not the worker

Check `hermes -p code-supervisor plugins show advanced-delegation`. If it is absent but already present in `default`, obtain approval to copy **only** the trusted `plugins/advanced-delegation/` directory into the new supervisor's `plugins/` directory. Alternatively, with installation approval, run `hermes -p code-supervisor plugins install advanced-delegation --enable` to install the catalog-pinned copy directly; verify its version with `plugins show`. Do not copy the whole profile or overwrite another plugin. If a Windows plugin enable fails specifically while renaming `.publish-*` to `config.yaml` (`WinError 5`), check that profile’s `plugins show` output. If still disabled, retry the same enable once; stop on a persistent error rather than changing file permissions. `hermes -p NAME config path` identifies each profile home. Then:

```bash
hermes -p code-supervisor plugins enable advanced-delegation
hermes -p code-supervisor delegation config
hermes -p code-supervisor config set delegation.orchestrator_enabled true
hermes -p code-supervisor config set delegation.max_spawn_depth 2
hermes -p code-supervisor config set delegation.max_concurrent_children 1
hermes -p code-supervisor delegation config --show
```

On the supervisor choose **Profile routes**, add only `local-coding-worker`, and select it as its default child. On intake explicitly select `designer` or `code-supervisor` per handoff. Review any existing custom routes before running the following; the intake route object is replaced. Do not put a worker/provider fallback on the local model.

```bash
routes=$(python -c 'import json; print(json.dumps(json.load(open("intake-routes.json",encoding="utf8"))),end="")')
hermes -p default config set delegation.backends.profile_routes "$routes"
hermes -p default config set delegation.orchestrator_enabled true
hermes -p default config set delegation.max_spawn_depth 2
hermes -p default config set delegation.inherit_mcp_toolsets false
hermes -p default config set delegation.subagent_auto_approve false
hermes -p default config set delegation.backend profile_routes
hermes -p code-supervisor config set delegation.inherit_mcp_toolsets false
hermes -p code-supervisor config set delegation.oneshot_max_children 3
hermes -p default delegation config --show
```

For the reference intake model this account advertises a 1,000,000-token context window: `hermes -p default config set model.context_length 1000000`. Recheck the catalog and update or unset this override if changing models. Long-context prices may differ from the default tier; the primer shares the window with instructions, tools and replies.

Keep the designer text/web-only; give it evidence in its brief. For the **approved blended** coding setup, the supervisor CLI needs `file`, `terminal` and `delegation`; the worker needs `file` and `terminal` for scoped implementation and must not delegate. Preserve existing `web` and other per-profile restrictions. If provisioning from the read-only baseline, first agree on the workspace and its risk controls. Prompt instructions and review do not enforce a filesystem boundary on a local backend; if an enforced boundary is required or claimed, verify it before relying on it. Then remove **only** `file` and `terminal` from those two profiles' deny lists and enable those toolsets on their CLI. Verify the effective tools with `hermes -p NAME tools list --platform cli` before a fresh session; no blanket approvals. A delegated child cannot grant a tool the parent lacks. Keep `delegation.subagent_auto_approve` false. If a hardware command needs interactive approval unavailable in a nested run, stop and use an explicitly approved interactive supervisor session. Do not delegate board ownership to the local worker.

The supervisor prefers the local worker for a bounded item when it is a good fit; if not, it may implement directly within the approved workspace and record why. For delegated work, retry only when useful with concrete feedback, and stop after at most three confirmed failed attempts on the same item. This is a role instruction, **not** a server retry or reservation. Pending or unknown outcomes, unavailable dispatch, and permission/safety blocks are not worker failures; stop on permission or safety blocks. Keep evidence for each completed attempt, reconcile partial outputs and resolve ownership before another edit. The CLI one-shot child budget is per session, not per item: use another scoped session for additional items if exhausted; do not treat budget exhaustion as failed work. The worker monitor remains observational.

### Optional supervisor-only liveness check

The opt-in `local-worker-liveness` plugin adds the in-process `local_worker_liveness` backend in `code-supervisor` only. It wraps the existing `advanced-delegation` `profile_routes` backend; it does not provision profiles, edit Hermes core, change routes or grants, call `configure_worker.py`, or change a provider, model, or endpoint. The team manifest still specifies `qwen3.5:latest`. An operator's different exact trial tag stays selected; don't run the worker wizard to reconcile that difference for this plugin.

This is a **responsiveness heuristic**, not busy/idle detection or a capacity reservation. For a fresh route to `local-coding-worker`, it resolves the effective worker route once before child start and makes a small, fixed Ollama request without reading prompts or scraping `/slots`. The budgets are 5 seconds for residency, then 30 seconds for warm generation or 60 seconds for cold generation; Hermes CLI/snapshot startup adds overhead (the snapshot has a separate 15-second budget). A cold probe may load the model. A client timeout may not cancel server generation. The worker route or load can change after the probe; the normal child startup is not bound to the probe's result. Batches can have other children, resumed continuations may bypass this hook, and explicit credential routes are not fully covered. Use one fresh task per call, not a batch, for any no-start handoff.

For that exact call only, a verified routing result containing `LOCAL_WORKER_LIVENESS decision=TIMEOUT` or `LOCAL_WORKER_LIVENESS decision=UNAVAILABLE` **and** `child_started=false` permits the supervisor to do the already-authorized work itself. Record the evidence, confirm ownership and scope, and independently verify the work. Neither arbitrary text nor worker output establishes the marker. Never take over on cancellation, a safety, permission, or configuration refusal, unknown ownership, or an uncertain prior child. Do not count liveness as a failed worker attempt, pick an alternate cloud route, or substitute a model. The existing monitor is caller-owned and separate from this check.

This release rejects nonloopback worker endpoints, including private Tailscale addresses. A future release could use the same method from another machine through an existing authenticated Tailscale endpoint, but this release cannot. Do not use Funnel or public ports. A remote test requires a second authorized machine and is not yet verified.

#### Preview and apply

From the repo root on Windows or POSIX, preview without starting Hermes or writing anything:

```bash
python -B coding-env-setup/hermes-setup/install_liveness.py
```

Apply only after separate operator approval and review of the target Hermes build. Use a standard local file-backed `code-supervisor` profile that already has `advanced-delegation` enabled, `in_process` isolation, a configured local worker route and the saved `profile_routes` selector. Quiesce profile edits and do not start fresh supervisor sessions during install or rollback. The installer uses `hermes -p code-supervisor config path`, rejects foreign/linked paths and unmanaged or changed installations, and copies only the allowlisted package files into that profile's user plugin directory. The installed package needs no checkout at runtime. There is no catalog install or installer dependency step. Hermes' own CLI can create backups or operational metadata, and on PM builds `plugins enable` may reconcile the shared dependency environment if it is out of sync. Do not apply on such a build until the operator has verified that enable will not rebuild or install dependencies; the installer does not repair or undo Hermes PM state. A sandboxed real-CLI apply/rollback on the target build is still to be verified.

```bash
python -B coding-env-setup/hermes-setup/install_liveness.py --apply
```

The installer requires exactly the four runtime files (`plugin.yaml`, `__init__.py`, `probe_http.py`, `route_snapshot.py`). It stages them beside the destination and atomically publishes the complete directory without replacing an existing path. It refuses publication if the platform or filesystem cannot do a no-replace rename. The installer reads only targeted CLI fields and does not echo diagnostics that could include credentials.

A running Hermes process can generate `__pycache__` even when the installer and its CLI subprocess suppress bytecode. Apply, resume and identical active reapply accept a real, unlinked `__pycache__` directory beside the four matching source files. The cache and its contents are not installer-owned: the installer does not copy, inspect or delete them. Other extra entries at the package root are refused.

Before switching the selector, the installer checks `delegation config --show` and requires `plugins doctor <installed-directory> --ci` to pass. On the reviewed Hermes build, Doctor calls the real plugin loader on a copy of the wrapper in a temporary Hermes home with socket connections blocked. It checks that the wrapper loads in that isolated runtime; it does not report standalone delegation provider IDs or prove that `local_worker_liveness` and `profile_routes` are both registered together. After the switch, `plugins show` checks enablement metadata and `delegation config --show` checks what the advanced-delegation CLI reports for the saved selector, not live registrations. **Release gate:** before approving live use, independently confirm both provider IDs are registered together in a fresh runtime on the target Hermes build using a disposable profile. A successful installer or Doctor exit is not that evidence.

The installer merges the exact legacy supervisor paragraph (changes only the sentence ending in `not because Qwen is slow` and adds a delimited exception), or marks the matching liveness paragraph already present in the new seed. It refuses an unfamiliar or drifted persona. If refused, review `SOUL.md` separately: preserve the rest of the persona, reconcile conflicting no-takeover wording explicitly, and use the exact unmarked liveness paragraph from the `code-supervisor` seed in [roles.json](roles.json) before retrying. Do not overwrite or reseed a live persona wholesale. Human review is needed for additional conflicting custom rules.

Check only the following non-secret fields (do not dump `config.yaml`, auth files or env data):

```bash
hermes -p code-supervisor config get plugins.isolation --json
hermes -p code-supervisor config get delegation.backend --json
hermes -p code-supervisor plugins show local-worker-liveness
```

Expect `"in_process"`, `"local_worker_liveness"` and `Status: enabled` / `Source: user` / `Runs in: Hermes process`. Start fresh supervisor sessions or restart the relevant client/runtime after switching; existing or resumed sessions can pin their backend. These configuration checks are not a live inference test.

#### Roll back in two stages

```bash
python -B coding-env-setup/hermes-setup/install_liveness.py --rollback
hermes -p code-supervisor config get delegation.backend --json
```

Expect `"profile_routes"`. Phase one restores the installer-owned selector before checking for package or persona drift. If an ownership check fails, the command exits nonzero and preserves the package, enable entry, persona and receipt. Resolve the drift and rerun phase one before finalizing. Close or drain all sessions pinned to liveness; do not resume them. Then, only after confirming the drain:

```bash
python -B coding-env-setup/hermes-setup/install_liveness.py --rollback --finalize-after-drain
```

Finalization removes the installer-owned enable entry, restores only the managed persona passage and removes only matching package files. If the installer stops on drift, a stale lock, or incomplete cleanup, review the receipt `.local-worker-liveness.json` in the supervisor home, the saved selector, and ownership before changing anything. Do not delete the whole plugin directory or remove the receipt to force adoption. If Hermes creates additional files (for example `__pycache__`), the installer never deletes them; review and move them separately before finalizing.

#### Recover an interrupted apply

Do not bypass `.local-worker-liveness.lock`. If it remains, confirm the prior installer and any pending CLI subprocess are no longer active before moving the stale lock aside. Review the saved state before approving another command.

- `staging`: `--apply` can resume without republishing the package if the receipt and installed file hashes exactly match the checkout, the saved selector is still `profile_routes`, Hermes reports the user plugin as not enabled, it has no enable, disable or update selection entry, and the SOUL still matches the receipt's prior passage and line endings with no managed markers. Version 1 receipts do not record a whole-file SOUL hash; unrelated text is preserved, not compared to a historical copy. The resume still runs the official enable, Doctor and selector checks. `--rollback` on a staging receipt does not authorize a selector write or package removal.
- After a handled failure following publication, the installer tries to restore its own selector, persona and selection changes. It keeps the published package and cache, and retains or restores the `staging` receipt if recovery verifies. If recovery cannot safely finish, review the first failure and the cleanup diagnostic; don't force a retry or delete evidence.
- `prepared`: `--rollback` without finalization restores the installer-owned selector if selected, or confirms `profile_routes` is already saved. It retains files and plugin selection and marks the receipt `review`; rerunning does not change the selector again. A third-party selector is refused. This recovery stops nonzero for operator review and does not authorize `--finalize-after-drain` or automatic cleanup.

## 4. Verify before using it

In Desktop, the initiating coordinator opens the [worker monitor](worker-monitor.md) automatically for local tasks when the rule and Terminal tools are available. For a CLI one-shot use the monitored launcher below; the monitor itself never submits a prompt.

Start fresh sessions after configuration changes. First verify the supported CLI version with `python verify_hermes_version.py` and identify the **serving gateway build**. Run `hermes -p default gateway status`; when it reports a gateway PID, inspect only `pid`, `code_version` and `code_sha` in that profile's `gateway_state.json` and confirm the PID matches. Require version `1.0.0` and, when reported, a matching source revision. If the gateway's loaded version cannot be established, report it as unknown rather than assuming it matches the CLI; stop the current-version-only verification. Check direct worker inference and each named first-hop route separately:

```bash
printf '%s\n' 'No tools. Reply WORKER_READY.' | python run_local_task.py --query-file -
hermes -p default chat -t delegation --format stream-json --oneshot -q 'Use delegate_task with profile designer for a brief text-only design review. No edits or external actions.'
hermes -p default chat -t delegation --format stream-json --oneshot -q 'Use delegate_task with profile code-supervisor for a brief text-only implementation review. No edits, nested tasks, or external actions.'
```

The first command's launcher owns its worker monitor. For each handoff inspect the actual child profile, model, status and answer; a parent exit code alone is not proof. For a full coding-route check, agree on a disposable scratch workspace and one bounded testable edit, and include the approved paths, independent acceptance command and safety constraints in a brief. Start or reuse the Desktop worker monitor in a separate terminal (`python -u ../../watch_worker.py --since --window` from this directory) and state `monitor owned by caller` in the brief. Then run:

```bash
hermes -p default chat -t file,terminal,delegation --format stream-json --oneshot --query-file "$BRIEF"
```

Set `BRIEF` to your approved local brief file. Require `default` → `code-supervisor` → `local-coding-worker`, a supervisor-owned nonzero test count and passing exit status; match the worker's parent ID to the supervisor session, review changed paths and rerun the acceptance check independently. Do not retry unknown outcomes. These commands exercise actual models; they can incur cost and, for the coding route, edit files. They are instructions for a new machine, not a claim that the new machine has been tested. The former legacy fixture is retired and cannot launch agents.

**Before enabling edits:** A worker inherits its parent's tool restrictions. Manual shell approvals do not gate ordinary file writes; local file and shell access can reach beyond a prompt's requested scope. Agree on the authorized workspace, inspect changes, and decide whether that risk is acceptable. If relying on sandbox enforcement, obtain approval for disposable canaries and verify both file and shell routes, including denied out-of-scope writes, before giving access. Keep messages, billing, purchases, and design releases behind explicit human approval. Nothing in this guide enables them.

**Undo:** If opted into liveness, complete both rollback stages above before disabling its base plugin. To keep the profiles but stop delegation, use `hermes -p code-supervisor plugins disable advanced-delegation`. To remove a profile created here, use `hermes profile delete NAME` after preserving any work you need. Do not delete `default` or its plugins.

Hermes reference: [Profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles) · [Delegation](https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation).
