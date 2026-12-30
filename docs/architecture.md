# Architecture — hybrid control plane and science runtime

OpenAI4S drives the model with one outer agent loop and two deliberately
different action channels:

- **Native JSON tool calls are the orchestration control plane.** They handle
  deterministic metadata operations, external services, permissions, and
  workflow control through provider-native structured calls.
- **Python/R Code-as-Action is the scientific execution plane.** Real
  computation runs in persistent language kernels. Python may synchronously
  call back into host services while a Cell is still executing; R remains an
  independent analysis channel without mid-Cell Host RPC.

The channels never compete in one step: structured calls take priority;
otherwise exactly one complete Python/R cell may run. A sole, valid
`finalize_response` call is routed as an Engine-owned `FinalizeAction`; it may
close a tool-only response or a run that executed Cells earlier. A Python Cell
can instead complete from inside the kernel with `host.submit_output(...)`.
Ordinary prose, a normal tool result, an R Cell, cancellation, or maximum-turn
stop is not completion.

```mermaid
flowchart TB
    UI["CLI · Web UI"] --> M["Planner / reasoner"]
    M --> LLM["Multi-provider LLM"]
    LLM --> ROUTE{"Action router"}
    subgraph outer["① OUTER LOOP · AgentEngine"]
        direction TB
        ROUTE -->|"native JSON calls"| TOOLS["Control-tool executor<br/>permissions · metadata · external services"]
        ROUTE -->|"sole finalize_response"| FINAL["Engine-owned FinalizeAction<br/>strict CompletionRecord"]
        ROUTE -->|"one Python/R cell"| SAFE{"Pre-exec safety classifier"}
        SAFE -->|SAFE python| K["Persistent PYTHON kernel · subprocess<br/>namespace persists · stdout captured"]
        SAFE -->|SAFE r| RK["Persistent R kernel · subprocess<br/>same frame protocol · analysis-only"]
        TOOLS --> OBS["Canonical tool results / observation"]
        FINAL --> DONE["completed"]
        K --> OBS
        RK --> OBS
        OBS --> M
    end
    subgraph inner["② INNER LOOP · host RPC · synchronous, mid-cell (python only)"]
        direction TB
        H["host.web_search · web_fetch · read_file<br/>host.llm · delegate · compute · fold · save_artifact"]
    end
    K <-->|"host_call → host_ack → host_response"| H
    K -->|"host.submit_output · scientific completion"| DONE
```

- **① Outer loop** — [`agent/engine.py`](../openai4s/agent/engine.py)
  owns the provider-neutral state machine. [`agent/actions.py`](../openai4s/agent/actions.py)
  chooses a native tool batch, Engine-owned `FinalizeAction`, one Python/R
  cell, or no action.
  [`agent/runtime.py`](../openai4s/agent/runtime.py) connects the engine to the
  local LLM client, compaction, kernels, dispatcher, and CLI transcript;
  [`server/agent_run.py`](../openai4s/server/agent_run.py) projects the same
  engine events and actions onto persistent Web sessions and WebSocket events.
- **② Inner loop** — *within a single cell*, agent code can call `host.llm(...)` / `host.delegate(...)` / `host.compute(...)` any number of times. Each is a synchronous `host_call → host_ack → host_response` RPC on a channel **separate from stdout capture**, so the cell blocks, the host services the call mid-execution, and the cell resumes. **This inner RPC loop does not exist in a `tool_use` architecture** — there, actions are atomic and never call back into the host mid-execution.

`AgentEngine` imports no concrete kernel, dispatcher, store, or server. Those
are ports assembled by entry-point adapters. The Engine is ledger-first: an
append-only action group is opened before execution, tool results and Cell
attempt milestones close it canonically, and terminal state is appended rather
than inferred from the UI transcript. This keeps terminal states, history
ordering, provider replay, and action priority testable without starting
infrastructure.
For Web sessions, tool/cell-only replies receive a deterministic public action
notice that never exposes hidden reasoning or raw arguments. On successful
submission, the Gateway projects the structured output, completion bullets,
and actual Artifact-version delta into the final assistant message before the
terminal frame event; a provider cannot leave the user with an empty reply.
With Stage 1 trusted delivery enabled, every Artifact link in that final
projection names an exact immutable `version_id` through the shared server URL
helper's reserved `/api/v1/artifacts/versions/{version_id}` namespace. The
verified manifest and assistant message commit before the
link-bearing `text_chunk` is emitted. The default posture pins the same exact
versions without a manifest: each produced row is annotated with whether its
version's snapshot is present (stat only), an available one gets the exact
link, and an unavailable one says so and links the current file. One reader,
`CompletionDeliveryService.open_verified_snapshot`, serves that namespace in
both postures, so a link either resolves to bytes that match the version row
or answers `404 artifact_version_unavailable`; it never reads the live
workspace file. A read the daemon cannot prepare (no room to stage a large
one, no free descriptor) is neither: it answers a retryable
`503 artifact_read_staging_failed`.

### Auto Mode durable boundary after Stage 2

Stage 2 implements the data and projection foundation behind the default-off
`stage2_auto_run_storage` flag. SQLite is authoritative for Auto Runs, canonical
events, result/permission audit owners, findings, Repair Runs, and exact Repair
action-ledger bindings. Every fact carries root, branch, turn, and execution
identity. Checkpoints freeze an `auto_event_cursor`; fork/revert projects the
logical branch prefix while retaining abandoned physical tails for audit. Each
transition commits before its canonical WebSocket hint, so a lost socket is
recovered through REST/reopen rather than by replaying a side effect.

This is deliberately a storage stage. It does **not** invoke a Scientific
Reviewer, Repair Agent, or Permission Guardian, does not gate completion, and
does not resolve a permission. The `autonomous` selection still means one
bounded preset (`auto_fix` + `auto_review` + deployment hard ceilings),
not a permission tier. With the Stage 2 flag off, GET remains an explicit inert
projection and PATCH is refused. Imported history is always quarantined,
unverified, `off`/`user`, identity-remapped, and non-resumable.

The only Stage 2 event vocabulary is `auto_run_started`, `candidate_ready`,
`auto_audit_started`, `auto_audit_completed`, `repair_started`,
`repair_completed`, and `auto_run_terminal`. Both audit kinds share the audit
events and are distinguished by the closed subject pairs
`result_review/candidate_evidence_snapshot` and
`permission_review/approval_action`; aliases are rejected. Local Verified
projection revalidates the durable candidate, independent review envelope,
ordered findings, event hashes, and owner bindings on every read. An integrity
failure is shown as `failed` with `terminal_reason=safety_boundary`, never as
Reviewer unavailability or Verified.

The existing optional evidence Reviewer is a constrained single LLM call that
runs after the final answer and persists an ordinary review step. The turn does
not wait for it: the step opens in the turn, with its evidence gathered there,
and reaches its verdict on its own thread. It is not a completion gate and its
historical `auto_review` name is not the new Auto Mode.

#### Stage 3 Scientific Reviewer shadow

`OPENAI4S_STAGE3_SCIENTIFIC_REVIEW_SHADOW=1` records an independent V2
Scientific Review after the existing answer is already delivered. It does not
change user-visible completion, does not start Repair, and does not write the
formal workspace. The Reviewer receives only a frozen Evidence Snapshot: user
request, plan, candidate, structured completion, this-turn artifact versions
and checksums, cells, tool ledger, lineage, environment, source metadata,
adapter coverage, and every omission/truncation. Filename-only coverage of
PDF, image, structure, or table artifacts is incomplete and cannot pass.

The Reviewer identity is frozen as `profile_id + profile_revision +
(provider, base_url, model)` fingerprint for the run. `review_only` may use
the same model in a separately labelled independent session; `auto_fix`
requires a different fingerprint or records `review_unavailable` with
`reviewer_independence_unavailable` instead of claiming an independent
recheck. Plan turns are included. Scratch verification is isolated: no
network, no formal-workspace write, no MCP, no `submit_output`. Findings
must cite snapshot `evidence_refs`; a forged ref is itself a high finding.

#### Stage 4 completion gate

`OPENAI4S_STAGE4_REVIEW_COMPLETION_GATE=1` changes promotion order when result
review is selected: candidate → frozen snapshot → review → promotion. Streamed
prose and the composed answer are marked `provisional`. At the turn boundary
their exact concatenated bytes are written once as a canonical assistant row
with `review_status=candidate`, before the Reviewer is called. For a Stage 1
Artifact completion, the exact-version manifest and candidate row commit before
its links are exposed, but the delivery remains unpublished. A daemon lost
mid-review therefore reopens an explicitly unverified candidate rather than
losing the answer or presenting it as reviewed.

