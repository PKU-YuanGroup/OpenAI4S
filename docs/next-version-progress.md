# OpenAI4S v0.3 — implementation progress and completion evidence

> Plan: `OpenAI4S-next-version-integrated-report-20260725.md`
> Decisions: [`v03-decisions.md`](v03-decisions.md)
> Baseline: `next` @ `126ef91`
>
> A per-item factual record, not a plan. Every status must be supported by
> **a real main-path wiring plus an executable verification command**.
> The existence of a class, function or file with the right name is **not**
> completion evidence.

## Status vocabulary

| Status | Meaning |
|---|---|
| `Completed` | Wired into the real main path, acceptance conditions met, regression test present |
| `Partially completed` | Partly wired; the remainder is named explicitly |
| `Implemented but unverified` | Code exists and looks correct, but the run that would prove it cannot be performed from a working copy — the missing run is named |
| `Not started` | Not begun |
| `Deviated` | Implemented differently from the plan; the reason is stated |
| `Blocked` | Blocked on an external decision, credential or machine |
| `Obsolete` | No longer applicable under the current design |

## How each item below was verified

Unless a row says otherwise, `Completed` means all of:

1. `uv run pytest` (whole offline suite) green;
2. `uv run mypy` green;
3. `uv run pre-commit run --all-files` green;
4. `uv run python scripts/capture_response_contract.py --check` green;
5. **the new test was verified to fail when the defect is put back.** A test
   that cannot fail measures nothing, so each row names what was neutered.

---

## 1. Audit-added defects

Seven defects the integrated report does not mention, found by a read-only
audit of `126ef91` and confirmed by reproduction before any fix.

| # | Defect | Commit | Status | Falsification |
|---|---|---|---|---|
| A1 | Every UI edit of a Specialist silently NULLed both allowlists and reset `unrestricted` to true — a restriction that loosened itself | `33e649c` | `Completed` | Routing the partial update back through `upsert` fails both repository tests |
| A2 | Web-Customize skill edit rewrote frontmatter to `name/description/origin`, destroying `requirements`/`license`/`category` | this batch | `Completed` | Measured across the 34 bundled skills: `license`+`category` on 23, nested `metadata` on 17, `requirements` on 13, `fold_cue` on 1 — all deleted by fixing a typo. Now edits raw lines rather than rebuilding. Restoring the rebuild fails 2 tests; parse-and-re-emit and a plain line filter each fail one, so both tempting wrong fixes are excluded |
| A3 | Cross-project memory leak: `list_memories(project_id=st.project_id or "all")` with `"all"` meaning no WHERE clause | `ae53e8e` | `Completed` | Restoring `or "all"` fails the forced-degenerate-state test |
| A4 | Imported sessions could restore no artifact version — snapshots written to a directory absent from `trusted_snapshot_dirs` | `9deac73` | `Completed` | Removing `session-imports` from the shared roots fails the test |
| A5 | `host.view_image` read any absolute path; an existence oracle for the host | `677f3f0` | `Completed` | Removing the confinement fails the test |
| A6 | `server/daemon.py`: a second HTTP server, `POST /run` → `Agent.run`, no Host allowlist, Origin check, token or headers | `b74372f` | `Completed` | A probe module defining a bare handler is reported by file and class |
| A7 | Kernel worker outbound frames had no size cap; one `print` allocated ~20 MB on both sides | `92501a4` | `Completed` | With both bounds removed the test fails on `20000000 <= 64064` |

## 2. P0-4 — error and state truth

| # | Item | Commit | Status | Falsification |
|---|---|---|---|---|
| 4.1 | Error envelope extracted to one definition in `errors.py`; the test module drives the real `Handler` instead of a copy of it | `83ea03b` | `Completed` | Neutering `public_failure` fails three tests; before the change the same neutering failed none |
| 4.2 | Both capture points observe the enriched body; artifacts regenerated | `e3bd0a4` | `Completed` | `grep -c request_id docs/response-*.json` went 0 → 1107 |
| 4.4 | `PLAN_STATUSES` enforced in the repository; `paused` added; `_spawn_job` distinguishes cancel from failure; startup reconciles orphaned `executing` rows | `23fab8c` | `Completed` | Removing the enum check and the reconciliation fails two tests |
| 4.3 | request-id carried into the turn/plan/REPL/local-job threads by an explicit context copy; `MessageJob` records the id it was built under so a failed job's result and its log line share one; daemon-lifetime sweepers deliberately excluded | `8a20ae6` | `Completed` | Unwiring any one spawn site fails the wiring test *by thread name*; the behavioural half asserts a bare thread still sees `""`, so the helper cannot be moot |
| 4.5 | Plan resume: `POST /frames/{id}/plan/resume` runs only the unfinished steps, through the same FIFO-owned turn the approve path uses; refused per-status with its own reason; a paused plan with nothing left completes instead of running an empty turn | `8a20ae6` | `Completed` | Three mutations caught: treating `failed` as unfinished, treating `in_progress` as settled, and relaxing the paused-only guard |
| 4.6 | `ApiError` keeps the whole envelope (`code`/`status`/`request_id`); 53 user-facing hints now show the id; four hand-rolled lossy conversions removed; the dead `/404/.test(e.message)` branch reads the structured status; `paused` plans render and offer a resume control | `8a20ae6` | `Completed` | Each of the three gates fails on its own reinstated defect |
| 4.7 | Customize skill failures reach `public_failure`: every soft dictionary carries a stable `code`, and the gateway projects it to a status (**five** routes, not the six first recorded — `set_enabled` returns `{"ok": True}` unconditionally and never fails). The four sibling routes that already answered 4xx keep their statuses and gain the specific code | `585aaf4` | `Completed` | Forcing the gateway back to 200 fails three tests; removing one code from the status table names it. The test that asserted `(200, {"error": …})` and was *named* "keep soft errors" was rewritten, not deleted |

## 3. P0-3 — bounded runtime and transport

| # | Item | Commit | Status | Falsification |
|---|---|---|---|---|
| 3.1 | Process-group stop ladder extracted and shared by local jobs and `host.bash` | `2edd779` | `Completed` | — |
| 3.3 | Worker output bounded at the producer; one truncation marker; `_cap` counts what it says | `92501a4` | `Completed` | See A7 |
| 3.4 | Background cell peek buffer bounded | `1881eed` | `Completed` | Removing the cap fails the test |
| 3.5 | Local job log reports its own truncation; pruning no longer promotes a running job to newest | `3e30c3e` | `Completed` | Both defects restored, both tests fail |
| 3.6 | `host.bash` drains concurrently and times out by process group | `2edd779` | `Completed` | Killing only the shell fails the real-subprocess test |
| 3.7 | MCP: single reader, id-keyed demux, abandoned-id set, absolute deadline, bounded frames, stderr tail, reaping close, registered probes, eviction on edit/disable | `34c8f8c` | `Completed` | Without the deadline the silent-connector test blocks past 30 s. **That was the only fault arm this column cited, and one of the six had no test at all:** deleting `_MAX_INVALID_IDS` and its branch turned nothing red, because the wrong-ID flood was never driven. It is now, together with its two negative arms — a handful of unmatched ids must *not* drop a connector, and neither must a backlog of late answers to abandoned ids, which is what a merely slow connector looks like. The kernel's own stderr flood (a different channel from the MCP one) is driven at 10 MiB against a worker that floods and keeps running, which is where an unbounded tail is a live leak rather than one allocation. |
| 3.8 | `glob`'s `count` means what it returns; `grep`'s `include` recurses | `dba11ac` | `Completed` | Both defects restored, both tests fail |
| 3.9 | Per-session execution queue depth cap | `6cd5f73` | `Completed` | Removing the check fails the test |
| — | `WorkspaceFileService.workspace()` memoised: 16.5 µs → 0.1 µs per call | `839d4e6` | `Completed` | Removing the memo fails the syscall-count test |

## 4. P0-2 — identity and scope closure

