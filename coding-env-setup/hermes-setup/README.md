# Hermes engineering profiles

Start a job in `default` with its primer. For architecture, difficult design or advanced diagnostics, the coordinator briefs `designer` and reviews the result. For implementation, it briefs `code-supervisor` directly or hands it the reviewed design. A design-only request stops after design. The supervisor uses `local-coding-worker` for bounded work when it is a good fit, or implements directly with a recorded reason, and verifies either result independently. The [intake rule](intake-rule.md) and [named routes](intake-routes.json) are separate from the model choices below.

[Model and provider assignments](model-manifest.json) · [Set up and verify the profiles](developer-setup.md) · [Exact role prompts](roles.json) · [Original Zoo Code workflow](../zoo-modes-export/README.md)

## Which profile should I use?

Models are assigned by profile name in the manifest, not by the role prompt. From this directory, `python profile_models.py` prints the blend without querying a provider or changing Hermes.

| Profile | Give it this kind of work |
|---|---|
| `default` | Scope the work, choose a specialist and verify the result. |
| `designer` | Resolve hard architecture and design questions, compare diagnostic hypotheses, and return a decision and testable implementation brief. No implementation or hardware operation. |
| `systems-architect` | Define requirements, compare architectures, specify interfaces, or review a design. |
| `code-supervisor` | Break down a firmware or software change, brief the worker, review evidence, and resolve blockers. |
| `local-coding-worker` | Implement one bounded change when writes are approved, or check one acceptance condition. Does not delegate. |
| `mechanical-fea` | Plan CAD studies or review FEA inputs and results. Mesh convergence alone is not physical validation. |
| `pcb-specialist` | Review circuits, layout, BOMs, or manufacturing inputs. Report ERC/DRC as passed only with results for the stated revision. |
| `project-ops` | Draft estimates and proposals; reconcile hours and costs against source records. Flag missing rates, effort, and scope rather than inventing them. |

For example, `hermes -p pcb-specialist chat` opens a PCB session without switching the default. Simple explanations stay direct; advanced diagnostics go to the designer. Honor an explicitly requested specialist. For CAD and EDA work, prefer documented APIs over GUI automation.

## The supervisor–worker handoff

[Watch the worker beside the chat](worker-monitor.md). When a plan already has numbered steps, start the **goal** with `Step 2/4: …`, not just the context. If the total is unknown, name the action rather than inventing a percentage.

Each worker starts fresh. For work it delegates, the supervisor assigns **one independently testable change**, waits for completion, checks the evidence, and records the decision before assigning dependent work. Retry a confirmed failed attempt only when useful, with actionable feedback; after at most three confirmed failures on the same item, stop dispatching it and take over if scope and permissions permit. Direct implementation can also be chosen sooner when further retries are not useful. A pending or unknown result, timeout, dispatch failure or permission/safety block is not a failed worker attempt; stop on permission or safety blocks. Reconcile partial work and resolve unknown ownership before another edit. A separate no-edit review is optional; the supervisor still runs its own checks. A worker returns files changed (or “none”), exact checks and results, and blockers. If scope expands, it stops rather than taking on adjacent work.

```text
Goal: One observable result.
Context: Include relevant source text, identifiers, constraints, and prior decisions; don't refer to a previous chat.
Scope: Name the approved workspace and paths, or say “return text only; no files.”
Non-goals: State what must not change and when to stop.
Acceptance check: Give a pass/fail condition and say what evidence to return.
```

Example for a docs-only task: “Return the handoff template as text. It passes if it has exactly five labeled lines and the Context line asks for source text rather than prior chat history.”

The [optional supervisor liveness check](developer-setup.md#optional-supervisor-only-liveness-check) can decline a fresh local-worker route before child start. Only a verified no-start liveness result for that specific single task permits already-authorized supervisor self-work. It is not a busy/idle detector, a capacity reservation, or a switch to another model. The setup wizard does not install it or change the current worker tag on its behalf.

## Verified baseline and limits

The supported setup and fresh-machine procedure target **Hermes `v1.0.0` only**. The reference git installation reported source revision `2e0157dd930767521e3f9ed1a7f61a7b59a0576d`. Use the version check in [developer setup](developer-setup.md) before provisioning; a version match without a reported source revision is not proof of the same source build.

On the reference workstation, named intake handoffs and a supervisor → local-worker scratch coding task completed; the supervisor and coordinator independently ran **5/5** acceptance tests. A separate worker-edited policy draft passed **3/3 static checks**. Those historical observations do not prove the flexible policy's judgment, efficiency, an edited real repository, a hardware test, or a fresh-machine installation. See [developer setup](developer-setup.md) for a current-version fresh-session route check and the distinction between configuration, inference, and independently verified work.

On the blended installation the supervisor has file and terminal access for approved builds, tests and scoped takeover. A role prompt **does not grant write access**. Flash only with explicit target/image approval and one bench operator; a compiled image does not prove a successful flash or device test. Sending a message, changing billable time, purchasing, releasing a design, or writing outside an approved workspace requires separate human approval.