Promotion is a value, not just a veto: the gate returns the text that may be
delivered, which is how a Stage 5 repair reaches the user instead of being
computed and discarded. Verified is stamped only on the exact bytes the passing
review read; a repair the caller can no longer deliver, a mismatch between
delivered and reviewed text, and a delivery that fails after the review all
resolve to a non-verified terminal. A `pass` may become Verified; `issues`
become `completed_with_issues`; timeout/parse/provider failure after the
bounded retry is `review_unavailable`. The user still has the candidate
artifacts. With Stage 2 enabled, exact message content/verdict, completion
delivery publication, and the immutable Auto Run terminal are committed
together in one SQLite transaction. The CAS is scoped by message, root, branch,
frame, and original
candidate bytes; it never guesses the newest assistant row. Reopen reads that
durable assistant-row stamp, never a cached WebSocket badge or a root-only
setting.

#### Stage 5 auto-fix

`OPENAI4S_STAGE5_AUTO_REPAIR=1` with `result_review_mode=auto_fix` starts a
bounded Repair Run after issues. Repair uses a dedicated executor, not the
Reviewer. A repaired candidate is independently re-reviewed; it can be
Verified only when that fresh review also committed as durable proof. A repair
whose fresh proof cannot be persisted may still replace the incorrect prose,
but remains `completed_with_issues` and explicitly unverified. Unchanged finding
fingerprints or a spent repair budget also stop as `completed_with_issues`.
Identical Artifact bytes reuse the previous version. The Repair Agent cannot
declare Verified.

#### Stage 6 Guardian shadow

`OPENAI4S_STAGE6_GUARDIAN_SHADOW=1` records a non-executing Guardian judgment
on the exact action envelope of an `ask`. Human allow/deny still decides.
Guardian cannot create a standing allow. An action-hash mismatch fails closed.

#### Stage 7 Guardian enforcement

`OPENAI4S_STAGE7_GUARDIAN_ENFORCEMENT=1` lets an unattended Guardian resolve
only a non-dangerous deterministic `ask`, and only as a one-shot capability
bound to the exact action digest and run context. Hard policy denies retain
priority; no Guardian output can create a standing allow. Timeout, invalid
output, hash drift, audit failure, and the denial circuit all fail closed. The
credential-shaped workspace-target fence promotes an otherwise permissive
file rule to an audited `ask`: an attached human may decide it, while a
headless run is refused before Guardian rather than treating model review as a
credential bypass.

#### Stage 8 live Notebook and lineage

`OPENAI4S_STAGE8_LIVE_NOTEBOOK_LINEAGE=1` makes the live Notebook a first-class
execution path on the same kernel generation and FIFO coordinator. Agent, user
REPL, repair, and review scratch remain distinct owners.

Cell lineage does not need the flag. Host-side file reads (Python and R) are
kept on the Cell as `files_read`, and a read becomes an input→output lineage
edge to that Cell's outputs only when the bytes it read are provably one
version's ([`server/notebook_lineage.py`](../openai4s/server/notebook_lineage.py)):
the file is unchanged across the Cell by the capture snapshot's own identity,
the read named the file itself rather than a symlink to it, a bounded SHA-256
(8 MiB per file, 32 MiB per Cell; opened `O_NOFOLLOW | O_NONBLOCK`, regular
files only, re-checked after hashing) equals a version of this session's
Artifact at that path, head first then newest. There is no fallback to a
version by history order. Only versions the Cell owns (`version_created`,
`same_cell_merge`, or no kind on the default path) receive edges; a
`head_checksum_reused` version is another Cell's history. Everything else stays
observed but unlinked: a path the Cell wrote (read-then-write and
write-then-read alike), a file it created, an alias, an over-budget, unreadable
or concurrently changed file, bytes no version in the session holds. That is
absence of evidence, not absence of a dependency; a read-mode `open` counts as
a read. A rewritten path still links through read-time evidence: Python's
object provenance resolves a read when it happens (see *Object-level file
lineage* below), and `host.save_artifact(input_version_ids=...)` declares
inputs explicitly. The lineage route and the raw `.ipynb` export carry
`read_versions` and `unlinked_reads` beside `files_read`, the Provenance card
shows the two apart, and reviewer snapshots cite only edge-backed versions.
Until this was ungated, the default configuration erased every Cell's observed
reads, so provenance showed no inputs even for a plain `read_csv` → `to_csv`.

For outputs, the raw and the clean `.ipynb` both list, under each Cell that
ran, the version it left of every file bound to it (`output_versions`).

#### Stage 9 Artifact workbench

`OPENAI4S_STAGE9_ARTIFACT_WORKBENCH=1` turns Artifact viewing into a workbench:
bounded full-dataset CSV/Parquet sort/filter/page, text version diffs, PDF/HTML
comments bound to a version and locator and quoted into the next turn, and the
vendored Ketcher 3.7.0 editor saving a new version of the same Artifact.
Projections reject snapshots above 32 MiB with `413 artifact_too_large`; tables
also cap rows, columns, cells, and Parquet decoded metadata before materializing
the optional engine. Diffs use a lower 8 MiB-per-version/50,000-line bound
because sequence matching retains both inputs and matching state.

#### Stage 10 scientific connectors

ClinVar, PubMed, and ClinicalTrials.gov are in the science envelope by
default (G-116); `OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS=0` takes them out.
Empty results, 429s, and schema drift are honest errors. With the variable set
to `1`, a successful search also records query, endpoint, retrieved_at, source
checksum, and accessions on a versioned Artifact; that recording stays opt-in.

#### Stage 11 durable remote compute

`OPENAI4S_STAGE11_DURABLE_REMOTE_COMPUTE=1` turns the existing durable job
ledger into the product path: a restarted manager only reconciles, never
resubmits; cancel still names the exact receipt; harvest Artifacts record the
remote environment, input versions, job receipt, and checksums.

#### Stage 12 GA

`OPENAI4S_STAGE12_AUTO_MODE_GA=1` arms the GA kill-switch declaration. Auto
Mode remains default-off. Earlier stage flags stay independently opt-in. The
evidence table for Stages 0–12 lives in
[auto-mode-stage12-evidence.md](auto-mode-stage12-evidence.md).

Stages 3–12 add the durable supervisor/services around the provider-neutral
`AgentEngine`; the Engine itself remains unaware of Web review and permission
product modes. See [Auto Mode contract](auto-mode.md) for the exact entry,
recovery, projection, and safety rules.

The Stage 6/7 Guardian is downstream only of deterministic `ask`. Existing hard
policy, sandbox, egress, biosecurity, secret/credential, cost, action-digest,
and audit-persistence controls always keep priority and are never relabelled as
Guardian decisions. Their committed reason remains precise: policy setup,
budget exhaustion, unknown external outcome, safe rollback unavailable, loop
detection, or a hard/integrity `safety_boundary`. Selection precedence and the
fixed finite budgets are frozen in the Auto Mode contract.

#### Trusted Artifact delivery and capture observations

The Stage 1 flag-on path treats delivery as an ordered, fail-closed protocol:

1. Artifact capture streams the workspace file into a temporary snapshot,
   verifies that the source identity, size, and time did not change while it
   was read, fsyncs the bytes, and atomically publishes the immutable snapshot
   before the version row can reference it.
2. Completion accepts exact version identities only and re-reads each trusted
   snapshot through a regular-file descriptor, checking its recorded size,
   SHA-256, session, and project. A filename or mutable Artifact head is never
   a substitute for a missing version.
3. The final assistant message and its canonical verified manifest enter
   SQLite in one transaction under an idempotency key. Only after that commit
   may the Gateway emit the link-bearing `text_chunk`, carrying a stable
   `delivery_id`. A lost socket publication leaves a committed message that
   REST reopen recovers, plus a queryable delivery fact for explicit/future
   reconciliation with the same id. The delivery ledger does not drive
   automatic re-emission; the ordinary bounded WebSocket sequence buffer may
   replay it while the turn remains live, and terminal/restart recovery uses
   REST. A verification or audit failure publishes no success link.

Session packages carry the delivery ledger beside the exact Artifact snapshots,
but never reuse source identities or URLs. Import verifies the restored local
snapshots, rebuilds each local manifest/URL, and atomically rebinds the remapped
assistant message. An envelope without its ledger (or the reverse), a changed
byte claim, or a partial bind rejects the package instead of projecting a link
that cannot reopen.