| # | Item | Commit | Status | Falsification |
|---|---|---|---|---|
| 2.x | Compute event stream owner-scoped; ssh alias cannot be read as an option | `c7b2092` | `Completed` | `ssh:-oProxyCommand=touch /tmp/pwned` refused; both checks removed, both tests fail |
| 2.x | `sqlite_master` denied to `host.query` (it returned the full DDL of denied tables) | `dea321c` | `Completed` | Removing it from the denylist fails the test |
| 2.x | A filename that names two artifacts names none | `a70c50f` | `Completed` | Relaxing to first-match fails the test |
| 2.x | `default_model_id` no longer drifts to a provider default on restart | `d9c9610` | `Completed` | Restoring the process-config seed fails the test |
| 2.5 | Upload refuses non-base64 instead of storing the text; three content fields mutually exclusive | `a4b592d` | `Completed` | Dropping `validate=True` fails the corruption test |
| 2.x | Lineage walk bounded by default and reports truncation; `skills/` egress surface frozen | `7a21459` | `Completed` | A planted fourth networked sidecar is named by the gate |
| 2.4 | Version-keyed reads (`lineage_get`, `artifact_path`, `lineage_graph`) confined to the calling session | `3301579` | `Completed` | Removing the scoping fails the test |
| 2.6 | Same-project cross-session materialisation (D3): `host.materialise_artifact` gives the caller its own Artifact/version plus a source→target lineage edge, in one transaction. Bytes are copied into a private immutable snapshot so exact restore/edit can enforce a single-link identity. Cross-project refused with the *same* message as absent — at both layers, worded identically so the depth is not itself a leak | `f078abf` | `Completed` | Removing the project bound at either layer fails; source, materialised snapshot, and writable live file keep distinct inodes |
| 2.10 | `ModelSelection` immutable revision (D2): append-only `revisions[]` keyed on `(provider, base_url, model)` — **not** on name or key, because the credential ref is derived from `profile_id`; migration **10** adds `frames.model_profile_id/revision`; binding happens on send only, so an unbound legacy session stays readable; `409 model_revision_unavailable` for a dangling pin and `409 model_revision_ambiguous` for a legacy session matching more than one profile | `5e56325` | `Completed` | Four mutations caught: sealing on every edit, ignoring the pin, guessing on ambiguity, and forgetting the `SCHEMA_VERSION` bump |
| 2.17 | All three networked skill sidecars migrated off raw `urllib`; the Host network capability grew the three things that were missing — `web_fetch(method="HEAD")` (one hop, no redirect following, so doi.org's own 302/404 survives), `user_agent=`, and `web_download` (workspace-confined, byte-capped while reading). `_SKILL_EGRESS` is now **empty** | `0453bea` | `Completed` | Replanting one `urlopen` in a skill is reported by file and line; removing the path check, the byte cap or the HEAD guard each fails its own test |

## 5. P0-1 — no implicit startup, local authentication

| # | Item | Commit | Status | Falsification |
|---|---|---|---|---|
| 1.3 | Dead unauthenticated second HTTP server deleted; guard against a replacement | `b74372f` | `Completed` | See A6 |
| 1.4 | Local auth required on loopback by default (D1): persistent owner-only token minted atomically, CLI credential + `OPENAI4S_TOKEN` escape hatch, constant-time compare, mutation query token refused, `/auth/status` reports the real mode, `OPENAI4S_REQUIRE_TOKEN=0` loopback-only for one minor release, removed in 0.3.0 | `57d4ff7` | `Completed` | Restoring the opt-in default fails the default test; the DNS-rebinding test was deliberately made *authenticated* so it still proves the Host check rather than the gate. **This row read `Completed` before its exit matrix existed.** Three legs were claimed and untested: an unauthenticated WebSocket upgrade (every `/api/v1/ws` test presented a credential, on a synthetic handler that could not tell a refusal from a live socket), an unauthenticated REST *matrix* that was one route, and "cookie across restart" asserted as token-file stability rather than a cookie replayed against the handler that replaced the issuer. `tests/test_auth_exit_matrix.py` drives all three over a real socket; removing the gate turns six of its assertions red and minting the token per boot turns the two restart legs red on their own. "One minor release" was prose in four places, then a version constant a test failed on; at 0.3.0 the opt-out was removed and that expiry test replaced by one that starts a daemon with `OPENAI4S_REQUIRE_TOKEN=0` and asserts the gate over the wire. |
| 1.1/1.2 | Demo seed opt-in; the example moved behind `POST /example/session` with `{"confirm": true}` and a dashboard button | `57d4ff7` | `Completed` | Restoring the `"1"` default fails the behavioural test with all six cells listed — not just the flag test |
| 1.x | The browser client's 3Dmol CDN fallback removed; frontend egress surface frozen | `57d4ff7` | `Completed` | Replanting the fallback fails both new gates by file and line |

## 6. P0-0 — exact-source-SHA release evidence

| # | Item | Commit | Status | Falsification / missing run |
|---|---|---|---|---|
| 0.x | `step_test`'s false "the suite gated the build" replaced by a receipt bound to the released SHA; three refusal paths tested | `5e32495` | `Completed` | Neutering the receipt check fails four tests |
| 0.x | Quality job, receipt upload, release concurrency mutex, timeouts on all seven jobs, `attach` runs inside the checkout | `5e32495` | `Implemented but unverified` | **Missing run:** one real `workflow_dispatch`. Nothing in this repository executes `.github/workflows/*.yml`. |
| 0.x | Every ci.yml action pinned to a digest; `inputs.tag` no longer inlined into `run:`; `persist-credentials: false` on the write-capable checkouts | `2eb3544` | `Implemented but unverified` | Each digest was independently re-resolved and matched. **Missing run:** one real CI run. |
| 0.x | `docs/release-validation.md` corrected in three load-bearing places | `5e32495` | `Completed` | — |
| 0.4 | Every run seals `openai4s-<version>-evidence.zip` in the format the product's **own** `evidence.verify_package` reads — not a second implementation that could disagree. A stopped run seals too; sealing is best-effort so it cannot fail a good release | `5e56325` | `Completed` | Dropping the manifest self-hash, or leaving a file out of the manifest, each fails; tampering and an added payload are both detected |
| 0.5 | Python support matrix reconciled: 3.13 classified and added to the CI matrix, and the four files are compared by a test rather than restated in prose | `20b46cd` | `Completed` | Reverting the classifier, the CI matrix or the `requires-python` floor fails a different arm each time, naming the exact file conflict. **It was three files, not four:** the reconciliation read `build_macos_dmg.sh` and not `build_linux_bundle.sh`, so the *second* shipped interpreter — the Linux tarball's, and through it the Windows zip's, since that wraps the same payload — could drift away from the classifiers and the matrix in silence, on the two platforms where the deliverable is the interpreter. Bumping `build_linux_bundle.sh` to an unclassified series now fails two arms. |
| 0.7 | `verified / not_notarized / preview / not_configured`, computed from evidence and never from a configured secret. `verified` is **unreachable** today (ad-hoc signing, no notarization attempt), so the macOS asset has no publishable path this version — stated in `macos_publishable`, not left as an absence. Per D11 the release-mode hard failure is untouched | `5e56325` | `Completed` | Inferring the state from `OPENAI4S_MACOS_SIGNING_IDENTITY` fails; claiming notarization fails the unreachability test, forcing the claim to be revisited rather than silently outdated |

| 4.x | **Found by running it, not by reading it:** the startup access-token banner used block-buffered stdout while every neighbouring notice uses stderr, so under `nohup`/systemd/Docker the credential a user needs to open their own daemon never appeared | `8a20ae6` | `Completed` | Reproduced against a real daemon with stdout redirected to a file: banner absent before, present after |
| 4.x | Both browser harnesses navigated to `/` with no credential and would have failed every check on a 401 once the gate was on; a shared `tests/browser_auth.mjs` logs in through the `?token=` bootstrap, exercising the 303 and cookie hand-off | `8a20ae6` | `Completed` | Neutering the login makes `browser_smoke.mjs` fail at its first check with HTTP 401 |
| 4.x | `PlanRepository.create` did not enforce `PLAN_STATUSES` while `update` did, and session import fed it a status straight from an uploaded package; an imported plan claiming `executing` now arrives `paused` | `8a20ae6` | `Completed` | Disabling either the enum check or the `executing`→`paused` mapping fails its own test |

## 7. Cross-cutting engineering

| Item | Commit | Status |
|---|---|---|
| Route-module inventory derived from the filesystem, with a convention guard | `3f4f59b` | `Completed` |

## 8. P0 is **not** closed — corrected 2026-07-29

This section read "P0 is closed. Every P0 item in the integrated report is
`Completed`" until a read-only production call-chain audit of `120af6a` went
through fourteen areas and came back with **no area fully wired**. The heading
was the most load-bearing claim in this file and it was false.

What the audit found, and where it now lives: every one of the 56 proposals has a
row in [`plan-crosswalk.json`](plan-crosswalk.json) with a status from a declared
vocabulary, checked by `tests/test_plan_crosswalk.py`. That file, not this
section, is the per-item record from here on — a table in prose can gain a
duplicate, lose a row, or say `Completed` about something no call chain reaches,
which is what happened.

**Re-audited at `408098f`.** The count that used to sit in this paragraph — "47
rows are `open`" — was itself a stale claim by the time anyone read it, which is
the failure this section is about, repeated. The re-audit went row by row against
the production call chain rather than against the previous label, and found the
labels lagging the work in both directions: the delegation stop/steer controls,
the owner-scoped remote task centre, the retrieval-source panel, the Notebook
language selector and the specialist connector allowlist were all `open` while
being implemented, wired in `app.js`, and covered by a named test. The local-job
deadline and abandoned receipt, the memory edit and its expiry quota, the plan
approve claim, the MCP byte budget and the checkpoint annotation binding were
genuinely missing and are now closed. The distribution at `408098f` is **48
`closed`, 5 `implemented_unverified`, 3 `deferred_p2`, and no `open` row**.

The five `implemented_unverified` rows are all the same missing run: one real
`workflow_dispatch` of the release workflow, plus notarization with credentials
this working copy does not hold. They stay unverified rather than closed on
purpose — a gate whose YAML has never executed is not a gate that passed.

Two examples of the shape of the error, because it recurs and is worth
recognising:

- **§6 recorded the quality receipt as `Completed`.** The receipt existed and was
  bound to the released SHA, which is what was checked. What nobody checked is
  that the consumer read only `format`, `source_sha` and a list of exit codes —
  never the gate names, the commands or the count. A two-row document naming
  `pytest` with the argv `["pytest"]` staged a release, and that document is
  verbatim what this repository's own test fixture wrote. The suite demonstrated
  the hole rather than closing it.
- **§6/0.7 stated that `verified` is "unreachable today" so the macOS asset has
  "no publishable path this version".** The stated reason was that the pipeline
  hardcoded `"notarized": None` — a fact about the pipeline, not about the image.
  Meanwhile the gate passed on the Developer ID signature alone, so the moment
  the signing-certificate secret exists (the workflow already imports it into a
  keychain) an un-notarized image publishes. "Unreachable" was documenting the
  absence of a check as if it were the absence of a capability.

The one shared reason that remains genuinely external is unchanged: **nothing in
this repository executes `.github/workflows/*.yml`**. Every workflow-level change
— the `freeze` job, the frozen-SHA checkouts, the build receipts, the platform
checks, the evidence and attestation uploads, the ci.yml timeouts — is written,
structurally tested against the parsed workflow graph, and settled only by one
real `workflow_dispatch`.

Two further statements belong here rather than in a release note, because both
are easy to mistake for oversights:

- **macOS has no publishable path in this version.** `verified` is unreachable
  by D11's own decision — the build ad-hoc signs and notarization is not
  attempted. The state vocabulary describes that accurately; it does not change
  it.
- **Six Web Customize routes** now answer a real status, but the wider question
  of which services may use soft dictionaries at all is untouched.

## 9. P1-A — visible product closure

| # | Item | Commit | Status | Falsification |
|---|---|---|---|---|
| A.6 | Tabular preview told the truth about neither dimension: `csv()` split on a hardcoded comma, so **every** `.tsv` reported one column with the whole header line as its name; and the renderer capped columns at 24 with a rows-only banner, so a 101-column table rendered 24 and looked complete. One `delimiterFor` now trusts the extension and sniffs the header when there is none (science writes tab-separated `.txt` constantly), and the banner names both dimensions | `54ef6e8` | `Completed` | Forcing `delimiterFor` to a comma fails the **browser** check with the defect's own signature (`expected 3 column(s), got 1`); removing the column banner fails the static gate |
| A.1 | ArtifactRef **backend contract**: `@name#v-<id>` sends that version's frozen bytes, never the live path; an unresolvable reference is reported instead of dropped; a binary artifact is named rather than pasted as U+FFFD; a same-project cross-session reference materialises **at send** (D3, decided with the owner) so an inserted-then-deleted chip leaves nothing behind. Legacy `@name` kept one release, session-scoped, and says it is unpinned | `221ff9b` | `Completed` | Reading the live path, dropping refs silently, or widening the legacy form to the project each fail. The composer chip is wired too: the `@` menu already listed artifacts from across the *project* while the resolver looked only inside the session, so it was offering files it could not deliver — it now inserts `name#version_id`, labels a file that will be copied in, and `artifact_ref_problems` renders inline. Driven in a real browser: 2 problem rows, server message shown |
| A.3 | Latest-first message paging. Two of this item's three parts were **already done** and are recorded as found, not as built: the session keyset cursor works (verified by paging 260 real sessions — 6 pages, no duplicates, none lost), and branch export already carries every branch's messages (`_export_messages` applies no branch filter and tags each row — read, not independently exercised). The real gap was message direction: a 640-message session returned messages 0–299, the *oldest* page | `45f7e85` | `Completed` | Forcing ascending order fails by message id; ignoring the cursor collapses 640 rows to 50 |
| A.5 | Notebook export split menu. `notebook/export` has always accepted `python`, `r` and `bundle`; the client hardcoded `?language=bundle`, so two working formats were unreachable — wanting the Python notebook meant downloading a zip and unpacking it, and nothing said the others existed. The default action is unchanged (one click, same file) with the other two behind a chevron | `43965fc` | `Completed` | Removing either format fails by name; reordering so the bundle is not first fails the default-action assertion. Driven in a real browser: menu toggles, both new hrefs present |
| A.7 | Retrieval-source read-only panel. The `artifact_versions.source` envelope has recorded the request URL, query and response hashes since retrieval provenance was added, and `list_versions` never selected the column — a figure built on a live API fetch was indistinguishable from one computed from nothing. Now allowlisted, bounded at 2000 chars per value, and redacted in the query string, the path and the userinfo; clipped and withheld fields are both counted rather than hidden | `3dcda11` | `Completed` | Removing the redaction, the allowlist, or the `source` column each fails — the last with "the provenance never reached the client", which is the trap my own first probe fell into |
| A.4 | Image attachment budgets: 8 images, 4 MiB each, 12 MiB total, measured after the pin markers are drawn because that is what goes on the wire. None existed — eight pins on a 3000×2200 raster sent ~10 MiB and nothing stopped eighty. Dropped figures are named to the user *and* to the model, which is told to say they were not received rather than describe them | `7c92a0c` | `Completed` | Raising any of the three limits fails its own test — **after** a rewrite: the first version of two of those tests defined their expectation in terms of the constant under test, so removing the budget broke nothing. Mutation testing found that, not review |
| A.2 | Readiness card (local-only: `ready`/`needs_key`/`needs_model`/`unsupported`, `checked_endpoint` always false), explicit `POST /model-profiles/{id}/probe`, and **two** providers made selectable — `gemini` *and* `openai_responses` were both dispatchable and both unreachable from the menu. Identity selection itself landed earlier in P0-2.10 | `8d715eb` | `Completed` | Making the card probe on render fails; dropping gemini fails by name; probing a keyless profile fails. **A live provider endpoint is never contacted by any test** — the success path of `probe` is `Implemented but unverified` |

## 10. P1-B — Agent, Skill and Compute control

| # | Item | Commit | Status | Falsification |
|---|---|---|---|---|
| B.4 | Specialist tri-state allowlist enforced. `None` inherits, `[]` denies all, a list is exactly those; a child may only narrow, and inheriting is not widening. Filtering covers the four surfaces the exit criterion names: catalogue, search, `load`/`get`, and `read`. **Corrected 2026-07-29** — this row previously read `Completed` / "Enforced on all four surfaces", and the filter was never armed: `set_allowed_skills` had one definition and six call sites, every one of them in `tests/test_resource_allowlist.py`. `_allowed_skills` stayed `None` — permit everything — for the life of every real dispatcher, so a specialist restricted to one Skill saw all 34 and could read any of them (measured). The tests passed because they armed the allowlist themselves. Now armed at `HostDispatcher.set_child_execution_policy`, the single choke point every child passes, and spec inheritance narrows instead of replacing so a nested child cannot widen. **Connector half built and armed 2026-07-30** — it had no mechanism at all: `connectors` reached `ChildExecutionPolicy` nowhere, so a specialist whose row read `connectors=['a']` still listed every enabled connector and could `mcp_tools`/`mcp_call` any of them through direct Host RPC, spawning the process (measured). The gate sits in `MCPService.connector()`, the single lookup all six MCP RPC methods share and the one the launch config is built from, so a denied connector has no command to be started with; `list()` is filtered too because the catalogue is what the model asks from. Both halves are armed on the same line of `set_child_execution_policy`. The same batch closes a hole in **both**: `_apply_parent_execution_ceiling` narrowed capabilities and permissions but left `skill_names`/`connectors` untouched, and it is the only narrowing that sees the parent *child's* spec — so a grandchild could widen what `_normalize_item` had bounded | `f7c108b` + this batch | `Completed` | Disarming the dispatcher fails 5 skills tests and 8 connector tests; the falsy collapse (`if not allowed:`) fails 1 here and 3 in the older file; letting a nested child replace its inherited list fails 1; removing the ceiling narrowing fails 3 |
| B.2 | Subtree stop and turn-boundary steering were **already implemented** and are recorded as verified, not built: `_stop_subtree` walks `descendants`, which follows `parent_child_id`, so siblings are structurally outside the walk, and `send_message` already queues with an explicit rejection. The exit criterion — cancelling one child does not affect a sibling — now has a test against the real runner | `624eaf5` + this batch | `Verified` | Replacing the walk with "stop everything" fails the sibling test; removing the descent fails the subtree test. The 409 now has a surface: `POST /frames/{id}/delegations/{child}/stop` and `.../steer` make the already-verified runner behaviour reachable, and keep three answers apart — **404** no such child in the record, **409** the record has it but nothing live can act on it (the ordinary post-restart state, where `daemon_restart` marks every pending child stopped), **200** done. `send_message`'s `{"ok": False}` became a 409 instead of riding out as success. Five properties falsified; success-path tests included, since a file that only asserts refusals passes on a handler wired to the wrong method. |
| B.3 | Skill `requirements` parsed and surfaced with `ready`/`needs_setup`/`unknown`. Five bundled Skills have declared `requirements: [gpu]` since they were written and **nothing read it** — not the loader, not the Skill object, not the catalogue — so a GPU-only Skill looked identical to one that runs anywhere and the agent found out at execution time. Readiness is local-only (`nvidia-smi` is looked for on PATH, never run), and sits beside `enabled` rather than inside it | `d905419` | `Completed` | Dropping the parse fails 1; guessing `ready` for an unknowable requirement fails 2; probing by running `nvidia-smi` fails 4 |
| B.6 | Memory budgets and context projection | `openai4s/memory_budget.py`, `server/gateway.py`, `tests/test_memory_budget.py` | `Verified` | The injection was `mems[:50]` — a count, and nothing else. Measured on 60 memories of a pasted protocol: **600,647 characters** added to every system prompt, roughly 150k tokens against a 262,144-token window. Now three budgets (50 items / 2,000 chars each / 16,000 total), and the model is told when items were withheld so it can say its remembered context is incomplete. Each of the four properties falsified individually. |
| B.1 | Follow-up FIFO while running | `server/gateway.py`, `tests/test_followup_admission.py` | `Verified` | The FIFO, the depth cap (64) and exact sibling-safe cancel already existed. Three refusals did not, or arrived wrong: a message had **no text cap** (the 128 MiB *session-archive* limit stood in for one, and an 8 MiB paste is persisted, replayed, and 8× the context window — compaction cannot rescue it because summarising means sending); a dangling model pin was refused inside the worker thread and reached HTTP as **200 + `{status: failed}`**; a full queue reached it as **500**. Now 413 / 409 / 429, all decided at admission before anything is written or queued. Model identity freezes when Send is pressed, not at dequeue. Four properties falsified individually. |
| B.5 | Owner-scoped remote compute task centre | `server/compute_tasks.py`, `storage/compute_jobs.py`, `server/gateway.py`, `server/webui/app.js`, `tests/test_compute_task_centre.py` | `Verified (no live provider)` | Read-only listing scoped by `owner_key`, plus an explicit per-task refresh. **Opening the page cannot contact a provider, structurally**: `compute_tasks` takes a `Store` and has no import of `ComputeManager` — which matters because in this system the probe *is* the harvest. `unknown` is never rendered as failure; pids, sandbox handles and cluster paths stay out of the projection. Six properties falsified. **Unverified:** the refresh path's success case — no test contacts a real BYOC host, so what a live provider returns is exercised by nothing here. |

## 11. Not started

All of `P2` (design freeze and real-platform experiments). By decision D8, P2
enters no public API, schema or definition of done in this version.

All of `P1-B` has landed: B.1 (follow-up admission), B.2 (delegation control
and the stale-record 409), B.3 (Skill `requirements` and readiness), B.5
(remote compute task centre) and B.6 (memory budgets and context projection)
are complete, and B.4 is complete on both halves. Its history is the useful
part: the Skill allowlist was recorded here as complete for several days while
nothing armed it, and the connector allowlist was recorded as *stored,
inherited and enforcing nothing* — accurately — for a day after that. Both are
now enforced at one choke point. What each of them could not verify is recorded
in §12 rather than left implied.

## 12. Externally unverifiable

See [`v03-decisions.md`](v03-decisions.md#externally-unverifiable). Nothing in
this file marks those `Completed`.


### Release-evidence gaps found after the audit

Four things this section recorded as closed were not, and are now:

* **Build receipts covered two artifact kinds.** `required_kinds` was
  `("dist", "macos")`, so the Linux tarball and the Windows zip were staged with
  nothing binding their bytes to the frozen commit — covered only by the in-run
  `incoming` digests, which attest that `attach` downloaded what it downloaded.
  The kinds are derived from the assets now, and the two build jobs write them.
* **The Python matrix compared three files.** `build_linux_bundle.sh` was the
  fourth and nothing read it.
* **A plain `--mode release` run answered the quality question with a local
  `pytest -q -x`** — no pre-commit, no mypy, no README check, no harness tier,
  no response schema or contract, no secret scan, no attestation — and then
  staged assets onto the draft. `--from-artifacts` could not bypass the quality
  receipt; this path never consulted it. It does now, and `step_build` stops
  deleting the receipt it needs: that document is an input to the run, not an
  output of it.
* **Every evidence bundle shipped without its SBOM.** `step_sbom` writes
  `sbom.cdx.json`; the collector asked for `sbom.spdx.json`, a name nothing here
  has ever produced, and the `if path.is_file()` filter dropped it silently. The
  step reported success on every release.

Still open and recorded rather than claimed: `platform_checks` receipt rows are
always `[]`. The platform-checks job really does run the sandbox smoke at the
frozen SHA and really does gate `build` through `needs`, but it is a sibling of
`quality` in the graph, so the job that writes the receipt cannot see its
result. Closing it needs an artifact hop between the two jobs, which is a
workflow change no working copy can verify.

## 13. Post-v0.3 audit remediation

A two-round multi-agent audit of this repository produced 41 candidate defects;
adversarial verification confirmed 28 and refuted 13 (8 on mechanism, 5 on
consequence). Every fix below was reproduced before being made and falsified
after, one property at a time.

| Severity | Defect | Commit |
| --- | --- | --- |
| High | provenance side table keyed on `id()` — a freed object's lineage inherited by an unrelated one, on the first allocation | `5c28437` |
| High | every saved specialist failed to delegate: SQLite's `int` met a strict `bool` check | `c8ce530` |
| High | `web_fetch` redirects escaped the SSRF/egress guard on the stdlib path | `c8ce530` |
| High | all nine `openai4s share` subcommands 404'd on an unversioned API root | `c8ce530` |
| High | an oversized `error` dropped the response frame and hung the kernel | `c6fb624` |
| High | `prov_record` published any absolute host path as a session artifact | `dce5ff4` |
| High | an enforced sandbox exposed the daemon access token and the macOS keychain | `dce5ff4` |
| Medium | the biosecurity trajectory screener never ran on the Web daemon | `b8dcad4` |
| Medium | the R variable inspector reported every variable as `symbol` | `8239f1f` |
| Medium | R read captured output whole before capping; reported a false `0` peak RSS; the loader escape was UNSAFE in Python and SAFE in R | `eb5fc53` |
| Medium | the managed-endpoint readiness probe was an unguarded SSRF oracle | `52e2833` |
| Medium | eight `@` references could add 1.6 MB to one prompt | `a13acce` |
| Medium | opening a project showed a blank new session instead of its sessions | `2165438` |
| Medium | `attachment_problems` was emitted to a client that never listened | `adfa082` |
| Medium | a fan-out to a specialist dropped the specialist's prompt | `37d9293` |
| Medium | a delegated child compacted against the daemon default, not its own model | `f2652bd` |
| Medium | a remote job in a cell that wrote nothing became the next cell's provenance | `669c1e0` |
| Medium | R cells emitted no `stdout_chunk`, so live output was dead for the R half | `2c3fae3` |
| Medium | `stop_kernel` queued its lifecycle ticket behind the executions it was cancelling | `7322140` |
| Medium | `generation_confidence` and `provenance` were written by a migration and read by nothing | `PENDING` |
| Low | `Tool.dangerous` was declared on ten tools and read by no gate, audit or prompt | `PENDING` |
| Low | `host.app_render` grew without bound (100 MB measured); a released idle session kept its history | `PENDING` |
| Low | model-profile `readiness` and the probe route had no UI call site | `PENDING` |

### Found by the pre-merge aggregate review (2026-07-29)

Eighty-seven commits were each reviewed and tested individually and CI was
green; six lenses then read the range as **one change**, and every finding was
handed to an independent adversarial verifier. 21 raised, 15 survived
refutation, 3 distinct blockers — each found by two lenses independently. None
was a test failure: all eight gates were green throughout, because these are
unreachable-code and no-recovery-path defects.

| Severity | Defect | Note |
| --- | --- | --- |
| Blocker | Deleting a model profile permanently bricked every session pinned to it: 409 "choose one to continue" with nothing able to choose | delete now releases the bindings; `POST /frames/{id}/model-binding` answers the other trigger; the client can act on the code |
| Blocker | The auth gate was on by default and nothing that hands a human a URL was updated — `GET /` and `/static/app.js` both 401, so the SPA could not load to offer a way in | `openai4s url` carries the token; a browser navigation gets an actionable HTML page |
| Blocker | `set_allowed_skills` had one definition and six call sites, all in one test file — a restricted specialist saw all 34 Skills and could read any | armed at `set_child_execution_policy`; spec inheritance narrows so a nested child cannot widen |
| Blocker | The connector allowlist had no mechanism: a specialist limited to one connector listed, discovered and called every enabled one over direct Host RPC, spawning the process | `ChildExecutionPolicy.connector_names` + `MCPService.set_allowed_connectors`, enforced in the shared `connector()` lookup and armed on the same line as the Skill half |
| Medium | The model pin was write-only: a session pinned to A after B was activated dispatched to B's endpoint, model and credential | `_llm_cfg` honours the pin, falling back on anything unresolvable |
| Medium | Latest-first paging had no client: a 640-message session opened on messages 0–299 | four call sites through one helper that also restores reading order |
| Medium | An 8 MB frame backstop counted bytes against caps counted in characters — CJK output within every documented limit lost stderr, the exception text, `error_lineno`, `guards` and `usage` | derived from `MAX_OUTPUT`; the first constant (6) was itself wrong and a test caught it |
| Medium | `web_download` was the only `writes_files` tool with no `secret_path_key`, so it could overwrite a `.env` that `write_file` refuses | declared; asserted over every file-writing tool |

### Still open from the audit

**Re-checked at `408098f`: none of the four is still open.** This section said
"Four", and before that it said "Nothing" while four rows sat above it reading
`PENDING`. Both were wrong at the time; the first is wrong now, which is why it
is being corrected rather than left as a conservative overstatement — a defect
list that names fixed things is as unreadable as one that omits broken ones.

| Severity | Defect | Status at `408098f` |
| --- | --- | --- |
| Medium | `generation_confidence` and `provenance` were written by a migration and read by nothing | closed — read by `app.js` (the version pane gates on `=== "verified"`) and by `openai4s/benchmark/steps.py` |
| Low | `Tool.dangerous` was declared on ten tools and read by no gate, audit or prompt | closed — `host_dispatch.py` carries it into the audit record, and `app.js` renders the high-risk permission badge and shortens the grant to once-only |
| Low | `host.app_render` grew without bound (100 MB measured); a released idle session kept its history | closed — `MAX_APP_TILE_CHARS` refuses an oversized payload and `MAX_APP_TILES` evicts oldest-first, reporting `dropped` so a cell cannot mistake `tiles()` for the full history |
| Low | model-profile `readiness` and the probe route had no UI call site | closed — Settings → Models renders the readiness card and the explicit probe; the protocol menu carries all five protocols including Gemini, verified in a real browser at this SHA |

### Deliberately not fixed

bubblewrap keeps the host PID namespace so `Kernel.interrupt()` can target
`Popen.pid` exactly. The credential-bearing half is closed —
`/proc/<daemon>/environ` is masked after the `--proc` mount — and the rest is
recorded in [`v03-decisions.md`](v03-decisions.md) rather than attempted blind
on a platform this is not developed on.

## 14. This batch (2026-07-29)

Two findings landed, both on complete production call chains, both previously
recorded above as `Completed`. Full detail is in the commit message; what belongs
here is the status vocabulary applied honestly.

| Plan item | What changed | Status | What is missing |
|---|---|---|---|
| P0-0 items 1-8 | Canonical gate manifest shared by producer and consumer with exact-match verification; `freeze` job peels the tag once and every job checks out that output; `--source-sha` checked against the checkout; per-artifact build receipts binding bytes to the frozen commit with builder OS/arch/interpreter (originally only `dist` and `macos` — the Linux tarball and the Windows zip were staged with no such document, and the required kinds are now derived from the assets present); evidence bundle promoted to a mandatory step before `checksums` and `upload`, carrying the receipts, artifact digests, sandbox posture and builder, re-verified with the product's own `evidence.verify_package`; out-of-band stage attestation so `finalize` no longer trusts the draft's own `SHA256SUMS`; notarization read from `xcrun stapler validate` and required for a public release; `timeout-minutes` on all ten ci.yml jobs; browser and Python-matrix gates bound to the release SHA by check-run attestation with run ids recorded; platform sandbox checks executed at the frozen SHA | `implemented_unverified` | One real `workflow_dispatch`. The script-level logic is falsified offline (`tests/test_release_gate_manifest.py`, 42 cases including retag-between-jobs, missing/duplicate/unknown/substituted gate, seal failure, Developer-ID-without-notary, and asset+manifest replaced together); the YAML is asserted against the parsed workflow graph, not executed |
| P0-2 items 9-11 | Agent SQL moved to a separate `mode=ro` connection under a real SQLite authorizer; artifact family reachable only through session-scoped `my_*` views; foreign and absent artifact refusals made indistinguishable; `view_image` scope-checked; `input_version_ids` validated before any copy or row | `closed` | Nothing for these three. `tests/test_artifact_scope_closure.py` (29 cases) covers direct SQL, CTE, five quotings, bound-parameter and `pragma_*` bypasses, the catalog by rule, and both refusal-indistinguishability directions |
| Plan section 14 | The 56-item matrix became [`plan-crosswalk.json`](plan-crosswalk.json) | `closed` | Nothing. `tests/test_plan_crosswalk.py` enforces 56 unique keys each appearing once, eight per source report, `closed` naming an existing test file, and `implemented_unverified` naming its missing run |

### The offline suite is not green at HEAD, and was not before this batch

`uv run pytest` fails one test at `120af6a`, the commit this batch started from:

    tests/test_r_kernel.py::test_interrupt_returns_interrupted_result_and_keeps_worker

It passes in isolation and in any small combination, and fails in a full run —
`RuntimeError: kernel worker exited unexpectedly`, the `fake_rscript` stand-in
dying, at around thread #1045. Measured both ways in matched, isolated
environments (Python 3.12.13, `--extra science`, each tree importing its own
source): `120af6a` fails it in 817 s, this batch's tree fails the same single
test in 800 s. **This batch introduces no new failures**, and the failure is not
one it caused.

Recording it here because §13 above states "all eight gates were green
throughout", and that is not true of this gate. Two things made it easy to miss,
and both are worth naming:

- Every early full-suite invocation in this work was written as
  `uv run pytest -q 2>&1 | tail -6`. In a pipeline the shell reports the *last*
  command's status, so the exit code observed was `tail`'s — always 0. A red
  suite and a green one produced the same signal.
- The failure needs the whole suite. Any per-module or per-directory run passes,
  which is the same trap `tests/README.md` already documents for global `Popen`
  patches.

Not fixed here: it is a cross-test resource or patch interaction in the R kernel
harness, unrelated to identity, scope or release evidence, and diagnosing it
means bisecting ~7000 tests. It belongs in its own change.

### Deliberately not claimed

P0-2 item 12 (materialisation/upload atomic boundaries), item 13 (immutable model
profile revision), items 14-15 (compute owner scope and result harvest), all of
P0-3 (items 19-22), all of P0-4 (items 16-18) and all of P1-A/P1-B (items 23-31)
were audited on their production call chains and are recorded `open` in the
crosswalk with the located defect. They are not started in this batch. Marking
them anything else is the error this section exists to stop repeating.

## 15. P0-2 items 12-15 (2026-07-30)

| Plan item | What changed | Status | What is missing |
|---|---|---|---|
| 12 — atomic boundaries | Materialisation refuses a same-name live file instead of `unlink()`ing it silently, verifies the source snapshot through the shared held-FD checksum/size/single-link reader, writes private durable copies, and rolls back symmetrically. The live file is a real **copy**: it was hardlinked to the source session's immutable snapshot, so one ordinary write through the borrowing session's working file rewrote another project member's frozen bytes and left that version's checksum describing bytes that no longer existed (measured, not reasoned). Upload resolves scope before touching disk; its immutable pending snapshot remains pinned through promotion and commit, and the recovery journal records the live file's inode and the checksum of both copies | `closed` | Nothing for item 12. `tests/test_materialisation_atomicity.py` covers private snapshot/live inodes, same-length source tamper, refusal-before-mutation, symmetric rollback, staging debris, and "a rejected upload writes nothing to disk at all"; `tests/test_upload_scope_resolution.py` covers pending/final name swaps and crash recovery |
| 13 — profile identity | `_pinned_llm_config` no longer prefers the request's bare `model` (the browser sent it on every message, producing a config in no profile), no longer returns `None` on a revoked key or any exception (which silently ran the turn on the globally active profile), `models_payload` is keyed on `profile_id` rather than deduped on bare model names, `PUT /models/default` activates a profile, `app.js` stopped sending `model` per turn, and delete is a tombstone | `closed` | Nothing. Sub-defect (5) closed separately below |
| 14 — owner-scoped idempotency | `by_idempotency_key` takes an owner and scopes like `live(scoped=True)`; the UNIQUE index is `COALESCE(owner_key,'')` because SQLite treats NULLs as distinct and NULL is exactly the CLI rows; migration 11 builds the new index before dropping the old one | `closed` | Nothing. Verified on a real pre-existing v10 database, not only on a fresh one |
| 15 — harvest capture | `compute_result` declares `writes_files`, which is the only thing the Web wrapper gates on; `refresh_compute_task` brackets the harvest with snapshot/capture | `closed` | Nothing. A live BYOC provider is still never contacted by any test — what a real provider returns is exercised by nothing here |

### A prior decision reversed, deliberately

§13 above records a Blocker fix: "Deleting a model profile permanently bricked
every session pinned to it ... delete now releases the bindings". Item 13 requires
the opposite mechanism — a tombstone that preserves the revision history — because
releasing the pin destroys the audit answer to "what configuration did this session
run under", and makes the next send re-pin somewhere else silently, which is what
D2 exists to prevent.

The anti-brick requirement is **not** dropped. It is now met by the route that was
added alongside that fix: `409 model_revision_unavailable` followed by
`POST /frames/{id}/model-binding`. The test that guarded the brick asserts the
whole path — refused, then explicitly rebindable, then sendable — rather than being
deleted. `activate` also refuses a tombstone, so a deleted profile cannot be made
live again with an empty credential.

If auto-release is preferred after all, it is a one-line revert in
`ModelProfileService.delete`; the trade is stated here so it is a decision rather
than a regression.

### Item 13 sub-defect (5): the queued follow-up

`submit_message` did freeze the model identity at send -- its comment says so, and
it was true. What it froze onto was the **frame**, and the frame's pin is mutable
*by design*: `POST /frames/{id}/model-binding` rewrites it, because that route is
the documented answer to a dangling pin. So the sequence a user can actually
produce was:

1. a follow-up is accepted under profile P; the client is told 202;
2. the user rebinds the session to Q, which is a supported action;
3. the item reaches the head of the FIFO, `run_message` calls
   `bind_model_revision` again, reads the frame, and dispatches to **Q**.

Nothing told the client the work ran on something other than what it was accepted
under -- the failure mode D2 exists to prevent, arriving through the one path that
is allowed to change a pin.

Closed by freezing the pair onto the ticket rather than only the frame:
`MessageJob` carries `model_profile_id`/`model_profile_revision`, `submit_message`
sets them from a named `freeze_model_binding()` seam, the worker thread passes them
into `run_message(frozen_binding=...)`, and `_pinned_llm_config` reads the frozen
pair **before** the frame. A direct (unqueued) turn still binds from the frame,
which is the freshest answer there is for it.

A queued item whose frozen profile was deleted or whose key was revoked in the
meantime raises the same `409 model_revision_unavailable` where the job's error
surfaces, rather than silently running elsewhere: it cannot run, and saying so is
the only honest outcome once 202 has been returned.

Falsified: making `_pinned_llm_config` ignore the frozen pair fails
`test_a_rebind_while_an_item_is_queued_does_not_move_that_item` by dispatching to
Q's model. Three cases covered -- the ticket records its binding, a mid-queue
rebind does not move the item, and a dead frozen profile fails visibly.

## 16. Browser evidence (2026-07-31)

Run against a real daemon at `60298b719cb87f3610fdd667bb8a6ce06a039542`, on an
isolated `OPENAI4S_DATA_DIR`, with the auth gate on (the daemon answered `401` to
an unauthenticated `GET /`, and the harness logged in through the `?token=`
bootstrap):

| Check | Engine | Result |
|---|---|---|
| `tests/browser_smoke.mjs` (full workbench walk) | chromium | passed |
| `tests/browser_matrix.mjs` | chromium | 9/9 |
| `tests/browser_matrix.mjs` | firefox | 9/9 |
| `tests/browser_matrix.mjs` | webkit | 9/9 |
| `tests/browser_p1_controls.mjs` (P1-A/P1-B controls) | chromium | passed |

The P1 control file was added after an audit found that **none** of the three
existing browser files mentioned any of `before_seq`, `newest_first`, chip,
profile, attachment, delegation, steer or memory — the whole P1-A/P1-B control
group rested on a single manual walkthrough taken 43 commits before the audit,
which is not evidence of the code as it stands now. It covers those eight and
only those eight; the remaining crosswalk rows whose `browser_evidence` is empty
are still empty, deliberately, rather than pointed at a file that does not drive
them.

Playwright 1.54.1; chromium 139.0.7258.5. The matrix covers app-shell boot,
session create, WebSocket connect/receive, artifact projection, consent
serialise-and-reconcile, consent rollback on a failed write, cancel, the recovery
projection, and **no uncaught page errors** — the last is what makes this
meaningful for nine commits' worth of `app.js` change, because a JavaScript
exception on load would surface there rather than as a silently dead control.

Two entries in the daemon log, neither a defect: `LLMError: no API key configured
for provider 'ark'` (correct — the isolated data dir has no credential, and a turn
that cannot dispatch says so) and a `ConnectionResetError` from a browser closing
its connection.

### What this does NOT establish

The smoke and the matrix exercise the shell and the transport. They do not click
through the specific controls this batch added, and no test here does:

- the load-more control firing with more than 100 sessions, and the scroll anchor
  holding when an older page is inserted above (item 25);
- the `@` menu offering two artifacts that share a filename (item 23);
- the `attachment_problems` card rendering its four reasons (item 24);
- the composer staying usable mid-run, and a queued item showing its execution id,
  preview, position and frozen branch/profile (item 26);
- the protocol dropdown offering `gemini` and `openai_responses` (item 27);
- the Skills list rendering `needs_setup`/`unknown` (item 28).

Each is named in its commit. "No uncaught page errors across three engines" is a
real and previously missing floor -- it rules out the whole class of failure where
a change to `app.js` breaks the page on load -- but it is a floor, not a
demonstration that these controls do what they say.

## 17. This batch (2026-08-01) — merge with main, then the Plan's remaining gaps

Ordered as it happened, because the merge is what made the rest possible.

**`origin/main` merged into `next`.** `next` had absorbed the v0.3 squash (#52)
as a plain commit rather than a merge, so git's merge base sat before both and
every file the squash touched came back as an add/add conflict against work that
already supersedes it. Fifty-two conflicts, thirty-six of which had no main-side
change at all after `f2d8adb` — verified mechanically, not by eye. Main's real
work is preserved: the BYOC confinement probe failing closed, the `$HOME`
read-class denial and its xattr channel, Linux and Windows packaging with the
bundle contract, the `wsl.exe` launcher exit code, and the example-session
contract widening. Two of main's decisions are accepted as deletions: the
gitleaks history scan and its allowlist are gone, and the working-tree source
secret scan carries the load.

The merge also recovered `120af6a`'s rendezvous deadline, which the sync commit
after it had reverted, and re-introduced one block it should not have — a v0.3-era
`release_model_binding` in `model_profiles.py` that the P0-2 immutable-revision
work had removed. Five tests were red on it. A three-way merge against a
superseded side can restore deleted code silently; the check that catches it is
"the merge result must equal ours wherever main contributed nothing".

| Plan clause | What was actually missing | Status |
| --- | --- | --- |
| P0-3 local job | No deadline at all (`MAX_ACTIVE_JOBS` said so in its own comment), the output cap applied *after* an unbounded `readline()`, no `close()`, nothing wired into `server_close`, no receipt across a restart, and `str(e)` on two public surfaces | `closed` — `tests/test_local_job_lifecycle.py` |
| P0-3 MCP budgets | `_MAX_FRAME_BYTES` counted characters off a `text=True` pipe, one `read(1)` per character: a frame at the limit was a four-million-element list of one-character strings | `closed` — `tests/test_mcp_lifecycle.py` |
| P0-4 plan state | `approve` had the read-then-write race `resume` was fixed for and none of the fix; two POSTs both got 202 and both turns ran the same steps | `closed` — `tests/test_plan_resume_claim.py` |
| P0-4 error truth | Three public bodies answered with the OS's words: `restore failed: {error}`, `write failed: {error}`, and the attachment problem card | `closed` — `tests/test_public_exception_projector.py` |
| P1-B memory | Expiry withheld a memory and kept its quota slot; and a memory could be written and deleted, never corrected | `closed` — `tests/test_memory_edit_and_expiry_quota.py` |
| P1-A attachments | The annotation version binding did not survive a checkpoint restore — captured by `SELECT *`, restored by an explicit column list without it | `closed` — `tests/test_checkpoint_binding_survival.py` |
| P1-A ArtifactRef | The chip existed on the *sent* message only; before the send a pinned reference was prose in a textarea | `closed` — verified by clicking against a real daemon |
| P1-A export | Three export forms, all for re-running; none for reading | `closed` — `tests/test_notebook_export.py` |
| P0-0 release | `linux-app` and `windows-package` arrived from a branch with no `freeze` job and checked out a moving ref, while P0-0's whole claim is one immutable SHA | `closed` — `tests/test_release_gate_manifest.py` |

**One defect this batch found only by driving the product.** `POST /uploads`
answered `500 internal_error` for every session outside the `default` project:
`upload` read `payload.get("project_id") or "default"`, so a request that named
a frame and no project asserted `"default"` on the caller's behalf, and the
scope resolver — correctly — refuses a stated project that disagrees with the
producer frame. The refusal then escaped as a bare `ValueError` and became a
500. Neither half is visible in a test that passes `project_id` explicitly,
which every existing upload test did; it surfaced on the first real upload
during browser acceptance. Closed by `tests/test_upload_scope_resolution.py`.

**The release gate itself stays `implemented_unverified`.** Nothing in this batch
changes that: the YAML is asserted against the parsed workflow graph, and one
real `workflow_dispatch` is still the missing run.

## 18. Browser evidence (2026-08-01)

Run against a real daemon at `2947bec9786633359e0a693ba9d6f5e637ecfdeb`, with
the auth gate on — the daemon answered `401` to an unauthenticated `GET /`, and
both harnesses logged in through the `?token=` bootstrap, so the 303 and the
cookie hand-off are on the path too.

| Check | Engine | Result |
|---|---|---|
| `tests/browser_smoke.mjs` (full workbench walk) | chromium | passed |
| `tests/browser_matrix.mjs` | chromium | 9/9 |
| `tests/browser_matrix.mjs` | firefox | 9/9 |
| `tests/browser_matrix.mjs` | webkit | 9/9 |

`browser_smoke.mjs` needs `OPENAI4S_NOTEBOOK_REPL=1`, the same variable CI sets.
A daemon started without it fails the run on `kernel/interrupt` with `403
notebook REPL is disabled` — an environment precondition, not a product defect,
and worth writing down because the failure reads like one.

### Driven by hand, in the browser, at the same SHA

Each of these is a click or a real request through the running product, not a
unit test standing in for one.

| Path | What was observed |
|---|---|
| ArtifactRef composer chip | Typing a partial `@figure_cell3` drew the chip in its unresolved state; accepting the autocomplete flipped it to resolved with `v-f85486107c9c · sha256:15e83e6a4e08`. Both halves matter — the unresolved state is the whole reason to draw it before the send. |
| Same-name Artifact selection | The `@` menu lists project artifacts keyed by `artifact_id`, each row carrying its short version id, so two files sharing a name are separately pickable. |
| Notebook language selector | All four export forms are real hrefs; `?language=markdown` came back `200 text/markdown; charset=utf-8`, 12,519 bytes, with the structured per-cell headings. |
| Models protocol menu | Five protocols including Gemini; the session model list is provider-qualified, so same-named models do not collapse. |
| Skills readiness | `alphafold2` renders `本机缺少: gpu` — a readiness verdict computed from declared requirements, separate from the enable toggle. |
| Memory scope and edit | Scope selector plus the injection counts (injected / omitted / inherited / overridden); the new pencil edited a row in place and it came back carrying the `edited` pill, without losing its position. |
| Table truncation banner | A 5001×101 TSV renders `共 5,001 行 × 101 列 … 1 行、1 列未显示` and reports the true shape rather than the displayed one. |
| Retrieval-source panel | A version created through a REPL cell calling `host.save_artifact(source=…)` renders all eight allowlisted fields, with `apiKey=` redacted to `<redacted:7314196d6cc3>` and the non-allowlisted field withheld and counted as `另有 1 个字段未展示`. |
| Dual-tab repaint | A rename issued in one tab repainted a second tab over the WebSocket with no reload. |
| Three-item queue, cancel the middle | Three `user_repl` tickets at positions 0/1/2; cancelling the middle over the real WebSocket returned `ok: true, scope: "queued"`, the running ticket kept `cancel_requested: false`, and the third survived and moved up — siblings untouched, FIFO preserved. |

### What this run does not establish

Two of the paths on the acceptance list could not be driven here, and neither
is recorded as verified.

**The composer follow-up queue strip** renders queued *agent messages*. Queuing
one requires a turn to be running, which requires a provider credential this
working copy does not hold and which is not ours to supply. The queue machinery
underneath it is exercised: `browser_smoke.mjs` asserts the Agent queuing behind
a REPL cell, its automatic admission and its terminal state, in Chromium against
this daemon, and `tests/test_queued_followups.py` covers the per-item cancel and
the FIFO order the strip displays.

**The remote compute task centre populated with a real record** requires a BYOC
submission. The route's central promise is verified live — opening it answers
`polled: false`, because the probe is the harvest and a page that refreshed
itself would bill a provider on a schedule nobody chose — but the list is empty
in this data directory. Seeding a row by writing to the store directly would be
evidence about a fixture, not about the product, so it was not done;
`tests/test_compute_task_centre.py` carries the owner isolation, the restart
survival and the `unknown`-is-not-failure rendering.

One defect was found by this run rather than by any test: `POST /uploads`
answered `500` for every session outside the `default` project. It is fixed and
recorded in §17.

## 19. The audit backlog, T0–T5 (2026-08-03)

Recorded here because §18 above was the last entry and it stops at
`2947bec9786633359e0a693ba9d6f5e637ecfdeb`. **Sixty-seven non-merge commits
landed after it and none of them appeared in this file** -- the admission
ledger, the diagnostics-bundle redaction, R-cell truncation, the eight-refusal
permission fix, and everything in T1–T5 below. A progress record whose last
section is two months of work behind does not read as incomplete; it reads as
"nothing has happened since", which is a statement rather than a gap.

Audited at `39bc788aa01d`, the same commit `plan-crosswalk.json` now declares.
This is a *grouped* record, not one row per commit: the per-item detail lives in
the commit messages, and restating sixty-seven of them here would be a second
copy that drifts from the first.

### T0 — clearing the floor

Uncommitted work landed; the Linux-sandbox release gate had no passing hosted
evidence, so requiring it blocked every release rather than a bad one. It was
declared unproven in `release_gates.PLATFORM_CHECKS_UNAVAILABLE` and carried in
the evidence bundle instead of dropped. The later restricted bwrap profile may
change the old runner result, but the raw-network interrupt job does not answer
the full-boundary question.

### T1 — the security boundary an agent can actually reach

Five closures, each on a call chain reachable from a cell: an agent could name
any SSH destination and the daemon dialled it (fixed in three places, not one);
`prov_resolve_path` answered existence questions across every project;
cross-session artifact reads had no capability gate and the inline cap sliced a
buffer that had already been read whole; the Specialist allowlist missed the
prompt surface its own exit criteria named; and two public surfaces still
printed exception text.

### T2 — lifecycle and resource correctness

`host.bash`'s deadline bound the shell and not the process group it left behind;
the kernel manager's stderr was an unbounded `readline`; `cancel` could overwrite
a published `timeout`; materialisation and capture double-registered, putting the
lineage edge on a superseded version; plan resume re-ran every step the agent had
deliberately skipped; and the decision route was a second, unstructured failure
shape.

### T3 — contract completion

A legacy session that matched no profile was silently pinned to whatever was
active; an endpoint's credentials were stored, published by `GET /model-profiles`
and sealed into an immutable revision; a `docs/v03-decisions.md` env override
nothing read; and the two channels that bounded their input correctly and then
described the result wrongly -- an artifact reference cut to fit that reached the
model reading as the whole file, and an MCP connector that answered promptly and
too largely being reported, and evicted, as one that had timed out.

### T4 — evidence and coverage

The implementations were right; the proofs were not. P0-1's exit matrix had no
unauthenticated WebSocket upgrade, a one-route REST "matrix", and a
cookie-across-restart case that asserted token-file stability. The MCP wrong-ID
flood budget had zero call sites outside production. All eight P1-A/P1-B controls
had zero browser coverage. Four of the nine CI gates were steps inside another
job and so could not fail on their own. And the release evidence bundle was
missing build receipts for two of four artifact kinds, compared three of four
interpreters, let a plain `--mode release` stage assets on a local `pytest`
alone, and shipped without the SBOM it built every time.

### T5 — documentation honesty

`plan-crosswalk.json` re-audited: one paragraph had been pasted onto four
`closed` rows, three of which it did not describe; `browser_evidence` was empty
on all 56 rows; and 25 of the 48 closed rows rested on a test file modified after
the audit the document declared. Each closed row now carries a digest of its
evidence and `scripts/reaudit_crosswalk.py` is the only thing that moves it. This
file's own duplicate `## 15` -- with `## 16` sitting between the two, and a `§15`
cross-reference that could mean either -- is fixed, and
`tests/test_progress_document.py` keeps both properties.

### What this section does not claim

It does not upgrade any status above. The five `implemented_unverified` rows
still wait on one real `workflow_dispatch`; the macOS notarization still waits on
a certificate; `platform_checks` receipt rows are still `[]`; and BYOC state is
still absent from the release evidence. Those are named in §12 and remain there.

## 20. v0.3.0 release preparation (2026-09-14)

Recorded against `81279076`, which was `origin/main` when the v0.3.0 release
audit ran. §8 gives the crosswalk distribution at `408098f`, and §19 changes no
status. Neither records that one row was reopened after them, so a reader of
this file would still believe no P0 row is open.

**The crosswalk distribution at `81279076` is 47 `closed`, 5
`implemented_unverified`, 3 `deferred_p2`, and 1 `open`.** It supersedes §8's
figure.

The open row is **R2/P0-03**: integrated P0-2, the unified network boundary for
the bundled research Skills. `e20bd966` (2026-08-21) moved it from `closed`
back to `open` and removed its evidence digest. The imported bioSkills
collection contains raw-network Python, shell, R and recipe-code paths that do
not pass through the Host egress allowlist or SSRF checks, and the gate that
fingerprints those clients detects them without confining them. The reopen
landed after the crosswalk's declared audit (`39bc788aa01d`) and before the
v0.2.0 tag, so v0.2.0 shipped the same behaviour.

**D12 is therefore not met as written.** The owner waived this one row for
v0.3.0 as a declared known limitation (`D12-W1` in
[`v03-decisions.md`](v03-decisions.md)). The row stays `open`. The waiver
changes what may be claimed, not the row's status: the release notes must
disclose the limitation, and nothing may say P0 is closed.

The five `implemented_unverified` rows still wait on one real `workflow_dispatch`
of `release.yml` with `publish=true`. The only dispatch that has succeeded so
far, run 32950628226 for v0.2.0, ran in `pypi_only` mode. That mode publishes
to PyPI but skips staging assets onto the draft and making the release public.
The v0.3.0 publish dispatch will therefore be the first
execution of the `attach` and `finalize` jobs, the stage attestation and the
evidence upload. D12 permits these rows because each one names that run.

Two more decisions for the release are recorded beside the waiver: D11 is
settled as "no DMG in v0.3.0", and the Windows/WSL2 zip ships (D13).

## 21. Next release: report items 01–08 (2026-10-01)

> Plan: `OpenAI4S-next-version-report-20260923-021531-0u0nrl.md` (items 01–08,
> release definition in its §12)
> Branch: `feat/next-version`, merged from three waves of parallel work packages
> onto `origin/main` @ `9f20ef8d`
> Recorded against the commit that adds this section; the gate table at the end
> names the head it was run on.

Each item below states its status in this file's vocabulary, where it is wired
into the real main path, the command that verifies it, what was put back to
prove the tests can fail, and the entry points it deliberately does not cover.
`Completed` carries the same five conditions as the top of this file, plus the
manual end-to-end run named in the row where one applies.

### 01 — Cell raw-network admission under `OPENAI4S_EGRESS=allowlist` (P0)

- **Status:** `Completed`. The R raw-network block under `enforce` has no test
  that can tell a block from an unsandboxed refusal (named below).
- **Wiring:** `egress.cell_admission_refusal` is the one admission rule
  (`enforced`, `self_test_passed`, `network_policy=blocked`). It is called by
  `Kernel.execute` (`kernel/manager.py`) before the execute frame is sent, by
  `BackgroundExecutor.launch` (`kernel/background.py`) before a background
  worker runs, and by the Cell service's posture precheck
  (`server/cell_run.py`). Refusals raised anywhere are recognized by
  `egress.is_boundary_refusal` / `boundary_refusal_decision` (typed exception
  or `.code` on the chain; the two exact bootstrap prefixes only while
  allowlist is on), projected by `CellExecutionService._refuse_egress_boundary`
  for Web Agent and REPL Cells, and by `LocalActionExecutor._egress_boundary_outcome`
  (`agent/runtime.py`) and `agent/loop.py` for the CLI. `doctor._with_allowlist_boundary`
  reports the same rule.
- **Verification:** `uv run pytest tests/test_egress.py tests/test_cell_execution_service.py tests/test_kernel.py tests/test_kernel_sandbox.py tests/test_background_cleanup.py tests/test_agent_runtime.py tests/test_doctor.py -q`;
  `OPENAI4S_KERNEL_SANDBOX=enforce uv run python -m harness.smoke.macos_sandbox`
  reports `allowlist_agent_cell: true` and `degraded_refused: true` on macOS;
  the Linux bubblewrap boundary is CI's `harness.smoke.linux_sandbox` job.
- **Put back:** reverting the W2 recognition change turned 13 tests red
  (a worker crash whose stderr names the code became a refusal again; an `off`
  daemon projected a bootstrap prefix as a refusal; R kept `R kernel unavailable`).
  Reverting the integration fix turned 7 red: a prefix refusal again borrowed
  the previous worker's passing posture, a cancellation wrapping a refusal
  became `egress_boundary_refused`, and a wrapped CLI refusal lost its reason.
- **Not covered:** lifecycle entry points do not project
  `egress_boundary_refused` (`start_kernel`, `set_env` answer 500;
  `restart_kernel` on a live worker reports success and the next Cell is
  refused); recovery replay, the Jupyter bridge and benchmark steps let the
  typed error propagate; `.pth` / `sitecustomize` run before the per-Cell
  gate; a cluster allocation is released on the first refusal; R under
  `enforce` (see Status). All listed in `docs/security.md` and in the upgrade
  notes.

### 02 — `host.judge` redaction in the generic RPC audit, new and historical rows (P0)

- **Status:** `Completed`.
- **Wiring:** new rows: `HostCallRepository.log` runs
  `AUDIT_ARG_PROJECTIONS["judge"]` = `judge_audit_args` before any
  serialization (registered template id or a marker, fixed state/params
  markers); `_result_audit` stores no digest for a judge soft-fail error.
  Historical rows: migration 33, `Store._apply_redact_judge_host_call_args`
  → `redact_stored_judge_args_preview`, by `rowid`, under
  `PRAGMA secure_delete = ON` restored by name.
- **Verification:** `uv run pytest tests/test_metadata_repositories.py tests/test_schema_migrations.py tests/test_judgment_rpc.py -q`
  (a raw sentinel inside and past the 500-character cut never reaches the
  database file, including free pages touched by the rewrite).
- **Put back:** reverting the W2 projection turned 5 tests red; reverting the
  integration fix turned 5 red (a raw row shaped like a projection survived
  verbatim; a failing registry import failed migration 33; the soft-fail digest
  of `unknown template: <id>` was stored).
- **Not covered:** the named `judgment` event carries raw state only when
  `experimental.judgment.audit_raw_state` is on (by design); a replay tape
  records raw arguments (by design); a database already stamped 33 by a
  development build does not re-run the step; bytes of rows deleted before
  the upgrade stay in free pages until `VACUUM`; a kernel-side
  `RuntimeError("unknown template: <id>")` reaches the Cell's own output.

### 03 — no access token in startup, daemon or container logs (P0)

- **Status:** `Completed` for logs, the CLI and the container. The desktop
  relaunch is `Implemented but unverified` on an installed app: the launcher
  block is tested by running it with a stub interpreter, not by a real DMG or
  Linux bundle.
- **Wiring:** `openai4s serve` and the gateway banner print the bare origin and
  point to `openai4s url` (single user) or `/login` (team);
  `cli/main.py::_daemon_credential_hint`; the relaunch block in
  `scripts/build_macos_dmg.sh` / `scripts/build_linux_bundle.sh`
  (`relaunch-sign-in:begin`) asks `openai4s status` before it opens a token URL
  and opens the bare origin otherwise; `scripts/container_smoke.sh::assert_logs_omit_token`
  checks the container logs at first start and after a restart.
- **Verification:** `uv run pytest tests/test_first_run_access.py tests/test_container_deployment.py tests/test_cli_contract.py -q`;
  `bash scripts/container_smoke.sh` (CI); every daemon started for the
  end-to-end runs of this branch had zero occurrences of its token in its log
  and `logs/`.
- **Put back:** each protection added by the integration fix turned its test
  red when reverted: the relaunch gated on `openai4s status`, the http(s)
  check on the URL it opens, the Linux fallback that prints only the bare
  origin, and the container log check that a full pipe cannot pass and whose
  failure output is redacted.
- **Not covered:** the Windows launcher warns that the URL carries no token for
  team mode's `/login`; `openai4s serve` still opens a token URL in the local
  browser unless `OPENAI4S_NO_OPEN` is set or `--no-open` is passed (by
  design).

### 04 — durable receipts for Web background Cells (P1)

- **Status:** `Completed`.
- **Wiring:** migration 34 adds `background_exec_receipts`
  (`storage/background_execs.py`; on `QUERY_DENYLIST`; deleted with the
  session). `BackgroundExecutor.launch` writes the receipt before the worker
  starts and refuses the launch when it cannot; output is flushed at 16 KiB or
  one second, with a timer for a quiet tail; terminal state is first-writer-wins.
  Public completion waits for the terminal receipt write (or an explicit
  `receipt_degraded` failure), so normal shutdown still joins a writer blocked
  on the Store lock rather than discarding its final output.
  `effective_status` derives `outcome_unknown` on read for a row another daemon
  recorded or one this process no longer holds; a same-process row that would
  read unknown is read again by id first, because its owner leaves the live
  set only after its terminal write commits. A cleanup pass (first use of any
  `exec_*` tool in a session runtime, then after a terminal write, at most
  every ten minutes) marks other daemons' unfinished rows, trims each
  owner's output to 128 MiB (per `owner_user_id`, so in team mode one member's
  jobs never clear another's) and drops terminal rows older than seven days;
  a failing pass touches no job. `HostDispatcher._bg` enables
  receipts only for the Web session dispatcher
  (`gateway._configure_background_kernel_factory` sets `durable_background`),
  and `_m_exec_peek` / `_m_exec_list` / `_m_exec_interrupt` fall back to the
  receipt; a receipt-only interrupt names which of three cases it is (another
  daemon, another session runtime in this process, or no handle left). One
  process id, `openai4s/process_instance.py`, is shared with session recovery.
- **Verification:** `uv run pytest tests/test_background_cleanup.py tests/test_gateway_kernel_lifecycle.py tests/test_schema_migrations.py -q`.
  End to end on a real, credential-less daemon: a finished job is read back by
  id after a restart (`source: receipt`, status, output); a running job whose
  daemon was `kill -9`ed reads `outcome_unknown` with its last flushed output,
  and a start marker written by the job shows it was not run again.
- **Put back:** reverting the receipt read rule, the scope predicate, and the
  write-before-spawn order each turned its test red; reverting the integration
  fix turned the quiet-tail and backoff tests red; the W3 follow-up's nine tests
  went red on revert, three of them through targeted mutations because a whole
  revert failed on a missing symbol first. The integration review added five
  tests, each red under a revert or a targeted mutation and green again on
  restore: a job that finished between the list's SELECT and the live check
  reads finished, not `outcome_unknown` with no output; a receipt-only
  interrupt for a job another runtime of this process holds says so; the
  quota trim stops at exactly the excess; a failed launch whose receipt write
  also fails reads unknown; and a failing cleanup neither masks the launch
  error nor marks a finished job `receipt_degraded`.
- **Not covered:** CLI and sub-agent jobs stay in memory (`persistent: false`);
  a worker that outlives a crashed daemon is not reattached; `list_jobs()` and
  idle release still see in-memory jobs only.

### 05 — bounded artifact evidence for sub-agents (P1)

- **Status:** `Completed`. The evidence is a record-consistency check, not an
  authorization boundary, and the browser scenario renders a sanitized fixture
  rather than a live sub-agent run.
- **Wiring:** `agent/delegation.py::_project_artifact_evidence` builds the
  envelope when the child finishes (`checked_at`, at most `EVIDENCE_ITEM_CAP`
  items); the producing Cell is the one `kernel/manager.py` stamps on
  `save_artifact`, `materialise_artifact` and `prov_record`: every spelling of
  the worker's Cell-id key is removed, and the Cell the host is executing when
  it reads the call is written back only when the worker's own claim is
  absent or the same. A disagreeing claim, or a call read with no execute in
  flight, is stamped `unattributed`, which never verifies
  (`host/data.py::provenance_record` reads the stamp). The REST projection is the allowlist
  `storage/delegation.py::project_browser_child` (no `result`/`output`, refs
  through `project_browser_artifact_refs`), used by GET, stop and continue;
  the live event is `workbench_state.delegation_event_projection`; delegate
  step cards drop host paths before truncation. Absolute filenames in evidence
  are projected to `null` both when generated and when existing records are
  read through REST or WebSocket. The panel is
  `frontend/src/features/timeline/island.ts` behind `sanitize.ts`.
- **Verification:** `uv run pytest tests/test_delegation_control.py tests/test_delegation_persistence.py tests/test_delegation_task_status.py tests/test_delegation_step_projection.py tests/test_kernel.py -q`;
  `npm test --prefix frontend`; `node tests/browser_p1_controls.mjs`
  (evidence panel: both verdicts, truncation, one scope note, and an expanded
  list that stays open across a rebuild). By hand: the expanded panel stayed
  open when a real turn's events rebuilt it.
- **Put back:** reverting the projection, the stop route, the continue route,
  the worker injection, the host-side stamp, and the panel's details key each
  turned its test red; a failed Cell that rewrote the worker's Cell id
  recorded the earlier successful Cell until the host stamp was restored. The
  integration review found three ways round that first stamp and one frame
  hazard; each is pinned by a test that a targeted mutation turned red:
  removing only the camelCase key let a snake_case `execution_cell_id` beside
  the stamp name an earlier Cell (the dispatcher keeps the last spelling);
  trusting the in-flight id regardless of the claim gave a failed Cell's late
  thread call the next Cell and its verified evidence; leaving the caller's
  `producing_cell_id` when the worker claims nothing let a Cell that cleared
  the worker global name another Cell; and stamping before the `try` sent no
  `host_response` for a malformed frame.
- **Not covered:** a live sub-agent producing evidence in the browser (needs an
  LLM; the CI browser daemon has none, so the scene's `GET /delegations` is a
  `page.route` fixture); a version with no producing Cell at all
  (`no_cell_receipt`, such as one a native tool wrote) can still verify; a
  thread an earlier Cell started that sends its call while a later Cell is
  running is attributed to the later Cell, because the worker's claim names
  that Cell too and nothing tells the two calls apart; a child that writes a
  host path into its own output text keeps it in the step card.

### 06 — branch from an exact user message in the default workbench (P1)

- **Status:** `Completed`.
- **Wiring:** stored user messages carry `fork_checkpoint_id`;
  `POST /frames/{fid}/branches/fork` with exactly `{from_message_id}`;
  `frontend/src/features/messages/list.ts` (`forkMessageControl`, and
  `syncForkMessageVisibility`, which sets `<html data-fork-from-message>` from
  the session capability) and `execution/branch.ts::forkFromMessage`
  (one in-flight fork per message, session guard, 409 shown as the server's
  sentence).
- **Verification:** `npm test --prefix frontend`; `node tests/browser_p1_controls.mjs`
  (one POST with the exact body, no second POST while it is in flight and
  still one after it settles, the new branch inactive, the control hidden when
  the server reports the capability false; the scene no longer rewrites the
  live `GET /branches` response when it does not). By hand:
  the control was correct after activating the new branch and after a revert.
- **Put back:** reverting the W2 visibility and session changes turned 14 and
  7 tests red; reverting the integration fix turned 2 red (a late fork from
  another session cleared this session's busy announcement; a repainted row
  started a second busy state).
- **Not covered:** forking from an assistant message; a click in the short
  window while `adoptCreatedFrame` switches sessions posts the old message id
  to the new session and gets a 409 (pre-existing).

### 07 — `@` artifact completion from the paginated index (P1)

- **Status:** `Completed`.
- **Wiring:** `GET /projects/{pid}/artifact-index?q=&limit=` (`server/artifact_index_routes.py`)
  over migration 32's browse index; `frontend/src/features/autocomplete/composer.ts`
  (`runFileSearch` with generation guards and an 8 s timeout through
  `requestSignal`, which falls back when `AbortSignal.any` is missing;
  `armAccept` / `acHoldSend` so Enter, Tab and the send button wait for a
  pending page); `send/send.ts` keeps composer focus on the send button.
- **Verification:** `npm test --prefix frontend`; `node tests/browser_p1_controls.mjs`
  (`/artifact-index?q=…&limit=20`, no `/projects/{pid}/artifacts`, at most 8
  rows, the hint inside the popup, `name#version` inserted, and Enter pressed
  after the index request started, in a session with no local candidates and
  no row shown, does not send; no message POST and no call to the project
  artifact array anywhere in the scene). By hand: Enter right after typing,
  and the send button, both held and then completed; the highlight did not
  drift when the page re-ranked.
- **Put back:** reverting the W2 change turned 11 tests red; reverting the
  integration fix turned 6 red, and a targeted mutation covered the typing
  disarm. The first browser version of the Enter scene passed with the
  pending-page guard removed (local rows answered first); with `acPending()`
  forced false the rewritten scene fails.
- **Not covered:** clicking send while the popup is open with no request in
  flight sends the uncompleted `@name` (pre-existing; a product decision); the
  editor's completion is unchanged.

### 08 — Auto Mode status specification (P2)

- **Status:** `Completed` as a specification. No control ships, as the plan
  says.
- **Wiring:** none by design. `docs/auto-mode.md`, "Workbench status surface
  (specification — not shipped)", and a pointer on the two auto-mode rows of
  `docs/webapp-api.md`.
- **Verification:** every enumeration, error code and copy key the
  specification names was matched against `server/auto_mode.py`,
  `config.py` and the frontend (28 identifiers, all present;
  `explicit` is false only for `built_in_defaults`, as the code says).
- **Put back:** not applicable; there is no behaviour to break.
- **Not covered:** the editor, the audit entry and their tests are for the
  version that builds the surface.

### Release documentation (report §12)

`docs/upgrading.md` / `docs/upgrading_zh.md` open with "Upgrading to the next
release (schema 32 → 34)": stop the daemon and copy the data directory, what
migrations 33 and 34 change, why the migration's own `.v32.bak` is not a
rollback copy, downgrade unsupported, and every behaviour change above.
Integration read both halves sentence by sentence against the code,
`docs/security.md` and `docs/webapp-api.md`, and corrected what the W3 fixes
had moved or the first draft had wrong: a 0.2.x database goes to 34 in one
open, which builds can still write a raw `judge` row, the shape of the
state-only marker, how a template id stops counting as projected, the
container `VACUUM`, the bootstrap prefixes, `--no-open`, the desktop sign-in
URL, the cleanup pass, the three receipt-only interrupt sentences, absent
rather than `null` delegation keys, and the agreement rule for the producing
Cell. `tests/test_release_docs.py` reads `SCHEMA_VERSION` from the code and
pins five sentences in each half of the new section; deleting each of the ten
once turned the test red. It also requires both halves to quote the three
interrupt reasons, `unattributed` and the state-only marker exactly as the
code's literals spell them (rewording one in the code or in a half turned it
red). The 0.2.x checks now read only their own section: before that, deleting
`openai4s url` from the 0.2.x section left them green because the new section
also says it.

### §21 gates at the PR head

Run on this machine (macOS, Python 3.13 venv with the `science` extra, Node 22)
against the commit that adds this section, with the developer's real data
directory checked before and after (unchanged). The commit that fills in this
table also corrects the `--no-open` sentence in 03; it changes no code, and the
documentation checks were run again on it.

| Gate | Command | Result |
| --- | --- | --- |
| Offline suite | `uv run pytest -n auto --maxprocesses=4 --dist loadfile` | 10953 passed, 34 skipped (8 min 33 s) |
| Format, lint, strict types | `uv run pre-commit run --all-files` · `uv run mypy` | every hook passed; mypy: no issues in 25 source files |
| Directory READMEs | `uv run python scripts/check_directory_readmes.py` | 171 maintained directories, complete bilingual coverage |
| Scenario contracts | `uv run python3 -m harness.cli run --tier pr --offline` | 38 of 38 passed (26 contract-only, 12 production-backed) |
| Response shapes and route contracts | `scripts/capture_response_schemas.py --check` · `scripts/capture_response_contract.py --check` | no breaking change to the frozen shapes; 215 of 215 routes have a contract. The shape check also lists two differences that come from this machine, not this branch (`PUT /models/default [error]` newly covered, `GET /compute/remote` additive); they were not recaptured |
| Source secret scan | `uv run python scripts/source_secret_scan.py` | passed (4080 files) |
| Plan crosswalk | `uv run python scripts/reaudit_crosswalk.py --check` | up to date, 47 closed rows |
| Workbench | `npm test --prefix frontend` · `npm run build --prefix frontend` · no diff under `openai4s/server/webui/dist` | Vitest 1343 passed in 135 files; build passed; no diff |
| macOS sandbox boundary | `OPENAI4S_KERNEL_SANDBOX=enforce uv run python -m harness.smoke.macos_sandbox` | seatbelt `enforced`, self-test passed; `network_blocked`, `outside_write_blocked`, `subprocess_secret_absent`, `allowlist_agent_cell` and `degraded_refused` all true |
| Browser | `node tests/browser_smoke.mjs` · `node tests/browser_p1_controls.mjs` (three runs) on a fresh credential-less daemon | smoke passed; P1 controls passed 3 of 3 (15, 16 and 15 s); the access token appeared 0 times in the daemon log and `logs/` |

Not run here: the container smoke, both Linux bubblewrap smokes, the
Firefox/WebKit browser matrix, the admission-fault and sandbox-preview browser
jobs, the Skill installer checks and the single-cell stack job. They are CI
jobs on this pull request.

### What §21 does not claim

- No release version number, and no `__version__` change.
- No Linux bubblewrap or container result from this machine: those are CI jobs.
- No live LLM turn, and no live sub-agent: every end-to-end run used a
  credential-less daemon.
- R raw-network blocking under `enforce` is not demonstrated by a test (01).

## 22. Next release: report items 01–07 (2026-11-22)

> Plan: the owner's "OpenAI4S 下一版本改进报告" (items 01–07, release definition
> in its §12), with the owner's design decisions of 2026-11-22
> Branch: `feat/next-version-1-1`, five parallel lanes cherry-picked onto
> `origin/main` @ `53e161b0`, then merged with `main` through #274
> (`d19338fd`). `main` had taken migration 44 (`execution_log_inlined_script`),
> so the receipt table is migration 45
> Recorded against the commit that adds this section; the gate table at the end
> names the head it was run on.

Same layout as §21: status, where it is wired into the real main path, the
command that verifies it, what was put back to prove the tests can fail, and
what it deliberately does not cover.

### 01 — Submission receipts for plain messages (P0)

- **Status:** `Completed`, with two stated deviations (below).
- **Wiring:** `POST /frames/{fid}/message` takes an optional `client_request_id`
  (exactly 32 lowercase hex; 400 with `annotation_ids`, with `wait` not false,
  or malformed; 404 on a sub-frame). `SessionRunner.claim_message_receipt`
  claims `(session root, initiator, id)` in `message_admissions` (migration 45,
  `openai4s/storage/message_admissions.py`) before `submit_message` freezes a
  model, takes a ticket or resolves an `@` file. The digest is the canonical
  SHA-256 of the normalized client input; same key and digest → the original
  receipt (202 accepted/pending, 200 refused/indeterminate), different digest →
  409 `client_request_id_conflict`. Correlation rides the existing `on_admitted`
  hook, so it is durable before `Thread.start`; every synchronous refusal is
  recorded with its code. `GET /frames/{fid}/message-admissions/{id}` reads it;
  `effective_state` resolves a `pending` row from this daemon's in-process
  record, else its `daemon_instance` (`PROCESS_INSTANCE_ID`). The table is in
  `QUERY_DENYLIST` and in the session-deletion cascade. The composer
  (`features/send/send.ts`, `admission.ts`) mints the id with the CSPRNG,
  stores it before the POST, and after no answer or a 5xx asks the receipt:
  accepted → reattach only when `execution-queue` names the same
  `execution_id`, else history; refused → the draft comes back; pending,
  indeterminate, 404, 503, offline → 「提交待确认」 with 「重新查询」.
- **Verification:** `uv run pytest tests/test_followup_admission.py tests/test_unstarted_worker_admission.py tests/test_schema_migrations.py -q`;
  `npm test --prefix frontend -- src/features/send`; `node tests/browser_admission_fault.mjs`
  (lost 202 + offline receipt then reload: no resend, one user row; a proxy 502
  with a 404 receipt stays pending and Check again re-asks).
- **Put back:** the claim never deduplicating, skipping correlation, dropping
  the local started record, skipping refusal recording, ignoring the initiator
  on read, reading a previous daemon's rows as pending, disabling the composer's
  receipt branch and not persisting the id before the POST each turned the
  targeted tests red.
- **Deviations:** a previous daemon's `pending` row with no correlated ticket
  reads `refused` (`daemon_restarted_before_admission`) rather than
  `indeterminate`, because correlation is committed before the worker starts;
  with a ticket it reads `indeterminate`. "Durable execution evidence" is the
  receipt's own committed state: failure metadata carries only a
  client-choosable request id, and the coordinator keeps no history of finished
  tickets.
- **Not covered:** annotation sends, synchronous `wait:true` calls, plan
  approval, the Notebook and the CLI keep their own entry points. An actual
  branch activation between send and replay is covered by construction (the
  receipt stores its branch), not by a test.

### 02 — History previews and Cell→Markdown read the recorded version (P0)

- **Status:** `Completed`.
- **Wiring:** `renderMessageRefChips` (`features/messages/list.ts`) and the step
  cards' `openArt` (`features/send/step.ts`) open the recorded
  `artifact_id`/`version_id` through `applyArtifactDeepLink`, without first
  finding the file in the session's list; a ref with no version shows
  「历史版本未记录」 and opens nothing; a late answer for an earlier click is
  dropped. `ArtifactManager.promote_cell` embeds only the figure version the
  Cell's `output_artifacts` binds (exactly one row; the version belongs to that
  Artifact; the Artifact belongs to the promoting session), read with
  `ArtifactRestoreService.verified_snapshot_bytes(max_bytes=…)` under an 8 MiB
  per-image and 8 MiB per-document budget; every refusal leaves a pointer line
  and the rest of the document is written.
