# Hermes engineering profiles

Start a job in `default` with its primer. For architecture, difficult design or advanced diagnostics, the coordinator briefs `designer` and reviews the result. For implementation, it briefs `code-supervisor` directly or hands it the reviewed design. A design-only request stops after design. The supervisor tries bounded work with `local-coding-worker` first and verifies it independently. The [intake rule](intake-rule.md) and [named routes](intake-routes.json) are separate from the model choices below.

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

Each worker starts fresh. The supervisor assigns **one independently testable change**, waits for completion, checks the evidence, and records the decision before assigning dependent work. After three confirmed failures on the same bounded item, take over that item and verify it within the approved workspace. A pending job, unrelated failure or permission denial does not consume an attempt. A separate no-edit review is optional; the supervisor still runs its own checks. A worker returns files changed (or “none”), exact checks and results, and blockers. If scope expands, it stops rather than taking on adjacent work.

```text
Goal: One observable result.
Context: Include relevant source text, identifiers, constraints, and prior decisions; don't refer to a previous chat.
Scope: Name the approved workspace and paths, or say “return text only; no files.”
Non-goals: State what must not change and when to stop.
Acceptance check: Give a pass/fail condition and say what evidence to return.
```

Example for a docs-only task: “Return the handoff template as text. It passes if it has exactly five labeled lines and the Context line asks for source text rather than prior chat history.”

## Historical checks (not model-selection defaults)

- **Installed:** Hermes `v0.23.5`; six new profiles alongside the existing Copilot default. Each answered a direct smoke prompt. At initial setup (before the worker model change), Ollama listed the then-selected tag even while busy; a later inference returned `LOCAL_OK`, and the Hermes worker returned `WORKER_READY`.
- **Configured:** `advanced-delegation` provides **profile routes**, which select a persona and its model together. The supervisor needed its own enabled copy of plugin `v1.2.0`; having it in `default` was not enough. In that earlier configuration, the supervisor routed to `local-coding-worker`, one child at a time. At the time, `default` listed only `default`, with spawn depth `1`.
- **Tested:** A temporary depth-`2` policy let Astra ask Sonnet for this guide's worker-brief section. Runtime events showed Sonnet had only `delegate_task`; the worker had no tools and completed with Sonnet's ID as its parent. Sonnet reviewed the draft and supplied missing context. Both agents completed. The coordinator, not the specialists, wrote the repository files.
- **Verified separately:** A fresh supervisor → worker run reviewed the finished handoff section as text. It confirmed the five template labels, the example's pass/fail condition, and the difference between live routing and the test policy. The coordinator checked the files and links locally.
- **After the model change:** A direct `local-coding-worker` session using a different installed tag returned a handoff for coordinator verification. The two-hop fixture resolved the new model in preflight; the completed nested runs above used the previous model.
- **Not tested:** A worker reading or editing the repository, executing tests, or verifying an integrated code change. The text-only runs did not activate production routing or verify write approvals.

On the blended installation the supervisor has file and terminal access for approved builds, tests and scoped takeover. A role prompt **does not grant write access**. Flash only with explicit target/image approval and one bench operator; a compiled image does not prove a successful flash or device test. Sending a message, changing billable time, purchasing, releasing a design, or writing outside an approved workspace requires separate human approval.