Artifact versions and capture observations answer different questions. A
version answers “which bytes?”; an observation answers “which Cell captured
these bytes on this occasion?”. When a flag-on capture has the same SHA-256 as
the current head, it reuses that version rather than creating a fake new one,
while appending a root/project-scoped observation for the new producing Cell,
environment/source details, and input-version lineage. The reused version keeps
its original producer and provenance; the Notebook binder never adds an edge
onto it. Stage 1 consumes these observations for
the local delivery delta and exposes the latest version's scope-checked,
path-free observations/producer frame through the Artifact lineage projection.
That lets the Provenance UI identify a delegated child without pretending it
was a root Notebook Cell. Session-package, share-snapshot, and Artifact-ZIP
serialization still do **not** write a portable observation ledger in this
release; a client-side metadata export only mirrors the current local lineage
projection. The schema, bounds, and importer compatibility for a future
optional v1 file are frozen below. Do not infer portable observation
provenance from the local table, a share snapshot, or an Artifact ZIP.

##### Portable capture observations (schema freeze; export off)

This release does not enable export or import of capture observations. No
production path may write `artifact_observations.json`. The local
`artifact_capture_observations` table, the path-free lineage DTO, and
`lineage.json` edges remain unchanged. A future enablement may add one
optional schema-v1 file; it must not bump `PACKAGE_SCHEMA_VERSION`.

The file, when a future exporter is switched on, is
`artifact_observations.json` at the package root. It is listed in
`manifest.json` like any other member (`path`, `size`, `sha256`). Packages
that omit it remain valid v1. The document is:

```json
{
  "schema_version": 1,
  "observations": [ /* records, deterministic order */ ],
  "observations_sha256": "<sha256 of canonical {schema_version, observations}>"
}
```

`schema_version` must equal package schema 1. `observations_sha256` is the
hex digest of the canonical JSON of `{schema_version, observations}` — the
same construction `manifest_sha256` uses on its body. Unknown document keys
fail closed. A future successful import may add
`observation_imported_count` to the import result; current importers omit
the field, and clients must treat absence as zero. Observations are capture
occasions, not authorship, peer review, or a claim that the bytes are true.

The record whitelist is path-free. Import accepts only identities that
already exist in the same package, then remaps every one. The same
`version_id` may appear on more than one observation so two Cells that
captured the same bytes stay two occasions; `(version_id, producing_cell_id)`
and `observation_id` are unique inside the file.

| Field | Type | Required | Package entity / rule |
|---|---|---|---|
| `observation_id` | string, ≤512 | yes | New identity on import; unique in the file. Not a reused source id. |
| `artifact_id` | string, ≤512 | yes | `artifacts.json` `artifacts[].artifact_id`. |
| `version_id` | string, ≤512 | yes | That artifact's `versions[].version_id` in `artifacts.json`. A version that exists on a different packaged artifact is a cross-entity reference and is rejected. |
| `producing_cell_id` | string, ≤512 | yes | `notebook.json` `cells[].producing_cell_id`. |
| `capture_kind` | string | yes | Closed set: `version_created`, `same_cell_merge`, `head_checksum_reused`. |
| `filename` | string | yes | Basename only, matching the referenced version's filename. Validated as a safe artifact filename (no `/`, `\\`, `..`, or secret names). Not a filesystem path. |
| `created_at` | integer | yes | Capture timestamp. Copied, not remapped. |
| `frame_id` | string or null | no | `session.json` `source.root_frame_id` or `snapshots.json` `branches[].branch_id`. Absent/null is allowed. A delegated frame that is not a packaged branch is out of scope and is rejected. |
| `content_type` | string or null | no | Mirrors the referenced `artifacts.json` version. |
| `size_bytes` | integer or null | no | Mirrors the referenced version. |
| `checksum` | 64-hex string or null | no | Content SHA-256 of the bytes, never a path. |
| `env_snapshot_id` | string or null | no | `environment.json` `artifact_environment_snapshots[].snapshot_id`. Not a raw environment dump. |
| `source` | object, string, or null | no | Sanitized provenance envelope, the same member already carried on an `artifacts.json` version. Not remapped (it describes an event on the exporter's machine). |
| `input_version_ids` | string[] | no (default `[]`) | Each id is a `version_id` in `artifacts.json`. |
| `updated_at` | integer or null | no | Last local merge time. Copied, not remapped. |

Forbidden record fields: `path`, `snapshot_path`, `ordinal`, `kernel_id`,
`generation_id`, `project_id`, `root_frame_id`, Cell `code`, hooks,
credentials, and raw environment payloads. Presence of a forbidden field
fails closed. Extra keys outside the whitelist fail closed. Path leakage is
a dedicated error, not an unknown-key warning. Nested credential-shaped
bytes fail the same secret scan the rest of the package uses.

**Limits.** At most 100,000 observation records, and the file is at most
16 MiB (`16 << 20` bytes). Either bound fail-closes with
`SessionPackageError` before any Store write; the importer must not truncate,
skip the tail, or import a prefix. These bounds are tighter than the ZIP
entry cap (64 MiB) and match the existing `lineage_edges` count cap. A
future exporter that would exceed either bound must refuse the export.

**v1 optional-file rule.** Schema v1 already requires the current JSON set
and allows the manifest to list additional files. Unlisted ZIP members are
still rejected. A listed extra file is hash-checked and secret-scanned, then
ignored by the current importer. The only extra name a future observation
consumer may read is `artifact_observations.json`; any other listed extra
file stays ignored.

**Compatibility probe (real old importer, this commit).** Two packages were
driven through `SessionDomainService.session_import` /
`SessionPackageService.import_bytes` — the production schema-v1 importer, not
a copy of it:

| Package | Old importer outcome |
|---|---|
| Schema v1, no `artifact_observations.json` | Imported. Quarantined view-only session. No `observation_imported_count`. |
| Schema v1, manifest lists `artifact_observations.json` | Imported. Extra file ignored. Zero observation rows written. |
| Unlisted extra ZIP member | Rejected (`session package contains unlisted files`). |
| Listed extra file with a Bearer-token canary | Rejected (`session package contains secret material`). |
| Listed extra file with `path` / `snapshot_path` and no secret shape | Imported; extra file ignored; zero observation rows. |

**Conclusion: `v1 可安全启用`.** The old importer ignores a well-formed listed
optional file and still imports a package that lacks it. It does not crash,
and it does not consume observations. A future exporter may add
`artifact_observations.json` without breaking current recipients. Enablement
is still blocked on implementing the whitelist, remapping, 100,000 / 16 MiB
fail-closed checks, and share projection; this release must not write the
file. Evidence: `test_old_importer_accepts_v1_package_without_artifact_observations`,
`test_old_importer_ignores_listed_artifact_observations_file`,
`test_portable_observation_v1_enablement_conclusion`.

###### Threat model

Three attacker capabilities matter at this boundary. Each fails closed
before write; a rejected import rolls back like any other package fault.

1. **Cross-entity ID remapping.** The attacker authors
   `artifact_observations.json` so that `artifact_id`, `version_id`,
   `producing_cell_id`, `frame_id`, `env_snapshot_id`, or
   `input_version_ids` name identities from another session, mix an
   artifact with a version that belongs to a different packaged artifact, or
   reuse a source id so import collides with a live local row.
   *Mitigation:* every reference must resolve inside the same package graph
   (`artifacts.json` / `notebook.json` / `session.json`+`snapshots.json` /
   `environment.json`). `version_id` must belong to the named `artifact_id`.
   Import allocates new `observation_id` values and remaps every accepted
   reference through the same maps the rest of the package uses. Source ids
   never become live local ids.

2. **Scope closure.** The attacker plants a frame, branch, environment, or
   input version that is not in this package — a sibling project, a
   delegated child frame that was never exported, or a version the artifact
   exporter excluded as secret/unavailable — hoping import will attach the
   observation to whatever those ids happen to mean on the recipient.
   *Mitigation:* the allowed frame set is exactly
   `source.root_frame_id ∪ branches[].branch_id`. A delegated `frame_id`
   that is not a packaged branch is out of scope. Excluded artifacts take
   their observations with them: an observation pointing at a version the
   package omitted is rejected. No global or cross-session lookup. Share
   projection, when later enabled, shows only producer/capture metadata that
   survived this closure; it still does not treat an observation as
   authorship.

3. **Path and secret leakage.** The attacker (or a buggy exporter) puts
   `path`, `snapshot_path`, absolute workspace paths, kernel generation
   dumps, or credential-shaped bytes into the optional file, or relies on
   an old importer that does not parse the file to smuggle them through.
   *Mitigation:* the whitelist omits path fields; their presence is a
   dedicated fail-closed error, not an unknown-key warning. Filenames pass
   the existing safe-artifact-filename check. The current importer already
   secret-scans every extra file as raw bytes (`_contains_secret_bytes`)
   and rejects the archive. A future consumer additionally runs
   `_assert_secret_free` on the parsed document. Kernel state, hooks, and
   raw environments are not in the whitelist. Canaries:
   `test_old_importer_rejects_secret_canary_in_optional_observation_file`,
   `test_portable_observation_path_canary_fails_closed`,
   `test_portable_observation_malicious_references_fail_closed`.

Truthful capture also requires exclusive authorship of the shared workspace.
With Stage 1 enabled, one per-session coordinator admits foreground capture,
independent background kernels, and person-facing Artifact mutations as three
mutually exclusive lifetime classes. Synchronous delegated children may nest
under the owning foreground thread; asynchronous/fanout delegation is refused
before work starts. Background admission spans worker creation through kernel
cleanup, and an external mutation spans its durable write and final event.
Session/branch/project lifecycle writers use the same root-stable execution and
turn barriers, including state-replacement and deletion tombstones, so a stale
`SessionState` cannot regain the workspace. Frameless uploads have no session
state; a separate global reader/deletion barrier covers their shared `uploads/`
namespace through project-row deletion and confined file cleanup. Flag-off
paths preserve the previous admission behavior.

#### Runtime evidence in Session packages

A package used to carry what a session said and produced, and nothing about
how the runtime behaved around it, so a report that arrived as a package was
still finished from the reporter's SQLite file (#174 rebuilt a stream stall
from `messages` timestamps and `host_call_log` by hand). Export now adds
optional, manifest-listed members, collected by
`server/package_runtime.py`. They ride the listed-extra-file rule above: a
schema-v1 importer hash-checks and secret-scans them, then ignores them.