- **Verification:** `uv run pytest tests/test_artifact_manager.py tests/test_gateway_session_domain_routes.py -q`;
  `npm test --prefix frontend -- src/features/messages src/features/send/step.test.ts`;
  `node tests/browser_artifact_preview.mjs` (chip opens V1 while Files opens
  the head; the step card draws the 1-pixel V1, not the 2-pixel head).
- **Put back:** the old promote code failed all eight promote tests; removing
  the budget, the session check, the single-row check or the read cap each
  failed its test; the old `list.ts`/`step.ts` failed 14 Vitest cases.
- **Not covered:** figures inline in assistant replies follow the completion
  links, which point at the head while trusted delivery is off. The Markdown
  refusal reasons are English, like the document's headings.

### 03 — Upgrade readback from the previous stable Linux bundle (P0)

- **Status:** `Completed` for Linux x86_64; see the real run in the gate table.
- **Wiring:** `scripts/installed_runtime_smoke.py --baseline-bundle/--baseline-sha256`
  runs `UpgradeScenario` after the fresh-install scenario: the old bundle's
  digest is checked before unpacking; each bundle unpacks into its own
  directory; the old bundle writes a project, a session, three Cells and two
  CSV versions and stops; the whole data directory is copied; the candidate
  migrates the same path and must read every id, Cell and CSV byte back, again
  after a restart; the copy is restored and the old bundle must read it.
  `preflight_schema` runs inside each bundle's own interpreter.
  `scripts/release_receipts.py` keeps and verifies `upgrade_readback`; it is
  required for any release after 1.0.1 and the old bundle must match the pin
  in `.github/workflows/release.yml` (`OPENAI4S_UPGRADE_BASELINE_*`).
  `release_pipeline.py` seals it into the evidence.