| Member | What it records |
|---|---|
| `runtime/environment.json` | Exporting process: version, install channel, Python, platform with a numeric kernel release and a WSL flag, posture knobs from a closed vocabulary. The session's resolved model configuration (the `_llm_cfg` a turn dispatches under): provider, wire, model, streaming, read/total timeouts, output limit, the effective capabilities `chat()` applies — a local endpoint drops native tool calls — and the profile's probe receipt. The endpoint is a class (`loopback`/`private`/`hostname`/…), whether it is the provider default, and a truncated origin fingerprint; never the URL. |
| `runtime/frames.json` | The frame tree, delegated children with their status and stop reason, each child's own Action Ledger (rooted at the child frame, so never in `ledger.json`), child kernel generations, and which frame ran each Notebook Cell (`notebook.json` stays frame-free). A child's `error`, stored as `str(exc)`, travels as a kind, a length and a fingerprint; its model-endpoint override as endpoint facts; a free-text stop reason as `text`. |
| `runtime/activity.json` | Every activity card of the root and its children with `created_at` and `updated_at`, not only review cards. A card that names a file the artifact filter refuses by name (`.env`, `credentials.json`, `*.pem` …) keeps its kind, title, status and times, with input and output withheld; so does such a child-ledger entry. |
| `runtime/host_calls.json` | The newest 20,000 `host_call_log` rows plus per-method call and failure totals over all of them. An `args_preview` is withheld when it or the row's resource keys (which hold the path in full) name such a file, and when a `write_file`/`edit_file` preview was truncated: argument order is the caller's, so the 500-character cut can drop the path and keep the body. |
| `runtime/permissions.json` | Permission requests without `payload`, `pattern`, `message` or `resolution_context`. |
| `runtime/compactions.json` | Compaction archive metadata and summaries, never the compacted slices. |
| `runtime/compute_jobs.json` | Remote compute jobs the session's workspace submitted (a job's only link to a session): status, exit code, the closed `termination_reason`, event kinds and times; the free-text `reason` as a kind, a length and a fingerprint. The host alias is fingerprinted; remote paths, process ids, receipts and event payloads stay behind. |
| `runtime/collection.json` | Per-section status. A section that cannot be read is recorded `unavailable` with its error category; one that still holds secret material after redaction is `omitted`. Neither fails the export. |
| `runtime/diagnosis.json`, `DIAGNOSTICS.md` | The content-free diagnosis below. |

Two records are captured at runtime for this. `ChatModel` measures every
provider call from outside — wall time, stream delta count with first and
last arrival, transport attempts, retry wait and the closed code an earlier
attempt was retried after — and the Action Ledger stores it as a
`model_call` event on the group the reply produced. Reducers select events
by type, so replay, the progress circuit and branch projection skip it, and
the Timeline projection drops it. A failed call produced no group; its
telemetry rides on the exception into the turn's terminal event, whose
`error.detail` now holds a content-free failure record: category, the
`error_class` fingerprint the daemon log also carries, the type chain,
stable LLM codes and flags (`output_committed`, `retryable`,
`llm_not_started`), and code locations inside `openai4s/` (stdlib frames by
relative path, anything else by base name). Never `str(exc)`.

`openai4s/package_diagnosis.py` reads a package with the standard library
only, like `evidence.py`, and writes one row per turn plus findings: stop
reasons with the failing call's own clock ("57 deltas, last at 12 s, then
nothing for 600 s"), no-progress trips with repeated tools, parse errors and
empty argument strings, tool results that came back as errors, Cell
exception types, abnormal kernel generations, degraded sandboxes, failing
host methods, cards left running, children's outcomes, withheld
permissions, remote jobs that did not deliver, retries and output-limit
truncation. Each `request_id` is printed beside the tag an
`openai4s diagnostics` bundle uses for it (`<redacted:…>`, the same
fingerprint), so a maintainer holding both can match a failed turn to its
log lines. Strings a package supplies are stripped of control characters
before they reach a terminal. It reproduces no message,
argument, Cell source, output, path or URL; it does name the model, the
provider and tool names. `openai4s inspect-package` runs it after the
integrity check and, because it derives turns from the ledger and messages,
it also diagnoses packages exported before `runtime/` existed.

The one member an importer reads is `runtime/activity.json`. When present it
is validated before any write (bounded count, kind shape, text and payload
size, timestamps, secret scan) and the source root's cards are restored with
their original timestamps — the transcript interleaves cards and messages by
`created_at` — with Cell, Artifact and version ids remapped and `running`
cards stopped. A malformed member rejects the package. Without it, import
restores review cards from `review.json` exactly as before.

## The `host` singleton

Inside the Python science kernel, audited Host capabilities are exposed through
the in-kernel `host` singleton
([`openai4s/sdk/host.py`](../openai4s/sdk/host.py)):

```python
host.web_search(...)   host.web_fetch(...)   host.web_download(...)   # networked tools
host.materialise_artifact(version_id)                                 # D3: copy in, never read in place
host.bash(...)          # shell — runs INSIDE the kernel process, never on the host
host.read_file / write_file / edit_file / grep / glob / list_dir     # filesystem (workspace-jailed)
host.llm(...)          host.delegate(...)    host.collect(...)       # models & sub-agents
host.science.list_databases(...) / search(...)                       # structured public science APIs
host.compute.create(...).submit_job(...)   host.fold(...)            # remote GPU (BYOC) + folding
host.save_artifact(...) host.artifacts(...) host.view_image(...)     # versioned artifacts
host.skills.*  host.env.use(...)  host.mcp.call(...)  host.query(...) # skills, envs, MCP, read-only SQL
host.submit_output(...)                         # scientific-cell completion
```

## Key design points

- **Lazy persistent namespaces** — a Tool/Finalize-only CLI run or Web session
  does not spawn Python or R; the first Cell starts only its selected language,
  whose namespace then persists across Cells until stop, restart, crash, idle
  release, or the end of a one-shot CLI run.
- **Append-only Action Ledger** — provider declarations, canonical tool
  results, and terminal events are append-only. Execution attempts, usage, and
  kernel generations keep durable lifecycle records that may update in place;
  all remain independent of chat and Notebook projections.