- **Verification:** `uv run pytest tests/test_installed_runtime_smoke.py tests/test_release_rehearsal.py tests/test_release_pipeline.py tests/test_release_gate_manifest.py tests/test_release_docs.py -q`.
- **Put back:** removing the version requirement, the pin comparison, the
  lost-version check, the candidate digest binding, the old-bundle digest
  check, the restored-schema check, the kept-copy manifest check, the restart
  re-read or the Cell-record comparison each turned a test red.
- **Not covered:** macOS and Windows packages, PyPI, the container image, and
  data written by releases older than 1.0.1. The nightly `linux-bundle-smoke`
  does not run the upgrade.

### 04 — The first-run wizard resumes after a reload (P1)

- **Status:** `Completed`.
- **Wiring:** `OnboardingService.web_status` adds `completed_explicitly`
  (`complete` keeps its upgrade-compatible meaning). `WizardHost` writes
  `{step:"test", profile_id}` to sessionStorage after a profile save answers
  and before activation; `resolveResume` (`features/onboarding/machine.ts`)
  returns to Test when that profile is the active one, offers it when it is
  visible but inactive, and otherwise clears the marker. Skip, Finish and
  sign-out clear it. Probe, activation, environment setup and project creation
  stay behind clicks.
- **Verification:** `uv run pytest tests/test_web_onboarding.py -q`;
  `npm test --prefix frontend -- src/features/onboarding src/features/chrome/team.test.ts`.
- **Put back:** the marker write, the resume dispatch, the boot mount, the
  sign-out clear, the skip/finish clear and the backend flag each turned tests red.
- **Not covered:** a resume in another tab (sessionStorage is per tab, by design).

### 05 — A model failure names its cause and opens model settings (P1)

- **Status:** `Deviated` in placement only: the five codes live in
  `llm_error_kind` (the public failure layer), not in `llm_failure_code`,
  whose vocabulary also feeds retry records and the recovery ledger and is
  pinned by `test_the_retry_vocabulary_did_not_grow`.
- **Wiring:** `llm_authentication_failed` (401), `llm_access_denied` (403),
  `llm_model_unavailable` (404 with a code in `_MODEL_UNAVAILABLE_CODES`),
  `llm_request_target_not_found` (other 404) and `llm_endpoint_unreachable`
  (`TransportError.endpoint_unreachable`, set by `_url_error` only for a refused
  connection or a DNS failure before a request byte was written). They reach
  the turn through `_friendly_error` → `llm_setup_message` and `failure_meta`
  unchanged; `failureMeta` (`features/messages/failure.ts`) offers
  「打开模型设置」 for each, live and on reopen. The Models-tab probe
  (`model_profiles._probe_detail`) words a 404 and a pre-send refusal the same way.
- **Verification:** `uv run pytest tests/test_llm_transport_typed.py tests/test_public_exception_projector.py tests/test_model_profile_probe_reachable.py -q`;
  `npm test --prefix frontend -- src/features/messages src/components/customize/ModelsTab.test.tsx`.
- **Put back:** the classifier change, `needsModelSettings`, the `_give_up`
  copy of the fact and the exclusion of connect timeouts each turned tests red.
- **Not covered:** `llm_auth_rejected` and `llm_model_not_found` remain for the
  same provider codes on another status; stored 1.0.1 failures keep their codes.

### 06 — The Compute tab keeps the last confirmed jobs when a read fails (P1)

- **Status:** `Completed`.
- **Wiring:** `ComputeTab.loadJobs` keeps four presentations (loading,
  confirmed, stale with 「上次确认 HH:MM:SS」 and Retry, unavailable). "No jobs"
  needs a 2xx whose `jobs` is an array of rows with a string `id` and `status`.
  A failure while the last confirmed list had a running or queued job re-reads
  after 2 s, then 4 s; the third consecutive failure leaves it to Retry. Cancel
  is offered only on a confirmed read. Only GETs are repeated.
- **Verification:** `npm test --prefix frontend -- src/components/customize/ComputeTab.test.tsx`.
- **Put back:** 11 of the 12 new tests fail against the original component;
  seven targeted mutations (coalescing, a third backoff step, wrong delays, no
  reset, Cancel on stale rows, no shape check, backoff without a running job)
  were each caught.
- **Not covered:** the cached list is component state, so leaving the tab
  during an outage shows "unavailable" on return.

### 07 — Lineage samples for a reused Artifact version (P2, preparation)

- **Status:** `Not started` for the logic, by design; the samples are in.
- **Evidence:** `tests/test_notebook_lineage.py` (NV-07 section) reproduces,
  through the real capture path, three wrong edges as `xfail(strict=True)`:
  a trusted same-bytes rewrite links B to V1 and gives V2 a new edge; after a
  restore, B links to a version never on disk; after a checkpoint revert, B
  links to V2 although V1's bytes were read. A fourth pins that
  `register_file` does not hand the reuse fact to capture. Different-content
  overwrite, same-Cell merge and untrusted capture are correct today and pass.
  The acceptance design is the comment block at the top of that section.