- **stdout/stderr captured** so `print` never corrupts the protocol wire; **per-cell linecache tags** give accurate `error_lineno`.
- **Synchronous host RPC mid-execution** — `host.llm(...)` blocks the cell, the host services it, the cell resumes.
- **`getrusage`-based accounting** (wall / cpu / peak_rss) per cell.
- **Bounded-depth delegation** — `host.delegate(...)` spawns concurrent sub-agents running the same loop (fanout cap 48, session cap 1000); children at `MAX_DEPTH` (4) become leaves that cannot re-delegate. Under the opt-in Stage 1 trusted-delivery boundary, Web children share one workspace and capture authorship from exact Cell brackets, so asynchronous and fanout delegation fail closed before budget reservation; single synchronous children and nested synchronous chains remain available. Flag-off and standalone delegation retain their existing parallel behavior. A child's `model` override may change the model id freely, but may move the child's `(provider, endpoint)` only to a destination the install has configured (a saved model profile's, or a provider's own endpoint), and the child then takes that destination's credential — never the parent's; an unconfigured endpoint is refused before budget is reserved (`openai4s/agent/child_model.py`, see `docs/security.md`).
- **Context compaction** — older turns are summarized past a token threshold; raw slices archived to disk.
- **One scientific writer per session** — a FIFO execution coordinator exposes
  an exact owner, queue positions, and scoped cancellation; interrupts target an
  execution ID, owner, and frozen kernel lease rather than a session-global PID.
- **An interrupt reports whether it was delivered.** One SIGINT ends one cell
  and never the worker: a signal the worker cannot raise yet is latched and
  paid at the first instruction of user code, and an idle worker swallows one.
  What the host cannot promise is arrival — `KernelSandbox.send_interrupt`
  returns True to mean "this adapter owns delivery", and six of its branches
  own it while sending nothing (no pidfd support, no pinned bubblewrap
  identity, a worker that exited between being pinned and being signalled).
  `Kernel.interrupt()` therefore returns an `InterruptDelivery`, falsy when
  nothing was delivered and carrying the sandbox's own diagnosis of why;
  `host.exec_interrupt(...)` surfaces it as `interrupt_undelivered`. The
  alternative is what it replaced: a cancel API answering the same silence for
  "the cell stopped" and "nothing was sent, and repeating this will send
  nothing again".
- **The worker owns its session.** A local kernel spawns with
  `start_new_session=True`, so a signal aimed at the daemon's process group is
  not also aimed at every cell running under it — the isolation Linux +
  bubblewrap already had from `--new-session`, which made signal semantics
  depend on whether bwrap happened to be installed. None of this system's own
  paths are group-scoped; every interrupt, kill, restart and abandon targets
  one pid. What the session buys is the other direction: the worker's group is
  captured at spawn, so `kill` can go through the same stop ladder as every
  other long-lived child and reap the cell's own subprocesses. That was not
  merely missing before, it was unaddressable — `os.getpgid(worker)` *was* the
  daemon's group. `openai4s run` installs a SIGINT handler that does what the
  terminal's group-wide Ctrl-C used to do, so the CLI loses nothing.

The engine is **pure Python stdlib**: the kernel is a subprocess speaking a hardened JSON-per-line protocol, the LLM client speaks OpenAI Chat-compatible, OpenAI Responses, Anthropic, and Gemini wires over `urllib`, and the daemon is `http.server` + a hand-rolled WebSocket — no framework, no third-party dependency in the core. Provider identities and model-profile presets live in validated process-local catalogs above those four adapters, so a deployment can add an endpoint or model without adding a router branch; a genuinely new wire still requires a focused adapter.

At spawn, each worker environment is rebuilt from a strict allowlist rather
than copied from the daemon, so provider/API/cloud secrets and loader injection
variables do not cross into Python, R, or their subprocesses. A pure-stdlib OS
sandbox adapter wraps kernels with Seatbelt on macOS or bubblewrap on Linux,
write-confines them to workspace/private temp, and blocks raw network by
default. `auto` mode degrades visibly if its real self-test fails;
`OPENAI4S_KERNEL_SANDBOX=enforce` fails closed. Durable approval and the
generation-bound one-shot `host.bash` capability are separate policy layers;
see [Security](security.md).

Durable approval preserves the decision, not a Python call stack. A live
decision resumes the exact blocked gate. After daemon restart, the surviving
request is surfaced directly from SQLite; approval records an argument-free
`permission_resolution` Action Ledger marker, states that the old operation
did not execute, and requires an explicit fresh continuation/replan. A
restart-only `once` grant is exact to conversation/tool/target, expires after
15 minutes, and is atomically consumed only by a matching fresh `ask` action.
Stored approval payloads are never replayed as execution arguments.

## Native JSON control tools

[`openai4s/tools/`](../openai4s/tools) defines every deterministic control
operation as a named `Tool` class, following the CoreCoder-style explicit
catalogue. Each class keeps its public name, schema, safety policy, and real
`execute()` behaviour together in the corresponding file. `TOOL_TYPES` is the
single ordered composition root; the LLM adapters translate its instances to
OpenAI Chat, OpenAI Responses, Anthropic, or Gemini wire formats. Provider
responses normalize to one lossless tool-call type containing the local ID,
wire ID, raw arguments, parsed arguments, parse error, and opaque provider
metadata.

The control executor routes each valid call through the same `HostDispatcher`
as in-kernel `host.*`, so permissions, egress, injection screening, activity
events, and audit logging remain shared. It writes one canonical `role=tool`
history item for every call, including parse errors and calls rejected by the
per-turn limit. The assistant declaration plus all of its tool results remain
an atomic group during context compaction.

A leading lane of class-declared read-only calls may run in bounded parallel
waves when their resource keys do not conflict. The first mutating or unknown
call is a barrier, later calls stay sequential, and results are written back in
the provider's original order. Parallel completion order therefore never
changes the canonical history group.

There is deliberately no registered shell tool and no registered
`submit_output` tool. `finalize_response` is also not a registry `Tool`: its
closed schema and execution live in `agent/finalize.py`, so plugins cannot
replace the Engine's terminal contract. Shell runs only inside the Python
kernel, and real scientific work continues through persistent Python/R cells.
The old fenced `tool`-block parser remains a
silent compatibility path for saved prompts and older clients, but it is no
longer advertised to the refactored agent.

## Task modes and code-deliverable evidence

A turn carries one of three task modes — `analysis_run` (the default and the
historical behaviour), `reusable_pipeline`, or `codebase_change`. The mode is
selected explicitly (the Web `task_mode` body field, `openai4s run --mode`) or,
absent a selection, classified conservatively from the request text by
`agent/task_modes.py`: a mode needs both a target and an action signal, so one
topic word never leaves the default. A non-default mode appends its own prompt
fragment to that turn's user message — the same per-turn seam explore mode
uses, so the seeded system prompt and the durable message row are untouched —
and the fragment carries a scoped override of the "working directory holds only
deliverables" clause, because in these modes the source files *are* the
deliverable.

Only an **explicit** selection changes what completion means; a detected mode
is advisory (its fragment says so) and never gates completion, because words
like `code` and `rerun` are common in this product's own domain and a
classifier false positive that armed the requirement would refuse an honest
completion — advice-only answers included. When a code mode is selected
explicitly, `host.submit_output(...)` and `finalize_response` both accept
`source_files`, `entry_points`, `architecture_summary`, and `test_evidence`,
and `host/code_evidence.py` requires and verifies them before either door
commits. Files must resolve inside the run's evidence roots, match a declared
sha256, and be registered artifacts; a Python entry point must `compile()`
from its own bytes and is never executed; and each test command names the cell
that ran it, whose stored status and recorded stdout — never the model's
description of them — decide whether it passed, and whose action group must
also hold a successful `host.bash` receipt for that exact command string (a
test run through `subprocess`, or merely printed, has none). That receipt is
the kernel worker's own report of the string's exit status: `host.bash` runs
inside the Cell's kernel process with the Cell's `PATH`, cwd and in-process
state, and the Host authorizes and audits the command but never executes it.
So the receipt catches a test that was not run, was only printed, or failed; it
is not proof against a Cell that deliberately fakes the runner. The
model learns the Host-minted cell id from the `[cell id: …]` line that heads
every Observation while the contract is armed (Web and CLI alike), and the
explicit mode fragment names `host.bash` as the runner and the four fields as
keyword arguments of `host.submit_output`. A detected mode's fragment keeps the
same structure guidance but swaps in an advisory completion that teaches
neither the runner nor the cell id — its Observations carry no id, and nothing
pre-authorizes `host.bash` for it. So that this contract is satisfiable outside
the Web gateway (which records every cell itself), a root CLI `Agent` running an
explicit code mode installs the same cell recorder delegated children get,
writing its cells to `execution_log` under its own frame with `origin="agent"`;
every other CLI run keeps its historical no-rows behaviour. The receipt still
needs `host.bash` to be authorized, and a headless run has no one to ask: the
operator pre-authorizes each exact test command string with `openai4s run
--allow-test-command CMD` (a conversation-scoped, glob-escaped `bash` allow
rule), and when no channel, rule, or unattended policy could authorize
`host.bash`, `openai4s run --mode reusable_pipeline|codebase_change` refuses
before the first model call instead of spending every turn on a contract it
cannot meet. An `analysis_run` completion is unchanged.

Scientific database breadth does not expand the model's tool count. The
registry exposes only `science_list_dbs` and `science_search`; a connector
service normalizes Zenodo, UniProt, RCSB PDB, Ensembl, ChEMBL, PubChem, arXiv,
OpenAlex, STRING, BindingDB, Crossref, Europe PMC, bioRxiv, medRxiv and GEO
records behind that pair, plus ClinVar, PubMed
and ClinicalTrials.gov unless `OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS=0`. The same operations are available as
`host.science.*` for loop/join-heavy code cells. Fixed HTTPS endpoints still
pass through the normal network switch, SSRF and redirect guards, egress
allowlist, permission/audit envelope, and untrusted-output screening. See
[Scientific database connectors](science-connectors.md).

Every search result carries a **provenance envelope**: the database, the exact
request, the filters, when it was fetched, the normalization version, and a
SHA-256 of the bytes upstream actually returned (per request, in the order
made, plus one combined digest). Pass it to
`host.save_artifact(..., source=result["provenance"])` and it is stored on the
artifact *version* — a property of that version rather than the artifact,
because rerunning the same analysis a month later produces the same file from
a different retrieval. It travels into an exported session package unchanged,
and is deliberately not remapped on import: it describes an event on someone
else's machine.

Two questions decide whether retrieved data is evidence, and neither could be
answered before: *when was this true* (a public database is a moving target, so
without a timestamp a changed result and a changed analysis are
indistinguishable) and *was it the same bytes* (without a response hash, a
rerun that quietly returned something different reads exactly like one that did
not).

Native `Tool` classes that declare `writes_files=True` are wrapped by the Web
adapter in a per-call workspace transaction. Every write/edit is diffed and
registered as a versioned Artifact immediately, including repeated edits to
the same path. This wrapper exists at the model control-tool boundary—not in
`HostDispatcher`—so an in-kernel `host.write_file()` is still captured exactly
once by its scientific Cell transaction and retains Cell provenance.

`HostDispatcher` is the shared orchestration envelope, not the implementation
home for every capability. It retains Host-RPC argument decoding, permissions
and human approval, audit/replay recording, injection screening, and activity events,
then calls the selected class with a `ControlToolContext`. File tools are typed
against the workspace path port; environment tools are typed against the
active-runtime hooks. This is a maintainable API boundary for trusted built-in
code, not an in-process security sandbox. [`host/files.py`](../openai4s/host/files.py)
owns path confinement and late-bound session workspace selection, while
read/write/edit/glob/grep/list behaviour stays in the corresponding tool
classes.

To add a built-in control tool, define one `Tool` subclass with `execute()` and
add its type to `TOOL_TYPES`; plugins may call `register_tool()` during
application bootstrap with a new, non-conflicting host method. The dispatcher
resolves it generically, so no new `_m_*` branch is required. New tools require
permission by default and may declare their permission target, direct
secret-path argument, and untrusted-output screening policy on the class.
Network tools must enable result screening before registration succeeds.
Model-originated calls use `Tool.invoke()` and must never call `execute()`
directly, so class extensibility cannot bypass the shared policy envelope.
Runtime hot-unload is intentionally unsupported.

## Backend ownership

The public compatibility files are composition boundaries, not catch-all
implementation files. New behaviour goes to the owning class below:

| Boundary | Owns | Implementations |
|---|---|---|
| `agent/` | the single provider-neutral outer loop and action routing | `AgentEngine`, actions, ports, local/Web adapters |
| `tools/` | JSON control-plane schema, policy, and behaviour | one named `Tool` subclass per capability; `TOOL_TYPES` is the only built-in instantiation point |
| `host_dispatch.py` | permission, approval, audit/replay, injection screening, and RPC routing | thin `_m_*` compatibility adapters |
| `host/` | host capability behaviour | LLM, files, completion, data/lineage, delegation, progress, skills, MCP, endpoints, credentials, remote capability/science services |
| `sdk/` | worker-facing `host.*` API | compatible host facade plus the independent compute namespace/job handles |
| `store.py` | one SQLite connection, schema, migrations, query guard, and public facade | forwards domain operations without duplicating SQL |
| `storage/` | persistence behaviour and transaction boundaries | frame/artifact/capture-observation and completion-delivery repositories plus Action Ledger, attempts, kernel generations, approvals, capability state, snapshots/branches, recovery, metadata/settings, plan/review, connector, and memory repositories |
| `server/` | persistent Web-session operations | execution coordinator, Cell/artifact/delivery transactions, Timeline, session domain/checkpoints/recovery/export/renderers, plan/review/skills/title; `gateway.py` exposes the currently wired subset over stdlib HTTP/WebSocket |

### Schema versioning

The database carries its version in `PRAGMA user_version`, with an auditable
record in `schema_migrations(version, name, checksum, applied_at)`; read both via
`Store.schema_state()`. Migrations live in
[`storage/migrations.py`](../openai4s/storage/migrations.py) and run inside one
explicit transaction, so **a database is either fully at version N or still fully
at version N-1** — an interrupted upgrade leaves no in-between state, and
re-running is safe. An upgrade integrity-checks first, backs up the file with
SQLite's backup API (kept on failure, removed on success), and refuses to migrate
a database that is already damaged.

Version 1 is the legacy baseline: the historical catch-up pass that used to
re-probe every table on *every* open. Retrofitting a version onto databases that
never had one works because that pass is idempotent by predicate — it adds only
absent columns and every backfill is guarded by a `WHERE` selecting only rows
that still need it. So it converges once, gets stamped, and is never re-derived
again. To add a migration: write the step, register it in `Store._migrate`'s map
under the next number, and bump `SCHEMA_VERSION`. Steps must not commit.