### Gate results

Run on `d94dca2d`, after the merge with `main` through #274, on macOS (Apple
Silicon) with credential-less scratch daemons; the developer's real data
directory was not used. The directory-README gate failed there on two rows the
merge had misplaced; `1072c249` fixed them and the gate was run again on it. The
commit that updates this table changes only this file. Before the merge the same
gates were green on `071b54a1` (13523 tests, schema 43 → 44).

| Gate | Command | Result |
| --- | --- | --- |
| Offline suite | `uv run python scripts/capture_response_schemas.py --check` (the suite under `-n auto --maxprocesses=4 --dist loadfile`) | 14098 passed, 42 skipped, 4 xfailed (the NV-07 samples) in 7 min 19 s |
| Format, lint, strict types | `uv run pre-commit run --all-files` · `uv run mypy` | exit 0; mypy: no issues in 50 source files |
| Directory READMEs | `uv run python scripts/check_directory_readmes.py` | 207 maintained directories, complete bilingual coverage (on `1072c249`) |
| Scenario contracts | `uv run python3 -m harness.cli run --tier pr --offline` | 38 of 38 passed (26 contract-only, 12 production-backed) |
| Response shapes and route contracts | `scripts/capture_response_schemas.py --check` · `scripts/capture_response_contract.py --check` | no breaking change to the frozen shapes (1395 route/status shapes, 250/250 routes exercised); 250 of 250 routes have a contract |
| Source secret scan | `python3 scripts/source_secret_scan.py` | passed (4652 files) |
| Plan crosswalk | `uv run python scripts/reaudit_crosswalk.py --check` | up to date, 47 closed rows |
| Workbench | `npm test --prefix frontend` · `npm run typecheck` · `npm run extract-i18n:check` · `npm run build --prefix frontend` | Vitest 2788 passed in 197 files; typecheck passed; i18n 1213/1213; build passed with no diff under `openai4s/server/webui/dist` |
| Packaging | `uv build` · `scripts/verify_release_artifacts.py` | wheel and sdist verified |
| Browser (Chromium) | `browser_smoke`, `browser_admission_fault`, `browser_p1_controls`, `browser_stage1_trusted_delivery`, `browser_sandbox_preview`, `browser_auto_mode_status`, `browser_artifact_preview`, `browser_matrix --browser=chromium`, `browser_stage0_acceptance` (self-test and acceptance), `browser_team_mode` | all passed; matrix 14/14; the access token appeared 0 times in the daemon log |
| Upgrade readback (03) | `installed_runtime_smoke.py --bundle <candidate> --baseline-bundle OpenAI4S-1.0.1-linux-x86_64.tar.gz --baseline-sha256 026c753d…4503b` in a `linux/amd64` container (`--network none`), candidate cross-built from `d94dca2d` | fresh install passed (15.4 s); upgrade passed all 14 checks (7.5 s): schema 43 → 45, three Cells and both CSV versions byte-exact before and after a restart, the restored copy read by 1.0.1 |
| Rollback refusal | the 1.0.1 bundle's `Store()` on a database the candidate created | `FutureSchemaError` (`future_schema`), database bytes unchanged |

Not run here: the container smoke, both Linux bubblewrap smokes, the
Firefox/WebKit browser matrix, the Skill installer checks, the single-cell
stack job and a `release.yml` dry run. The first five are CI jobs on this pull
request; the dry run needs the owner's go-ahead.

### What §22 does not claim

- No release version number: `pyproject.toml` still says 1.0.1, so the
  candidate bundle in the upgrade run is named 1.0.1 too.
- The upgrade run used a bundle cross-built on macOS and executed under
  emulation; the release job builds and runs it on a Linux x86_64 runner.
- No live LLM turn: every end-to-end run used a credential-less daemon or a
  mock provider.

## 23. Next release: report items P0-1 – P2-1 (2026-11-28)

> Plan: the owner's "OpenAI4S 下一版本改进报告" (baseline 1.0.2, schema 45;
> items P0-1, P0-2, P0-3, P1-1, P1-2, P1-3, P1-4, P2-1; release definition in
> its §12)
> Branch: `feat/next-version-after-1.0.2`, seven parallel lanes branched from
> `main` @ `9bfefac5` and merged with `--no-ff` (F, G, A, D, B, C, E; no textual
> conflict), then one dist rebuild, one contract and one schema regeneration and
> a crosswalk re-record by the integrator. An adversarial review followed, and
> its fixes were merged the same way in two rounds (see "Review and fix
> rounds"). Migration 46 (`repl_admissions`) is the only schema change.
> Recorded against the commit that adds this section; the gate table at the end
> names the head it was run on.

Same layout as §22. The owner was not interviewed this time: where the report
is explicit it was followed, and where it is silent or contradicted by the code
the read-only verification pass's recommendation was taken. Every such decision
is listed in "Decisions taken without the owner" below, for veto.

### P0-1 — Import and view keeps the session open at the click (P0)

- **Status:** `Completed`.
- **Wiring:** `importProjectFile` (`frontend/src/features/sessions/project-files.ts`)
  freezes, before its first `await`, the upload target from the one shared
  helper `uploadTarget()` (`features/chrome/upload.ts`, also used by
  `uploadFiles`), the navigation generation and the dialog identity. It refuses
  at the click when another project is open (「请先打开该项目」 / open that project
  first) and on Home (no read, no session, no upload). Every `await` (raw GET,
  body read, first-session creation, upload, artifact list) is followed by an
  identity check; leaving aborts the raw read through an `AbortController`; the
  last check and `uploadFiles` run in one synchronous stretch. A project with no
  session keeps first-session creation, joined through the shared
  `UploadCreation` and adopted only once that session opened. The viewer opens by
  the `artifact_id` `/uploads` returned (new optional `UploadResult.artifactId`),
  never by file name, and only from a list stamped for this session. The
  dialog's identity requires its own pane to be attached to the shared modal,
  so another view that reuses the modal (a viewer's Fullscreen, the structure
  editor, the context view) is never taken for the import dialog. A first
  session's viewer is checked against the navigation generation taken when that
  session's opening settled, and each Import and view button keeps one status
  line, rewritten on each refusal.
- **Verification:** `npm test --prefix frontend -- src/features/sessions/project-files.test.ts src/features/chrome/upload.test.ts`;
  `node tests/browser_project_folders.mjs` (raw GET held with `page.route`, Back
  under the open dialog: the read is aborted, zero `POST /uploads`, no
  attachment anywhere; the hand-over scene stores the file in the import's
  session only; an empty project's first session is created once and adopted;
  Escape and then the dock viewer's Fullscreen during a held read send no
  `POST /uploads` and leave Fullscreen open).
- **Put back:** the base importer failed 16 of the 19 new or updated cases; ten
  targeted mutations (no abort effect, no check after the body, no await of the
  creation, no workspace check, freezing `project.value`, no list-stamp check,
  a filename lookup, a stop resolved as success, a dropped stop code, an empty
  reason) each failed their case. With a dist built from the base importer the
  browser scene fails at "nothing is sent to any session". From the review:
  removing the pane check, reading the generation after the upload, or creating
  the status line per click each turned their Vitest case red, and the first
  two also the browser scene.
- **Deviations:** `tests/browser_project_folders.mjs` was already red on `main`
  (it waited for a `<pre>` preview that ART-3 replaced by a sheet); only that
  assertion was repaired. It is a local scene, not a CI job.
- **Not covered:** two imports clicked at once in one dialog, and an import
  racing `openProject`'s own first-session creation (the second asks to try
  again).

### P0-2 — Submission receipts for manual Notebook Cells (P0)

- **Status:** `Completed`.
- **Wiring:** migration 46 adds `repl_admissions`
  (`openai4s/storage/repl_admissions.py`, reusing `message_admissions`' state
  machine: `pending`/`accepted`/`refused`/`indeterminate`, `effective_state`,
  `daemon_instance`, `NOT_STARTED_CODE`); it is in `QUERY_DENYLIST` and in the
  session and project deletion cascades. `POST /frames/{fid}/kernel/execute`
  takes an optional `client_request_id` (32 lowercase hex; 400 with
  `execution_id` or a `wait` that is not false); the server mints the execution
  id. `ReplReceiptService` (`openai4s/server/repl_receipts.py`) claims
  `(session root, initiator, id)` with the digest of the normalized
  `(language, code)` after validation, the REPL switch and the control check;
  same key and digest return the original receipt even after a branch switch, a
  different digest is 409. The claim freezes branch and language, the job is
  queued with the expected branch and correlated before `Thread.start`; a branch
  switch before queueing or while queued refuses it with `branch_changed`. When
  the Cell's attempt exists, `_allocate_cell_attempt` links
  `producing_cell_id`, which is the durable evidence that it started. The link
  requires the receipt's own ticket (this daemon instance and the ticket's job
  id), so a legacy request that reuses a receipted execution id, before or
  after a restart, cannot write it.
  `GET /frames/{fid}/kernel/admissions/{id}` answers only the initiator who can
  still control the session, with one uniform 404 otherwise, and still answers
  with the REPL switch off. A request without the field gets the 1.0.2 call and
  202 unchanged. The Notebook (`features/notebook/kernel.ts`, `receipt.ts`,
  `features/receipts/receipts.ts`) stores the key before the POST, never
  resends, shows 「提交待确认」 with 「重新查询」 after a lost answer, keeps Run locked
  through three 3 s re-asks and a 60 s grace, keeps the draft on a refusal or an
  unknown outcome, restores an accepted Cell by its exact id after a reload, and
  offers Interrupt only for a confirmed target. A pending identity is checked
  again once the session's subscription is in place (the replay's end, the end
  of every open), so a Cell restored from its receipt never keeps Run locked
  until a reload. The guard keeps its mint time in memory where storage refuses
  it. A reopened page that reads a pending receipt shows the notice and holds
  the REPL, and an indeterminate receipt is said once and its key forgotten. A
  Cell found accepted later (by a re-ask, 「重新查询」 or a reopen) releases the
  REPL draft and the composer's code block only if they still hold exactly the
  text that ran.
- **Verification:** `uv run pytest tests/test_gateway_kernel_routes.py tests/test_unstarted_worker_admission.py tests/test_schema_migrations.py -q`;
  `npm test --prefix frontend -- src/features/notebook src/features/receipts src/features/timeline`;
  `node tests/browser_repl_admission_fault.mjs` (the 202 is dropped after the
  server received it, the page reloads, the receipt finds the same Python
  execution, one POST in total and a counter file proves one side effect; 503,
  offline and unknown receipts stay pending; 「重新查询」 is clicked only after the
  page's own re-asks are spent). The browser scene runs in the existing
  chromium browser step of `ci.yml`.
- **Put back:** 6 storage, 13 route/gateway and 14 frontend reverts (no
  denylist entry, no cascade, a replay that submits again, no digest conflict,
  no queue-time or admission-time branch check, no Cell link, no control check on
  the GET, correlation after `Thread.start`, the GET gated by the REPL switch, a
  403 instead of the uniform 404, an extra legacy kwarg; the key stored after the
  POST, every error read as a refusal, no grace release, no re-asks, Interrupt
  ungated, …) each turned their test red, and two browser-dist reverts made the
  fault scene time out. From the review: the ticket-bound link, each frontend
  fix and the late-accept registration each turned their test red when put
  back, and the browser test's 「重新查询」 check now fails when the button does
  nothing.
- **Deviations:** two extra 400 codes, `client_request_id_with_execution_id`
  and `invalid_code`; the refused receipt keeps the frozen `branch_id` and
  `language` so a `branch_changed` refusal is readable.
- **Not covered:** the Cell link is best-effort; if its write fails, a restarted
  daemon reads a started Cell as `indeterminate` (argued, not fault-injected).
  Legacy (non-receipt) REPL requests still get no admission-time branch check.
  Receipt keys of deleted sessions stay in the browser's storage; nothing asks
  about them.

### P0-3 — Notebook reads link only to the version they read (P0)

- **Status:** `Completed`.
- **Wiring:** `register_file` hands each capture's kind to
  `CaptureResult.artifacts` and on to `bind_cell_lineage`; outputs are
  `version_created` and `same_cell_merge` only, and no edge is written onto a
  version the Cell merely reused (`head_checksum_reused`). The gateway passes the
  Cell-start snapshot that `_bind_notebook_lineage` used to discard;
  `verified_file_digest` (`openai4s/server/notebook_lineage.py`) hashes a read
  path with `O_NOFOLLOW|O_NONBLOCK`, `S_ISREG` and a re-`fstat`, within 8 MiB
  per file and 32 MiB per Cell, and a read links only to a version of the same
  Artifact in the same session scope whose checksum equals both the Cell-start
  and the bind-time bytes. Anything else — write-then-read, a rewrite, a
  symlink alias, a file changed while hashed, over budget — stays an observed
  but unlinked read. `HostDataService.provenance_resolve_path` byte-verifies a
  live path before object-level provenance tags it, so a read after a revert no
  longer produces an edge to the head. It compares a snapshot path by file
  rather than by spelling, so a symlinked data directory keeps large snapshot
  reads exact, and it keeps a verified live digest per session in a bounded
  memo (256 entries) keyed by device, inode, size, mtime and ctime, bypassed
  where ctime is not authoritative and for a file changed in the last 2 s; 200
  opens of an unchanged 7 MiB file went from 1.00 s to 0.31 s. `evidence_snapshot`
  no longer falls back from a file name to the current head. The lineage
  route's Cell interactions, the `.ipynb` Cell metadata (Python and R) and the
  Review card list `read_versions` (bound) apart from `unlinked_reads`.
- **Verification:** `uv run pytest tests/test_notebook_lineage.py tests/test_host_data_service.py tests/test_evidence_snapshot.py tests/test_notebook_export.py tests/test_execution_view_service.py -q`;
  `npm test --prefix frontend -- src/features/execution`. The four NV-07 strict
  xfails of §22 now pass and their markers are gone.
- **Put back:** dropping the capture-kind pass-through, the reuse filter, the
  Cell-start comparison, the byte check, the alias check, the budgets, the
  post-hash re-check, the resolved-spelling fallback, the `before` hand-off, the
  provenance byte check and restoring the filename fallback each turned their
  tests red. From the review: removing the reused-head rule or the head-first
  rule, comparing snapshot paths by spelling, and a memo key without ctime each
  turned a test red; before the review the first two left the suite green.
- **Deviations:** after a revert, object-level provenance returns no tag rather
  than searching the Artifact's versions by checksum (stricter: unlinked, not
  V1). A Python read through a symlink stays unlinked; R reports resolved names
  at read time, so an R read through a link binds when its target verifies.
- **Not covered:** historical false edges are not backfilled (a non-goal);
  `readLines(<name>)` in R is not observed by the R tracer; a bare
  `open(p,'w').write(tagged)` reports no object lineage until close; the
  overlay/WSL digest path ran only with `OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT=1`
  forced on macOS. After an Artifact rename, a bound read is also listed as
  unlinked: telling the two apart needs the read path on each edge, which is a
  schema change (review finding C-5; the lineage route row says so).

### P1-1 — Home reads running sessions on their own (P1)

- **Status:** `Completed`.
- **Wiring:** `GET /frames?running=1` (strictly parsed: `1`/`true`/`yes`
  running, `0`/`false`/absent history, anything else, an empty or bare flag
  and a flag given twice included, 400 `invalid_running`) takes one
  `SessionRunner.running_frames()` snapshot and passes the ids as `frame_ids` to
  `Store.browse_frames` → `FrameRepository.browse_frames`, chunked by 400 and
  merged in `(created_at DESC, frame_id DESC)` order, with project, team
  visibility, root-only and cursor rules in the same SQL and a primary-key
  planner hint; an empty snapshot answers an empty page with no read. Home
  (`features/sessions/dashboard.ts`) reads the running list (up to four pages,
  "N+" past that) and the history independently, polls the running list and
  re-reads history only when the running set changed (the first successful
  read counts as a change), trusts the running list over a history row's flag,
  keeps the last confirmed list with a stale notice and Retry on failure or a
  10 s deadline, skips ticks while a read is in flight, drops late or
  superseded replies, and badges a running card that waits for approval, with
  a static warning badge, when no attention card covers it.
- **Verification:** `uv run pytest tests/test_frame_pagination.py tests/test_session_sidebar_scope.py tests/test_team_session_ownership.py -q`;
  `npm test --prefix frontend -- src/features/sessions/dashboard.sessions.test.ts src/features/sessions/dashboard.projects.test.ts`.
- **Put back:** an empty planner hint failed the EXPLAIN cases; one IN list, no
  merge sort, no visibility in the candidate branch, ignoring or leniently
  parsing the flag, `has_more` from the candidate count and no empty fast path
  each failed their route tests; 13 dashboard mutations each failed their case.
  From the review: not counting the first read as a change, and a test that
  repainted the badges itself, are now caught by the poll and Retry cases.
- **Not covered:** `AttentionService` still scans the newest 200 sessions, so an
  older session waiting for approval gets only the running card's badge; Recent
  is still "the 10 most recently updated among the 50 newest-created". A
  session whose only activity is a running manual Cell stays hidden from both
  pages until its first Cell is recorded: that is the existing empty-session
  rule, which the report keeps (review findings D-2 and X-2; the API row says
  so).

### P1-2 — Completion links pin the turn's exact version (P1)