The PRAGMA policy is documented in `Store._apply_pragmas` so the reasoning is not
lost. `journal_mode` is `TRUNCATE` (a database another tool switched to WAL stays
in WAL), still the rollback journal: a commit cuts `openai4s.db-journal` to zero
bytes instead of deleting it, so the file stays beside the database for the Linux
kernel sandbox to mask (bubblewrap can mask only a file that exists when a
kernel's command is built). It is not WAL: WAL is the
usual answer to the real multi-process access here — `openai4s run` and
`openai4s init` open the database from their own process — but measurement showed
no reader blocking to fix, and changing a live database's on-disk format on
folklore is a bad trade. `synchronous` stays FULL because this database holds
an audit ledger. `foreign_keys` is ON. DataPro index entries are the first rows
to use it: each references its batch with `ON DELETE CASCADE`; lifecycle
repositories still delete both explicitly so upgraded or externally opened
databases remain correct as well.

Repositories share the `Store` connection and `RLock`; services use narrow
ports or late-bound providers for replaceable session state. Compatibility
facades keep existing imports, SDK calls, REST/WS payloads, and saved databases
working while making each algorithm directly testable. See the
[backend extension guide](backend-extension-guide.md) for the required path for
new tools, host capabilities, persistence, and Web-session behaviour.

Store and Skill lifetimes are explicit. `Store.close()` is idempotent and
removes only itself from the process cache; a later `get_store()` for the same
database path creates a fresh connection owner. Long-lived default
`SkillLoader` instances therefore resolve capability repositories through the
current Store generation rather than retaining a closed repository. Bundled
Skills stay under `skills/` and win collisions; all Host/Web-authored documents
are confined to `<data_dir>/user-skills`. Host authoring preserves the
`draft → personal` lifecycle, while Web Customize documents retain `user`
origin and cannot claim a trusted bundled origin.

## Session kernel ownership

Each Web session owns one [`KernelSupervisor`](../openai4s/kernel/supervisor.py)
with independent, lazy Python and R slots. The supervisor never executes code
and never reads a protocol frame: each `Kernel` remains the sole synchronous
reader for its worker. It only owns lifecycle identity, active-environment keys,
manual-stop state, a session-monotonic ordinal, and a durable UUID generation
identity.

Lifecycle replacement is build-first. A new worker and its dispatcher must be
live before the session publishes them and shuts down the old pair, so a failed
environment switch leaves the usable runtime intact. Every user turn, Notebook
cell, lifecycle operation, and recovery operation holds an exact FIFO execution
ticket. Stop/cancel targets that ticket's owner and frozen lease; cancelling a
queued writer never interrupts the current writer. The watchdog freezes a
`KernelLease` and uses identity-checked kill/restart/abandon operations,
preventing a stale helper from
damaging a newer worker. Python sidecar bootstrap runs once per new generation,
outside the supervisor lock; R never runs Python bootstrap.

Watchdog policy lives one layer higher in
[`execution/watchdog.py`](../openai4s/execution/watchdog.py). It is a pure,
protocol-neutral boundary: timeout budget, permission-pause accounting, exact
interrupt, hard recovery, and bootstrap callback are inputs; WebSocket events,
SQLite logging, artifacts, and `host.submit_output()` are deliberately absent.
Finishing a watched Cell only yields an observation. Completion emitted from
inside that Cell is recognized only through the signal set by
`host.submit_output()`; the separate Engine-owned `FinalizeAction` never enters
the watchdog or starts a kernel and may be accepted on a later model step.

[`server/cell_run.py`](../openai4s/server/cell_run.py) owns the Web cell
transaction: allocate identity, prepare the language runtime, emit the existing
Notebook stream, apply the safety gate, execute through the watchdog, capture
figures/files, and finally append the execution log. Its request/result values
live in [`execution/models.py`](../openai4s/execution/models.py). This ordering is
intentional: even when `host.submit_output()` fires mid-cell, artifact capture
and logging finish before control returns to `AgentEngine`, which then observes
the completion signal. The transaction-allocated cell ID is passed into the
kernel execute frame, so worker provenance, captured artifacts, and the
execution log share one identity; background and system cells that are outside
this transaction continue to receive independent kernel-generated IDs.
The direct protocol-only `host.submit_output(...)` Cell still executes through
this complete transaction and remains in the raw audit log. It is not a
scientific analysis step, so its live source is suppressed and the Notebook
projection filters it out. A Cell that computes, reads, writes, or prints in
addition to submitting remains visible.

Every allocated Python/R Cell transaction also receives a positive,
session-monotonic `state_revision`. The current implementation deliberately
shares the durable Cell ordinal, while naming it separately in storage and on
the wire so a display index is not confused with a recoverable object snapshot.
The revision is persisted on the execution attempt before language preparation;
successful, refused, interrupted, unavailable-runtime, and worker-failure rows
retain the same revision in the execution log. A background Cell has no attempt.
It gets its revision when it ends, on the job's own thread, together with its
row in the execution log. In both cases the Store takes the next revision in the
step that writes it down (`next_revision=True`). A caller that read the cursor
first and wrote the number afterwards would share it with a Cell that started or
ended in between, and the log would then refuse one of the two. Live
`notebook_cell_start`/`notebook_cell_finished` events and reopened Notebook
entries carry that revision plus the exact worker `generation_id`. Reopened
generation identity is joined from the immutable execution-attempt association,
never inferred from `kernel_id` text. An older revision may therefore be shown
as stale relative to the current session cursor, but this does **not** claim its
Python/R variables can be inspected or restored.

[`server/artifacts.py`](../openai4s/server/artifacts.py) owns the durable
workspace side of that transaction: deliverable diffing, Python figure export,
environment/provenance snapshots of the producing cell, version registration,
immutable byte snapshots, and restore. In the Stage 1 flag-on path it freezes
and verifies the snapshot before registration and asks the repository to reuse
an identical current head while retaining a separate capture observation.
Kernel system execution, remote provenance draining, event transport, and HTTP
serialization remain injected Gateway ports, so the manager has no dependency
on `SessionRunner`, `HostDispatcher`, or `WSHub`.

A foreground Cell, background Cells and sub-agents can change one workspace at
once, and a diff does not tell whose work a change is. What the dispatcher learns
about a run while it serves the run's `host` calls
([`host/run_evidence.py`](../openai4s/host/run_evidence.py): where results were
computed, which files the run surely wrote) therefore travels with the result of
that run. A file names the machines that one run used only if that run is known to
have written it and no other did, or if it changed during a foreground Cell that
nothing else ran beside.

Artifact ownership separates three identifiers: `frame_id` is the actual
producer (including a delegated child), `root_frame_id` is the session and
artifact-collection boundary, and `project_id` is inherited from that root.
The Store resolves this scope from the frame tree for every write; Web session
state uses the same resolver. Additive startup repair corrects historical child
frames/artifacts that were accidentally assigned to `default` or to a child as
their collection root, while unframed legacy uploads keep their old scope.

Object-level file lineage starts inside the Python worker, where the real
execution cwd is known. [`kernel/provenance.py`](../openai4s/kernel/provenance.py)
normalizes reader/writer arguments to an absolute identity path plus a
filename relative to the kernel's stable execution root before calling
`prov_resolve_path` or `prov_record`. A later `os.chdir()` changes where a
relative path resolves but not the artifact namespace root. The Web and CLI
runtime adapters also inject their workspace, interpreter, and environment into
independent background-kernel factories, so the host never guesses where a
relative path came from. Store lookup first matches an exact frozen
`snapshot_path` -- what `host.artifact_path(version_id)` returns -- so a read
of an older version keeps that version even after the live path moves on.
Then it uses the exact live path, then a physical-path fallback (over live and
snapshot paths) for legacy relative rows. A path names the newest version
recorded there, not what the file holds now, so `prov_resolve_path` returns a
live-path match only while the file's bytes hash to that version's checksum,
through the Notebook binder's bounded read (8 MiB, no follow, no block); a
snapshot path or a session-staged copy stays exact, compared as the same
physical file, so a symlinked data directory keeps it exact. Otherwise the read is
untagged: after a checkpoint revert restores V1's bytes under a path whose
newest row is V2, a read is not tagged V2, and a symlink alias is never
followed. An unchanged live file is hashed once per session and identity
(device, inode, size, mtime, ctime) only on a filesystem whose kernel owns the
ctime: ext2/3/4, XFS, Btrfs, tmpfs, ZFS and F2FS on Linux, APFS and HFS+ on
macOS. The type is the one listed for the longest mount point holding the
file, in `/proc/mounts` or the `/sbin/mount` listing, each read once per
process, and that mount must be on the file's own device. Everywhere else
every read hashes the file again: FAT and exFAT (macOS reports their mtime as
the ctime), network and FUSE mounts, other platforms, a failed lookup, WSL,
overlayfs, `OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT=1`, and within 2 s of the
file's last change.

Pandas object tags also follow `DataFrame.groupby` / `Series.groupby`, column
selection, and `agg` / `aggregate` / `count` / `size` / `sum` / `mean` / `min` /
`max` results. Only known parent, direct operand and result tags are forwarded;
scalar options (`None`, bools, numbers, plain strings) contribute none, because
CPython shares those objects by identity. The normal pandas values and
exceptions remain unchanged. This is bounded operator coverage: every other
GroupBy method (`median`, `std`, `first`, `nunique`, `describe`, ...), group
iteration and `get_group`, `apply`, `transform` and hidden reads inside
user-defined functions are untracked. Use `host.save_artifact(input_version_ids=...)`
when those unsupported transformations require explicit input declarations.

## Standard-profile readiness admission

[`kernel/readiness.py`](../openai4s/kernel/readiness.py) is the Stage 1,
local-only preflight for the shipped `standard` profile. It parses the direct
dependency intent from `envs/python.yml` (33 normalized packages) and
`envs/r.yml` (8), discovers the existing `python` and `r` environments, and
compares their package metadata without importing a science package, starting
an interpreter, contacting the network, or mutating an environment. An
unreadable manifest, ambiguous environment, or unavailable package inventory
is `unavailable`, never an empty-set guess presented as ready.

With `stage1_trusted_delivery` enabled, daemon startup, the status API and the
UI expose this projection before a task is sent. Admission itself belongs to
the first routed Code Cell, not to the user message: native control tools and a
sole `finalize_response` still run without starting a kernel. On the Web path,
the action adapter checks before applying a pending environment switch and the
Cell service checks again before allocating a Cell id, revision, attempt, or
kernel. Direct Notebook Cells use the same second boundary. The CLI action
adapter raises a typed refusal at the same point, after action routing but
before its lazy Python/R worker or safety classifier is touched. Thus the first
scientific symptom is the complete readiness report rather than an
`ImportError` from a partially started computation. Approved/resumed plans are
also checked before their status CAS because their execution contract requires
scientific Cells and deliverables; plan drafting remains available. Daemon
startup and `doctor` report the state but never repair it implicitly.

The remediation is explicit and transactional:
`openai4s env plan python r --repair` previews fresh generations, and
`openai4s env apply python r --repair` builds them. Apply runs the actual
Python/R interpreter and verifies the full direct standard-package set before
moving the atomic `current` pointer. A failed build or incomplete generation
therefore leaves the previously selected generation unchanged.

## The R execution channel

An R Cell runs on a **persistent R kernel** — `kernel/r_worker.R` spawned by [`kernel/r_kernel.py`](../openai4s/kernel/r_kernel.py) through the *same* manager as the python worker (`Kernel(argv=…)`), speaking the same `execute`/`response` frames with the same result contract (`stdout/stderr/error/interrupted/trace.error_lineno/usage`). The R interpreter resolves from the selected env's `Rscript` → the prebuilt `r` env → `PATH`; `host.env.use("r")` retargets the channel. Differences from the python kernel, by design: the R kernel is an **analysis kernel** — no `host` object, no mid-cell RPC, completion stays on the python control plane — and its plots are captured through the workspace diff (`ggsave()` into the working directory), not a figure device. The two namespaces are separate; cells exchange data through workspace files. One further difference is not by design but forced by R: an R cell's captured output is bounded by the **host**, not by the worker. R is single threaded and no callback fires inside a top-level expression, so a cap living in `r_worker.R` could only act between expressions — one expression printing 300 MB still wrote all of it. The cell's two streams are therefore sunk to fifos the manager drains ([`kernel/sink_drain.py`](../openai4s/kernel/sink_drain.py)), which keeps the first megabyte, drops the rest as it arrives, and reports `stdout_seen_bytes`/`stdout_dropped_bytes` in `usage` so a capped result cannot be mistaken for output that was lost, alongside explicit `stdout_truncated`/`stderr_truncated` booleans. The booleans are stated rather than derived: a consumer asking "was this cut?" would otherwise have to know that `dropped > 0` means yes and that a marker in the text means yes, and the second is not a promise — output ending exactly at the cap was never cut, and a cell whose own text contains the marker's wording is not evidence.

## The Notebook as a read-only execution trace

The web UI's right-hand Notebook is, by default, a **read-only scientific execution trace** of the kernel: it renders analysis cells with their stdout/stderr/artifacts, but hides a direct protocol-only `host.submit_output(...)` Cell. The raw execution record remains available for auditing. Arbitrary in-Notebook entry is gated behind the manual-cells switch in Settings → General (off by default; `OPENAI4S_NOTEBOOK_REPL` forces it on; see [Security](security.md)); when explicitly enabled, the developer input is multiline, selects Python or R, and uses Shift+Enter to append a new Cell through the same execution queue. Executed source and older revisions remain immutable. Runtime segments in the trace are labeled by `kernel_id`: `python` for the default env, `python — struct` / `python — phylo` etc. when the agent switches conda env, so a single session's trace shows which environment each cell ran under.

While the model is still streaming its first Python/R fence, the Notebook shows
one transient, replace-in-place draft block. It is neither an execution attempt
nor history: it may change until the response closes, disappears when no valid
action is routed, and is replaced by the immutable server-identified Cell at
execution start. Incomplete fences never execute. Reconnect replay retains only
the newest draft revision plus the structured live-Cell lifecycle.

The selected conda env is **persisted per-session** in `frames.runtime_env` and used on the next lazy start. Each worker generation has a durable UUID, parent identity, bootstrap/environment manifests, state, and activity timestamps; an optional idle TTL never releases an active, approval-paused, recovery, or background session. Mind the persistence boundary: **workspace files persist** across a restart, but **in-memory Python/R variables do not** unless a verified recovery recipe rebuilds them.

## Optional Jupyter adapter

[`adapters/jupyter/`](../openai4s/adapters/jupyter) is a standalone ecosystem
adapter, not another core runtime. Its pure-stdlib layer describes, exports, and
installs standard `openai4s-python` / `openai4s-r` KernelSpecs. When one is
launched, the bridge lazily imports the optional `ipykernel`/ZeroMQ stack and
maps Jupyter execute/stream/error/interrupt/shutdown messages onto the existing
Python or R `Kernel` manager. The manager/worker JSON-line protocol is unchanged.

The adapter intentionally owns an independent namespace and has no
`HostDispatcher`: it does not attach to a Web session, expose Host RPC, capture
Gateway Artifacts, or participate in the Action Ledger/recovery pipeline. Core
imports and daemon startup still succeed when Jupyter is absent. See
[Optional Jupyter compatibility](jupyter.md).

## Checkpoint, recovery, export, and renderer status

The domain foundations and their primary product controls are implemented;
remaining limits are stated explicitly rather than presented as recovered
state:

| Capability | Implemented now | Still partial / not wired |
|---|---|---|
| Action Timeline | Append-only ledger, redacted/field-bounded projection, maximum-500 latest windows with older/newer cursors, `GET /frames/{id}/action-timeline`, safe Timeline cards with runtime/queue status, and an explicit UI control that pages backward from the first loaded ordinal. | Incremental WS action replay remains limited; the browser keeps a bounded recent window while preserving the latest actions. |
| Checkpoint / branch / revert | SQLite repositories, workspace content-addressed snapshots, immutable checkpoints, conflict-aware revert preview/apply/undo, visible branch activation, and one shared append-only history projector for provider messages, UI conversation, and Notebook Cells. New checkpoints atomically capture full plan/review/memory state; activation restores that state together with Artifact heads and environment. The files are those in the branch's own folder; the conversation's permission rules and the session's own Skill and specialist switches stay as they are, except in a revert. Every durable Cell and user-message boundary best-effort captures an internal cursor checkpoint, and so does leaving a branch that has changed since its last one. | Old checkpoints without the structured state sidecar remain usable but activation reports `Partial` and preserves live plan/review/memory instead of guessing. The default workbench offers "branch from this question" on stored user messages that carry an exact cursor checkpoint while `fork_from_message` is enabled; it asks first, then opens the new branch, or only creates it where the session cannot switch branches. Assistant-message fork is not wired. |
| Kernel recovery | Python and R generations persist versioned bootstrap manifests. The exact worker records interpreter/runtime, prefix, complete installed-package manifest, locale, SDK/provenance/Host protocol versions and a content hash. `POST /frames/{id}/recovery/actions/{restore\|retry\|restart_fresh}` performs exact FIFO admission, build-first candidate restore, CAS/Artifact validation, replay-safety checks, state validation, and atomic publish. | A checkpoint with prior Cells still defaults to `namespace_coverage=unverified`; without an explicit replay/symbol coverage recipe it ends Partial. Python Skill-load events originate in the same interpreter as the untrusted Cell, so they cannot prove which sidecar executed: observing one marks sidecar capture failed and automatic restore refuses that generation. Frozen-sidecar replay remains available only for independently trusted manifests. Arbitrary namespace objects are never serialized or claimed as restored. |
| Notebook / Jupyter compatibility | Deterministic Python and R `.ipynb` generation, a stable ZIP bundle, a visible download of the clean Notebook with a menu for the raw Python, R, ZIP and Markdown forms, pure-stdlib KernelSpec export/install, and an optional standalone `ipykernel` wire bridge over the unchanged Python/R manager protocol. | The Jupyter bridge has an independent namespace and does not expose Web-session sharing, Host RPC, Gateway artifacts/ledger/recovery, rich display/comm, debugger, completion, inspection, or history. |
| Scientific renderers | Safe catalog/selection routes bind image/table/3D molecule/2D chemistry/genome/sequence/MSA/PDF/LaTeX/text/download descriptors to immutable Artifact versions; dedicated chemistry, genome, sequence/MSA and LaTeX components consume those descriptors in the UI. | Renderer availability remains data- and browser-dependent; unsupported kinds fall back to a safe metadata/download view and never execute Artifact content. |

These boundaries are intentionally usable independently: completing Gateway
and UI wiring should add adapters, not move checkpoint, recovery, export, or
renderer algorithms back into `gateway.py`.