- **Status:** `Completed`.
- **Wiring:** default-posture completion messages link each produced Artifact to
  `artifact_version_url` of the turn's version when its snapshot was saved
  (presence and size by `stat`); otherwise the line says the snapshot is
  unavailable (本轮快照不可用 / this turn's snapshot is unavailable) and links the
  current file separately; rows with no snapshot state keep the head link. The
  `versions/` branch of `_serve_artifact` is one strict reader in every posture:
  exact version rows only, the team guard before any snapshot I/O, small
  snapshots read under an explicit bound, larger ones copied while hashed into an
  unnamed private staging file under the data directory and streamed from that
  handle; a missing or corrupt snapshot is 404 `artifact_version_unavailable`,
  never the live file, and a failure to stage the read (disk full, no file
  handles) is 503 `artifact_read_staging_failed`, which the workbench offers to
  retry. `_stream_file` is bounded by `Content-Length` and closes the
  connection instead of splicing a JSON error into a half-sent body.
  `GET /artifacts/{aid}/versions` gains `snapshot_available`. Snapshot file
  names are bounded in every writer (the version id, a digest of the full name
  and a UTF-8-safe tail), so a deeply nested output keeps its snapshot, and a
  failed snapshot write is a diagnostic instead of a silent pass.
  A private-scratch delegation child's output gets the same immutable
  snapshot, taken from the audited bytes and named under the configured data
  directory, so its line opens the exact version and an Artifact delete removes
  it. The workbench opens an exact completion link pinned in the
  Viewer, and the editor, version history, pinned tabs and Notebook outputs say
  快照不可用 instead of breaking. Trusted delivery is unchanged and the default
  posture writes no `completion_deliveries` row.
- **Verification:** `uv run pytest tests/test_completion_delivery.py tests/test_server_completions.py tests/test_gateway.py tests/test_team_isolation_hardening.py -q`;
  `npm test --prefix frontend -- src/features/artifacts src/islands/viewer.test.ts src/features/notebook`;
  `node tests/browser_stage1_trusted_delivery.mjs`; `node tests/browser_artifact_preview.mjs`
  (an exact completion link opens its own version while Files opens the head; a
  version whose snapshot is gone says so and never shows the live bytes).
- **Put back:** the base posture-gated reader failed six tests; the unbounded
  `_stream_file`, no early size refusal, no `O_NONBLOCK`, no staging-directory
  `lstat`, no release of the staged copy, unannotated rows, a head-linking
  unavailable line and the frontend reverts each failed theirs; the three new
  browser cases fail against the base dist. From the review: a staging failure
  reported as 404, and unbounded snapshot names, each failed their tests (a real
  `RLIMIT_FSIZE`/`RLIMIT_NOFILE` failure, a 243-character path through a real
  Cell), and a private-scratch child output without its snapshot failed its
  exact-read and completion tests.
- **Deviations:** the reader is built on `CompletionDeliveryService`'s verified
  opener, not `ArtifactRestoreService.verified_snapshot_bytes`; trusted-posture
  exact-read failures now answer `artifact_version_unavailable` rather than
  `not_found`; the CI-run Stage 1 browser scene uses modified clicks for its byte
  sweep and adds a plain-click Viewer check. The route contract keeps `[200,
  404]` for the exact route: its prober cannot provoke a staging failure, so the
  503 is documented in `docs/webapp-api.md`.
- **Not covered:** no concurrency cap on staged reads (a stalled client holds its
  copy until it disconnects); deleting an Artifact makes its old links 404; a
  session-package import does not remap default-mode exact links; inline message
  figures whose snapshot later disappears show a broken image; upload snapshot
  names stay basename-based, so a basename over about 212 bytes still fails the
  upload loudly, as before.

### P1-3 — The BYOC helper starts from an exact environment allowlist (P1)

- **Status:** `Completed`.
- **Wiring:** `_helper_exec_env` (`openai4s/compute/manager.py`) copies only the
  names in `_HELPER_ENV_ALLOWLIST` (PATH, HOME, USER, LOGNAME, locale, TZ,
  TMPDIR/TMP/TEMP, CA bundle variables, proxies in both spellings, `NO_PROXY`,
  `DOCKER_HOST/CONTEXT/CONFIG/CERT_PATH/TLS_VERIFY`, content trust's
  `DOCKER_CONTENT_TRUST` and `DOCKER_CONTENT_TRUST_SERVER` but never its
  signing passphrases, podman's `CONTAINER_HOST`, and the variables the docker
  CLI hands to its credential helpers: `XDG_RUNTIME_DIR`,
  `DBUS_SESSION_BUS_ADDRESS`, `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`,
  `GNUPGHOME`, `WSL_INTEROP`, `WSL_DISTRO_NAME`), and every existing deny rule
  plus the kernel's `name_can_carry_a_secret` still applies on top. The
  proxies, `CONTAINER_HOST` and `DOCKER_CONTENT_TRUST_SERVER` are URLs and pass
  whole, userinfo included.
  `PYTHONPATH`, `LD_*`/`DYLD_*` and inherited `OPENAI4S_*` anchors are not
  passed; the confinement anchor comes only from `probe_environment()` and only
  on the wrapped spawn. The degraded rerun and the exit-71 restart use the same
  restricted environment; `enforce` still refuses. Declared credentials still
  travel only by `secret_env` on stdin.
- **Verification:** `uv run pytest tests/test_byoc_confinement.py -q` (real
  spawns read the helper's own exec-time environment through `KERN_PROCARGS2` on
  macOS and `/proc/<pid>/environ` on Linux; a synthetic ordinary-named marker
  reaches no path, log or error; a private CA and an authenticated proxy work
  inside the helper; the nvidia provider's docker CLI keeps its `DOCKER_*` and
  its credential helpers' variables; the confined helper still passes its own
  probe with HOME outside every read root).
- **Put back:** the old subtractive filter failed 13 fake-spawn cases and the
  real-reader cases on both platforms; each deny clause, the anchor placement,
  HOME, the CA names, the proxy names and `DOCKER_*` were each removed in turn
  and caught. From the review: dropping the credential-helper names, the
  content-trust names, `CONTAINER_HOST` or `XAUTHORITY` turned the stand-in
  docker case red, and the docs test fails when `docs/compute.md` names only
  the proxies as passed whole.
- **Not covered:** WSL, and the nvidia provider against a real Docker daemon
  (only `reconcile` against a fake CLI). The macOS-confined assertions do not
  run in Linux CI. Under Linux confinement `/run` is masked, so a credential
  store that needs the session bus works only where the helper runs
  unconfined. Pre-existing and filed separately: macOS stages created under the
  daemon's `TMPDIR` fail `_resident._stage`'s `/private/tmp` prefix check.

### P1-4 — The Windows candidate is accepted on a real host before approval (P1)

- **Status:** `Partially completed`: the workflow summary, the record verifier
  and the checklist are in, and the checklist ran end to end on a real Windows
  and WSL2 host against the published 1.0.2 ZIP (not binding). The binding run
  is the one on the publish candidate of the release that ships this.
- **Wiring:** `release.yml`'s attach step runs `release_pipeline.py --step-summary
  "$GITHUB_STEP_SUMMARY"`, which, only after verification passed, states the
  frozen source SHA, the run id, the one Windows ZIP's name and its recomputed
  SHA-256 checked against the same run's Windows build receipt, the
  `SHA256SUMS` line and the draft copy (no URL or token; a rehearsal says it is
  not binding; a run with no or two Windows ZIPs fails closed). `release_receipts.py
  verify-windows-host <record> --candidate <block> [--zip <zip>]` accepts a
  host record only for that run's ZIP with every step passed, a throwaway distro
  and port, and an explicit "R not bundled / not exercised" step, and prints the
  record's SHA-256 for the deployment review comment. `docs/release-validation.md`
  has the pre-approval Windows/WSL2 checklist; `docs/windows-wsl.md` points at
  it in both languages. The checklist's `wsl.conf` line has no double quote
  (Windows PowerShell 5.1 and PowerShell 7.0–7.2 do not escape one inside a
  native argument), the `wslpath` call decodes UTF-8 as the launcher does, and
  the record's accepted encodings name the writers that produce them.
- **Verification:** `uv run pytest tests/test_release_pipeline.py tests/test_release_gate_manifest.py tests/test_release_docs.py -q`.
  On a hosted Windows Server 2025 runner (24H2, OS build 26100.33828; WSL
  3.0.5.0, kernel 6.18.58.1-1; Ubuntu 24.04.5 LTS; bubblewrap 0.9.0), a
  workflow on a branch that is never merged (`chore/windows-host-check-dry-run`,
  like the 1.0.0 and 1.0.2 platform-validation branches) took the published
  1.0.2 ZIP from its publish run's `windows-package` artifact and ran every
  PowerShell block of the checklist verbatim under Windows PowerShell 5.1:
  all 9 steps passed (step 4 through Playwright's Chromium, because the runner
  has no desktop session), and `verify-windows-host` verified the record it
  wrote (run 46190480121, record SHA-256 `5a5048ae96d0…`).
- **Put back:** the run-id, failed-step, not-run, R-channel, leak-scan,
  default-port, throwaway-distro, recomputed-ZIP and missing-step refusals and
  the BOM-aware reader were each removed and caught; so were the pipeline's
  receipt, digest, manifest, draft-copy and one-ZIP checks and the workflow
  flag. The first Windows run was refused for an empty `host.distro`, a fault
  in the run's own fact collection, which the verifier caught.
- **Not covered:** the attach step has not yet run in real GitHub Actions (only
  a tagless rehearsal from `main` can reach it); the hosted host is Windows
  Server, not Windows 10 or 11 on a desktop, and the launcher's own browser
  opening was replaced by Playwright there.

### P2-1 — Recognizable input-overflow samples (P2, preparation)

- **Status:** `Not started` for the logic, by design; the samples are in.
- **Evidence:** `tests/test_llm_transport_typed.py` holds 15 labelled synthetic
  samples (OpenAI-compatible chat, Responses, Anthropic, Gemini; HTTP answer,
  stream event, local response cap, `finish_reason=length`) and two strict
  xfails for the property "a structured input overflow has a kind of its own";
  `tests/test_public_exception_projector.py` pins today's generic sentence and a
  strict xfail for one that names the context window and the larger-window
  choice; `tests/test_model_revision_binding.py` pins that a cold session reports
  the global model's window, with a strict xfail for its pinned one. No runtime
  code changed. Every sample is labelled "synthetic, unverified shape"; no
  maintainer-confirmed real sample was supplied.

### Release gate input: the upgrade read-back starts from 1.0.2

`release.yml` now pins `OpenAI4S-1.0.2-linux-x86_64.tar.gz` (SHA-256
`3c854a15c88f31756e22a555dfbc3ef64dd2ae14e5b57c301b9cca43cc11650f`, checked
against v1.0.2's `SHA256SUMS` and the asset's digest) as the bundle the release
job's upgrade read-back starts from, instead of 1.0.1: the report asks for a
read-back from the previous stable release, and this one changes the schema.

### Review and fix rounds

After integration, eight independent reviewers (one per lane plus one for the
cross-lane result) read the merged diff at `51016818`, ran it, and kept only
what they reproduced: 32 findings. Two of them (B1-1, C-2: the response-schema
artifact had not been regenerated) were closed by the regeneration in
`004af39c`. The other 30 went to seven fix lanes at `7a3c9292`. Each lane
reproduced its findings at the base, fixed each with a regression test, and
showed the test fail with the fix put back. An independent verifier then
re-ran the reviewer's reproduction at the lane's head, put each fix back by a
scripted edit, and hunted for regressions in the neighbouring behaviour.
Round 1 was merged at `ae1230a4` with no conflict. The verifiers reported four
new findings. Those four, plus one source of snapshotless versions that the
E-2 review named but no lane owned (E-3), went to round 2.

| Id | Item | What was wrong | Now |
| --- | --- | --- | --- |
| A-1 | P0-1 | Closing the import dialog and opening another view in the shared modal (a viewer's Fullscreen) let the held import continue | The dialog's identity includes its own pane being attached; Vitest and a browser scene (Escape, then Fullscreen during a held read: no `POST /uploads`) |
| A-2 | P0-1 | A first session's viewer read the navigation generation after the upload, so leaving and coming back still opened it | The generation is taken when the session's opening settles; Vitest for staying and for A→B→A |
| A-3 | P0-1 | Each refused click stacked another identical status line (pre-existing) | One status line per button, rewritten in place |
| B1-1, C-2 | P0-2, P0-3 | `docs/response-schemas.json` was not regenerated, so the default suite was red | Regenerated (`004af39c`) |
| B1-2 | P0-2 | The Cell link matched any manual-Cell ticket by execution id, so a reused id after a restart turned a previous daemon's receipt `accepted` with another Cell | The link requires the receipt's own ticket: this daemon instance and the ticket's job id |
| X-1 | P0-2 | Every test that reached the receipt replay stubbed the runner, so the capture would freeze `producing_cell_id` as always null | An unstubbed replay-after-link test; the stubbed ones are marked; schema records `null`/`string` (`9a5805d6`) |
| B2-1, B2-2 | P0-2 | A Cell restored from its receipt on reopen (or after a session switch) could keep Run locked until a reload | Pending identities are re-checked once the session's subscription is in place |
| B2-3 | P0-2 | The browser test's Check again assertions passed on the automatic 3 s re-ask alone | Check again is clicked only after the automatic re-asks are spent |
| B2-4 | P0-2 | Without writable `localStorage` the lost-answer guard released at 9 s, or never after a switch | The watch keeps its mint time in memory; a dropped sweep is rescheduled |
| B2-5 | P0-2 | A reloaded page showed nothing and left Run enabled while its receipt read `pending` | A pending receipt shows 「提交待确认」 and holds the REPL |
| B2-6 | P0-2 | A Cell accepted on a later re-ask left its code in the REPL input and the composer, ready to run twice | The draft and the composer block are released if they still hold exactly the submitted text |
| B2-7 | P0-2 | An indeterminate receipt's key was never removed and raised the notice on every open | Said once, then forgotten |
| C-1 | P0-3 | Behind a symlinked data directory, `host.artifact_path()` reads of a version over 8 MiB lost their tag | Snapshot identity is compared by file, not spelling |
| C-3 | P0-3 | Object-level provenance re-hashed up to 8 MiB on every read-mode open (4.3× slower loop) | A bounded per-session memo keyed by device, inode, size, mtime and ctime, bypassed where ctime is not authoritative and for files changed in the last 2 s; 200 opens of a 7 MiB file at rest: 1.00 s → 0.31 s |
| C-4, C-6 | P0-3 | No test bit the "no edge onto a reused head" rule or the head-first rule | Tests that fail when either rule is removed |
| C-5 | P0-3 | After an Artifact rename, a bound read also shows as unlinked | **Not fixed**: needs the read path on each edge, a schema change; documented in the lineage route row |
| D-1, D-4 | P1-1 | When the first running read that succeeded was empty, Home kept a stale project badge and dropped a session from Recent; the test for it repainted the badges itself | The first successful read counts as a change; the test lets the poll repaint |
| D-3 | P1-1 | An empty, bare or repeated `running` flag gave the unfiltered history page | `400 invalid_running` |
| D-5 | P1-1 | The Running card's approval badge was drawn as the running spinner | A static warning badge from existing tokens |
| D-2, X-2 | P1-1 | A session whose only activity is a running manual Cell is hidden from `running=1` | **Not fixed by decision**: the report keeps the empty-session rule; the API row now says so |
| E-1 | P1-2 | A failed staging write (disk full, no file handles) was reported as a missing snapshot and the workbench dropped Retry | `503 artifact_read_staging_failed`, retryable everywhere the workbench reads exact versions |
| E-2 | P1-2 | A long relative path's snapshot name exceeded NAME_MAX, so a fresh output was "unavailable" everywhere (pre-existing, made visible by the strict reader) | Snapshot names are bounded (version id + digest + tail); the failure is a diagnostic, not a silent pass |
| FG-1 | P1-3 | The allowlist dropped the session-bus, display, gpg and WSL interop variables docker credential helpers use | Allowlisted; a stand-in docker reports them |
| FG-2 | P1-4 | Checklist step 2 wrote a broken `/etc/wsl.conf` under Windows PowerShell 5.1 | No double quote in the line; `id -un` must print `oa` |
| FG-3 | P1-4 | Step 6 garbled the payload path for a non-ASCII folder | UTF-8 console decoding around `wslpath`, as the launcher does |
| FG-4, FG-5 | P1-3, P1-4 | `docs/compute.md` said the helper env never holds a credential (proxy userinfo passes); the record encodings were described wrongly for 5.1 | Corrected |

Round 2 ran on `ae1230a4` the same way, one lane and one verifier per group:

| Id | Item | What was wrong | Now |
| --- | --- | --- | --- |
| B2-8 | P0-2 | 「重新查询」 or a reopen that found the Cell accepted while the first receipt read was still out left the code in the REPL and the composer | The late-accept action is on the watch from the start and runs once; a first read that another ask already decided resolves false; Run releases on success only text that is still exactly what ran, which also stops a slow answer from wiping a draft typed in another session (present at the base); a browser scene holds the first read |
| C-7 | P0-3 | No test pinned ctime in the memo key | A same-size rewrite with its mtime put back must miss the memo |
| FG-6 | P1-3 | `CLAUDE.md` summarised the allowlist as ending at `DOCKER_*` | Complete again; a test checks that every listed name falls under the summary |
| FG-7 | P1-3 | Content trust, podman's `CONTAINER_HOST` and `XAUTHORITY`, which reached the helper in 1.0.2, were dropped, so a deployer's `DOCKER_CONTENT_TRUST=1` silently stopped applying | Allowlisted, never the signing passphrases; `CONTAINER_HOST` and the notary URL are documented as passed whole, userinfo included, like the proxies |
| E-3 | P1-2 | Private-scratch delegation published child outputs with no snapshot, so their lines said 「本轮快照不可用」 | Each child output gets the same immutable snapshot, taken from the audited bytes rather than the child-scoped path another session's child can rewrite |

Round 3 took the two findings the round-2 verifiers traced to this release's
own fixes, one lane each:

| Id | Item | What was wrong | Now |
| --- | --- | --- | --- |
| C-8 | P0-3 | The live-digest memo trusted the ctime on FAT32, where it is not kernel-owned: a same-size rewrite with its mtime put back was answered with the previous version | The memo is used only where the file's own mount keeps a kernel-owned ctime (ext2/3/4, xfs, btrfs, tmpfs, zfs, f2fs; APFS, HFS+), read from `/proc/mounts` or a once-per-process `/sbin/mount` listing and checked against the file's device; anywhere else every read is hashed, as before the memo |
| E-4 | P1-2 | A child output's snapshot was named in the data directory's resolved spelling, so under a symlinked data directory deleting the Artifact left it behind | Named under the configured data directory, as every other snapshot is |

The round-3 verifiers found nothing new in this release's code. Their one
further finding is older: under a symlinked data directory, session and
project delete compare snapshot paths in the resolved spelling and leave
snapshot files behind, default-capture ones since before this release and now
child outputs too. It is listed under "Found in passing, not changed".

### Workbench walkthrough (report §9)

A scripted walkthrough against a credential-less daemon with manual Cells on,
on `d9d4fb34`, with screenshots read by the integrator. A long Cell ran in a
session of one project, and a Cell asking for a shell command waited for
approval in a session of another. `GET /frames?running=1` listed both, the
second with `awaiting_approval: true`. Home showed the long one under Running
and the other under Needs attention with its Approve action, and both projects
carried their running marker. That held after opening the other project and
returning, and after closing the browser and opening a new one. The running
card opened the session with the Cell still running and Stop available. A
Python and an R session each read a file a previous Cell wrote and wrote
another, and the Python one also wrote and then read a third. In both `.ipynb`
exports the reading Cell's metadata named the version it read under
`read_versions`, and the write-then-read was listed under `unlinked_reads`.
Not part of it: a pending-confirmation Cell, historical Artifacts against the
current files, and an import across projects, which the browser scenes in the
gate table drive.

### Found in passing, not changed

The legacy form of `POST /frames/{fid}/kernel/execute` (no
`client_request_id`) runs a Cell for a session id that has no session row
(200, or 202 with `wait:false`), while `GET /frames/{fid}` answers 404 and the
receipt form refuses it. `openai4s/server/kernel_routes.py` documents the
`store.get_frame(fid) or {}` fallback on these routes as deliberate and its
removal as a behaviour question, so it is left as it is and listed here.

Under a symlinked data directory, `SessionDeletionService` compares snapshot
paths in the data directory's resolved spelling while `ArtifactManager` names
them in the configured one, so session and project delete leave the snapshot
files behind (no row names them; the exact route cannot serve them). That was
true of default-capture snapshots before this release; private-scratch child
outputs now behave the same way. A child's durable copy under
`<data>/artifacts/delegation/<child_id>/` is removed by no delete at all.
Canonical data directories, the default `~/.openai4s` included, are not
affected. Both are follow-ups (decision 64).

### CI on the pull request

The first CI run on #282 failed six checks, from three causes that did not
show on macOS:

- **The confined BYOC helper could not start on Linux** (the three offline test
  jobs and the response-shape job, three `tests/test_byoc_confinement.py`
  cases). `build_bwrap_argv` masks `$HOME` and binds back only the resolved
  interpreter trees, so a uv-managed venv under `$HOME`, whose interpreter is
  reached through uv's minor-version alias symlink, had no such path inside the
  sandbox: bwrap exited 1, `auto` did not degrade (only exit 71 does) and
  `enforce` failed. The defect predates this release (`byoc_confinement.py` is
  unchanged here); it surfaced because P1-3 made the real spawn path run in
  Linux CI. The Linux builder now recreates, with bwrap's own
  `--symlink` and the same link text, every link on the route to the
  interpreter (the unresolved `argv[0]`, `sys.prefix`, `sys.base_prefix` and
  `pyvenv.cfg`'s `home`) that lies under the masked home, at its physical
  location, and resolves to something the sandbox already shows; the walk is
  the macOS profile's, factored out, and the Seatbelt profile is byte-for-byte
  unchanged. A link to anything the sandbox does not show is not recreated, so
  the boundary is unchanged: in a Linux container, hostile links on the route to
  `~/.ssh`, a secret file or a socket under `/run` were not recreated and read
  as missing inside, and the argument list minus the new `--symlink` entries
  equals the old one. In that container, with uv-style layouts under `$HOME`
  (relative, absolute and chained aliases, a symlinked checkout), the three
  cases failed before and pass after (`c5188be4`).
- **The Stage 1 browser scene** opened each of its 100 exact links in a
  background tab with a modified click and read that tab. In headless Chromium
  on Linux the tab, its URL and its response body each arrived late or not at
  all. The sweep now checks the two facts that navigation combined, for every
  link: the workbench leaves a modified click to the browser, and the exact URL
  the link names serves the link's bytes; plain clicks keep their real-click
  check that they open the version pinned in the Viewer (`a33b2f09`,
  `f29cd2c0`, `f3ce4709`; with `links.ts` taking modified clicks over, the
  scene fails). A Notebook export test that predates this release waited 1 s
  for a lazily imported module and failed once on a busy webkit worker; it now
  waits up to 10 s (`29deacdb`).
- **CodeQL** reported the `/static/` read in `_stream_file` as a new
  `py/path-injection` (alert 207) because this release reworded that line; it is
  the flow of alert 173, verified at runtime and dismissed before. The realpath
  prefix test in `_resolve_static_file` now stands on its own branch, which
  CodeQL counts as the barrier; every status is unchanged and the next
  analysis reported no new alert (`e86896e3`).

Found in passing while fixing the first: on Linux the boundary's self-test
probes with `/bin/sh`, not with the interpreter, so a layout the route walk
does not anticipate still reports the boundary available, and the helper then
fails as `unknown_state` (rc 1) instead of `auto` degrading visibly or
`enforce` refusing. macOS probes with the interpreter for this reason. It
predates this release and was left for a follow-up. That follow-up has the
Linux probe run `sys.executable -I` too, with the same home `st_dev`
comparison, so an interpreter that cannot start inside the boundary fails the
self-test. In a Linux container, an interpreter copied to `$HOME/bin` with a
venv made from it was reported active and failed as `unknown_state` before; now
`auto` runs the helper unconfined with the posture `unavailable`, and `enforce`
refuses with `confinement_unavailable`. The Seatbelt profile is unchanged.

### Decisions taken without the owner

The owner declined the design interview for this report. Each line below is a
choice the report left open or that the code contradicted; the report's own
rules (marked "report") were followed as written. Any of them can be vetoed and
redone without touching the rest.

**P0-1 (import target)**
1. A project with no open session still gets its first session created by the
   import, but only while that project's workspace is visible; on Home the
   import refuses ("open the project first") instead of creating a stray session.
2. Leaving means the dialog's own identity (mode and open state) changed, or the
   session, project or navigation generation moved; browsing inside the dialog
   does not cancel an import.
3. A stopped import rejects with a coded error handled by the existing error
   branch (button re-enabled, new copy, silent once the dialog is gone).
4. First-session creation is joined through the shared `UploadCreation` in the
   same synchronous stretch as `uploadFiles`, and the viewer opens only once
   that session opened.
5. The raw read is aborted through an `AbortController` on every failed check
   and by a navigation effect.
6. The end-to-end scene extends the local `tests/browser_project_folders.mjs`;
   no new CI job.

**P0-2 (manual Cell receipts)**
7. `producing_cell_id` is written on the receipt when the Cell's attempt exists
   and is the durable evidence that it started (accepted after a restart).
8. In receipt mode the branch is also checked at admission (`branch_changed`);
   only branch and language are frozen. Legacy requests keep no admission check.
9. Report: only the initiator who can still control the session reads a
   receipt; every other caller gets the same 404; readable with the REPL switch
   off. Documented in `docs/security.md` as a deliberate exception to "no control
   predicate on read routes".
10. Lost answer: Run stays locked through three 3 s re-asks and a 60 s grace,
    then the input is released while 「提交待确认」/「重新查询」 stays; Interrupt only
    for a confirmed target; never an automatic resend.
11. The storage reuses `message_admissions`' helpers; the service is a new
    `openai4s/server/repl_receipts.py`; `gateway.py` gains only the
    `submit_repl` kwargs, the Cell link and one attribute.
12. Python at-most-once is proven in the browser (counter file, one POST); R
    at-most-once by a pytest spy (no R in CI).

**P0-3 (read lineage)**
13. Object-level provenance byte-verifies a live path (≤ 8 MiB) before it tags a
    read; a snapshot or staged path stays exact; over budget, no tag.
14. The binder hashes at bind time only reads unchanged across the Cell,
    within 8 MiB per file and 32 MiB per Cell; changed or created paths stay
    unlinked; no new port.
15. A verified digest binds only to a version of the same Artifact at that path
    in the same session and project: the head first, then newest. Never a global
    checksum search.
16. The capture kind is passed through only when the repository returned it; a
    missing kind is the Cell's own output.
17. The new capture keys stay internal (stripped from persisted step output and
    from the promote response).
18. No binder edge onto a version the Cell merely reused; producer-scoped edges
    stay as they are.
19. Additive fields only: `read_versions` and `unlinked_reads` on the lineage
    route and in `.ipynb` Cell metadata, two rows on the Provenance card.
20. The `evidence_snapshot` filename-to-head fallback is removed.
21. Report: the four fallback-dependent tests become unlinked expectations plus
    evidence-backed variants; the NV-07 acceptance comment is rewritten.
22. A read-mode open counts as a read; it links only when unchanged and
    verified.

**P1-1 (running sessions)**
23. The running list walks at most 4 pages of 50 and shows "N+" past that.
24. The running list is polled every tick; history is re-read on load, retry,
    and when the running set changes.
25. Once a running read succeeded, the running list is authoritative over a
    history row's flag.
26. Planner hints and a chunk size of 400 (old SQLite's 999-variable cap),
    with an EXPLAIN QUERY PLAN test.
27. Strict flag: `1`/`true`/`yes` running, absent/`0`/`false` history, anything
    else 400 `invalid_running`.
28. A running card shows the approval badge when no attention card covers it;
    widening `AttentionService`'s 200-session window is a follow-up.
29. New tests go to files that are not crosswalk evidence.
30. Each read has a ~10 s deadline; ticks are skipped while a read is in flight;
    failures keep the last confirmed list with a stale notice and Retry.

**P1-2 (exact completion links)**
31. One reader for both postures, built on `CompletionDeliveryService`'s
    verified opener; no `nlink == 1` requirement.
32. Report: strict for every `versions/` consumer — a verified snapshot or
    "unavailable", never the live file.
33. "Snapshot saved" at turn end is presence plus size by `stat`; the read
    fails closed anyway.
34. Above 8 MiB the snapshot is staged in an unnamed private file under the data
    directory while hashed; no concurrency cap (a recorded risk).
35. A missing snapshot is 404 `artifact_version_unavailable`, only after the
    team guard.
36. The workbench resolves exact links client-side and opens them pinned in the
    Viewer; no new route.
37. Three states per completion line: no snapshot state → the old head link;
    available → the exact version; unavailable → 「本轮快照不可用」 plus a separate
    current-file link.
38. The onboarding example session, `/preview/{vid}` and session-package import
    remapping are left as they are (the last is a documented limitation).

**P1-3 (BYOC helper environment)**
39. `DOCKER_HOST/CONTEXT/CONFIG/CERT_PATH/TLS_VERIFY` are on the allowlist (the
    shipped nvidia provider drives the docker CLI).
40. Non-secret provider settings belong in a config file in the provider's own
    skill directory; `secret_env` is for secrets only.
41. Proxies (both spellings, `NO_PROXY` included) and CA bundle variables pass
    unchanged; under confinement the CA file must be readable inside the
    boundary.
42. `TMPDIR/TMP/TEMP` pass unchanged; synthesizing them is a follow-up.
43. No new log line.
44. HOME is allowlisted (the confined helper's own probe needs it), with a
    positive control; the env reader covers Linux `/proc` so the tests run in CI.
45. The private-CA test mints a CA with the `openssl` CLI at run time and skips
    without it; no key is committed.

**P1-4 (Windows candidate) and P2-1 (overflow samples)**
46. Report: the host run stays a manual maintainer step during the `pypi`
    approval wait; no new `release.yml` job.
47. The sample is Python-only and the record says "R not exercised" (R is not
    bundled).
48. A JSON host record checked by `release_receipts.py verify-windows-host`; its
    SHA-256 goes into the deployment review comment; after publication the record
    is attached like the 1.0.2 macOS record, never as a draft asset.
49. `--step-summary` is rendered from the verified facts only, on the attach job.
50. The checklist covers both the in-WSL restart read-back and a `.cmd`
    stop/start relaunch read-back, in a throwaway distro with its own user, data
    directory and port, and offers an optional non-binding run on a tagless
    rehearsal.
51. P2-1 lands labelled synthetic samples and property-based strict xfails only;
    no runtime change and no real provider call.

**Taken during the review rounds**
52. A failure to stage an exact read is `503 artifact_read_staging_failed`,
    retryable, kept apart from `404 artifact_version_unavailable`, which now
    means only that the snapshot itself is missing or corrupt.
53. Report: the empty-session rule stays as it is, so a session whose only
    activity is a running manual Cell is hidden until its first Cell is
    recorded; the API row says so instead.
54. The docker CLI's credential helpers keep what they need: `XDG_RUNTIME_DIR`,
    `DBUS_SESSION_BUS_ADDRESS`, `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`,
    `GNUPGHOME`, `WSL_INTEROP`, `WSL_DISTRO_NAME`; so do content trust
    (`DOCKER_CONTENT_TRUST`, `DOCKER_CONTENT_TRUST_SERVER`) and podman's
    `CONTAINER_HOST`, all of which passed in 1.0.2. Never the content-trust
    signing passphrases.
55. A Cell found accepted after its answer was lost releases the REPL draft and
    the composer's code block only when they still hold exactly the text that
    ran; text the person changed is never cleared.
56. The live-digest memo skips a file changed in the last 2 s, because within
    one filesystem timestamp tick a same-size rewrite can leave its identity
    unchanged; a read loop right after the writing Cell is therefore not faster.
57. After an Artifact rename a bound read also shows as unlinked; fixing it needs
    the read path on each lineage edge, a schema change left to a later version.
58. Private-scratch delegation outputs get the same immutable snapshot as every
    default-posture version, taken from the audited bytes rather than the
    child-scoped path, which another session's child can rewrite.
59. The release workflow's upgrade read-back starts from the published 1.0.2
    bundle, moved in this pull request rather than in the release one.
60. The Windows host checklist's automation on a hosted runner lives on its own
    never-merged branch, like the 1.0.0 and 1.0.2 platform-validation branches;
    making it a `release.yml` job stays a separate proposal.
61. The live-digest memo is used only where the file's filesystem is known to
    keep a kernel-owned ctime (ext2/3/4, xfs, btrfs, tmpfs, zfs, f2fs on Linux;
    APFS and HFS+ on macOS); anywhere else every read is hashed, as before the
    memo. The capture snapshot's metadata fingerprint is unchanged: a workspace
    on FAT or exFAT should set `OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT=1`.
62. `CONTAINER_HOST` and `DOCKER_CONTENT_TRUST_SERVER` are URLs that may carry
    userinfo (podman honours an ssh password; Go sends userinfo as Basic auth).
    They pass whole, like the proxies, because the container CLI the provider
    drives needs them; the docs now list them with the proxies as values passed
    userinfo included.
63. A private-scratch child output's snapshot is recorded in the configured data
    directory's spelling, as every other default-posture snapshot is, so
    deleting the Artifact removes it under a symlinked data directory too. The
    pre-existing differences between Artifact delete and session delete, and the
    child's durable copy that no delete removes, are left for a later version.
64. Session and project delete compare snapshot paths in the data directory's
    resolved spelling while snapshots are named in the configured one, so under
    a symlinked data directory they leave snapshot files behind (default-capture
    ones since before this release, child outputs too now). Pre-existing and
    outside the report: left for a follow-up rather than changed in deletion
    code at the end of the release.

### Gate results

Run on `0291a836` on macOS (Apple Silicon) with credential-less scratch
daemons; the developer's real data directory was not used. The commit that
records this table changes only this file.

| Gate | Command | Result |
| --- | --- | --- |
| Offline suite | `uv run python scripts/capture_response_schemas.py --check` (the suite under `-n auto --maxprocesses=4 --dist loadfile`) | 14482 passed, 42 skipped, 4 xfailed (P2-1's strict expected failures) in 7 min 34 s |
| Format, lint, strict types | `uv run pre-commit run --all-files` · `uv run mypy` | exit 0, no file changed; mypy: no issues in 50 source files |
| Directory READMEs | `uv run python scripts/check_directory_readmes.py` | 208 maintained directories, 2314 direct files and assets, complete bilingual coverage |
| Scenario contracts | `uv run python3 -m harness.cli run --tier pr --offline` | 38 of 38 passed (26 contract-only, 12 production-backed) |
| Response shapes and route contracts | `scripts/capture_response_schemas.py --check` · `scripts/capture_response_contract.py --check` | no breaking change to the frozen shapes (1401 route/status shapes, 251/251 routes exercised); 251 of 251 routes have a contract |
| Source secret scan | `python3 scripts/source_secret_scan.py` | passed (4662 files) |
| ok tokens | `uv run python scripts/check_css_tokens.py` | ok |
| Plan crosswalk | `uv run python scripts/reaudit_crosswalk.py --check` | up to date, 47 closed rows, evidence unchanged |
| Workbench | `npm test --prefix frontend` · `npm run typecheck` · `npm run extract-i18n:check` · `npm run build --prefix frontend` | Vitest 2932 passed in 198 files; typecheck passed; i18n 1213/1213; build passed with no diff under `openai4s/server/webui/dist` |
| Packaging | `uv build` · `scripts/verify_release_artifacts.py dist` | wheel and sdist verified |
| Browser (Chromium) | `browser_smoke`, `browser_admission_fault`, `browser_repl_admission_fault`, `browser_p1_controls`, `browser_stage1_trusted_delivery`, `browser_sandbox_preview`, `browser_auto_mode_status`, `browser_matrix --browser=chromium`, `browser_project_folders`, `browser_artifact_preview`, `browser_stage0_acceptance` (self-test and acceptance), `browser_team_mode` | all 13 passed, including the new held-first-read 「重新查询」 scene and the Escape-then-Fullscreen import scene; matrix 14/14; the access token appeared 0 times in the three daemon logs |
| Upgrade read-back (source installs) | 1.0.2 (`git archive v1.0.2`) and the candidate, each a non-editable venv install, driven by `installed_runtime_smoke.UpgradeScenario` | passed all 14 checks (7.5 s): schema 45 → 46; the project, session, three Cells and both CSV versions byte-exact before and after a restart; the restored copy read by 1.0.2; no `openai4s.db.v45.bak` left. A receipted manual Cell on the migrated data reads accepted, its replay returns the same receipt and runs nothing (one run), and after a second restart it still reads accepted with the same execution id |
| Rollback refusal | 1.0.2's `Store()` on the upgraded database | `future_schema`, database bytes unchanged |
| Windows/WSL2 checklist | `chore/windows-host-check-dry-run` on a hosted `windows-2025` runner, published 1.0.2 ZIP | all 9 steps passed; record verified (run 46190480121; not binding) |

After the CI round ("CI on the pull request" above), every local gate in
this table ran again on `c5188be4`: the offline suite under the schema check
passed 14486 (42 skipped, 4 xfailed) in 7 min 57 s with no breaking change to
the frozen shapes; pre-commit, mypy, the scenario contracts (38/38), the
directory READMEs, the secret scan, the CSS tokens, the route contract
(251/251) and the crosswalk passed; Vitest 2932 in 198 files, the typecheck,
the i18n check and a build with no `dist` diff passed; the Chromium browser set
passed 13/13 with the token absent from the daemon logs; and the upgrade
rehearsal passed 14/14 (8.2 s), its receipt replay naming the producing Cell.
The round changed `openai4s/security/byoc_confinement.py`,
`_resolve_static_file`, two tests and the security README pair. The Linux
offline jobs and the Firefox and WebKit browser jobs are on CI.

Not run here: the container smoke, both Linux bubblewrap smokes, the
Firefox/WebKit browser matrix, the Skill installer checks, the single-cell
stack job and a `release.yml` dry run. The first five are CI jobs on this pull
request; the dry run needs the owner's go-ahead.

### What §23 does not claim

- No release version number: `pyproject.toml` still says 1.0.2.
- The schema upgrade read-back here ran on source installs (non-editable venv
  installs of `v1.0.2` and of the candidate), not on release bundles; the
  release job runs the bundle version against the pinned 1.0.2 tarball.
- No live LLM turn: every end-to-end run used a credential-less daemon. The
  Windows run used a hosted Windows Server runner and the published 1.0.2 ZIP;
  it is not the binding run for the next release.
