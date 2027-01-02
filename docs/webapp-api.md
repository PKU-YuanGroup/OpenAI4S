# Web App API Contract (as implemented)

This document records the **actual** HTTP/WebSocket contract between
`openai4s/server/gateway.py` (backend) and the workbench frontend
(`frontend/` source, served from `openai4s/server/webui/dist/`;
`openai4s/server/webui/app.js` is the `OPENAI4S_WEBUI=legacy` hatch),
including known warts and gaps. It is descriptive, not
aspirational: every claim below maps to the Gateway/frontend or to a focused
service they compose (notably the execution coordinator, session-domain,
workbench-state, and permission services). If you change that public surface,
update this document.

Scope note: this covers the **gateway** started by `openai4s serve` /
`./start.sh`, which is the only HTTP surface the package serves. A second,
minimal server (`openai4s/server/daemon.py`, `POST /run`) was removed rather
than documented: nothing imported it and it had none of the gateway's Host,
Origin, token or header defences.

### Auto Mode API status after Stage 2

Stage 2 implements the versioned storage/read/configuration surface:
`GET/PATCH /api/v1/frames/{fid}/auto-mode` and
`GET /api/v1/frames/{fid}/auto-audits?subject_kind=&before=&limit=`. There is no
unversioned or alternate alias and no HTTP transition endpoint. In particular,
these routes cannot invoke a Reviewer, Repair Agent, or Permission Guardian,
resolve a permission, or resume imported execution. The default workbench
reads both GET routes for its read-only Auto Mode status block and Audit view
([auto-mode.md](auto-mode.md), *Workbench status surface*) and sends no PATCH.

GET returns `{schema_version,feature_enabled,writable,disabled_reason,
root_frame_id,branch_id,selection,deployment,budgets,run,last_event_id,
last_event_ordinal}`. `budgets` are deployment hard ceilings and are read-only
in Stage 2. PATCH accepts a CAS `revision` plus only `preset`,
`result_review_mode`, and `approvals_reviewer`; all three null values clear the
frame override. The Stage 2 flag defaults off: GET then says
`feature_enabled:false`/`writable:false`, while PATCH returns
`409 auto_mode_storage_disabled`. A quarantined import always projects
`off`/`user`, is non-writable, and returns 423 to PATCH.

The durable and post-commit WebSocket vocabulary is exactly
`auto_run_started`, `candidate_ready`, `auto_audit_started`,
`auto_audit_completed`, `repair_started`, `repair_completed`, and
`auto_run_terminal`. SQLite, not the socket, is truth. A reconnect or lost hint
uses GET and the event cursor; it never retries an already committed side
effect. Checkpoint/fork/revert reads apply the branch's `auto_event_cursor`, so
abandoned tails remain in physical audit storage but cannot mutate or appear in
the active logical projection.

`auto_audit_started` and `auto_audit_completed` are the sole wire and storage
event names for both audit kinds. Their required `subject_kind` is
`result_review` or `permission_review`; phrases such as “review started” and
“Guardian completed” are domain descriptions, not additional event types or
aliases. One durable event id names one committed transition, so an adapter
must never duplicate it under a second name. The existing `permission_resolved`
event remains canonical; Stage 7 attaches `resolution_actor` and `audit_id` to
that event after the corresponding durable transaction rather than inventing a
second permission-resolution event.

The audit envelope also requires an orthogonal
`subject_entity_kind`: `result_review` pairs only with
`candidate_evidence_snapshot`, and `permission_review` pairs only with
`approval_action`. Entity values must not be placed in `subject_kind` and do
not create event aliases. A started/completed pair shares one `audit_id` and
one `audit_request_digest`, which binds only the immutable request and subject.
`auto_audit_completed` additionally carries the canonical assessment and a
separate `assessment_digest` binding the request digest, subject fields,
attempt, verdict/decision, findings, risk, authorization, outcome, rationale,
failure, durability, and retry state. Request and assessment digests are not
interchangeable; the server must fail closed on reuse, substitution, or an
assessment hash mismatch.

The existing per-frame `auto_review` preference still starts the legacy,
single-call evidence Reviewer after the answer has already been finalized. Its
ordinary `step`/`step_update` records do not promote or veto `frame_update`, and
reopen/share/export must not reinterpret such a step as a new Auto Mode
terminal fact. Legacy true migrates only to result `review_only`; it cannot
enable repair or permission review.

`OPENAI4S_STAGE3_SCIENTIFIC_REVIEW_SHADOW=1` adds a post-delivery shadow
Scientific Reviewer V2 step (`kind=review`, `input.mode=shadow`). It does not
change `frame_update`, does not emit a Verified badge, and does not add a new
HTTP route. Plan turns are included. When Stage 2 storage is also enabled, the
shadow review is persisted as a `result_review` audit on the current Auto Run
and remains non-terminal.

`OPENAI4S_STAGE4_REVIEW_COMPLETION_GATE=1` runs that review *before* promotion
when `result_review_mode` is not `off`, and the turn is ordered candidate →
frozen evidence → review → promotion.

While the gate is armed the composed final answer is streamed as a `text_chunk`
carrying `provisional: true`, `review_status: "candidate"`, `turn_id`, and
`execution_id`; the marker applies to every prose chunk, not only the completion
suffix. At the turn boundary the exact turn-wide candidate is committed once as
a canonical assistant message with the same identities and Candidate metadata,
before the Reviewer runs. A Stage 1 Artifact manifest is likewise committed but
unpublished before its exact-version link is emitted. Live order is the early
Candidate marker and provisional stream, durable canonical candidate, review
events, one atomic promotion/terminal commit, `candidate_resolved`, then one
terminal `frame_update` with `review_status`. A verified final therefore always
arrives after a durable passing review and successful delivery, never before it.

`candidate_resolved` is the promotion applied to what was actually delivered. It
carries the exact `message_id`, `turn_id`, `execution_id`, `review_status`,
`user_truth`, `durable`, `delivered`, `replaced`, `answer_repaired`, an optional
`delivery_id`, and the canonical `text` after durable promotion. `replaced`
means the provisional live rendering must be reconciled to those exact reviewed
bytes; `answer_repaired` separately says Stage 5 changed the candidate's
substance. The frontend upserts the identified stored/live row, so provider
whitespace and incremental chunk separators cannot make live display differ
from REST reopen, and the old claim cannot remain beside its correction.

`GET|PATCH /frames/{id}/model-options` (G-44) reports and changes a session's model options: `reasoning_effort` (its own choice, `""` = default), `effective_reasoning_effort` and `reasoning_effort_source` (`session` / `default` / `env` / `provider`), `default_reasoning_effort`, `efforts`, and `reasoning_effort_support` `{supported, parameter, reason}` for the session's model (`reason`: `not_reasoning`, `local_server`, `unknown_model`, `unknown_provider`, `no_model`); an unknown effort is `400 invalid_reasoning_effort`. G-51: `subagent_model` is the session's sub-agent model override as stored (`""` inherits the instance default, `"__main__"` means the main model, otherwise a model-list entry id: a saved profile's id or a bare model id), with `effective_subagent_model`, `subagent_model_source` (`session` / `default` / `main`) and `default_subagent_model`; a delegation spec that names no `model` or `provider` receives it and goes through the same destination and credential checks as a model the spec named (`400 invalid_model_id` for a malformed id). `GET|PUT /settings/model-defaults` reports and changes the instance defaults (G-52: `default_reasoning_effort`, `subagent_model`, `reviewer_model`, `title_model`; `default_model`, `env_reasoning_effort` and `env_title_model` (`OPENAI4S_TITLE_MODEL`) are read-only, the default model being chosen on the Models page; a malformed model id is `400 invalid_model_id`; `env_reasoning_effort` is read-only); the PUT is instance config (admin-only in team mode).

`GET /frames/{id}/messages` (G-103) labels a user row that handed review findings back to the agent with `review_followup: {review_step_id, findings}`, also carried by its live `user_message` event; `GET|PATCH /frames/{id}/review-settings` reports and switches `review_followup` (default on), and a review step's `output.resolution` is `{status: in_progress|fixed|not_reproduced|unresolved, items: [{finding, outcome, note}], turn_status}` once its findings were handed back. An automatic review ends after its turn: the turn's terminal `frame_update` comes first, the review step's `step_update` later. Its findings are handed back only if, when it ends, no other execution of the session runs or waits and no newer user message arrived; otherwise they stay on the card. Until it ends, `POST /frames/{id}/review` is a 409, as while any review call is in flight.

`GET|PATCH /frames/{id}/review-settings` (H-59) also carries the session's own switches from its options menu: `memory_enabled` (this session's memory switch, default on; off means no saved memory in its prompt or `memory_search`, nothing captured from it, and `memory_update` / `memory_forget` / `host.remember` refuse with "memory is turned off for this session"), `memory_global` (read-only: whether Settings -> Memory has memory on at all) and `specialists: [{name, description, source, enabled}]` (built-in, `source: "bundled"`, and custom, as this session sees them). PATCH `{"specialists": {name: bool}}` writes a session-scope switch that wins over the project and global ones for this session only; a name no specialist has is `404 unknown_specialist` and nothing in the request is applied.

`GET /frames/{id}/messages` may include an optional `review_status` object
(`status`, `unverified`, `user_truth`) reconstructed from message metadata,
plus `turn_id` and `execution_id` for a gated row. Refreshing cannot promote a
candidate to Verified without that durable stamp. A daemon lost mid-review
leaves both the canonical row marked Candidate and the frozen/open review audit;
it does not lose the answer and does not manufacture a verdict.

Verified is stamped only on the exact bytes the passing review read. A
mismatch, a repair the caller could not deliver, or a delivery that failed
after the review all resolve to a non-verified terminal rather than a guess.
Every rollout stage consumes only its own flag. The full truth and recovery
rules are frozen in the [Auto Mode product contract](auto-mode.md).

Any `blocked_by_guardian` projection requires a durable Guardian assessment
of a deterministic `ask`. Sandbox, egress, secret/credential, biosecurity,
cost, deterministic hard-deny, action-digest mismatch, and permission-audit
persistence controls remain prior to Guardian; the API/UI must not claim
Guardian made those decisions. Projection follows the committed reason:
`policy_requires_explicit_setup`, `budget_exhausted`,
`safe_rollback_unavailable`, `outcome_unknown`, `loop_detected`, or the
hard/integrity `safety_boundary`, with the user truth frozen in the Auto Mode
contract.

## 1. Transport and general behavior

- Server: stdlib `http.server.BaseHTTPRequestHandler`, `HTTP/1.1`
  (`protocol_version = "HTTP/1.1"`), hand-rolled WebSocket upgrade on
  `/api/v1/ws`. Default bind `127.0.0.1:8760`.
- **REST lives under `/api/v1/*` — contract v1.** The handler strips the
  `/api/v1` prefix (`_API_ROOT`) and matches the remainder (`sub`). Routing is
  being migrated incrementally: the focused `server/*_routes.py` modules export
  declarative `RouteSpec` tables (`ROUTES`), while the rest is still the long
  `if`/`re.fullmatch` chain in `Handler._api`. `server/contract.py` unions both
  into the inventory behind `docs/response-contract.json`. There is no OpenAPI
  spec.
- **There is no un-versioned surface and no legacy alias.** Any path under
  `/api/` that is not `/api/v1/` returns `404` with a JSON body naming
  `api_root`. That is deliberate: falling through to the SPA shell would answer
  `200 text/html` to an API call, which a client reads as success and then
  fails to parse — a worse failure than a clear one. The un-versioned `/api/*`
  surface was removed outright rather than aliased, because it had no external
  consumers at the time of the cut.
- The workbench builds requests from an `API = "/api/v1"` constant declared in
  each feature's API module under `frontend/src/features/` (sessions,
  execution, chrome, customize, and the WebSocket client); the frozen legacy
  `app.js` keeps its own. A future version bump changes those constants plus
  `_API_ROOT` in the gateway.
- **Every error response is `{"error": <message>, "code": <stable>, "status":
  <int>, "request_id": <id|null>}`**, plus any route-specific diagnostic fields.
  `code` is the machine-readable contract; `error` remains the human message and
  is unchanged, so the enrichment is additive. Match on `code`, never on prose —
  the message wording is not an interface and will be improved.
  The enrichment never overwrites a field the route itself set, so on the few
  routes that return a domain result under an error code — `POST
  /frames/<id>/recovery/actions/<id>` answers a failed action with its whole
  result and `409` — `status` stays that route's own value. Read the HTTP
  status line, or `code`, when you need the transport status specifically;
  those are always present, whereas a clobbered domain field has no second
  copy.
  Status is too coarse to branch on alone: four distinct 400s
  (`malformed_json`, `invalid_body_type`, `invalid_cursor`, `invalid_limit`)
  need telling apart, and a client retrying `invalid_cursor` the way it retries
  a transient failure would loop on a request that can never succeed.
  `request_id` matches the `X-Request-Id` response header and the correlation id
  in the structured log line, so one id ties a user report to a server event.
  A **background job that fails** carries the same field on its *success-path*
  body (`200 {"status":"failed", …}` from a waited turn, plan or cell), holding
  the id of the request that started it. It used to be absent there, and worse,
  the log lines from inside those job threads carried an empty id: a new thread
  starts with an empty `contextvars` context, so the id was lost at exactly the
  boundary where the slow, failure-prone work begins. The field is **omitted,
  never null**, when a job was built outside any request — a daemon-lifetime
  sweep or a recovery pass — because `null` would read as "this request had no
  id" rather than "there was no request".
- **Success bodies are not wrapped in a `{data: …}` envelope.** Considered and
  declined: it would churn every route and every consumer to relocate
  information that is already unambiguous, and a half-finished reshape presents
  as a silently broken screen rather than a failing test. What the contract
  needs from the success side is a documented, stable shape per route, which the
  route/event inventory test enforces.
- **WebSocket events carry a monotonic `seq` per root frame.** A client resumes
  with `{"type":"view_session","root_frame_id":…,"since_seq":N,"epoch":E}` and
  receives only events after `N`; `replay_begin` reports `from_seq`/`to_seq`,
  this daemon run's `epoch`, and
  `gap: true` when the capped buffer no longer reaches back to `N+1`, so a
  client that was away too long can refetch state instead of resuming into a
  hole it cannot detect. `since_seq` absent or `0` replays the whole buffer.
- A cursor is only meaningful inside the daemon run that issued it. The
  sequence counter lives in the process, so a restart puts it back to zero
  while the client still holds a cursor from the previous run — which used to
  produce no replay frames at all and left the client believing it was caught
  up on a stream it had entirely missed. The server now declares `gap: true`
  in that case, detecting it either from a mismatched `epoch` or, for a client
  that sends none, from its own counter sitting below the presented cursor.
  The client stores the `epoch`, drops every cursor when it changes, and
  refetches the session on `gap: true`. A cursor the server cannot place
  replays *nothing* — the client is about to refetch, so replaying the buffer
  from the start would render events that are immediately discarded, and a
  fabricated cursor must never wrap around into a full replay.
  The counter does not reset between turns — a per-turn counter would make a
  stale cursor look already-satisfied and skip the new turn's first events.
  Only `broadcast` events are sequenced; point-to-point snapshots delivered on
  subscribe (`execution_queue`, pending approval cards) and the replay control
  frames deliberately carry no `seq`. A re-sent approval card is a copy with
  the `seq` its first broadcast was stamped with removed. Every sequenced event
  names the `root_frame_id` its `seq` counts, since that is the key the client
  files its cursor under.
- The frontend is a single-page app. `/`, `/index.html`, and any unknown
  non-API `GET` serve the SPA shell (`webui/dist/index.html` by default;
  `webui/index.html` when `OPENAI4S_WEBUI=legacy`) so deep links such as
  `/projects/{pid}/frames/{fid}` work. `/static/*` is the ordinary static
  tree. Unknown non-GET, non-API paths return `404 {"error": "not found"}`.
- All JSON responses are `application/json; charset=utf-8` with
  `Cache-Control: no-cache` and an explicit `Content-Length`.
- Request bodies are JSON except the explicitly documented Session-package
  import route, which consumes raw ZIP bytes. `Handler._body()` accepts an
  empty body, but an unparsable one is rejected with `400 malformed_json`, and
  a body that parses to something other than an object with
  `400 invalid_body_type`. Neither is silently coerced to `{}`.
- Query strings are parsed with `parse_qs` (every value is a list;
  handlers read `q.get("x", [default])[0]`).

### Authentication and CSRF

- **CSRF/origin guard:** every mutating request (`POST`/`PUT`/`PATCH`/`DELETE`)
  to `/api/v1/*` whose `Origin` header is present and whose netloc differs from
  the `Host` header is rejected with `403 {"error": "cross-origin request
  refused"}`. Requests without an `Origin` header (curl, same-origin fetches)
  pass.
- **Token gate — always on, including on loopback.** All paths except
  `/health`, `/api/v1/auth/status`, and the separately authorized sandbox-grant
  byte route require a credential, in either spelling:
  the `os_token` cookie, `Authorization: Bearer <token>` (what a generic client
  or `curl -H` reaches for), or `X-OpenAI4S-Token` (for when something upstream
  already owns `Authorization`). Neither header is preferred; the scheme is
  compared caselessly per RFC 7235 and the value in constant time.
- **`?token=` bootstraps the root page only.** A `GET` for `/` or
  `/index.html` responds `303` with the cookie set, redirecting to the same
  page with only the token stripped (any other query parameters survive).
  Everywhere else it is refused — deep links included. They used to bootstrap,
  because the rule was "any path that is not `/api/v1/*` or `/static/*`", and
  `/preview/<id>` is neither: a link carrying a token there set the cookie and
  then served the artifact bytes. A URL carrying a credential is a shareable
  credential: pasted into chat, logged by proxies, kept in history, leaked by
  `Referer`. On the root page the link buys an empty SPA shell; on a data path
  the response *is* the payload.
- **A `token` query parameter on a mutating request is refused outright** with
  `401`, even when the request also carries a valid cookie or header. Ignoring
  it meant the leaked URL worked, so the caller never discovered they were
  shipping a secret in a URL. Send `Authorization: Bearer <token>` or
  `X-OpenAI4S-Token` instead.
- The token is minted once under the data dir (`access-token`, owner-only) and
  survives restarts; it used to be per-boot, which invalidated every cookie
  already issued. The CLI reads the same file, or `OPENAI4S_TOKEN` when the
  daemon runs under another account.
- The gate cannot be disabled. `OPENAI4S_REQUIRE_TOKEN=0` disabled it on
  loopback for exactly one minor release (decision D1, v0.2.x); from 0.3.0 the
  variable is ignored on every bind, as it always was off loopback.
- `GET /api/v1/auth/status` is reachable unauthenticated so a client can
  discover it needs a credential, and answers
  `{authenticated, auth_mode: "token", token_header}` — a mode string
  only, never any part of the token. It previously reported `"none"`
  unconditionally, so a daemon running with the gate on told every caller there
  was no gate.

### Error envelope

- The backend error shape is the enriched envelope described in §2 —
  `{"error", "code", "status", "request_id"}` plus route-specific diagnostic
  fields. The unenriched `{"error": "<message>"}` shape this section used to
  describe has not been the wire format since the envelope landed; the two
  sections contradicted each other, and the frozen artifacts agreed with the
  wrong one because the contract capture observed bodies before enrichment ran.
  The sources are unchanged: raised `GatewayError(code, message)`; any
  unhandled exception → `500`; the `_api` catch-all → `404` carrying `path`
  and `method`.
- The frontend `api()` helper reads `j.error || j.detail`, so the Gateway's
  error text is shown. `detail` remains accepted for compatibility with
  external adapters.
- An **unhandled** exception never puts its own text on the wire. It is
  projected through `errors.public_exception` into `{"error": "internal
  error", "code": "internal_error", "status", "request_id"}`, and the original
  goes to the redacted `unhandled_exception` diagnostic that
  `diagnostics.build_bundle` collects. A `GatewayError`'s message is
  author-written and is passed through unchanged. Two kinds are
  known rather than unhandled: a secret broker that failed closed (no
  keychain, libsecret or DPAPI, and no environment backend) answers `503`
  with `"code": "secret_store_unavailable"` and a fixed sentence naming the
  ways to configure a store, never the backend's own error text. So is a request
  that was cancelled before it had its turn in the session's queue, because the
  kernel was stopped or the session closed: `409` with `"code":
  "execution_cancelled"`. One that waited while the session switched to another
  branch is refused with `409 branch_changed`. A message or a Cell that was
  cancelled there is answered `200`, and its result says `status: "cancelled"`.
  Quote `request_id` in a support report: it is this daemon's own correlation
  id, never an upstream provider's.
- Some handlers still return errors **inside a 200 body** instead of an error
  status: `POST /api/v1/artifacts/{aid}/versions/{vid}/restore` maps a soft
  `{"error": …}` result to 404 but other handlers pass soft errors through as
  200. Do not assume "2xx ⇒ no `error` key". `POST /api/v1/connectors/{id}/call`
  used to be in this list and now answers `502 connector_failed`: `api()` in
  the web client only rejects on a non-2xx, so a connector that never ran was
  reported to the user as one that did.

### JSON routes vs raw-bytes routes

Most routes return JSON. The exceptions return **raw bytes** with a guessed
or stored `Content-Type`:

| Route | Body | Notes |
| --- | --- | --- |
| `GET /` , `GET /index.html`, unknown non-API GET | HTML | SPA shell from `webui/dist/index.html` (or `webui/index.html` when `OPENAI4S_WEBUI=legacy`). |
| `GET /static/<rel>` | file bytes | Path-traversal-guarded; 404/403 as JSON. |
| `GET /api/v1/artifacts/{ident}` | artifact bytes | Compatibility route. `ident` may be a **version_id, artifact_id, or filename** (in that resolution order: `store.resolve_artifact_path` tries `artifact_versions.version_id` first, then `artifacts.artifact_id` → its latest version; the handler falls back to a filename lookup, and serves what that Artifact's id would). `Content-Type` comes from stored metadata, else guessed from the filename. Completion messages stored before P1-2, and the "current file" link of a turn whose snapshot was unavailable, use this route; it is the mutable head and may read the live workspace file for a version that has no snapshot. The un-versioned `/api/artifacts/{ident}` form that 0.2.0 wrote into stored messages is still a 404 on the server (no alias); the workbench markdown renderer rewrites exactly that one-segment form to this route. |
| `GET /api/v1/artifacts/versions/{version_id}` | immutable artifact-version bytes | Completion links in every posture (Stage 1 trusted delivery and the default), pinned Viewer tabs, the editor's baseline read and Notebook outputs use this reserved canonical route. The server helper rejects empty and dot-only identifiers and encodes slash, Unicode, and URL metacharacters into one path segment. The route resolves that exact version row or 404 and never falls back to an Artifact id, a filename or the version's live workspace path, so a reopened link remains bound to the same bytes after the head changes. It serves only the version's snapshot, after the team-scope check and only once the bytes match the recorded size and SHA-256 inside trusted storage: up to 8 MiB read into memory with an explicit bound, a larger snapshot copied while hashed into an unnamed private file under `<data_dir>/artifact-read-staging/` and streamed from that verified copy (released on every exit path, including a client disconnect). A missing, corrupt, untrusted or non-regular snapshot answers `404` with code `artifact_version_unavailable` — never other bytes; an unknown or out-of-scope version answers the ordinary `404 not_found`. A read the daemon cannot prepare — a large read's staged copy cannot be written or flushed (ENOSPC, EFBIG, EDQUOT) or its staging directory cannot be made or written, or no file descriptor is free to open the snapshot at any size — answers `503` with code `artifact_read_staging_failed`: nothing was learned about the snapshot, the workbench keeps Retry, and the same request can succeed once the condition clears. Like the other refusals it is sent only after the team-scope check. Artifact security headers and the inline `Content-Disposition` apply to both read sizes. `?version=` on `/artifacts/{ident}` and `/preview/versions/{version_id}` follow the same rules. |
| `GET /api/v1/frames/{fid}/artifacts.zip` | ZIP bytes | Current Artifact versions for one session. |
| `GET /api/v1/projects/{pid}/artifacts.zip` | ZIP bytes | Current Artifact versions across one project. |
| `GET /api/v1/frames/{fid}/notebook/export?language=&variant=` | `.ipynb`, ZIP or Markdown bytes | `python`/`r` returns one Notebook; omitted/`bundle` returns the Python Notebook, the R one only when the branch has R cells, and a manifest; `markdown` returns one `.md` with both languages in execution order. `variant=clean` (with `python`, `r` or no language for automatic) returns the cleaned Notebook the Workbench downloads by default; automatic is one `.ipynb`, or a ZIP of both cleaned Notebooks when Python and R cells both remain. |
| `GET /api/v1/frames/{fid}/session/export` | Session ZIP bytes | Deterministic `application/vnd.openai4s.session+zip`; carries schema and SHA-256 headers. |
| `GET /preview/{ident}` | artifact bytes | Same resolution, but `Content-Type` is **forced** to `text/html; charset=utf-8`; `ident` may also be a version id, which pins that version. A filename that is ambiguous store-wide is first resolved within the frame of the referring `/preview/` document (same-origin `Referer`), the rule the grant route applies, so a report's relative sibling answers the same in both preview modes. This app-origin preview remains script-free under a response CSP sandbox, including direct navigation. Not under `/api`. |
| `GET /sandbox/{grant}/preview/{ident}` | grant-scoped artifact bytes | Executable HTML is served only on the alternate loopback origin signed into the grant, with the minting app origin as its sole framing ancestor. The nonempty root-frame scope and deadline are checked before serving bytes; no session cookie is required or set. Relative resource paths retain the grant. Invalid/expired grants, wrong Host, a request presenting the daemon's own session cookie (a framed spend is cross-site and never carries one), foreign-frame Artifacts, API/shell paths, and non-GET methods return 404. Snapshot verification failures are recorded daemon-side under `artifact:sandbox_read` (and `artifact:sandbox_grant` at mint) without changing the response. See the [bearer URL limitations](security.md#executable-artifact-previews-use-a-scoped-alternate-origin). |
| `GET /ketcher` | HTML | Authenticated first-party document on the app origin, with same-origin framing. Flag-off: historical placeholder. Stage 9: wrapper around vendored Ketcher 3.7.0 plus the `openai4s-artifact` save/load bridge. |

**Wart:** when a raw-bytes route fails (artifact missing) it responds with a
*JSON* body `404 {"error": "artifact not found"}` — a consumer streaming the
response to disk gets a JSON document.

Note the overlap on `GET /api/v1/artifacts/…`: the specific matchers
(`/lineage`, `/environment`, `/versions`, …) are tried first; the final
`re.fullmatch(r"/artifacts/(.+)")` + GET catch-all serves bytes, and because
it matches `.+` (slashes included) it also catches any otherwise-unmatched
GET under `/api/v1/artifacts/`.

## 2. REST routes

All paths below are under `/api/v1` unless stated otherwise. "→" describes the
success response body. Serializer shapes are in §4.

### Identity / config / meta

| Method & path | Behavior |
| --- | --- |
| `GET /health` (not under `/api`) | Public projection `{"status":"ok","model","version","uptime_s","rss_mb","active_sessions","sandbox":{"mode","active","backend"}}` (G-5; `rss_mb` is current on Linux, the peak elsewhere; `active_sessions` counts sessions running a turn). Exempt from the token gate and deliberately omits host filesystem paths, hosts and ids. |
| `GET /me` | Local identity: `{"user_id":"local-dev","email":null,"provider","has_api_key","shared_api_key":false,"auth_mode":"token"}`. Behind the credential gate (401 without one). `auth_mode` is always `"token"`: the loopback `OPENAI4S_REQUIRE_TOKEN=0` opt-out was removed in 0.3.0 (§1). |
| `GET /auth/status` | `{"authenticated":bool,"auth_mode":"token","token_header":"X-OpenAI4S-Token"}`. Exempt from the gate, so a client can discover it needs a credential; `authenticated` says whether *this* request carried a valid one (§1). Never any part of the token. |
| `POST /auth/login` · `POST /auth/logout` · `GET /auth/me` | Team mode (M1). A signed-out browser page request is sent to `/login?next=<the page>` and returns there after the login — only a path of this origin (one leading `/`, printable ASCII, no backslash; checked by the server and again by the login page), so the parameter is not an open redirect. HttpOnly `SameSite=Lax` cookie; only the token's sha256 is stored. The username is matched the way creation keeps it unique (NFKC + casefold), so `BOB` signs in as `bob`. Login is rate-limited per account+IP (the account key, not the spelling) and the bucket is charged *before* the password hash, so the limit also bounds the hashing an attacker can provoke. Wrong password and unknown user are one sentence (401), and so is a disabled account asked with a wrong password — the difference is the attacker's question. Only the *right* password of a disabled account gets `403 account_disabled`, which tells its owner to ask an administrator rather than retry. |
| `GET /auth/me/llm-key` | Whether this user has a key of their own, per provider: `{keys: [{provider, configured, created_at, updated_at}]}`. Never the value — a credential a screen can display is one a screenshot leaks — and never the reference either, which names a keychain slot. |
| `PUT /auth/me/llm-key` | Body `{provider, api_key}` (M4-1, decision D7's second half). The key goes to the `SecretBroker`; the database keeps only a reference. A broker that cannot store it answers `503 secret_store` and **writes no row**: a row pointing at a slot that was never filled would make the next turn refuse with "configured but unreadable" for a key that was never accepted. The override is per provider, so a user with their own Anthropic account and no OpenAI key runs on theirs for one and the group's for the other. It is also per *endpoint*: the key is sent only where the session's configuration reaches the endpoint the provider registry names for that provider, over https and not to a local host; anywhere else — a local server, an admin's proxy, an `OPENAI4S_<PROVIDER>_BASE_URL` gateway — it is withheld (not refused) and the configuration's own credential goes. See `docs/team-server.md` §4. |
| `DELETE /auth/me/llm-key` | Body `{provider}` → `{ok, removed, provider}`. `removed:false` when there was nothing to clear, which is not an error: the intent — "do not use my key" — is satisfied either way. Disabling an account clears every key it had, because a credential that outlives its account is one nobody is watching. |
| `POST /auth/me/password` | Team mode, a signed-in person (not a guest, not the CLI identity: `400 no_password`). Body `{current_password, new_password}` → `{ok}` with a fresh `os_user` cookie. The current password is required — a borrowed cookie must not be enough to take the account over — and a wrong guess is charged to the same per-account bucket as the login (`403 wrong_password`, then `429 rate_limited`). The new password follows the same rule as every chosen one, at least 8 characters (`400 weak_password`, checked before any hashing). Like a reset, the change revokes every live session of the account; only the browser that made it stays signed in. With team mode off: `403 team_off`. |
| `GET /auth/me/replays` | Team mode. `{sessions: [{session_id, name, updated_at}]}`, newest first, at most 200: the sessions this login may open in the read-only replay viewer — its own, and project-visible sessions of projects it belongs to (for a guest, the ones it was invited into). Every id is checked with the same predicate as `GET /sessions/{id}/replay`, and `name` goes through the same sanitizer, so the list shows nothing the viewer would not. One of a guest's few paths. With team mode off: `403 team_off`. |
| `GET /csrf` | `{"csrf_token":"local"}` (a stub; the real CSRF defense is the Origin check). |
| `GET\|POST\|PUT\|PATCH /config/llm` | GET → `{provider,model,base_url,has_api_key}`. Write → persists `provider`/`model`/`base_url`; `api_key` only overwrites when non-empty; `clear_api_key:true` empties it. Changing provider without a replacement key also clears the old provider-bound credential so it cannot be reinterpreted or sent to the new provider → `{"ok":true,"has_api_key"}`. The raw key is never returned. |
| `GET /search?q=` | `{sessions:[{id,project_id,name,task_summary}], artifacts:[{id,filename,content_type,root_frame_id,project_id}], datapro:[{query,dataset_type,json_pointer,content,artifact_id,root_frame_id,project_id}]}`; empty `q` → empty lists. `datapro` searches every recursively indexed key and scalar in successful DataPro content; each hit is a logical result occurrence, so equal records at different JSON pointers remain distinct. |
| `GET /` (i.e. `/api` or `/api/v1/`) | `{"service":"openai4s","ok":true}`. |

### First-run onboarding

| Method & path | Behavior |
| --- | --- |
| `GET /onboarding` | Redacted first-run state: the active `provider`/`model`/`base_url`, `has_api_key`, saved `profiles`, the local-model catalogue and environment/network posture, plus one `complete` flag the wizard opens on. Derived entirely from stored state, so opening the wizard contacts no provider and cannot be used to probe whether a key works. No credential value appears in the payload. `complete` is true once `POST /onboarding/complete` (or `openai4s init`) wrote the flag, **or** when the install is evidently past its first run: a stored model configuration (`llm_*` settings, an active or saved non-deleted profile) or history: any session that has held a message, or any executed Cell (a Notebook REPL cell records an execution and never a message, so an install used only through the Notebook counts; a session created and never run does not). 0.2.0 had no Web wizard and never wrote the flag from the Web UI, so without that rule an upgraded install reopened behind a first-run modal over its own history. An environment key alone does not count — with no history and no stored configuration that is what a fresh `.env` install looks like. The GET never writes the flag. Because the wizard saves and activates a profile as soon as a new model is chosen, a page reload after that choice reads `complete: true`; `completed_explicitly` (the stored flag alone, written by `POST /onboarding/complete` or `openai4s init`) is what lets the same browser tab tell "finished or skipped" from "saved part-way" and reopen the wizard at the connection test. The tab keeps only `{step, profile_id}` in `sessionStorage`, verifies the id against `profiles`/`active_id` in this response, and contacts nobody until the user clicks; a response without the field keeps the original flow. When the saved profiles are included, `provider_presets:[{id,base_url,model}]` gives the registry's own endpoint and default model for each offered protocol, so the wizard can name a provider and show its endpoint. `can_configure` says whether this reader may save the setup: `false` for a team member, who is never shown the wizard (`POST /onboarding/complete` and every model-profile write would answer `403 admin_only`). |
| `PUT /onboarding/profile` | G-30: the reader's own optional "about your work" answers, `{field, data, language}`, each `""` or a value from a closed vocabulary (`openai4s/onboarding_profile.py`; anything else is `400 bad_request`). Stored per person; on a single-user install also kept as one memory labelled `user` in the global scope (block `profile`), replaced by the next answer and deleted when every answer is cleared. Team mode writes no global memory. → the saved answers plus `memory` (`saved`, `cleared`, `none`, `not_in_team_mode`, or the memory store's refusal code). `GET /onboarding` returns them as `research_profile`; the UI uses them to order example sessions and starter prompts and sends them nowhere else. |
| `POST /onboarding/complete` | Marks first-run finished. In team mode this is admin-only (`403 admin_only`): the state is installation-wide, so a member dismissing it would be deciding for everyone. |

### Diagnostics

All three are admin-only in team mode on every verb (`403 admin_only`, never
404) and answer with `Cache-Control: no-store`.

| Method & path | Behavior |
| --- | --- |
| `GET /diagnostics/status` | Passive security posture (`security`, `environment`, `request_id`): permission stats plus the sandbox / egress / secret-store / confinement env knobs, and `security.resolved`: what those knobs resolved to in this daemon (sandbox mode and the backend found on PATH, the sandbox self-test as `not_run`, or `failed` when the last one this daemon saw failed, egress mode, how a new local kernel is expected to be networked (`kernel_network`; a prediction, not a measurement), and the credential store the daemon's Store resolved, else `not_resolved`). No network, no child process, no Store open. |
| `POST /diagnostics/checks` | The full `doctor.report()` — the same probes the CLI `doctor` runs, side effects included (a temp sandbox self-test, environment root walks). `{"status","checks":[…],"request_id"}`. |
| `POST /diagnostics/bundle` | Streams the redacted support zip (`application/zip`, `Content-Disposition: attachment`). The body is ignored — the client cannot name the output path. One generation in flight per process and one per principal per 60 s (`429 rate_limited`; a 413 or a failed generation does not spend the cooldown); `413 payload_too_large` above 32 MiB. |

`security.resolved.kernel_network` has three fields, each `unknown` if the
answer could not be worked out:

- `state`: `open` (Cells connect directly), `proxy` (only to allowed hosts,
  through OpenAI4S's proxy), `none` (no network) or `no_cells` (the kernel does
  not start, or refuses every Cell).
- `reason`: a code for why. New codes may be added.
- `if_self_test_fails`: the `state` if the sandbox fails the self-test that a
  new kernel runs. It is the same as `state` once this daemon has seen that
  self-test, or where the result makes no difference.

### OpenMHS simulated lab (Lab panel)

Served only when OpenMHS (the SDK `mhs`, found in the `third_party/OpenMHS`
submodule or a downloaded copy) is importable; otherwise `GET /mhs-lab/status`
answers `{"available": false, "reason": …}`, `POST /mhs-lab/setup` can download
it, and the other routes answer `404 mhs_lab_unavailable`.
The data comes from each lab endpoint's persisted evidence chain (`--state-dir`),
so receipts from every access path (MCP connector, native `mhs_*` tools, stdio)
appear in one stream. See [openmhs.md](openmhs.md#simulated-lab-and-the-lab-panel).

| Method & path | Behavior |
| --- | --- |
| `GET /mhs-lab/status` | `{available, prepared, format, lab_dir, simulated, endpoints:[{id,title,device_id?,group:"mhs"\|"mcp",builtin,package?,category?,risk?,connector?,access,surface,wire,url?,running,backend,provenance,latch:{latched,reason?,since?},state,…}], lims:[vial…]}`. An installed market device's `backend` is `fake` or `sim`. `sim` means that device runs its recorded upstream simulator in a container; `provenance` says the evidence is `contract_checked` on a simulator and is not a hardware qualification. Built-in instruments keep their existing `backend` value. HTTP endpoints report their live `main` resource state; stdio devices report their last pose and receipt count from receipts. Without OpenMHS: `{available:false, reason, setup, openmhs:{pinned_ref,checkout,searched,…}}`. A lab the operator left running is restarted in the background. |
| `GET /mhs-lab/activity?limit=` | `{items:[{endpoint,access,seq,ts,capability,capability_id,status,code,message,summary,principal,receipt_id,digest}], total, counts:{endpoint:{completed,rejected,failed,other}}}`, oldest first, the newest `limit` (default 300, at most 2000). A non-integer `limit` is `400 invalid_limit`. |
| `GET /mhs-lab/results` | Chart data derived from receipt outputs: `{dose_response:[…current plate…], reactor_runs, reactor_best, vials, arm_path}`. |
| `GET /mhs-lab/verify` | Offline verification of every endpoint chain (`mhs.evidence.verify_chain`) and the host ledger: `{chains:{id:{valid,checked,head_digest,errors,schema}}, host_ledger:{…}, verified_at}`. |
| `GET /mhs-lab/card` | `{card}`: the device card given to the agent as project context. |
| `GET /mhs-lab/market?q=&track=&mode=&category=&limit=&offset=` | Search the OpenMHS market: `{total, offset, limit, count, categories:{name:n}, website, packages:[{id,name,category,topic,mode,risk,track,intro,tags,upstream,stars,measures,adjusts,install,sim,installed:{id,via}\|null}]}` (`limit` 1–200, default 40). `sim` is the market entry's simulator record (`status`, `platform`, `python`, `checked_at`, …) or `null` when the package has none. A non-integer `limit`/`offset` is `400 invalid_limit`. |
| `POST /mhs-lab/devices` | Install a market device and start the lab. Body `{package, via?:"mcp"\|"mhs", backend?:"fake"\|"sim"}`. Omitted `backend` is `fake` (the same pure-Python stand-in as before). `sim` runs the package's recorded upstream simulator in a container and is MCP only. → `{added, device:{id,package,via,backend,name,category,mode,risk,device_id,sim_runtime?,sim_env?,port?,added_at}, started, not_ready, …}`. A stored device from before this field has no `backend` key and means `fake`. Missing `package` is `400 invalid_package`, a bad `via` `400 invalid_via`, a bad `backend` `400 invalid_backend`, an unknown package `404 unknown_package`. `sim` is `409` when the market entry has no `sim` object (`sim_record_missing`), the surface is native HTTP (`sim_surface_unavailable`; a simulator container has no network), this OpenMHS build has no `mhs sim` (`sim_command_missing`), no container runtime is found (`sim_runtime_missing`), or `mhs sim list` does not show the package built and matching its record (`sim_env_not_built`; the error is the `python3 -m mhs sim build <id>` command). The lab does not build the environment. Admin only in team mode. |
| `DELETE /mhs-lab/devices/<id>` | Uninstall a device the operator added: stops its endpoint, deletes its connector row and allow rules → `{removed, connectors, …}`. A built-in device is `409 builtin_device`; an unknown one `404 unknown_device`. Admin only in team mode. |
| `POST /mhs-lab/start` · `POST /mhs-lab/stop` | Start the lab's endpoints and register its connectors (`{started, not_ready, connectors, lab_card, …}`), or stop them (`{stopped}`). Admin only in team mode. |
| `POST /mhs-lab/setup` | Body `{confirm:true}`: download the pinned OpenMHS release into `<data dir>/openmhs` when no checkout exists → `{ok, openmhs}`; without `confirm` `400 confirm_required`; a failed download `502 mhs_lab_setup_failed`. Admin only in team mode. |
| `POST /mhs-lab/estop` | Operator e-stop. Body `{endpoint:<lab device id>\|"all", reason?}` → `{action, operator, results:{id:{status,code,receipt_id}\|{error}}}`. Admin only in team mode (`403 admin_only`); an unknown endpoint is `400 invalid_endpoint`. |
| `POST /mhs-lab/reset` | Operator reset of one latched endpoint. Body `{endpoint, operator?}`; `all` is `400`. A reset releases the latch only; the device's declared re-enable restores motion. Every action is appended to `<lab>/operator-actions.jsonl`. |

### Update check

Two routes, one feature (F14/F15; the response shape is appendix B.2). Both are
admin-only in team mode (`403 admin_only`, decided before the cache is read or a
socket is opened), carry `Cache-Control: no-store` on every status, and only
report: this version has no install/stop/rollback action, no automatic polling,
and no Agent Tool, Host method or Skill entry.

Both 200 responses share one shape:
`{"running": "<version>", "channel": {"id": "<channel.CHANNEL_IDS member>", "refusal_text_key": "<static i18n key>", "refusal_command": ["<static command text>", …]}, "check": null | {…}, "apply_available": false}`.
`refusal_command` is text to copy for the manual upgrade path, never executed;
the channel's `evidence`, `install_root` and `interpreter` are not published.
When a record exists, `check` is
`{"status": "unknown"|"update_available"|"up_to_date", "reason": "<discovery.REASONS member>", "latest": "<version, empty when unknown>", "source": "pypi"|"offline"|"none", "checked_at_ms": 0, "retry_after_at": 0, "cached": true|false, "age_s": 0, "previous": {} | {"status","latest","checked_at_ms"}, "trust": {"integrity": "two_witnesses"|"single_witness"|"none", "authorship": "not_established"}}`.
`detail`, `assets`, `index`, raw `witnesses`, download URLs, absolute paths and
any credential are never part of it; `apply_available` is always `false`.

| Method & path | Behavior |
| --- | --- |
| `GET /updates/status` | Read-only: the running version, the detected channel and the cached check, if any. It never calls the discovery check, never writes the cache and opens no socket. `OPENAI4S_UPDATE_SOURCE=offline` returns the offline state (`status:"unknown"`, `reason:"offline_pin"`, `source:"offline"`) without reading the cache; otherwise only `read_cache()` is consulted and a missing or invalid record answers `"check": null`. |
| `POST /updates/check` | Body may be `{}` or `{"refresh": boolean}`; any other body — non-object, unknown key, non-boolean `refresh` — is `400 bad_request`. Calls the existing discovery check with the server-side index fixed (a client cannot name an index, host or version) and returns the same shape with a non-null `check`. One check runs instance-wide at a time, and one forced refresh (`refresh: true`) per authenticated principal per 60 s: a duplicate in-flight or cooled-down request is `429 rate_limited` with a bounded `retry_after_s` and a matching `Retry-After` header. `OPENAI4S_UPDATE_SOURCE=offline` short-circuits before the cache or the network. A failure is `unknown` with a reason — never `up_to_date` — and `previous` carries its own timestamp rather than masquerading as this check. |

### Models and model profiles

**Readiness is local; reachability is asked for.** Every profile carries a
`readiness` object — `ready` / `needs_key` / `needs_model` / `unsupported` —
derived entirely from stored state, so listing profiles costs no network at
all. `checked_endpoint` is always `false` there, and `ready` means *the
configuration is complete*, not that anyone answered; the detail line says so,
because a user who read it as "verified" would be reading a stronger claim than
the data supports.

`POST /model-profiles/{id}/probe` is the only thing that contacts a provider.
POST rather than GET because it spends the user's own quota and rate limit, and
a GET invites a prefetch or a refresh loop to spend it for them. It refuses
without contacting anything when readiness is not `ready` — a keyless profile's
401 reads like an endpoint fault rather than the missing credential it is. A
failure reports the provider's own message, redacted, because a rewritten one
loses the detail that distinguishes a bad key from a bad model name. Its
response also carries `capability_receipt` (the observation just made) and
`effective_capabilities` (the resulting next-request decision), so a caller can
show both without a second round trip.

`gemini` and `openai_responses` are selectable protocols. Both were dispatchable
by the LLM layer and absent from the profile menu, so a user holding a Gemini
key had no way to say so.

**The receipt is the observation; `effective_capabilities` is the decision.**
A profile carries both, and they answer different questions. `capability_receipt`
is the latest probe observation (three-state `true`/`false`/`unknown`, plus
`stale` when it no longer describes the current configuration).
`effective_capabilities` is the read-only projection of what the *next request*
will decide, resolved through the same function the LLM client uses. Appendix
B.3 fixes its shape: exactly two entries, `tool_calling` and `streaming`, each
`{value, source}` with `source` one of `catalog` (the provider catalogue default
or built-in model table — never a measurement), `explicit_override` (a configured
value, which evidence never silently rewrites) or `probe` (the effective value
exists because of positive evidence for this exact endpoint/model/wire). It is
`null` for a protocol this build cannot dispatch, and computing it never
contacts a provider.

Evidence follows the frozen rule: the overlay key is
`(endpoint_sha256, model, wire)`. A key's effective evidence is the receipt whose
profile is not deleted, whose `revision` is that profile's current revision, and
whose `probe_version` is current, with the largest `observed_at` (ties broken by
the larger `receipt_id`). That receipt is adopted only if `native_tool_call` or
`streaming` is `true`; otherwise it is **not** adopted and any older adopted
promotion for the key is removed. So two saved profiles that share an endpoint
share one evidence slot and the latest observation wins, and a second probe that
observes `unknown` or `false` withdraws the earlier positive promotion — the
next request stops declaring tools the model just failed to use. `unknown` is
not "unsupported": the field falls back to its catalogue or override value
rather than becoming permanently false, and F11 keeps an explicit
`set_capability_override(...)` above probe evidence, labelled as its source.

An observation is stamped when it *starts*, so a delayed probe cannot replace
newer evidence. A probe that finishes after its configuration was edited is
still stored for display but changes nothing effective (its revision is no
longer current). A storage failure leaves the previous decision untouched. The
process and a restart use the same rule and the same replacement function:
reopening the Store walks the still-valid receipts in ascending `observed_at`
order, and deleting or reconfiguring a profile re-selects each affected key from
the repository, so an older receipt from a still-current configuration can take
the key back exactly as a restart would read it.


**A session binds `profile_id + revision`.** A frame used to store a model
*string*, which answers "which model name" and not "which configuration" — and
the two come apart in exactly the case that matters, because two profiles can
name the same model against different providers or endpoints, and editing a
profile rewrote it in place. A replayed session therefore reported whatever its
profile says today.

- Each profile carries `revision` and an append-only `revisions[]`. A new
  revision is minted only when `(provider, base_url, model)` changes. A rename
  does not, and neither does a key rotation — the credential reference is
  derived from `(scope, profile_id)`, so revisions must share the profile id or
  rotating a key would strand earlier revisions on an unreadable secret and
  deleting any revision would destroy the key the others point at.
- Binding happens on **send only**. Reading a session never binds it, so an
  unbound legacy session stays fully readable — history, artifacts, Notebook.
- `409 model_revision_unavailable` — the session is pinned to a revision that
  no longer exists, or whose credential no longer resolves. Resolving to the
  nearest one would be the silent follow-latest behaviour this replaces,
  wearing a number. A pinned revision whose provider or effective endpoint is
  not the one the profile names now is refused the same way (an empty
  `base_url` is resolved the way dispatch resolves it:
  `OPENAI4S_<PROVIDER>_BASE_URL`, then `OPENAI4S_LLM_BASE_URL`, then the
  protocol's default): the profile's key is shared across revisions and
  belongs to its current configuration, so it is never sent to an older
  revision's endpoint — nor is an environment key substituted for it. A
  model-only revision keeps provider and endpoint and still dispatches.
- `409 model_profile_needs_key` — the profile a send would pin (the active one,
  or a legacy session's unique match) has no usable credential, so it is not
  pinned at all. Rebinding would land on the same profile; the answer is a key.
- **One credential rule** serves readiness, every binding branch and the pinned
  dispatch: the profile's own key; else keyless for a local endpoint (loopback,
  private, link-local, `.local` or `host.docker.internal`) — checked before any
  inherited key, so a cloud credential such as `OPENAI_API_KEY` is never sent
  over plain http to a local server; a local server that needs a key gets the
  one saved on its profile; else a key the daemon's environment holds for the
  *same* provider (`OPENAI4S_<PROVIDER>_API_KEY`, the provider's native
  variable, or — for the daemon's own provider only — its resolved key and an
  operator-injected `llm` credential), never another provider's. A brokered key
  that no longer resolves is refused rather than replaced by an environment key.
  In team mode a member's own key (`PUT /auth/me/llm-key`) is laid over that
  answer only at the provider's own https, non-local endpoint.
- `409 model_revision_ambiguous` — a legacy session whose recorded model
  matches more than one live profile. Backfill happens only on a **unique** match;
  an ambiguous one stays unbound and asks, because picking either would be a
  guess presented as a fact. A deleted (tombstoned) profile is never a
  candidate: it is history, not a configuration to continue under.
- `POST /frames/{id}/model-binding` answers both `model_revision_unavailable`
  and `model_revision_ambiguous` by re-pinning the session to the **active**
  profile — what the client's confirmation prompt says — and never through the
  legacy backfill. The active profile's credential is checked before the old pin
  is dropped, so a refused rebind (`409 model_profile_needs_key`) leaves the
  session's record untouched. With no active profile the rebind takes the
  decision the next send would: the session is left unbound on the global
  configuration, or backfilled to the one live profile its recorded model names,
  and `binding` says which (`bound`, `backfilled`). When that send would be
  refused again — several live profiles match, or the unique match has no
  usable credential — it answers `409 model_profile_needs_active` ("activate a
  profile in Settings → Models") before dropping the old pin, rather than a
  `200` the next send contradicts.
- `POST /frames/{id}/model-binding {model_id}` is the composer selector
  switching models **inside an open conversation**. `model_id` is the
  selector's option value. A live profile id pins that profile's current
  revision, whatever is active. The selector's first entry is not a profile:
  its id is the daemon's live model name and it stands for the global
  configuration, so it re-pins to the active profile — or, with none active,
  leaves the session unpinned on the global configuration (recording that
  model in `frames.model`, so the next send's legacy backfill does not re-pin
  the profile just left). Any other value was chosen from a list that has
  since changed and is `409 model_selection_stale`, not quietly answered with
  whatever is active now. The target's credential is checked before the old
  pin is dropped (`409 model_profile_needs_key`, pin untouched); a deleted
  profile's id is `404 model_profile_not_found`; an unknown session, including
  one deleted while the binding is being saved, is `404 session not found`
  and a delegated child frame `400 not_a_session_root` (dispatch reads the
  root's pin); a `model_id` that is not a string is `400 invalid_model_id`.
  It is session-scoped: the instance default is the selector's separate
  `PUT /models/default`, which in team mode only an admin may make, while the
  session's owner (or an admin) may re-pin their own session to any live
  profile. Every pin write — this one, the first send's and the bodiless
  rebind's — also records the pinned model in `frames.model`, which is what
  `GET /frames/{id}`, the native `session_status` tool and a share report as the session's
  model. A turn already admitted keeps the pair it was frozen with (queued
  items at admission, direct plan turns when they start) for the whole turn,
  and the pair is dropped when the turn's lease ends; the switch applies from
  the next turn. Re-pinning stays a request someone makes on this route — a
  `model` sent with a message is still never consent.
  The workbench saves re-pins and default changes in order. While a choice is
  still pending, Send preserves the draft and asks the user to retry after the
  save finishes, so admission cannot silently use the previous configuration.
- An install with no profiles at all (driven by `.env`) binds nothing and runs.
  An absent profile is an absent binding, not an error.

| Method & path | Behavior |
| --- | --- |
| `GET /models` | `{"models":{"default":[{id,name,description}…]},"default_model_id"}` — the live model first (its `id` is the bare model name), then one entry per live saved profile keyed by its profile id (`id` = `profile_id`, plus `model`, `provider`, `base_url`, and `revision` — the revision choosing that entry pins now, so a session pinned to an earlier one can be shown as such). When the active profile is still exactly the live configuration (same provider, endpoint and model since it was activated) the bare live entry is omitted -- it would list one configuration twice -- and a `default_model_id` naming the live model names that profile instead. Built-in provider defaults are not listed: an endpoint the user never configured must not be selectable. A profile that leaves `model` blank is resolved through its protocol's default. G-45: every entry also has `source` (`environment` for the live configuration, `profile` for a saved one) and the capability tags `vision` and `reasoning`, from the same capability resolution a request uses (false when the table cannot place the model). |
| `GET /models/default` | `{"default_model_id"}`. |
| `POST /models/default` (any non-GET) | Body `{model_id}`. A live profile id activates that profile; any other value is written to `llm_model` as a model name (`.env` installs and older clients) → `{"default_model_id"}`. A deleted profile's id → `404 {"error": "profile not found"}`, and nothing changes. |
| `GET /model-endpoints/discover?force=1` | Explicitly probes the fixed loopback catalogue for Ollama, LM Studio, vLLM, and llama.cpp, with environment proxies disabled. Returns sanitized profile suggestions plus `mutated_settings:false`; it never accepts a caller-supplied URL and never creates or activates a profile. `force=1` bypasses the short in-process cache. A discovered endpoint is keyless, but vendor capabilities are not inferred: until an explicit override exists it uses conservative Code-as-Action (no inherited vision/tool/schema claim). |
| `GET /model-profiles` | Returns only user-saved profiles as `{"profiles":[masked…],"active_id","protocols":["chatgpt","claude","ark","stepfun","gemini","openai_responses","ollama"]}`; no default endpoints are seeded. A one-time migration removes entries matching the preset identities generated by older releases. Profiles are **masked**: `{id,name,provider,base_url,model,has_api_key,credential_source,readiness,capability_receipt,effective_capabilities,…}` — the API key is never echoed. `has_api_key` says whether the profile holds a key of its own; `credential_source` says where the credential it is dispatched under comes from (`profile` / `environment` / `local` / `revoked` / `missing`); `capability_receipt` is the latest probe observation and `effective_capabilities` the per-field next-request decision (see the paragraph above). |
| `POST /model-profiles` | Body `{name,provider,base_url?,model?,api_key?}` where `provider` selects the `chatgpt` (OpenAI-compatible), `claude` (Anthropic-compatible), `ark`, `stepfun` (StepFun Step Plan), `gemini` (Gemini-compatible), `openai_responses` (OpenAI Responses), or `ollama` (cloud or local) protocol; missing `name` or an unsupported protocol → `400 {"error":…}`; success → `201` masked profile. |
| `POST /model-profiles/discover` | Body `{provider,base_url?,api_key?}`. Fetches the model ids the endpoint actually serves and answers `{models,default_model,count,source}`, where `default_model` is the protocol default when the endpoint lists it and otherwise the first id; it saves nothing and echoes no credential. A blank `base_url` or `api_key` resolves the way dispatch would for a saved profile: the provider/generic base-URL environment variables before the protocol default, and a same-provider environment key only at that provider's own endpoint (none for a local endpoint or another URL). It reaches whatever http(s) host the caller names, private and link-local ranges included (that is how a LAN or loopback model server is listed), which is why it is an instance-config route (admin-only in team mode). The key is sent only to that endpoint: redirects and proxy environment variables are disabled, the response is capped at 1 MB, at most 500 model ids of 512 bytes each are returned (Anthropic and Gemini are asked for a 1000-entry page, so their first page is the whole list), Gemini lists only models that support `generateContent`, and StepFun only those whose entry declares the `chat` protocol. The 8 s timeout applies per socket operation, not to the whole exchange (Ollama's native tag-listing fallback is a second request). An unsupported protocol, a malformed URL or port, or a key that cannot be sent in a header → `400`; an endpoint that cannot be reached, rejects the key, or lists no models → `502`/`422` with `{models:[],error,code}` so the caller can fall back to manual entry. |
| `POST /model-profiles/{id}/activate` | Copies the profile's fields into the live `llm_*` settings, moves it to the front of the list → `{"ok":true,"active_id","has_api_key"}`; unknown id → 404. Activating an Ark Agent Plan profile (a Volcengine Agent Plan endpoint such as `https://ark.cn-beijing.volces.com/api/plan/v3`, or a blank Base URL that no `OPENAI4S_ARK_BASE_URL` / `OPENAI4S_LLM_BASE_URL` override sends elsewhere) saves its key as the Agent Plan Key used by DataPro and Doubao Search, unless the user saved a key there themselves. The first such save on an install also switches DataPro's connector and Skill on; every later one (a rotated key, another Agent Plan, a re-adoption after the copy was removed) only updates the key. Every other route that changes the live model (`/volcengine/configure`, `PUT /models/default`, `PUT\|PATCH /model-profiles/{id}`, `/config/llm`, `POST /onboarding/complete`) does the same, and removing the source key (deleting or re-keying its profile, clearing the live key, `/volcengine/disconnect`) removes the saved copy unless a profile still holds it. |
| `PUT\|PATCH /model-profiles/{id}` | Partial edit; `api_key` only overwrites when non-empty; `clear_api_key:true` clears. Editing the active profile also syncs the live settings → masked profile; unknown id → 404. |
| `DELETE /model-profiles/{id}` | Removes it (clears `active_model_profile` if it was active) → `{"ok":true}`. Deleting a nonexistent id still returns `{"ok":true}`. |

### Volcengine account connector

These routes wrap the official `arkcli`; OpenAI4S does not implement a second
Volcengine OAuth client. Public responses allowlist display name, project,
region, plan metadata, quota periods, and connector state. IAM user/account
identifiers, tokens, authorization codes, and API Keys are never returned.

| Method & path | Behavior |
| --- | --- |
| `GET /volcengine/connection` | Returns `{installed,version,state,identity,plans,usage,access,login,cached,linked,configured,configured_plan_key,model_profile}`. Account `state` is independent from `access.state`: a successfully connected account may still report `no_plan`, `key_missing`, `key_choice_required`, `key_check_failed`, `profile_missing`, `plan_inactive`, `seat_required`, `quota_exhausted`, `platform_endpoint_required`, `endpoint_choice_required`, `endpoint_check_failed`, `platform_ready`, `plan_choice_required`, or `check_failed`. `ready` configures a Plan; `platform_ready` configures a pay-as-you-go API Key plus Endpoint. Key and Endpoint choices use in-memory opaque references rather than cloud identifiers. `linked` means the dedicated masked model profile exists, while `configured` means it is also active. Read projections are cached briefly, while the in-flight login state remains live. |
| `POST /volcengine/refresh` | Performs one fresh identity, plan, usage, profile, API Key, and Endpoint projection. Key and Endpoint inventories are queried live, so console changes are discovered without copying credentials into OpenAI4S. A unique usable Platform Endpoint is eligible for immediate automatic configuration. Returns the same public shape as `connection`; Key material is never returned. |
| `POST /volcengine/login` | Body `{mode:"browser"\|"device"}`. Both modes use the same cross-platform two-phase `arkcli auth login --no-browser` flow and return `200 {state:"awaiting_code",login_id,method:"browser_oauth",phase:"authorization",authorize_url,expires_at}`. `browser` remains a compatibility alias; no system terminal is opened. |
| `POST /volcengine/login/complete` | Body `{code}` completes the pending browser authorization. Ark's normal value is the complete Base64 authorization string containing `code` and `state`; for convenience, OpenAI4S also accepts the inner code and binds it to the pending authorization state. The bounded value is passed only as an Ark CLI argument and is never persisted or echoed. |
| `POST /volcengine/login/cancel` | Cancels the pending browser authorization and returns its public state. It does not log the user out of Ark CLI. |
| `POST /volcengine/configure` | Body `{plan_key?,api_key_choice?,endpoint_choice?}`. A single available Plan or a unique Platform Key + Endpoint pair is used automatically; ambiguous inventories require the corresponding opaque choice. The connector validates every choice against a fresh Ark inventory, resolves the raw Key only inside the backend, creates or updates one dedicated Ark model profile, brokers the Key, activates the profile, and returns `201` with masked profile/connection data only. |
| `POST /volcengine/disconnect` | Body must be `{confirm:true}`. Removes only the dedicated OpenAI4S model profile and its brokered credential, plus the copy of that credential saved as the Agent Plan Key (a different key saved separately stays). The shared Ark CLI login remains intact for other local tools. |

### Projects, notes, folders, example session

| Method & path | Behavior |
| --- | --- |
| `GET /projects` | `{"projects":[project…],"total":n}` on an unparameterized request (compatibility full dump). With `q`, `limit`, `cursor`, or `offset`, the envelope also carries `next_cursor` and `has_more`. `limit` is 1–100 (default 100, values above 100 are capped). Official clients page by opaque keyset `cursor` on `(last_active_at DESC NULLS LAST, project_id DESC)`; `offset` is honoured only for one compatibility window and must not be combined with `cursor`. `q` searches project `name` and `description` only: trim, at most 128 Unicode code points, parameterized `LIKE … ESCAPE` with `\`, `%`, `_` treated as literals, ASCII case-insensitive and non-ASCII exact. `total` is the exact count after the team-visibility filter and `q`, not after `LIMIT`. An illegal cursor or one bound to a different `q` / principal returns `400 invalid_cursor` and does not restart at page one. |
| `POST /projects` | Body `{name?,description?,context?,folder_path?}` → project JSON (with `conversation_count: 0`). `folder_path` binds an existing absolute local directory, canonicalized by the server; null/empty leaves it unbound. |
| `GET /projects/{pid}` | Project JSON, or `{}` when not found (**not** a 404) — a compatibility shape kept deliberately for existing readers; test for `project_id` rather than the status. Team mode answers a project the caller does not participate in, and one that does not exist, `404` `project not found` instead (INV-13); an admin, who passes that guard, still reads `{}`. |
| `GET /projects/{pid}/action-timeline?limit=` | Bounded cross-session safe Timeline projection with session labels. A non-integer `limit` is `400` `limit must be an integer`; zero or negative is `400` `limit must be a positive integer` (both `invalid_limit`). Missing/blank defaults to 500; positive values are capped at 2000. |
| `GET /projects/{pid}/lineage?limit=` | Project-wide Artifact/version lineage graph with bounded nodes/edges. The same `400` `invalid_limit` errors apply to non-integer, zero, and negative limits. Missing/blank defaults to 2000; positive values are capped at 5000. |
| `PUT\|PATCH /projects/{pid}` | Updates `name`/`description`/`context`/`folder_path` → project JSON. An omitted `folder_path` preserves the binding; null/empty detaches it. A body naming none of these fields changes nothing and still answers the full project. An unknown id is `404` `project not found` — the same sentence team mode gives a project the caller may not see — and nothing is written. It used to answer `200 {}`, which a client could not tell from an edit that landed. |
| `GET /local-folders?path=&hidden=` | Local directory picker: `{path,parent_path,entries:[{name,path}],truncated}`. Omitted/empty path starts at the daemon user's home; entries contain directories only. Names starting with `.` are left out unless `hidden=1`; credential directories are never listed. In the home directory `Documents`, `Desktop` and `Downloads` come first. A path outside the allowed roots is `403 project_folder_outside_roots`, whose message lists the roots. |
| `GET /projects/{pid}/files?path=` | Read-only immediate children of a project-relative directory: `{folder_path,path,parent_path,entries:[{name,path,kind,size}],truncated}`. Empty path selects the root. Directory entries can be opened recursively. |
| `GET /projects/{pid}/file?path=` | Bounded UTF-8 preview: `{path,name,size,content,encoding,truncated}`. Binary files return 415; they can still be imported for analysis through the agent's project import tool. |
| `GET /projects/{pid}/history` | Reads local `.openai4s` history status and session directory: `{directory,status,last_saved_at,error,sessions,truncated}`. Timestamps are epoch milliseconds. Does not trigger a save. |
| `POST /projects/{pid}/history` | Saves project settings and current sessions, then returns the same directory/status envelope. A failed save returns the standard 503 error with archive status nested under `history`; the conversation remains in the daemon database. |
| `GET /projects/{pid}/history/{sid}?revision=` | Reads the latest or a specified immutable history revision: `{session_id,title,revision,branch_id,saved_at,can_continue,revisions,messages,cells,files,settings,omissions,read_only,untrusted}`. Messages and Cells describe the saved active branch. `can_continue` requires an existing root session in this same project. Saved records never restore execution authority. |
| `GET /projects/{pid}/history/{sid}/file?revision=&path=` | Downloads the checksummed file bytes from that revision as an attachment. Paths must match that revision's file manifest; traversal, symlinks and corrupted objects are refused. |
| `DELETE /projects/{pid}` | Deletes project + frames, unlinks artifact files and session workspaces → `{"ok":true,"freed_files","freed_sessions"}`. While a remote job may still run in one of its sessions: `409 remote_jobs_running`, with the body and the `?leave_remote_jobs=1` of `DELETE /frames/{fid}`. The jobs of sessions that the caller may not see count in `live_jobs`, but `places` does not name these sessions. |
| `GET /projects/{pid}/notes` | `{"notes":[note…]}`. |
| `POST /projects/{pid}/notes` | Body `{content}` → note JSON. |
| `DELETE /notes/{note_id}` | `{"ok":true}`, also for an unknown id. Team mode answers a non-admin's unknown id `404` `not found`, the same as a note in a project they cannot read (INV-13). |
| `GET /projects/{pid}/folders` | `{"folders":[…]}`. |
| `POST /projects/{pid}/folders` | Body `{name}` → folder row. |
| `PUT\|PATCH /folders/{fid}` | Rename → `{"ok":true}`. An unknown id is `404` `folder not found` and nothing is written; it used to answer `200 {"ok":true}`, which a client could not tell from a rename that landed. A missing, blank or non-string `name` is `400` `folder name cannot be empty` (an unknown id is still `404`); `{}` used to blank the name and a non-string answered `500`. Team mode answers a non-admin's unknown id and a folder in a project they cannot read with the same `404` `not found` (INV-13). |
| `DELETE /folders/{fid}` | `{"ok":true}`, also for an unknown id. Team mode answers a non-admin's unknown id `404` `not found`, the same as a folder in a project they cannot read (INV-13). |
| `POST\|PUT\|PATCH /frames/{fid}/folder` | Body `{folder_id}` (or null) → `{"ok":true}`. |
| `GET /example/session` | `{seeded,frame_id,project_id,started,running,seeds_at_startup,error,result}` — state of the bundled example analysis. `started` is always `false` on a GET. `result` is `{cells, failed}` for the last run this daemon performed (how many of the example's cells did not complete), `null` before one has finished. |
| `GET /example/disciplines` | G-29: `{project_id, examples:[{key, field, data, name:{en,zh}, frame_id}], running, error, results}` — the example sessions from other fields (chemistry, clinical research, physics, social science, engineering) and the session each became once seeded (`null` before, or after that session was deleted). |
| `POST /example/disciplines` | Body **must** carry `"confirm": true` (else `400 confirmation_required`); optional `lang` (`en`/`zh`, the sessions' own text) and `order` (example keys, seeded first). Seeds the missing examples on a background thread: each is a new session in `proj_example` whose two cells run in its own kernel through the notebook REPL, with no model call and no network; the kernel is stopped afterwards. Returns the same body as the `GET`; poll it while `running`. |
| `POST /example/session` | Body **must** be `{"confirm": true}`; anything else is `400 confirmation_required` and seeds nothing. Idempotent: already seeded → `{"seeded": true, "started": false}`; already running → `{"started": false, "running": true}`, which is distinguishable from a refusal. Seeding happens on a background thread, so this returns immediately and the client polls the `GET`. |

Granting a project-folder binding, discovery, and reads require authenticated local access
to a standalone daemon bound to loopback, without trusted-proxy configuration.
Team/nonlocal deployments return `403 local_project_folders_only`; existing
project and session management, including clearing a binding, stays available.
Source folders must not overlap the daemon's data directory. Project file routes return 404
for a missing project and `409 no_project_folder` for an unbound one. Reads
reject traversal, symlinks, credential paths, and multiply linked files through
the same descriptor-based file boundary used by workspace tools. They never
create the source directory. Session import does not restore local folder grants.

项目的 `folder_path` 是独立的只读数据来源，并非会话工作区。清空字段可解除绑定；
业务文件保持只读，只有专用 `.openai4s/` 历史目录会自动写入；删除项目或恢复会话
检查点不会删除该目录。浏览器选择的是服务端所在电脑的目录，
只有本机单用户服务开放这一入口；目录内容按需读取，未预加载为模型上下文。

The history endpoints use the same local-only folder grant and project guards.
Archives remain after deleting their database session; a newly linked project
can inspect them, while `can_continue` remains false for absent sessions.
Project metadata and files are retained in immutable revisions. Provider
credentials and global settings are not exported; known credential paths and
content are excluded or redacted, without a guarantee of detecting arbitrary
secrets in user files. History is excluded from ordinary project
file listing/search, and is available through these explicit history routes.

### Frames (sessions) and turns

**`@file` references are version-pinned.** A pinned reference sends the
frozen bytes of that exact version; it used to read the artifact's *live path*,
so the same reference meant different bytes once a later cell overwrote the
file. It has two spellings. The workbench writes `@name` in the text and sends
the version beside it, as a `mentions` entry `{filename, version_id}` on
`POST /frames/{fid}/message` (ART-16): the stored message, its bubble and the
session title are then exactly what the user typed. The text form
`@name#v-<version_id>` is still accepted from any client; the session title and
the queue preview drop its `#v-<id>`, and the stored message keeps what was
sent. A mention counts only while its `@name` token is in the text, so either
spelling is withdrawn by deleting the token. The model is told the version in
the header of the appended file block, not in the user's words. A same-project
reference belonging to another session is **materialised**
into this one (D3) when the turn is sent — not when the reference is typed, so
an inserted-then-deleted reference leaves no Artifact and no lineage edge
behind. Cross-project is refused with the same answer as absent.

The bare `@name` spelling — with no `mentions` entry pinning it — is
deprecated: it still works, and is removed in 1.1.0
(`artifact_refs.LEGACY_REF_REMOVED_IN`, which a test fails on). Until then it
resolves inside the calling session only, through the artifact's latest
*version* rather than its live path, and says in the injected block that it is
unpinned. Pin it with a `mentions` entry or the `@name#v-<version_id>` form.

With `stage1_trusted_delivery` enabled, ordinary messages remain routable while
the standard profile is incomplete. This is required for native control-tool
and sole `finalize_response` turns, neither of which needs a kernel. If routing
selects a Code Cell, `needs_setup`/`needs_repair` fails it with
`environment_not_ready`; an unreadable or ambiguous local inventory uses
`environment_readiness_unavailable`. The refusal occurs before a pending
environment switch, Cell identity/attempt, runtime start, or workspace side
effect, and the terminal job/WebSocket projection carries the stable code. The
complete structured gaps and copy-only repair commands come from
`GET /environments/status`. Approved/resumed plans retain a synchronous
pre-CAS check because their execution contract requires scientific Cells;
`plan:true` drafting remains available.

In team mode, project visibility grants the frame GET surfaces below, not
write authority. Every mutating `/frames/{fid}` request is owner/admin-only;
the D4 visibility toggle is stricter and remains owner-only, while the
POST-shaped Revert preview is the explicit read-only exception. Mutating
Artifact, annotation and share resource routes, plus body-addressed uploads,
resolve their owning root and enforce the same rule.


| Method & path | Behavior |
| --- | --- |
| `GET /frames?project_id=&limit=&cursor=&running=` | `{"frames":[…],"next_cursor":…,"has_more":bool}`. Keyset pagination, newest first; `limit` 1–200 (default 100). `cursor` is opaque — parsing it would couple a client to the sort key. An unreadable cursor is a `400`, never a silent restart, which would loop a client on page one. `has_more` is observed by collecting one row beyond the page, not inferred from the page being full: hidden abandoned sessions are filtered *after* the read, so a full-looking page is not evidence of a next one. A session is hidden only while nobody has used it: no message, title, Cell, or file (a session that only received an upload is listed). Each row carries `running`, `awaiting_approval` (a running turn blocked on an approval request), `awaiting_answer` (H-80: one blocked on the user's answer to `ask_user`), `current_step` (H-87: what a running turn is doing now, `{kind: "cell"\|"step", title}` read from the hub's live window -- the newest host step without a result yet, or a Cell still running -- and `null` while the model chooses its next action or when the session is not running) and `kernel_alive`. `running=1` (or `true`, `yes`) lists only the sessions with a live turn on this daemon, from one snapshot of its turns per request: a finished turn and a turn held after a failed one wait for nobody and are left out, while a queued turn, an asynchronous Notebook Cell and a turn blocked on an approval (`awaiting_approval: true`) are listed. Every other rule is the same — project scope, team visibility, root sessions only, the cursor and its order, the hidden-session rule and an observed `has_more` — and nothing on the page is counted from other users' turns. The hidden-session rule counts a Cell only once it is recorded, when it finishes, so a session whose only activity is a running manual Cell stays hidden from both pages until its first Cell is recorded. An empty snapshot answers `{"frames":[],"next_cursor":null,"has_more":false}`. No flag, `running=0` or `running=false` is the history page; any other value (an empty or bare `running` included) or a flag given more than once is `400 invalid_running` rather than an unfiltered page. The home page reads its Running list, count and project badges this way, so a running session created before the 50 newest is still listed. |
| `GET /session-pins` | G-37: the caller's pinned sessions, newest pin first, across projects: `{pinned:[{id,project_id,name,task_summary,status,updated_at}], max}`; a `failed` row whose last turn the daemon's restart ended also carries `status_reason: "daemon_restart"`, as `GET /frames` rows do. Per person (the settings key `session_pins`, `session_pins:user:<id>` in team mode); a deleted session or one the caller can no longer read is left out. |
| `PUT /session-pins/{fid}` / `DELETE /session-pins/{fid}` | Pin or unpin a session; answers like the GET. Pinning again moves it to the top; at most `max` (50) are kept, the oldest pin dropped. `404 frame_not_found` for an unknown session or one the caller cannot read, `400 not_a_session_root` for a sub-frame. |
| `POST /frames` | Body `{project_id,model?,reuse_empty?}` → frame JSON for a new root frame. `project_id` is required: a missing, empty or non-string id is `400 project_id_required` (create a project with `POST /projects` or list them with `GET /projects`); an id with no project row is `404 not_found`. With `reuse_empty: true` (the workbench entering a project that lists no session) the answer is the newest root session in that project that nobody has used yet — one the list hides — when there is one and it runs nothing (team mode: only the caller's own), instead of another new frame. |
| `GET /frames/{fid}` | Frame JSON. An unknown or deleted id is `404` `session not found` — the same sentence team mode gives a session the caller may not see (INV-13). It used to answer `200 {}`, so a tab still showing a session deleted elsewhere read it as a session with no fields. It also carries `model_profile_id` / `model_profile_revision` — the configuration the session is pinned to, `null` until its first send binds one — which the composer selector shows for the open session. List rows report the same pin. |
| `GET /frames/{fid}/auto-mode` | Durable Stage 2 logical-branch projection: feature/writable state, effective selection and precedence source, deployment metadata, read-only hard budget ceilings, sanitized current run, and last committed event identity/cursor. The run carries its own sub-modes, frozen at start (`result_review_mode`, `approvals_reviewer`). It carries its latest review and repair rounds counted from 0 (`review_round`, `repair_round`). For `completed_with_issues` it carries `unresolved_finding_count`. An imported run, a quarantined session, or a run whose proof fails carries none of these. It never returns prompts, hidden rationale, permission payloads, or reusable authorization. The default workbench reads it for the read-only Auto Mode block in the session options menu, as [auto-mode.md](auto-mode.md) specifies under *Workbench status surface*: on menu open, explicit retry, canonical event hints, reconnect and reopen. |
| `PATCH /frames/{fid}/auto-mode` | CAS selection update. Body requires `revision` and may set only `preset`, `result_review_mode`, and `approvals_reviewer`; setting all three to null clears the frame override. Disabled storage is 409, stale revision is 409, and imported quarantine is 423. It changes configuration only and starts no model or action. No workbench control sends it: the editor in [auto-mode.md](auto-mode.md) *Workbench status surface* §4 is not built. |
| `GET /frames/{fid}/auto-audits?subject_kind=&before=&limit=` | Newest-first sanitized durable audit summaries for the active logical branch. `subject_kind` is `result_review` or `permission_review`; `before` is an event cursor/id and `limit` is 1–500 (default 100). The response contains no raw assessment prompt, hidden rationale, permission request, or authorization capability. The workbench Audit view reads it in pages of 20 with a kind filter and copies only the allowlisted row fields. |
| `PATCH /frames/{fid}` | Updates `name`/`task_summary`, broadcasts `frame_update` → frame JSON. A body naming neither field changes nothing and still answers the full frame. An unknown id is `404` `session not found` — the same sentence team mode gives a session the caller may not see — and broadcasts nothing. It used to answer `200 {}`, which a client could not tell from a rename that landed. |
| `DELETE /frames/{fid}` | `{"ok":true}`. A sub-agent's frame is `404 not_a_session_root`, as on every route that acts on a Session's live state (sending a message, a checkpoint, a branch, a plan revision, a package install, a compute refresh): such a route names the Session, never one of its sub-frames. **Remote jobs:** a deletion does not stop them, and afterwards no route lists or reaches them. So while one may still be running on any branch of the session, also one that is not open, the answer is `409 remote_jobs_running` and nothing is deleted. Its body adds `live_jobs` (how many) and `places`, at most 10 of `{frame_id, frame_name, branch_id, branch_name, live_jobs, providers}`; the `branch_id` of the main line is the session's id. A job counts if `GET /frames/{fid}/compute/tasks?state=live` lists it while its branch is open. `?leave_remote_jobs=1` deletes all the same, and the jobs go on. When the record of jobs cannot be read, the answer is `503 compute_record_unavailable`; nothing is deleted then either, and the same parameter goes ahead. A Cell may submit one more job until the deletion has stopped it, so the jobs are counted again after that; whatever has been stopped can submit none any more. **Refused after the stop:** then, and when a deletion fails for another reason once it has stopped the session, the session is kept and takes work again at once. But what ran in it was stopped, what waited is cancelled, and its kernels are gone, as after an idle release (`kernel_status` with `state: "ended"`). If the removal of the records was what failed, its share links may be revoked as well. For a project that goes for each session that had been stopped by then. |
| `GET /frames/{fid}/messages?from=&limit=&branch_id=` | Branch-projected `{"messages":[{message_id,role,content,created_at,fork_checkpoint_id,artifact_refs,annotations?,attachments?,memories?,failure?,cancelled?,review_status?,turn_id?,execution_id?}…]}`. `annotations` is present only on a user message sent with pinned annotations: `[{number,kind,artifact_name,body}]`, the user's own comments for the bubble's attachment chip. `attachments` is present only on a user message sent with files from the composer: `[{artifact_id,name}]`, for the chips under its bubble. `memories` is present only on a user message whose turn's system prompt carried saved memories (Settings → Memory on): `[{memory_id,block,preview}]` (`preview` the first 120 characters), recorded when that prompt was built, so a memory edited or deleted later does not change what an earlier turn says it was given. The message `content` is what the user typed (the user's comments for a pin-only send); the annotation instructions go only to the model. A gated assistant row exposes the allowlisted `review_status:{status,unverified,user_truth}` plus its turn/execution identity so REST and WS replay can upsert the same canonical candidate. `failure` is present only on a message that recorded one, and carries `{request_id,code,output_committed?}` — an allowlisted projection of the row's metadata, never the exception. It exists because reopening otherwise lost both the support id and the retry veto: the socket event is gone once the tab closes and the stored row is a sentence. `output_committed` appears only when true; absent is "no claim". `cancelled` is present only on the stopped marker that closes a cancelled turn — a trailing assistant row written whether or not the turn streamed prose, in the request's language (`_Stopped by user._` / `_已由用户停止。_`, or the Auto Mode budget variant) — and carries the allowlisted `{request_id,execution_id,reason}` with `reason` one of `user` (an explicit cancel) or `auto_budget` (an Auto Mode budget denial ended the turn). Omitted `branch_id` selects the durable active branch; its inherited prefix and post-Revert continuation are included, while sibling/abandoned rows remain only in the audit source. `from` (default 0) and `limit` (default 300) are real slice parameters. **Latest-first paging:** `?newest_first=1` returns the newest page and adds `next_before_seq` + `has_earlier`; `?before_seq=<seq>` walks backwards. Without either, the response is exactly what it always was — oldest-first from `from`, and no cursor keys. It mattered because a 640-message session returned messages 0–299: the *oldest* page, with the newest 340 absent. The cursor is a `seq` bound rather than an offset, because newest-first plus OFFSET shifts on every arriving message. `has_earlier` is observed, not inferred from a short page — the branch projection can hide rows, which a client cannot tell from the end of history. `before_seq` that is not an integer is `400 invalid_cursor`. |
| `GET /frames/{fid}/steps` | `{"steps":[…]}` (persisted semantic steps). A finished step's `output` may carry `summary_parts`, the structured form of its English `summary` that clients word in the UI language; older steps have only `summary`. A Notebook REPL cell's artifact step carries `input.origin: "notebook"`: the live chat never streams a manual cell's steps (it is not an agent turn), so the transcript leaves such rows out on reload too. |
| `GET /frames/{fid}/approvals` | `{"root_frame_id","approvals":[…]}` — every approval request this session asked, oldest first: `{decision_id, frame_id, state, scope, message, resolution_context, created_at, resolved_at}` — `state` is `pending\|allowed\|denied\|timed_out\|cancelled` and `message` a denial's reason — plus the card fields the `await_permission` event showed (`tool`, `kind`, `title`, `input`, `target`, `suggested_patterns`, `scopes`, `sub_agent`, `dangerous`, `choices?`, `policy_review_kind?`, `resolved_file_path?`). The transcript interleaves them with messages and steps, so a reload keeps every decision. 404 for an unknown session. |
| `POST /frames/{fid}/message` | Starts a turn. An unknown or deleted session is `404` `session not found` before anything is reserved, queued or written — it used to be accepted, and the turn ran with no session row to show it. Body `{request}` (or `{input_data:{request}}`), optional `model`, `plan`, `explore`, `task_mode`, `annotation_ids`, `mentions`, `attachments`, `client_request_id` (see below). `steer:true` (G-60, the token chip's "Wrap up now") queues the message already marked "insert at next step", so the running agent turn reads it at its next step (see `…/execution-queue/{execution_id}/steer`); with no agent turn running it is `409 no_running_turn` (and `409 steer_unavailable_plan` while a plan is drafted) and nothing is queued or started; a message with attachments, pins, plan or task mode is `400 steer_not_supported`. `mentions` is a list (at most 64) of `{filename, version_id}`, each pinning the `@filename` token of the request text to that artifact version (see `@file` references above); other keys are ignored, an entry whose token is not in the text is not resolved, and a malformed list (not a list, a missing or empty `filename`, a control character in it, a `version_id` that is not `v-` plus 6–64 alphanumerics) is `400 invalid_mentions` before anything is stored. `attachments` is a list (at most 64) of `{artifact_id,name}` naming the uploads the composer showed as going with this message; only those two keys are stored on the user row (duplicates by `artifact_id` dropped), it changes nothing the model reads, and a malformed list (not a list, an `artifact_id` outside `[A-Za-z0-9_.-]{1,128}`, an empty name, a name over 512 characters or with a control character) is `400 invalid_attachments` before anything is stored. `model` never re-pins a pinned session — switching a session's model is `POST /frames/{fid}/model-binding {model_id}`. `task_mode` is one of `analysis_run` (default) / `reusable_pipeline` / `codebase_change`; an unrecognised value is `400 invalid_task_mode`. A non-default mode appends a guidance fragment to the turn's user message (the stored message row is unchanged). Only an EXPLICIT `task_mode` additionally makes the Host require and verify `source_files` / `entry_points` / `architecture_summary` / `test_evidence` on that turn's completion; omitted, the mode is classified conservatively from the request text and stays advisory — the fragment (with an honest advisory note) is appended, but completion is never gated, so a classifier false positive cannot refuse an honest answer. `plan:true` drafts a reviewable plan instead of executing: the turn gets no tools, and unless the request already opens with plan-mode text (`[Plan Mode]` / `[计划模式]`, which the workbench prepends) the server appends a plan-draft instruction to the turn's model input — Chinese when the request contains CJK, otherwise English — asking for a short approach plus a fenced `json` block `{title, rationale, confidence, steps:[{id,title,detail,deliverables}]}` (the stored message row is unchanged). A captured draft emits `plan_ready` and is readable at `GET /frames/{fid}/plan`. A plan turn's result (the waited response and the job result) carries `plan_captured` (boolean; absent on non-plan turns), and a plan turn that completes without yielding any steps emits `plan_not_captured` rather than `plan_ready` — its status is still `completed`, because the model did answer, but there is no plan to approve. With `wait:false` → `202 {"status":"accepted","frame_id","job_id","execution_id","owner":{"kind","id"},"queue_position","request_id","model_binding":{"model_profile_id","model_profile_revision"}}`; `model_binding` is the pair this turn was admitted under (`""`/`0` when unpinned) — the first send is what pins a fresh session, so this is where the composer learns it; `request_id` is the local id this turn will be named by everywhere else — the failure `frame_update`, the job result, the persisted assistant message and `GET /frames/{fid}/messages` all carry the same one, and a `wait:false` client has no other synchronous chance to learn it; default (`wait` omitted/true) blocks for the turn result.

When `annotation_ids` are sent, **both** branches additionally carry `annotations` and `annotation_reservation_id`. Admission is exactly-once: the pins named are claimed atomically, only what was actually claimed is quoted into the prompt, and `annotations` says what became of them — `sent` (consumed), `pending` (the turn was accepted but the consume did not confirm; they are still reserved, so neither retry them nor treat them as gone) or `none` (this request claimed nothing, because a concurrent turn won the race, and they are still the user's to send). The fields are **absent** when no pins were sent: an absent field and a field saying "none" are different claims. `annotation_reservation_id` is what `GET /frames/{fid}/admissions/{reservation_id}` is asked about after a lost response — a dropped connection, a closed tab, a reload — and it is scoped to the frame, so it is a value a client holds rather than a capability. A synchronous refusal (413/409/429, or a worker that could not be started) releases the reservation and leaves the pins `open`; a failure with **no** response is not a refusal and must not be treated as one. A valid sole `finalize_response` is an Engine completion (even if an earlier step ran a Cell); `host.submit_output(...)` is the only completion emitted from inside a Python Cell. Ordinary prose/results and max-turn exhaustion are not success. |

When `client_request_id` is sent, the message carries a **submission receipt** (NV-01). It is exactly 32 lowercase hex characters, which the workbench mints from the platform CSPRNG and stores before dispatch; anything else is `400 invalid_client_request_id`. It is only for a `wait:false` send without pinned comments: with `annotation_ids` it is `400 client_request_id_with_annotations` (those use `annotation_reservation_id`), and with `wait` omitted or not `false` it is `400 client_request_id_requires_async`; a sub-frame is `404 not_a_session_root`. The receipt is claimed, keyed on session root + the sender's identity (the team-mode user, or nobody in a single-user daemon) + the id, before the model is frozen, a ticket is taken or a file is resolved. The first request's `202` is the usual body plus `admission_state:"accepted"` and `client_request_id`. A later request naming the same key never submits: if its normalized input (request text, `mentions`, `model`, `plan`, `explore`, `task_mode`) has the same digest it is answered with the original receipt — the `GET` body below plus `status` (the `admission_state`), `owner`, a live `queue_position` (`null` once the turn left the queue) and `replayed:true` — as `202` when `accepted` or `pending` and `200` when `refused` or `indeterminate`; with a different digest it is `409 client_request_id_conflict`. A refusal (413/409/429, a correlation write that failed — `500 admission_not_recorded`, or a worker that could not start) is recorded on the receipt as `refused` with its code. A request without `client_request_id` gets exactly the response it always got.

| Method & path | Behavior |
| --- | --- |
| `GET /frames/{fid}/message-admissions/{client_request_id}` | `{"client_request_id","frame_id","admission_state","job_id","request_id","execution_id","branch_id","model_binding":{"model_profile_id","model_profile_revision"}\|null,"refusal":{"code","status"}\|null,"created_at","updated_at"}` — what a client asks after its plain-message `202` was lost (a dropped connection, a 5xx, a reload). Read-only: it never submits. `admission_state` is `pending` (claimed, not yet confirmed), `accepted` (the worker started; the ids, branch and model pair are the ones it was admitted under, whatever was re-pinned or switched since), `refused` (not started; ids are `null`, `refusal.code` says why — `queue_full`, `message_too_large`, `admission_not_recorded`, `worker_not_started`, … — and `daemon_restarted_before_admission` for a row a previous daemon claimed but never correlated) or `indeterminate` (a previous daemon correlated a ticket and stopped before recording whether its worker started; nothing durable says, so neither resend blindly nor assume it ran). The receipt confirms queue acceptance only: progress and results come from the execution queue and history. `404 message_admission_not_found` when this session (a root, not a sub-frame) has no such receipt for **this** identity — the same answer for another member's key, an admin's read of it, another session's key and a guessed one. |
| `GET /frames/{fid}/execution` | Authoritative FIFO snapshot: `{root_frame_id,owner,queue,queued_count,active_count,closed,close_reason}`. Owner/queue entries include `execution_id`, `{kind,id}` owner, status, position, branch/language/generation and resource keys when known. |
| `POST /frames/{fid}/cancel` | Scoped cancellation. Body `{execution_id,owner:{kind,id}}` (or `owner_kind` + `owner_id`) and optional `reason` → `{ok,execution_id,owner,scope,…}`. Missing identity returns HTTP 400 with `error`; stale/mismatched identity returns `ok:false`. A queued cancellation does not affect the active owner. Cancelling a running agent execution also stops the `exec_background` cells that turn launched (SIGINT, then an exact kill after a grace period; they end `interrupted`); the result then carries `background_stopped: [exec_id…]` (omitted when there were none). Background cells launched by an earlier turn or from the Notebook keep running. |
| `GET /frames/{fid}/status` | `{"frame_id","running","status","awaiting_approval","awaiting_answer",kernel:{…kernel status…}}`. `status` is the **frame's** stored status, which `running` cannot express: `running:false` is equally true of a session that completed, one that was cancelled and one that failed, so a client reopening a session could not tell which and could not restore a failure that had already ended. `awaiting_approval` is `true` while the turn is blocked on an approval request (it reads `processing` like any running turn), and `awaiting_answer` while it waits for the person to answer a question the agent asked. |
| `GET /frames/{fid}/background` | `{"frame_id","cells":[{exec_id,status,started_at,ended_at,interrupted,stop_requested,launched_by:"agent"\|"user",code_preview,output_tail}]}` — this daemon's background cells (`host.exec_background`) for the session, so a cell still running can be seen. Not the source: `code_preview` is the first statement and `output_tail` the last printed line, both through the free-text redactor; `started_at`/`ended_at` are epoch ms. An empty list for a session that launched none. |
| `POST /frames/{fid}/background/{exec_id}/stop` | Stops that one background cell: SIGINT, then an exact kill after a grace period, on its own thread, so the answer is immediate: `200 {"ok":true,"exec_id","status":"stopping"}`. `409 {"ok":false,"exec_id","reason",status?}` when no such cell is live or it is not running; `400` for a malformed id. Owner/admin only in team mode; refused (423) on a quarantined imported session. A turn's own background cells are stopped with the turn (`POST /frames/{fid}/cancel` names them in `background_stopped`); this is for any other. |
| `POST /frames/{fid}/feedback` | Body `{key,rating}` → `{"ok":true}`. |
| `GET /frames/{fid}/feedback` | `{"feedback":[…]}`. |
| `GET /frames/{fid}/session/export` | Raw deterministic Session-package ZIP with `X-Content-SHA256` and `X-OpenAI4S-Session-Schema`. It contains branch-owned messages, complete sanitized provider groups/wire state, Notebook and Artifact/lineage records, Revert cursors, evidence reviews and checkpoint plan/review/memory snapshots; secret material is rejected. The text of memories from outside the session's project (the global tier, another project, one since deleted) is left out, as a share leaves it out: the ledger's memory tool calls, a user message's applied memories, the checkpoints' memory snapshots in `snapshots.json` and the runtime evidence's `memory` steps and host-call previews keep their records and memory ids, with `[withheld: a memory from outside this session's project]` in place of the text. `?memories=all` keeps it (`project`, the default, leaves it out; any other value answers `400 invalid_memories`); `memory.json` lists the project's own memories either way. Optional `runtime/*.json` members add the host environment, the session's resolved model configuration (endpoint class and fingerprint, never its URL), delegated children and their ledgers, every activity card, host calls, permission requests without payloads, compactions and session-scoped remote compute jobs, with a content-free `runtime/diagnosis.json` and `DIAGNOSTICS.md` (see `docs/architecture.md`, *Runtime evidence in Session packages*). State the package refuses to publish answers `409 session_not_exportable` with the refusal in `error`, and nothing is published in part: Auto Mode history that does not resolve against the packaged branches, ledger turns, Artifacts and versions, a revert still awaiting recovery, records past the package limits, or secret material. |
| `POST /sessions/verify` | Raw Session ZIP body (same limit as import) → HTTP 200 with the `verify_package` report: `{ok, format, schema_version, archive_sha256, files_verified, problems, verifies}`. Reads only the archive — no daemon state, no network, nothing admitted to the database — so a recipient can check what they were handed before deciding to import it. Beyond the hashes it runs the importer's own preflight on the records, so a package it passes is one `/sessions/import` admits; a refusal is reported in `problems` as `the importer would refuse this package: …`. The frontend calls this *before* `/sessions/import` and refuses the import when it fails. `verifies` states plainly what the check does not establish: internal consistency is not authorship, which would need a signature. |
| `POST /sessions/import` | Raw Session ZIP body (not JSON, maximum archive 128 MiB) → HTTP 201 with new `{project_id,root_frame_id,active_branch_id,kernel_state:"ended",view_only:true,trust_state:"quarantined",explicit_recovery_required:true,…}`. The entire archive is preflighted as untrusted input, all identities are remapped, permissions are downgraded, review automation is disabled, and no Kernel/hook/package code starts. The quarantine is durable: frame-scoped mutations return HTTP 423 until the user calls `POST /frames/{fid}/recovery/actions/restart_fresh` with `{"confirm":true}`; read/export/delete remain available. |

### Plan mode

| Method & path | Behavior |
| --- | --- |
| `GET /frames/{fid}/plan` | `{"frame_id","plan_id","status","plan"}` (nulls when no plan). |
| `POST /frames/{fid}/plan/approve` | `202 {"status":"accepted","frame_id","job_id","request_id","execution_id"}` — auto-execution runs in the background; `request_id` correlates with the failure surfaces exactly as the message route's does. `execution_id` is a real coordinator execution taken at submit, so the 202, the job poll, the socket and any failure all name the same one; a plan turn is queued behind the running turn and holds the session until it has written its own outcome, exactly like a message turn. The approve/resume routes claim the plan row before answering, and the background turn always settles that claim — `failed` when it faults, `paused` when it is cancelled, including a cancellation that arrives while it is still queued. |
| `POST /frames/{fid}/plan/resume` | `202 {"status":"accepted","frame_id","job_id","request_id","execution_id"}` — runs only the plan's **unfinished** steps. `409 plan_not_paused` when the plan is any other status, refused synchronously: the `paused` → `executing` transition is a compare-and-swap performed *before* the 202, so of two concurrent resumes exactly one is accepted and the other is refused with the status it lost to, instead of both being handed a job that runs the same steps. A step counts as settled when it is `completed` or `failed`: `failed` is a decision the agent made and moved on from, while `in_progress` was interrupted with no record of how far it got, so it is re-run. The resume seed names the settled steps and instructs the agent not to redo them. A paused plan with nothing unfinished is marked `completed` without running a turn. |
| `POST /frames/{fid}/plan/revise` | Body `{changes}` (or `{feedback}`); empty → `400 {"error":"changes required"}`; else `202 {"status":"accepted","frame_id","job_id","request_id","execution_id"}`. The revision runs as a `plan:true` turn whose seed already opens with plan-mode text, so no second draft instruction is appended. |
| `POST /frames/{fid}/plan/discard` | Result of `runner.discard_plan` (synchronous). |

Approve, resume and revise each run an ordinary turn whose stored user message is a server-written seed. Seeds are written in the plan's language: Chinese when the request that drafted the plan (the newest user message stored no later than the plan row), the plan's own text, or the revision feedback contains CJK; otherwise English. The turn's narrations and completion headings take their language from that seed, so an English plan executes with English `Metrics:` / `Completed work:` headings.

Under the Stage 1 flag, `approve` and `resume` run the same standard-profile
preflight **before** their draft/paused compare-and-swap. A readiness refusal
therefore uses the 409/503 codes above and leaves the plan in its prior state;
it cannot strand a plan as `executing` without an admitted job. Draft/revise
remain non-executing authoring operations and are not readiness-gated.

### Cluster batch jobs (orchestration)

Long unattended work: submitted here, executed by whatever resource plane the daemon has (this machine by default, a scheduler when `cluster.toml` configures one). The API is deliberately backend-neutral — a response names an `allocation_id`, never the scheduler's job id, and a `profile` name, never a queue (INV-2, decision D5).

Nothing here submits synchronously. A request writes a durable row; the reconciler loop does the talking on its next pass. That is what makes a cancel survive a daemon restart, and what keeps one submission from being attempted twice by a request thread that goes away mid-flight.

| Method & path | Behavior |
| --- | --- |
| `POST /orchestration/jobs` | Body `{command: [...], profile?, backend?, workdir?, environment?, project_id?}`. `202 {id, phase, ...}` — accepted, not started; `201` would promise a resource that has not been granted. `command` **must** be a list: a string is refused with `400 invalid_command`, because splitting a command line is where quoting bugs become injection. Unknown profile → `400 unknown_profile` (with no usable `cluster.toml`, every profile but the default `cpu-interactive` is unknown); unknown backend → `400 unknown_backend` with the available ones (`cluster` without a `cluster.toml` says so and names the file). In team mode both built-in backends are **admin only** (`403 admin_only`, with the refused `backend` named) — see below. |
| `GET /orchestration/jobs` | `{jobs: [...]}`, filtered to the caller's own unless they are an admin. `project_id`, `limit` and `all=0` (hide terminal) narrow it. A finished job whose backend reported an exit status carries `exit_code` (here and in the detail); the local backend reports a command that could not be started (exit 126/127) as `reason: BOOTSTRAP_FAILED`, with the start error in its stderr log. |
| `GET /orchestration/jobs/{id}` | One job plus its `allocation` (the live attempt) and `allocations` (every epoch). Someone else's job is `404`, not `403` — which jobs exist is itself information about what a colleague is working on. |
| `POST /orchestration/jobs/{id}/cancel` | Records the desire to stop and returns `{ok, reason}`; the reconciler runs the cancel barrier. `409 already_final` when the job has already ended. An admin cancelling another user's job is recorded as `ADMIN_CANCELLED` rather than `USER_CANCELLED`. |
| `GET /orchestration/jobs/{id}/logs` | `{allocation_id, stdout, stderr}` — the tail (64 KiB) of what the job wrote. |
| `GET /orchestration/profiles` | `{cluster, configured, profiles: [{name, cpus, memory_mb, gpus, walltime_s, nodes}]}`. The queue and service-class each profile maps to are **not** in this payload: they live in `cluster.toml` and nowhere else. |

**Which backends a member may name.** Neither built-in backend is available to a member in team mode. `local` runs `Popen(argv)` as the **daemon's** uid, outside the kernel sandbox, with the daemon's filesystem access. `cluster` invokes the scheduler with the daemon's Unix identity and site credential; OpenAI4S has no authenticated mapping from a browser member to a scheduler account. Both therefore spend or expose instance resources and are admin only, by the same rule that makes `/compute/jobs` admin only.

The check runs *after* the backend name is validated and *before* anything is written, so a misspelled backend still reads as `400 unknown_backend` rather than a permission problem, and a refused submission leaves no workload row and no audit entry behind.

A single-user daemon is unaffected (INV-1): without team mode there is no member/operator distinction, because the person running the daemon is the operator.

Note what this does **not** do: it does not put `LocalBackend` inside the kernel sandbox. That sandbox degrades visibly rather than failing closed on hosts that cannot give it namespaces, and a privilege boundary that is sometimes absent is worse than a refusal. Member-submitted local work wants a separate, fail-closed `local-sandboxed` backend designed as one.

### Where a session runs (cluster sessions)

A session's kernel is on the daemon by default. Asking for it to be on a granted resource instead is these three routes, and the answer they exist for is `readiness`: a cluster session is not one boolean but four conditions (INV-5), so the payload names the one that is outstanding. "Queued for a node", "waiting for the worker to dial in" and "starting the kernel" are three different waits with three different expected durations, and one spinner for all of them is how a user concludes the product is broken.

| Method & path | Behavior |
| --- | --- |
| `GET /sessions/{id}/compute` | `{session_id, location}` — `location:"local"` with `workload:null` when this session runs on the daemon, which is the default and is not an error. On a cluster session: `readiness:{ready, blocked_on, allocation_granted, worker_registered, workspace_ready, kernel_ready}`, `workload:{id, profile, phase, desired_state, reason, execution_epoch}`, `allocation:{allocation_id, epoch, phase, reason}`, `lease:{idle_ttl_s, max_lifetime_s, last_active_at, created_at, released_at}`, and `state_lost_epochs` — the epochs whose kernel memory was lost to a node failure. Someone else's session is `404`, not `403`. |
| `POST /sessions/{id}/compute` | Body `{profile}`. `201` with the same status payload only when the selected backend explicitly provides verified per-allocation OS isolation. A backend without that optional capability returns `409 {ok:false, code:"remote_isolation_required", error, backend}` before any session-keyed workspace, workload, lease, allocation, or bootstrap credential is written. The built-in `LocalBackend` and Slurm backend do not claim the capability, so interactive `SESSION` placement through them currently fails closed; `BATCH` submission is unaffected. A shared Unix uid plus `0700`/`0600` modes is insufficient because a sibling allocation can still read the unused credential. A profile the operator has not configured is `400 unknown_profile` rather than a guess: guessing is how a session lands on resources its owner never chose. A daemon with no worker listener answers `409 not_configured` and says which variable turns one on — the listener is off by default because a listener on every laptop that will never run a cluster job is an attack surface, not a convenience. In team mode this request is also **admin only**: the scheduler is invoked with daemon-managed identity or credentials, not an authenticated account belonging to the browser member. |
| `POST /sessions/{id}/compute/release` | Records the desire to stop and ends the lease; the reconciler runs the cancel barrier. `{ok, session_id}`. In team mode only the session owner or an admin may release it; project visibility alone does not confer control of another user's allocation. |

`state_lost_epochs` is what the UI turns into a banner. When a node dies the kernel's memory dies with it — variables, imports, the seed somebody set three cells ago — and the session continues on a new epoch. Saying so is mandatory (INV-11): the results afterwards look exactly like results from the session that was lost.

### Cross-session attention

| Method & path | Behavior |
| --- | --- |
| `GET /attention?limit=&cursor=` | Read-only aggregation of what is waiting across every visible session: `{items, next_cursor}`. An item is `{id, source_kind, source_id, state, severity, frame_id, project_id, title, updated_at, target:{surface,dock,frame_id}, action_hint, step}`, where `step` (G-34) is `{tool, target}` for a pending approval -- `target` only a network request's host or a shell command's program name, never a URL, path or argument list -- and, for a waiting `question` (H-87), `{tool: "ask_user", target}` with the first question's header (or text) scrubbed of URLs, paths and secrets and cut to 80 characters; `null` otherwise. Four closed sets: `source_kind` ∈ `running`/`queued`/`approval`/`question`/`recovery`/`blocked`/`compute`/`failed`/`finished`, `severity` ∈ `high`/`medium`/`low`, `target.surface` ∈ `session`, `target.dock` ∈ `timeline`/`recovery`/`security`/`compute`/`conversation`. A `failed` item (H-88) is a session whose last turn ended as `failed` (`state` `failed`, high; `interrupted`, medium, when the daemon's restart ended it -- the frame row's `status_reason: "daemon_restart"`), `cancelled` (`state` `stopped`, medium) or `blocked_by_guardian` (`state` `blocked`, high) after the caller last had it open (`POST /frames/{id}/seen`); its `source_id` is the session, `updated_at` is when the turn ended, `action_hint` is `open`, and its dock `conversation` opens the session and no pane. A `finished` item (H-89) is the same for a last turn that ended `done` (`state` `done`, low); a session package import does not count as a turn ending. A session already carded for another reason gets no second, ended-session card. In team mode it covers only the caller's own sessions. They are closed so the client builds navigation locally and the server never emits a URL. Items are deduplicated by `source_kind + source_id` — one card per fact, not per source that noticed it. The cursor is keyset over `(updated_at, id)` and bound to the caller's scope and filter fingerprint. Team visibility is applied *before* aggregation, ordering and `limit`, so a row the caller may not see cannot consume a slot. The GET has no side effects: no kernel spawn, no provider call, no harvest. Retry / approve / restore remain on their existing mutation routes. |
| `POST /frames/{id}/seen` | H-88: record that the caller has the session open now: `{frame_id, seen_at}` (`frame_id` is the session root, `seen_at` epoch ms). Writes only the caller's own mark (the team user id, or one shared mark without team mode), which only moves forward and survives a restart; no turn, kernel or provider is touched. An ended session is unread for a person while its `frames.ended_at` (stamped whenever a terminal status is written) is later than their mark. The workbench writes it when a session is opened, when it is left and when the page is hidden. 404 `session_not_found` for an unknown id; in team mode the frame scope guard applies (404 for a session the caller may not see, 403 for one they may read but not control). |

### Permissions

| Method & path | Behavior |
| --- | --- |
| `POST /frames/{fid}/decision` | Answers a pending `await_permission` prompt. Body `{decision_id,allow,scope?("once"),pattern?,message?}`. A live decision returns `{ok,decision_id,allow,scope,resolution_context:"live_thread",requires_continue:false,original_action_executed:null}` and wakes the exact blocked call. After daemon restart it returns `resolution_context:"after_restart"`, `original_action_executed:false`, and `requires_continue:true` for an approval; no stored arguments are replayed. A restart `once` approval also returns its exact-grant `continuation_expires_at` and `continuation_authorization`; broader scopes persist a standing rule. Unknown, cross-frame, conflicting, or expired decisions return `ok:false` with `error`. Item 14: an answer for `request_network_access` with a scope wider than `once`, whose `pattern` (or, with none, the card's `target`) would be stored as a network rule that matches no request (`10.0.0.0/8`, a text of only spaces, a name with a path), is `400 network_rule_refused` with a message naming the forms a rule takes: nothing is recorded, the prompt stays pending and can be answered again. |
| `GET /frames/{fid}/permissions` | `{"root_frame_id","project_id","rules":{"global":[…],"project":[…],"conversation":[…]}}` — the rules effective for that conversation, by tier. |
| `GET /permissions` | `{"rules":{"global":[…]}}` — the global tier alone, for Settings with no session open (the same rows the per-frame read carries). |
| `POST /permissions` | Upsert a rule. Body `{scope("global"),scope_id?,frame_id?,tool("*"),pattern("*"),decision("ask")}`; when `scope_id` is omitted but `frame_id` given, the scope id is derived from the frame → `{"ok":true,"rule_id"}`. R3-NET-6: a `request_network_access` pattern is stored as the host it names, the way the card asks about it (`Example.ORG.`, `example.org:443`, `https://example.org/x` and `.example.org` are `example.org`; a raw international name its IDNA form; `[v6]` the address), and a glob in lower case, so one host typed two ways is one rule; a pattern with a path and no scheme names no host, and is refused since item 14 (below). R5-REV-1, R5-REV-2: an input method's stops (`。`, `．`, `｡`) are read as the ASCII one wherever they are typed (`*.example.org。` is `*.example.org`, `[::1]。` is `::1`), and a URL is its host whatever path or query follows it; only the empty pattern and `*` itself are stored as `*`. R6-REV-7: the pattern is read in its ASCII spelling, with every full-width form (`＊`, `：`, `［`, a letter or digit) as its ASCII character and characters a screen shows nothing for dropped. R6-REV-3: what follows a host's colon is a port, or the pattern names no host (`2001:db8::1x`, `example.org:abc`) and is refused since item 14. R6-REV-4: where a pattern begins with a bracket group holding a colon and is no bracketed address, or has text after the bracket, an allow reads that bracket as a literal (`[::1]*` as `[[]::1]*`), which matches no host, so such an allow is refused since item 14; a deny or an ask keeps the group as the class it was typed as (R7-REV-6), and is saved where that matches a host. The card's remembered pattern is stored the same way. R9-LOOK-1: an allow and a deny store some patterns differently (a deny keeps a character class as typed), and the page changes a rule's decision by sending its stored pattern back: the row holding exactly that pattern under another decision is the rule being changed. It is stored again as a rule typed with that pattern and the new decision would be, under the same `rule_id`. R9-LOOK-2: no other rule is changed for it, and the answer is `409 rule_change_refused`, with nothing written and a message that says why, in two cases: another row already holds the pattern the rule would be stored as (that row is neither given the new decision nor removed), and the rule would not come back (a deny or an ask typed with a character class is another rule as an allow stores it, so `[A-C]x.example` is not made an allow in place: delete it and add the rule that is wanted). R9-LOOK-3: a card's remembered answer is not refused for either of these reasons (item 14's refusal, on `POST /frames/{fid}/decision`, still applies); where its pattern would be one of these two changes it is stored as a rule typed anew is, in the row that holds the stored pattern or in a new one. `scope`, `scope_id`, `frame_id`, `tool`, `pattern` and `decision` are strings or absent, and `decision` is `allow`, `ask` or `deny`: anything else is `400 bad_request` (a number sent for `pattern` used to find the row SQLite reads it as, and `0` was `*`). Item 14: a `request_network_access` rule that would match no request -- `10.0.0.0/8`, a text of only spaces, a name with a path, an allow stored with a literal bracket (`[::1]*`) -- is `400 network_rule_refused`, with nothing written and a message naming the forms a rule takes (a host, a glob of hosts, an IP address, a URL); it is judged as the gate reads the decision, so a deny typed with a class that matches hosts is saved. A change of a row's decision that R9-LOOK-2 refuses is refused for that reason first. |
| `POST /permissions/reset` | Re-seeds defaults → `{"ok":true,"rules":[…]}`. |
| `DELETE /permissions/{rule_id}` | `{"ok":true}`. |

### Image annotations (figure review)

| Method & path | Behavior |
| --- | --- |
| `GET /frames/{fid}/annotations?artifact_id=` | `{"annotations":[annotation…]}`. |
| `GET /frames/{fid}/admissions/{reservation_id}` | `{"reservation_id","state","annotations":[id…],"request_id","job_id"}`, or `404` when this session has no such admission. What a client asks after its 202 was lost. Scoped to the frame: a reservation id travels in a response, so it is a value a client holds and not a capability. |
| `POST /frames/{fid}/annotations` | Body `{artifact_id,body` (or `text`)`,artifact_name?,x?,y?}` (`x`/`y` are 0–1 fractions; `rel_x`/`rel_y` accepted as aliases). With the Stage 9 workbench on, also `kind?` (`image`, the default, `pdf` or `html`; else `400 invalid_kind`) and `locator?`, the place in that kind of file (§4): a `pdf` pin needs a `quote`, an `html` pin a `quote` or a `selector` (`400 invalid_locator`), and an `image` pin falls back to `x`/`y`. Missing artifact_id/body → 400; in team mode, an `artifact_id` that is no file of a session the caller may see → `404 artifact not found`; else `201 {"annotation":…}`. The server binds the pin to the artifact's **current version id + checksum**; a client may not supply them. On send, that exact version's bytes are read (its immutable snapshot, else the live path verified against the checksum) — a file overwritten after the pin is refused as `version_changed`, never substituted. |
| `PATCH\|POST\|PUT /annotations/{aid}` | Body `{body?,status?}` → `{"annotation":…}`, `404`, `400 invalid_status`, or `409 annotation_reserved`. `status` is a whitelist (`open`/`sent`/`resolved`/`dismissed`); `reserved` is not publicly writable, because that state is entered only together with its holder and a row holding nothing is released by nothing. A pin currently held by an in-flight turn refuses with 409 — the check and the write are one statement, so a reservation taken concurrently is respected rather than raced. |
| `DELETE /annotations/{aid}` | `{"ok":true}`, or `409 annotation_reserved` while a turn holds the pin. Same single-statement guard as PATCH. |

### Kernel / notebook (per-session)

Kernel status and execution-log reads are lazy: they never start Python or R.
The first Agent/user Cell starts only the selected language; a native-tool or
`FinalizeAction`-only turn can complete with no kernel process.

| Method & path | Behavior |
| --- | --- |
| `GET /frames/{fid}/execution-log` | `{"kernels":[id…],"entries":[cell…]}`; entries include stable `producing_cell_id`, `cell_index`, session-monotonic `state_revision`, attempt-derived `generation_id` (nullable for legacy rows or when no worker was acquired), `kernel_id`, `language`, `origin`, source/output/error, files/figures, usage, immutable retry metadata when recorded, optional `inlined_script:{path,content,size_bytes,truncated,sha256}` when the cell only ran a workspace script (`exec(open(…))`, `runpy.run_path`, `%run`, R `source()`; the script as read just before the cell ran, at most 256 KB, `sha256` null when truncated; null on older rows), `egress_blocked` (H-64: how many of the Cell's requests the kernel egress proxy refused, the count `notebook_cell_finished` sent; null when it refused none and on rows recorded before schema 50), and optional `output_artifacts:[{filename,artifact_id,version_id,url}]`. Each binding is confirmed by a visible producing Cell or capture observation; `url` addresses the immutable version. An empty/missing list never implies the latest version. |
| `POST /frames/{fid}/kernel/execute` | Body `{code,language?,execution_id?,client_request_id?,wait?}` where language is `python` (default) or `r`. Default/`wait:false` returns HTTP 202 `{status:"accepted",job_id,execution_id,owner,queue_position}` immediately, so a queued cell remains addressable. `wait:true` blocks for the completed FIFO-owned Cell result. Execution always appends and never edits history. A request without `client_request_id` may supply a portable `execution_id` and gets exactly this response; the shipped workbench Notebook sends a `client_request_id` instead (below) and no `execution_id`. |
| `POST /frames/{fid}/kernel/execute` with `client_request_id` | A **submission receipt** for a manual Cell (P0-2). The id is exactly 32 lowercase hex characters, which the workbench mints from the platform CSPRNG and stores before dispatch; anything else is `400 invalid_client_request_id`. The server assigns the execution id, so `execution_id` alongside it is `400 client_request_id_with_execution_id`, and `wait` other than absent or `false` is `400 client_request_id_requires_async`; `code` must be a string (`400 invalid_code`) and a sub-frame is `404 not_a_session_root`. The REPL switch, session control and language checks run first, so none of these refusals writes anything. The receipt is then claimed, keyed on session root + the sender's identity (the team-mode user, or nobody in a single-user daemon) + the id, with the session's current branch and the language frozen into it, before a ticket is taken; the ticket is correlated before the worker thread starts. The first request's `202` is the usual body plus `admission_state:"accepted"`, `client_request_id` and `branch_id`. A later request naming the same key never submits: if the code and language have the same digest it is answered with the original receipt — the `GET` body below plus `status` (the `admission_state`), a live `queue_position` (`null` once the Cell left the queue) and `replayed:true` — as `202` when `accepted` or `pending` and `200` when `refused` or `indeterminate`, even after the session switched branch; a different digest is `409 client_request_id_conflict`. A refusal is recorded on the receipt as `refused` with its code: `429 queue_full`, `409 branch_changed` (the session moved to another branch between the claim and the queue), `500 admission_not_recorded` (the correlation write failed), `worker_not_started`, and so on. A receipted Cell queued behind a branch activation is cancelled when it is admitted, with reason `branch_changed`, instead of running on the new branch; its receipt stays `accepted` (the worker started) with the branch it was submitted for. A request without the field is not checked against the branch. |
| `GET /frames/{fid}/kernel/admissions/{client_request_id}` | `{"client_request_id","frame_id","admission_state","language","branch_id","job_id","execution_id","owner":{"kind":"user_repl","id"}\|null,"producing_cell_id","refusal":{"code","status"}\|null,"created_at","updated_at"}` — what a client asks after its receipted `202` was lost (a dropped connection, a 5xx, a reload). Read-only: it never submits, and it answers whether or not manual cells are still switched on. `admission_state` reads as for plain messages: `pending` (claimed, not yet confirmed), `accepted` (the worker started), `refused` (not started; ids are `null`, `refusal.code` says why, `daemon_restarted_before_admission` for a row a previous daemon claimed but never correlated) or `indeterminate` (a previous daemon correlated a ticket and stopped before recording whether its worker started). `producing_cell_id` is set once the Cell's attempt existed, which is also exact evidence that it started: a row a previous daemon left `pending` with it reads `accepted`. Only the Cell that ran under this receipt's own ticket sets it; a legacy request that names the same execution id never does. It is the Cell's id in `GET /frames/{fid}/execution-log` once the execution left the queue; `language` and `branch_id` are the ones frozen at the claim. `404 repl_admission_not_found` when this session (a root, not a sub-frame) has no such receipt for **this** identity, or when this identity can no longer control the session — the same answer for another member's key, an admin's read of it, another session's key and a guessed one. |
| `POST /frames/{fid}/kernel/restart` | → `{"ok":true,"status":"restarted","generation","generation_id","frame_id"}` + `kernel_status` WS event. In team mode this is owner/admin only. |
| `POST /frames/{fid}/kernel/stop` | → `{"ok":true,"state":"stopped"\|"none","frame_id","cancelled_queued"}`. `cancelled_queued` holds the ids of the queued executions this stop cancelled, without the one that was running. In team mode this is owner/admin only. |
| `POST /frames/{fid}/kernel/start` | → `{"ok":true,"state":"running","generation","frame_id",…}`. In team mode this is owner/admin only. |
| `POST /frames/{fid}/kernel/interrupt` | Interrupts one exact running ticket. Body `{execution_id,owner:{kind,id}}` (or owner aliases) identifies it, and a signal is requested only for its frozen lease; the result's `interrupted` flag says whether a lease was actually signalled. A queued ticket has no lease: it stays in the queue, and the answer is `ok:false` with `scope:"queued"`. `POST /frames/{fid}/cancel` takes a queued ticket out. Missing identity returns HTTP 400; stale/wrong-owner requests return `ok:false`. The shipped Notebook Stop control selects only `user_repl` tickets. In team mode this is owner/admin only. |
| `GET /frames/{fid}/kernel` | Kernel status: `{frame_id,state("none"\|"running"\|"stopped"\|"ended"),alive,generation,generation_id,generation_ordinal,last_activity_at,ended_reason,turn_running,cell_count,manual_stop,repl_enabled,env:{name,language,python_version,pending,kernel_id}}`. `repl_enabled` is the manual-cells switch: `OPENAI4S_NOTEBOOK_REPL` forces it on, otherwise `GET /notebook/settings` decides. |
| `GET/PUT /notebook/settings` | The Settings switch for manual Notebook cells: `{repl_enabled, env_forced, can_change}`. `PUT {"repl_enabled": true\|false}` (a JSON boolean, else `400`) persists it; `env_forced` is true when `OPENAI4S_NOTEBOOK_REPL` forces it on, and then the switch cannot turn it off. Instance-wide: in team mode `PUT` is admin-only (`403 admin_only`) and `can_change` is false for members. |
| `GET /kernels/monitor` | The kernel monitor (G-72), across sessions: `{sampled_at, sampler:"procfs"\|"ps"\|"unavailable", host:{cpu_count,memory_total_bytes,disk:{total_bytes,free_bytes}}, kernels:[…], totals:{kernels,rss_bytes}}`. One row per live local Python/R worker of a session the caller may read: `{key,frame_id,session_title,project_id,project_name,language,generation_id,state:"busy"\|"idle",turn_running,started_at,idle_s,cells_run,last_cell:{cell_index,title,code,status,at}\|null,can_stop,rss_bytes,cpu_percent,process_count,growing,history:[{t,rss,cpu}]}`. Memory and CPU count the worker with its descendants and are sampled from outside it (no protocol frame), at most every two seconds; `cpu_percent` is percent of one core and `null` on a worker's first sample; `growing` is a steady climb over the last six samples. Starts no kernel. |
| `POST /kernels/monitor/stop` | Body `{frame_id}` → the `POST /frames/{fid}/kernel/stop` result, through the same execution-coordinator path (a running turn is cancelled first; conversation, Notebook history and workspace stay). Not gated by the manual-cells switch, since it runs no code. `400 invalid_frame_id`, `404` for an unknown session or one the caller cannot read, `403 owner_only` for a reader who is not the owner or an admin. |
| `GET /usage?days=7\|30&tz=<minutes east of UTC>` | Settings → Usage (G-128): `{days_range, scope, since_ms, until_ms, total, days:[{day,…}], sessions:[{session_id,name,project_id,deleted,last_call_at,models,…}], models:[{model,…}], purposes:[{purpose,…}]}`, where every bucket is `{calls, fresh_input, cached_input, output, reasoning, unknown_calls}`. Summed from the Action Ledger's model-call rows plus (H-57) the per-call rows of the model calls made beside a turn (`llm_usage_calls`: title, review, memory capture, side question, summarizer, screeners, `host.llm`, continuation summary); every table counts the same calls. `purposes` splits them by what they were for: `agent`, `delegation`, `review`, `review_recheck`, `review_followup`, `memory`, `title`, `side_question`, `compaction`, `screening`, `kernel_llm`, `continuation`, `reproduction`; `other` for a call metered without a purpose; `unattributed` for an agent call recorded before purposes existed. Counting: `fresh_input` is input not read from the provider's cache, `cached_input` the part that was, `unknown_calls` calls whose usage was not reported (counted, no tokens). Days start at the caller's local midnight. Imported sessions are excluded; a delegated child's calls count toward its session. In team mode `scope` is `own_sessions` and only the caller's sessions are read. Any other `days` is `400`. |
| `GET /licensing` | G-97: `{use_intent, restricted_skills:[{name, digest, note, license, confirmed}], third_party:[{name, kind, license, version, source?, used_for}]}`. `use_intent` is `non_commercial`, `commercial` or `""`. A restricted skill is one whose SKILL.md frontmatter says `commercial_use: restricted`, `no` or `non-commercial` (with `commercial_use_note`), among the bundled Skills, the members of a collection, the user's own, and those installed for a project the reader may read (every project outside team mode and for an administrator, a member's own projects otherwise); its `name` is the name the Skill goes by (the one it declares, else its directory's) and `digest` the SHA-256 (64 lowercase hex) of its SKILL.md as read, the pair to `confirm`. A row is one document: the same Skill found in several places is one row, and Skills that share a name with different documents are a row each. Loading one carries a `license_notice`, and under a commercial intent it is neither loaded, nor read out a file at a time (`host.skills.read`, `read_skill_file`), nor imported by a kernel that starts before it is `confirmed`. The third-party list is read from what ships. |
| `PUT /licensing` | Body `{use_intent}` or `{confirm:{name, digest, confirmed}}`; an unknown intent, a missing or malformed `digest` or a non-boolean `confirmed` is `400`. `403 admin_only` for a team member. Answers like the GET. |
| `GET /credentials` | G-94: `{credentials:[{id, group, label, detail, configured, source, managed_on, sent_to?}], backend}` — every credential the installation holds and the Settings tab (`managed_on`) that saves it; `source` is `saved`, `environment` or `none`. Never a value. `403 admin_only` for a team member, like every route below. |
| `PUT /credentials/{id}` | Body `{value}`: saves or replaces one of the page's own credentials (`github_token`, `semantic_scholar_api_key`, G-95's `elsevier_api_key` and `wiley_tdm_token`, `custom_<NAME>`) through the SecretBroker; `literature_proxy` is the library proxy prefix, a plain setting (an `https://` address ending where the article address goes) that the list shows back as `display`. One managed on another page is `404 credential_not_here`; an empty or multi-line value is `400`. Answers the list, without the value. |
| `DELETE /credentials/{id}` | Removes one of the page's own credentials and the stored secret behind it. Answers the list. |
| `POST /credentials/custom` | Body `{name, value}`: a custom entry, `name` 2-64 of `A-Z 0-9 _` starting with a letter (at most 50). Stored and listed only. Answers the list. |
| `GET /usage/prices` | G-129: `{currency, models:{<model id>:{input, cached?, output}}, known_models}` — the prices the user entered, per million tokens, for the Usage page's estimated cost; `known_models` are the model ids this reader's recorded calls used. OpenAI4S ships no prices. |
| `PUT /usage/prices` | Body `{currency, models}`: a three-letter currency and, per model id, `input` and `output` (required) and `cached` (optional; absent prices cached input as new input), numbers from 0 to 100000. Anything else is `400 bad_request`; an empty `models` clears the table. An instance setting: `403 admin_only` for a team member. With any price set, every bucket of `GET /usage` carries `cost` (over the priced calls) and `unpriced_calls`, and the payload `cost_estimate: {currency, priced_models}`; without, `cost_estimate` is `null`. The composer's token chip never shows a cost. |
| `GET /storage/usage` | Settings → Storage (G-85): `{data_dir,total_bytes,categories:[{id,bytes,files,clearable}],truncated,scanned_at,cached}` with `id` one of `artifacts`, `versions`, `workspaces`, `environments`, `cache`, `logs`, `history`, `database`, `other`. Symlinks are not followed, a hard-linked file counts once, and a walk over its time or entry budget answers `truncated:true`. Reused for a minute; `?refresh=1` measures again. Team mode: admin only (`403 admin_only`). |
| `POST /storage/cache/clear` | Empties `<data_dir>/cache` (the only `clearable` category; a link inside is unlinked, a symlinked `cache` is refused with `409`) → `{ok,freed_bytes,removed,usage}` where `usage` is a fresh measurement. Team mode: admin only. |
| `GET /compute/providers/{id}/credentials` | G-82: `{provider, secrets:[{name,configured,source:"environment"\|"saved"\|null}], test_available}` for the secrets the provider's `provider.json` declares (`404 unknown_provider` when none). Never a value. Team mode: admin only. |
| `PUT /compute/providers/{id}/credentials` | Body `{name,value}`: saves one declared secret through the credentials broker (an empty value clears it) and answers like the GET. `400 unknown_secret` / `invalid_secret`, `503 secret_store_unavailable`. Team mode: admin only. |
| `POST /compute/providers/{id}/test` | One authenticated read against the provider's API (NVIDIA: its model list) after the egress check → `{ok, code:"ok"\|"key_refused"\|"unreachable"\|"egress_blocked"\|"not_configured"\|"http_error"\|"no_test", status?, source?, detail?}`; the key is never echoed. Team mode: admin only. |
| `GET /cluster/config` | G-83: `{path,exists,config:{name,job_name_prefix,profiles:[{name,partition,qos,description,cpus,memory_mb,gpus,walltime_s,nodes}]},error?,restart_required}` — the operator's editable view of `<data_dir>/cluster.toml` (the file `openai4s cluster` reads). `restart_required` is true when the file differs from what this daemon loaded at start. Team mode: admin only; the member-facing `GET /orchestration/profiles` still never names a queue. |
| `PUT /cluster/config` | Body `{config}` in the same shape: validated with the daemon's own reader (unknown fields, quotes, backslashes and control characters refused, `400 invalid_cluster_config`), the previous file kept as `cluster.toml.bak`, written atomically with mode 0600 → the GET body plus `saved:true`. No field holds a credential. Team mode: admin only. |
| `GET /object-storage/settings` | G-84: `{endpoint,region,bucket,prefix,path_style,has_access_key,has_secret_key,configured}` -- never a key. |
| `PUT /object-storage/settings` | Body: any of those fields plus `access_key_id` / `secret_access_key` (saved through the credentials broker, scope `object_storage`; an empty string clears one). An endpoint must be an http(s) scheme and host only (`400 invalid_endpoint`, `credentials_in_url`); `invalid_bucket`, `invalid_region`, `invalid_prefix`, `invalid_key`; `503 secret_store_unavailable`. Team mode: admin only. |
| `POST /object-storage/exports` | Body `{version_id}` → `202 {id,state:"running",bytes_sent,total,key,…}`: uploads that exact verified version to `<prefix>/<artifact_id>/<version_id>/<filename>` with a SigV4-signed `PUT` after the egress check. `404 artifact_version_not_found` / `artifact_version_unavailable`, `409 object_storage_not_configured`, `413 too_large` (over one PUT's 5 GiB). The exact-version team guard applies. |
| `GET /object-storage/exports/{id}` | The job: `{state:"running"\|"done"\|"failed",bytes_sent,total,object_uri,url,etag,error}`; `url` is a presigned `GET` valid for seven days. Jobs live in the daemon's memory; `404 export_not_found` after a restart. |
| `POST /frames/{fid}/kernel/install` | Body `{packages:[…]}` or `{package}` (+`restart`, default true) → pip-install report (`{ok,installed,…,restarted}`). In team mode this is admin only, including when the caller owns the session, because the installation changes a shared runtime environment. |
| `GET /frames/{fid}/environments` | `{"environments":[…],"current","current_r","default","pending","runtimes"}`. `current_r` is the R environment the session's R cells use (`null`: the default resolution). `runtimes` says what each language actually runs in: `python` `{available,environment,kind,version}` and `r` `{available,selected,environment,kind,version,checked,packages:[{name,available}]}`, where `kind` is `builtin` / `managed` / `local`, `environment` is `""` for an R found on PATH, `checked` says whether the key-package probe ran, and no field carries a path. |
| `POST /frames/{fid}/kernel/env` | Body `{env}` (or `{name}`) — switches the kernel to a prebuilt env (restart) → `{"ok":true,"state","env","generation","language","python_version","frame_id"}`. An R-only env retargets the session's R cells instead (`language: "r"`; the next R cell starts there). Not gated by the manual-cells switch. In team mode this is owner/admin only. |

When Stage 1 trusted delivery is enabled, `kernel/execute` also performs the
standard-profile admission before allocating a Cell id/index/state revision,
execution attempt, or runtime. A not-ready/unavailable result carries the same
stable readiness codes, so the Notebook does not manufacture a failed Cell
merely to discover the first missing import. A queued request reports that
failure through its job/terminal projection; a synchronous caller receives the
corresponding refusal directly.

**Notebook REPL gate:** the Notebook is a **read-only execution trace** by
default. The mutating `kernel/*` routes — `execute`, `restart`, `stop`,
`start`, `interrupt` — return `403 {"error":…}` unless manual cells are on
(Settings → General, `PUT /notebook/settings`, or `OPENAI4S_NOTEBOOK_REPL`). `kernel/install` is intentionally not gated:
it backs Settings → Compute rather than arbitrary Notebook execution. Neither
is `kernel/env`: choosing the session's environment (the session options menu)
runs no code. An R-only environment retargets the session's R cells (the next
R cell starts its kernel there; nothing starts now); `GET
/frames/{fid}/environments` reports that choice as `current_r` (`null` for the
default R resolution). The
read-only `GET /frames/{fid}/kernel` and `GET /frames/{fid}/execution-log` stay available.
The REPL flag is not an authorization grant: project members may read a
project-visible session, but only its owner or an admin may Stop, Restart,
Start, interrupt an execution, or change its runtime environment. WebSocket
execution cancellation follows the same owner/admin rule. Package installation
remains admin only in team mode.
`GET /frames/{fid}/kernel` reports the current state in `repl_enabled`. When
enabled, the shipped UI provides multiline Python/R input and Shift+Enter;
every submission appends a Cell through the same FIFO coordinator as Agent and
lifecycle work.

**`kernel_id` runtime segment:** the `kernel_id` returned by the kernel and
execution-log routes now carries the runtime segment — `python` for the
default env, `python — struct` / `python — phylo` etc. when the agent has
switched conda env — so per-cell rows label which environment they ran under.
`state_revision` currently reuses the durable session Cell ordinal. It is a
state-change cursor used for stale/read-only UI labeling, not serialized
variable state and not evidence that an older in-memory namespace is
recoverable. `generation_id` is the UUID bound to the execution attempt rather
than a value reconstructed from this display label.

### Scientific session workbench

These routes are thin Gateway adapters over `SessionDomainService` and
`SessionWorkbenchStateService`:

| Method & path | Behavior |
|---|---|
| `GET /frames/{fid}/action-timeline?branch_id=&before_ordinal=&after_ordinal=&limit=` | Researcher-facing Action Ledger projection. `limit` defaults to 500 and must be 1–500. Without a cursor it returns the latest window; `before_ordinal` moves older and `after_ordinal` moves newer. Cursors must be non-negative and mutually exclusive (invalid values → 400). Fields are bounded/redacted and raw arguments/provider wire state are omitted. Canonical usage is included; `cost` is non-null only when explicit deployment price metadata was recorded. Response metadata includes `count`, `total_count`, `truncated`, `has_earlier`, `has_more`, `first_ordinal`, and `last_ordinal`. A tool-batch group carries `step_titles` (the same titles the chat's step cards use; `title` joins them), its duration runs from the proposed call to its last result, and a request the user declined has `status: "denied"`. Every group carries `restart_decision`: `{decision: "approved"\|"denied"\|"resolved", tool}` on a `permission_resolution` row decided across a daemon restart, null otherwise, so clients word it in the UI language. |
| `GET /frames/{fid}/execution-queue` | Alias of the authoritative execution snapshot (`/execution`). Each queued item carries `held` (bool) and agent items carry `metadata.request_id` (the sender's `X-Request-Id`). |
| `POST /frames/{fid}/execution-queue/resume` | After an agent turn fails, the agent turns queued behind it are held (`held: true`): they keep their places and are not admitted, and a held turn does not count as running. This releases them in order → `{ok, frame_id, released}` (`released` is 0 when nothing was held). |
| `POST /frames/{fid}/execution-queue/{execution_id}/steer` | G-48 "Insert at next step": marks one queued agent message (`metadata.steer`) so the running turn takes it at its next model-call boundary, after the tool result or observation it is waiting for, without stopping. → `{ok, frame_id, execution_id, steer:true}`. `409 no_running_turn` (nothing to join; it runs as the next turn), `409 steer_unavailable_plan` (a plan turn is running), `409 queue_held`, `409 steer_not_supported` (the message has attachments, pinned comments, plan mode or a task mode: its ticket carries `metadata.steerable:false`), `409 steer_branch_mismatch`, `404 not_queued`. At delivery the ticket ends `cancelled` with reason `delivered to the running turn`, the job result is `status:"steered"`, the message is stored as a user row (`metadata.steering`) and recorded as a `user` Action Ledger group, so resume and branch fork rebuild the same history. A marked message the turn never reaches runs as the next turn. Nothing is delivered while a tool call, approval or `ask_user` question is pending. |
| `POST /frames/{fid}/side-question` | G-47: body `{question}` (at most 4,000 characters) → `{ok, frame_id, question, answer, model, usage}`. One model call, no tools, from the session's current context (its recent history rendered as plain text, a running turn's included) under the session's own model configuration; metered like a daemon-owned call (quota gate, frame tokens, team ledger) and written nowhere: no transcript row, no Action Ledger group, no change to the running turn or its queue. `400 bad_request` without a question, `413 message_too_large`, `409 no_model` when the session has no usable model, `409 side_question_busy` while another side question in the session is being answered, `502 side_question_failed` (fixed words, never the provider's) when the model call fails. |
| `POST /frames/{fid}/continuation` | H-79 "Continue in a new session": body `{message}` -> `{ok, frame_id, project_id, from_frame_id, artifacts, sent, job_id?}`. One model call (the compaction handoff prompt, streamed with the chunks dropped, metered as purpose `continuation` and charged to this session) summarises this session from what the person typed (harness-composed prompts left out) and the agent's answers; only then is a new session created in the same project (same pinned model, no plan, pending question, review follow-up or session switch copied), given a note row linking back (`GET /frames/{new}/messages` row `continuation: {from_frame_id, from_title, summary, artifacts: [{filename, version_id}]}`), and sent `message` as its first turn. The summary and the file references (with `host.materialise_artifact(version_id)` to bring one over) reach the model in that first turn's copy only; the stored user row is `message`. `400 bad_request` without a message (nothing spent or created), `413 message_too_large`, `404 session_not_found`, `409 no_model`, `409 continuation_busy` while this session is already being continued, `502 continuation_failed` (fixed words) when the summary call fails, and no session is created. `sent: false` with `error` / `code`: the new session exists but refused the message. |
| `GET /frames/{fid}/context` | Safe token-composition projection: totals/limit, message count, handoff/compaction state (including `compaction_trigger_ratio` and the resulting `compaction_threshold` in tokens, against the same window the runtime compacts with), and text/image/tool/wire token layers; no message content. |
| `GET /frames/{fid}/security` | Aggregate sandbox self-test projection plus per-language `sandbox.runtimes[]`, durable-permission pending count, and Notebook interactive flag. Python-only and R-only sessions report the worker that actually ran; before either worker starts, state is truthfully `not_started`, not inferred. |
| `GET /frames/{fid}/delegations` | Safe durable child-agent tree, shared spawn budget, progress/terminal status, enforced override summary, and steering delivery counters. Each child carries the machine-readable `task_status` (`completed`/`partial`/`blocked`/`failed`, NULL for stopped or still-running children) beside its lifecycle `status`, plus its `stop_reason` and delegate `frame_id`. The browser projection omits the `result` and `output` keys (absent, not null) and omits steering message text. `POST` stop and continue return that same projection: an allowlist of child keys, and for continue the stored child rather than the attempt's run envelope. `artifact_refs` keep `artifact_id`, `version_id`, `filename`, `checksum`, `frame_id`, and a relative `path`; `durable_path` is omitted, and an absolute `path` or `filename` is omitted. When the stored result contains `artifact_evidence`, the child also carries that object; the key is omitted when the result has none, including a stopped child. It is derived from Store version rows, capture observations, and `execution_log` for that child frame, never from filenames or pointers the child reports. The producing Cell id is decided by the host before dispatch on `save_artifact`, `materialise_artifact`, and `prov_record`: it is the Cell the host is executing when it reads the call, provided the worker's own claim is absent or names that same Cell. A claim that disagrees (a value rewritten inside the worker, a snake-case spelling beside it, or a call a thread sent after its Cell returned) records `unattributed`, which never verifies. The verdict stays a record-consistency check of the stored version, snapshot, and Cell row rather than an authorization boundary. It is checked when the child finishes (`checked_at`, unix seconds). A later read shows that record; it is not recomputed while the panel is open. Shape: `{"scope":"version_and_producer","checked_at":<unix seconds>,"items":[...],"total":N,"truncated":bool}`, plus `unavailable:true` when the read fails. Each item has `filename`, `artifact_id`, `version_id`, `checksum` (lowercase sha256 hex or null), `size_bytes`, `capture_kind`, `producing_cell_id`, `cell_status`, `verdict`, and at most four `reasons`. `verdict` is `verified_version_and_producer` only when the version row or a capture observation belongs to that child frame, the recorded checksum is sha256 hex, the snapshot file exists and its size equals `size_bytes`, and the Cell used for the check — when one is present — has `execution_log.frame_id` equal to the child and `status` `ok`. An owned version that already names a Cell uses that Cell. An owned version with no Cell uses the latest same-frame observation's Cell, and a non-ok observation blocks. Any miss is `insufficient_evidence` with a reason from `other_frame`, `no_checksum`, `no_snapshot`, `snapshot_missing`, `size_mismatch`, `cell_not_recorded`, `cell_failed`, `cell_other_frame`, `no_cell_receipt`. A version with no Cell and no same-frame observation is `no_cell_receipt` and can still verify. That reason does not mean the write was a native tool. At most 12 items, newest capture first. The check compares those stored records and the snapshot file's presence and size. It does not recompute a content hash, and it is not a scientific conclusion or a claim of statistical validity. The live `delegation_child_event` copies this evidence object and keeps at most the same 12 items. |
| `GET /frames/{fid}/subagent` | H-74: the read-only page of one delegated child, by its child frame id (the link on a sub-agent card). `{frame_id, project_id, root_frame_id, title, role, status, task_status, parent:{frame_id, title, is_session}, brief, result, usage:{input_tokens, output_tokens}, duration_s, cells[], steps[], artifacts[]}`. `brief` is the task the parent gave the child, with a builtin specialist's persona prefix removed (any other prefix is left as given). `result` is the delegate step card's child projection without `environment`, `turns`, `max_turns`, `frame_id` or `child_id` (null while the child runs). R1-RUN-17: when the child's end stopped background jobs it had left running, `result.background_stopped` lists their exec ids (at most 50); the key is absent otherwise. `cells` are the child's own `execution_log` rows (at most 200; `code`, `stdout`, `error` bounded); `steps` the semantic steps relayed into the parent session for it (`input.delegation.child_frame_id`); `artifacts` the versions the store attributes to the child frame (`artifact_id`, `version_id`, `filename`, `size_bytes`, `content_type`). An unknown frame is `404 frame_not_found`; a frame that is not a delegated child is `404 not_a_subagent_frame`. Read-only. |
| `GET /frames/{fid}/branches` | Branch tree plus checkpoints and capability descriptors. A GET does not create the initial branch/checkpoint. |
| `GET\|POST /frames/{fid}/checkpoints` | List or create immutable checkpoints. `/branches/checkpoints` is an alias. POST accepts `branch_id`, `reason`, `expected_head`. `branch_id` says which branch the caller shows: if another one is open, the answer is `409 branch_changed` and nothing is done. The same goes for `revert/apply` and `revert/undo`. |
| `POST /frames/{fid}/branches/fork` | Body must select exactly one of `from_checkpoint_id`, `from_cell_id`, or `from_message_id`; optional `name`. Cell/message sources resolve only through an exact boundary checkpoint in this root session. Old history without one returns 409. `before_source: true` (only with `from_message_id`; otherwise, or a non-boolean, 400) forks from the checkpoint taken just before that question, so the new branch ends before it -- the Workbench's "branch from this question", which then prefills the question to edit; questions asked before this release have no such checkpoint and return 409. The new branch has an independent workspace and remains inactive/view-only. |
| `POST /frames/{fid}/branches/{branch_id}/activate` | Exact FIFO lifecycle mutation. Stops the old branch runtime, atomically selects the requested branch/checkpoint side-state, and returns `status: active\|partial\|failed\|cancelled` plus per-dimension apply/recovery details. `status` is that of the kernel's variables (`dimensions.namespace.status`), except that it is `partial` instead of `active` when the opened checkpoint has no copy of the plans, annotations and project memories, for example one made before 0.1.0. They then stay as they are, and `dimensions.plans` and `dimensions.memories` have `applied: false` and `reason: "legacy_checkpoint_without_domain_state_snapshot"`. A global memory belongs to no branch: a switch leaves it as it is, and that is no reason for `partial`. `ok` is true for `active` only. Before it switches, it appends one internal checkpoint (`reason: "branch_left"`) to the branch it leaves: what happened there after the last Cell or message (an upload, an edit, a rename, a refreshed or cancelled remote job, a rule) is in no other. A branch that is still as its last checkpoint has it gets none, so a look at another branch and back adds nothing to the history. Existing checkpoints are never changed. When that checkpoint cannot be taken the switch goes on, with a `cursor_checkpoint_failed` event. The files in the opened branch's folder are never written over: `dimensions.workspace` counts those that are not what its last checkpoint recorded (`changed_count`, `missing_count` and, for new files, `preserved_untracked_count`; the first two are `null` when the folder could not be compared). `dimensions.artifacts` has `added_count`, the Artifact versions registered in the branch's folder after that checkpoint and now current, and `missing_count` / `missing`, the files it had that were deleted since (`missing` holds their names, and is empty when an older checkpoint does not tell them). When the branch is not what its last checkpoint recorded, it gets another internal one (`reason: "branch_opened"`), and `checkpoint_id` is that one. The session's own permission rules, and the Skills and specialists that are turned on or off for this session, belong to the session: a switch leaves them as they are (`applied: false` under `dimensions.permissions` and `dimensions.capabilities`). A Cell is not replayed when a file in the branch's folder that it is on record as having read (`files_read`) was changed or removed after it ran; its `non_replayable` entry in `dimensions.namespace.issues` lists them in `files`. A Cell that opens such a file, or one that came later, only when it is replayed gets the same entry. One that does not open the same files as then, although these are as they were, gets an entry without `files`, whose `reason` names them. No variable is restored then, as whenever a Cell cannot be replayed (`dimensions.namespace.status: "partial"`): a `missing_symbols` entry names them all (`language`, `names`). A revert and its undo do restore what the checkpoint recorded for the session itself. The Skill and specialist switches of Settings and of the project are never restored: they hold as they are now. Of the conversation rules, each for `request_network_access` is stored as migration 52 stores a saved one (owner decision 9), since a checkpoint taken before that migration holds them as they were typed. |
| `DELETE /frames/{fid}/branches/{branch_id}` | Deletes a branch that is neither the active one nor the main line (the branch whose id is the session's own). The branch is tombstoned, not erased: it leaves `GET /frames/{fid}/branches` and can no longer be activated, while its checkpoints, messages, Cells, Artifact versions and workspace stay, because branches forked from it project them as their own prefix. A Session package keeps the tombstone. → `{ok, root_frame_id, branch_id, deleted_at}` and a `branch_deleted` event. `404 branch_not_found` for a branch this session does not have (or one already deleted), `409 branch_active` for the active branch, `409 branch_main_line` for the main line, `409 session_busy` while a turn or Cell runs (refused, not queued), and `409 remote_jobs_running` while a remote job may still run on this branch, with the body and the `?leave_remote_jobs=1` of `DELETE /frames/{fid}`; the jobs of other branches do not count. A quarantined or revert-locked session answers 423 like every other session mutation. |
| `POST /frames/{fid}/revert/preview` | Body `{target_checkpoint_id,branch_id?}` → `{preview}` including workspace/message/action/Notebook/artifact/env/permission/capability differences and conflicts. `capabilities` names the switches of Skills and specialists that the revert changes; only those of this session, as it restores no others. The files on disk are looked at as they are. Everything else is compared with the branch's last checkpoint (`current_checkpoint_id`): a switch or a permission rule changed after it is not listed, and the revert takes it back too. `/branches/revert-preview` is an alias. |
| `POST /frames/{fid}/revert/apply` | Conflict-checked append-only revert, invalidates live kernels, returns 409 when it cannot safely apply. `/branches/revert` is an alias. The project's memories are shared, so a revert, its undo and a branch switch undo only this session's own memory changes since the checkpoint (its agent's remember / update / forget, its undecided proposals, what its earlier restores wrote); what other sessions or a person did is left as it is. `projection.session_state.memory` carries `undone` and `left_as_is` counts. When the target checkpoint has no copy of the plans, annotations and project memories, they stay as they are, and `projection.session_state` has `partial: true` and the `reason` that the answer to `activate` gives. `projection.artifacts` has `added_count`, `missing_count` and `missing`, as in the answer to `activate`; the undo answers the same. |
| `POST /frames/{fid}/revert/undo` | Body `{revert_checkpoint_id,branch_id?}` — reverts to the recorded pre-revert checkpoint. The folder is compared with the branch's newest checkpoint, leaving out those that a switch between branches takes (`branch_left`, `branch_opened`). Until a message, a Cell, a manual checkpoint or another revert follows it, that is what the revert left: a file changed since is a conflict (409), and so is a new one in the place of a file that the undo brings back; any other new file stays in the folder but is no longer listed. This also holds when a switch to another branch and back has recorded them in between. After a message, a Cell, a manual checkpoint or another revert, only what was changed later than that newer checkpoint is a conflict. A change that this checkpoint already holds is not: the undo writes over it, and deletes a file that was new in it. |
| `GET /frames/{fid}/revert/operations` | Durable revert operation history. |
| `GET /frames/{fid}/recovery` | Safe Recovery Journal status projection. |
| `GET /frames/{fid}/recovery/actions` | Describes enabled/disabled reasons for `restore`, `retry`, and `restart_fresh` on the current root branch. |
| `POST /frames/{fid}/recovery/actions/{restore\|retry\|restart_fresh}` | Runs the advertised verified-recovery action under an exact recovery execution ticket. `restart_fresh` requires `{"confirm":true}` and never claims namespace restoration. |
| `GET /frames/{fid}/kernel/variables?language=python\|r` | Bounded idle-only Variable Inspector projection. It never starts a stopped language worker and returns explicit Busy/Restoring/Ended/Not Started states. |
| `GET /frames/{fid}/notebook/export?language=` | Raw deterministic `.ipynb` for `python`/`r`; omitted or `bundle` returns a stable ZIP with the Python Notebook, the R one only when R cells exist, and a manifest. `markdown` returns a `text/markdown` rendering of the branch — both languages in execution order, because the interleaving is the record the split forms lose — with every cell's index, language and state revision in a citable heading, and failed cells kept and labelled. `variant=clean` returns one `.ipynb` meant to be read and re-run: failed, environment-probe, scratch and completion-only cells left out (and counted in a header cell and `metadata.openai4s.left_out`), cells renumbered, a cell that only ran a workspace script given that script's recorded content as its source (under an `# inlined from …` comment), each cell's image Artifacts embedded from their frozen version bytes (8 MiB each, 64 MiB in all; larger ones are listed by name), the agent's narration interleaved as Markdown without the product's progress lines, `host.*` cells marked and preceded by one stub cell that makes `host.*` a printed no-op outside OpenAI4S, and background-task cells marked; it is named after the session title. With no language it is one `.ipynb`, or `<title>.notebooks.zip` holding both cleaned Notebooks and a manifest when Python and R cells both remain. `variant=raw` or no variant is the execution log above (scripts are inlined the same way); each raw cell's `metadata.openai4s` carries `files_read` (observed reads) beside `read_versions` (`[{version_id, filename}]`, the versions that Cell's own edges bind) and `unlinked_reads` (observed reads none binds), as on the lineage route. In both forms, each cell that ran also carries `output_versions` (`[{filename, artifact_id, version_id}]`, sorted by those three): the version of each file as that cell left it, including tables and images too large to embed. `[]` means no version is confirmed for the cell. An entry identifies a version; it does not promise that its bytes can still be read. `filename` is the file's current name, so after a rename it differs from `files_written`; with `OPENAI4S_STAGE1_TRUSTED_DELIVERY=1` an entry can also, or only, stand under the name the file had when the cell saved it. The `host` stub, the narration cells and notebooks exported before this field existed do not have it. Every variant's file is named after the session title, falling back to the frame id. Anything else is 400. Includes `Content-Disposition` (with an RFC 5987 `filename*`) and `X-Content-SHA256`. |
| `GET /frames/{fid}/execution-sources` | The executed-code hierarchy: `{"root_frame_id","truncated","frames":[{frame_id,parent_id,root_frame_id,name,kind,depth,status,order,counts:{cells,ok,error,interrupted},cells:[{id,seq,language,status,source_sha256,generation_id,environment:{name,interpreter}\|null,artifacts:[version_id…],interrupted}]}]}` — the root frame (active branch) plus every descendant `kind='delegate'` frame recursively, in creation order. Cell metadata only; code text is served by each frame's own `GET /frames/{fid}/execution-log`. Deliberately the **raw execution history**: rows the read-only Notebook projection hides (protocol-only completion cells, non-scientific unpinned cells) are counted and listed here, so per-frame `counts` may exceed the entries `GET /frames/{fid}/execution-log` renders for the same frame. A legacy session with no child cells returns the root-only tree. Unknown session → 404. |
| `GET /frames/{fid}/execution-sources/export` | `sources.zip`: the executed source files themselves — `root/cell_NNNN_<status>.py\|.R` plus per-frame `session.py`/`session.R` (`# %%`-separated), `children/<ordinal>_<name>_<frameid8>/…` recursively for delegated frames, a NEW `manifest.json` (`{version:1,root_frame_id,generated_at,truncated,frames,cells}` — distinct from the notebook bundle's manifest), and a bilingual README pair warning that cells ran in a persistent kernel and single files are not guaranteed standalone. Failed/interrupted cells are included and marked in the file name; like the projection, the archive is the raw execution history, so it also carries cells the read-only Notebook hides (protocol-only completion cells, non-scientific unpinned cells). Only `execution_log` fields and public metadata are exported — no prompts, host payloads, cell output, or credentials. Byte-deterministic for the same durable history (`generated_at` derives from stored timestamps, never the wall clock). Includes `Content-Disposition` and `X-Content-SHA256`. |
| `GET /frames/{fid}/session/export` | Raw deterministic, manifest-hashed Session package. Exact-version completion deliveries are included; import verifies their snapshots and remaps message, Artifact, version, manifest, and URL identities atomically. An orphaned or inconsistent delivery rejects the package (`409 session_not_exportable`). |
| `GET /renderers` | Safe scientific renderer descriptor catalog. It includes the read-only `notebook` renderer (`capabilities: ["view","copy"]`, `.ipynb` / `application/x-ipynb+json`) whose `copy` is the code-cell Copy button. Descriptor selection checks a `.ipynb` extension before the generic kind/content-type loops, so a saved notebook captured with a generic `code`/`text` kind or an `application/json` content type is still described as a notebook (`matched_by: "extension"`); a `.json` file is still plain text. The viewer renders that file statically: nbformat-4 cells and saved outputs only, 200 cells in 50-cell batches, 20 outputs per cell, 65536 code units per text block, PNG outputs validated before display (2 MiB, signature/IHDR/positive dimensions, 16 M cumulative pixels, at most 2 decoding at once), Markdown with resources disabled (no image or navigable link), and every other rich MIME shown only as an unsupported-type notice. Opening it executes nothing and makes no request other than the exact version bytes. |
| `GET /artifacts/{aid}/renderer?version=&root_frame_id=` | Selects a version-bound renderer descriptor plus immutable checksum/size/provenance metadata; it never executes Artifact content. |
| `POST /artifacts/{aid}/sandbox-grant?version_id=` | Authenticated mint for an executable HTML preview. Optional `version_id` selects an exact version of this Artifact; omitted uses its current head. Success: `{origin,path,expires_in}` with a one-hour default, signed scope for the Artifact version, nonempty root frame, minting app origin and alternate spend origin. Unsupported deployment/origin, missing signing secret, missing root frame, or missing/corrupt version snapshot → 409; missing Artifact/version metadata → 404. The client validates `origin` before upgrading its inert iframe. Main-document bytes stay pinned; sibling resources use their current checksum-verified snapshots, with filename lookup scoped to that frame. No mutable-file fallback. |
| `GET /artifacts/{aid}/table` | Stage 9 workbench. Bounded full-dataset sort/filter/page over CSV/TSV/Parquet. Query: `sort` (must equal a header exactly), `dir=desc` (only the literal `desc` is descending), `q_{column_header}` (integer/number: trim then equal; other columns: case-insensitive substring), `offset` (negative becomes 0, non-integer 400), `limit` (default 50, clamped 1–500, non-integer 400), optional `version_id` (exact immutable snapshot; **never** falls back to latest). A snapshot above 32 MiB, or a table above 250,000 data rows, 256 columns, or 2,000,000 rectangularized cells → `413 {"code":"artifact_too_large"}`. Parquet additionally preflights at most 512 row groups and 64 MiB decoded bytes before reading columns. Missing optional Parquet engine → `415 {"code":"parquet_unavailable"}`. Flag-off → `403 {"code":"workbench_disabled"}`. |
| `GET /artifacts/{aid}/table/profile` | Stage 9 workbench. Per-column type/missing/unique/min/max/mean/histogram for the filtered set. `version_id` is required. `q_{column_header}` uses the same parser as `/table`. Passing `sort`, `dir`, `offset`, or `limit` → `400 {"code":"invalid_query"}`. Histogram bins ≤ 50. If exact unique cannot be finished inside the tracking bound, `approximate` is `true` rather than a pretended exact count. Stats are not persisted. Flag-off → `403 workbench_disabled`. |
| `GET /artifacts/{aid}/table/export.csv` | Stage 9 workbench. Full filtered CSV (same parser for `sort`/`dir`/`q_…`). `version_id` is required. Optional `spreadsheet_safe=1` prefixes formula-like headers and cells for spreadsheet downloads while preserving complete signed numeric/scientific literals; omitted or `spreadsheet_safe=0` preserves raw values for direct/scientific API callers. Other values → `400 {"code":"invalid_query"}`. `offset`/`limit` → `400 {"code":"invalid_query"}`. Server-side chunks ≤ 1 MiB; total output above 32 MiB → `413 {"code":"artifact_too_large"}`. Success is `text/csv` with `X-Artifact-Id`/`X-Version-Id`/`X-Checksum`/`X-Filtered-Rows`/`X-Approximate`. Flag-off → `403 workbench_disabled`. |
| `GET /artifacts/{aid}/diff` | Stage 9 workbench. Unified diff between two versions (default oldest→newest), bounded to 8 MiB and 50,000 lines per version; excess → `413 {"code":"artifact_too_large"}`. |
| `POST /artifacts/{aid}/structure` | Stage 9 workbench. Save a Ketcher mol/SMILES payload as a new version, or `{unchanged:true}` when the checksum matches the head. |
| `GET /artifacts/{aid}/pdf-text` | Stage 9 workbench. Page-quoted PDF text for locator comments; snapshots above 32 MiB → `413 artifact_too_large`. |
| `GET /artifacts/{aid}/html-outline` | Stage 9 workbench. Element outline (`id`/`selector`/`text`) for HTML locator comments; snapshots above 32 MiB or excessive element/depth shapes → `413 artifact_too_large`. |
| `GET /artifacts/{aid}/preview-table?version_id=&sheet=` | ART-11. **Not** gated by the Stage 9 flag: the default viewer calls it for a table over its 8 MiB browser read budget, an `.xlsx` workbook, or a gzip file. Reads one immutable snapshot (`version_id` must belong to this Artifact and never falls back to latest; omitted = current) and returns the header plus at most 100 data rows. The container is decided by the bytes: gzip by its `1f 8b` magic (inflation capped at 512 MiB), zip as `.xlsx` (worksheets only; ≤128 MiB file, ≤10,000 members, workbook/rels/styles parts ≤8 MiB, sheet and shared-string reads ≤512 MiB, stored/deflate parts only, any `<!DOCTYPE`/`<!ENTITY` refused), anything else as CSV/TSV in the encoding UP-4 detects. Rows are counted exactly with `csv` (quoted newlines are one record, blank lines are not rows; xlsx counts rows that hold a value) until a 5 s bound, after which `total_rows` is `null` and `total_rows_lower_bound` carries the rows counted. Cells are capped at 2,000 characters, rows at 512 cells, the response at 2,000,000 cell characters. Refusals: `415 not_tabular`, `415 unsupported_format` (legacy `.xls`/password-protected workbooks, `.xlsb`, bzip2/xz/zstd), `413 too_large_to_inspect` (a line/record/part beyond its cap before the header), `422 invalid_file` (corrupt gzip/zip/XML, DOCTYPE/ENTITY, non-UTF-8 XML), `404 sheet_not_found`; unknown Artifact or foreign/unknown version → `404 artifact_not_found`/`artifact_version_not_found`. |
| `GET /artifacts/{aid}/word-preview?version_id=` | H-104. **Not** gated by the Stage 9 flag. A `.docx` snapshot (same version rule as `preview-table`) converted with the standard library only (`zipfile` + an incremental `ElementTree` parse): ≤64 MiB file, ≤10,000 members, `word/document.xml` ≤48 MiB, other parts ≤8 MiB, ≤128 MiB inflated in all, stored/deflate members only, encrypted members and any `<!DOCTYPE`/`<!ENTITY` refused. Answers the summary the viewer's header and the answer card read, without reading any picture. Refusals: `415 unsupported_format` (legacy `.doc`, an Excel/PowerPoint zip, bzip2/other compression), `413 too_large_to_inspect`, `422 invalid_file` (not a zip, corrupt XML, DOCTYPE/ENTITY); unknown Artifact or foreign/unknown version → `404`. |
| `GET /artifacts/{aid}/word-preview/document?version_id=` | H-104. The converted document as `text/html` (`Cache-Control: no-store`) under the inert Artifact policy (`script-src 'none'`, `connect-src 'none'`, `sandbox allow-same-origin`); the viewer frames it with `sandbox=""`. Headings, bold/italic/underline/strike runs, nested lists, tables (header rows, column spans) and inline PNG/JPEG/GIF/WebP/BMP pictures as `data:` URIs (≤5 MiB each, ≤16 MiB and 100 in all). Every piece of text is escaped; external relationships, linked pictures and hyperlink targets are never followed or emitted; tracked deletions, field codes and text boxes are dropped. Over 4 MiB of markup the document is cut with a note (`truncated`). Same refusals as the summary. |

The Timeline UI requests the latest 500 records first. When `has_earlier` is
true it exposes an explicit control that requests
`before_ordinal=<first_ordinal>&limit=500`, merges by durable group identity,
and keeps a maximum of 2,000 records without dropping the latest window.

The Notebook header and the provenance execution view share one download
control. Its button saves the clean Notebook (`variant=clean`). Its menu has the
raw execution log as a ZIP (`language=bundle`), the raw Python and R logs
(`language=python` / `language=r`), the Markdown form (`language=markdown`) and
the executed sources (`GET /frames/{fid}/execution-sources/export`).

### Artifacts

Stage 1 trusted completion treats a version URL as a delivery claim, not as a
generic Artifact lookup. Before the final message is visible, the server
requires a frozen regular-file snapshot whose size and SHA-256 match the exact
version and whose session/project scope matches the turn. The message and its
path-free manifest commit in one SQLite transaction; a snapshot, checksum,
scope, relation, or persistence failure emits no success link. The event then
uses the canonical server helper's `/api/v1/artifacts/versions/{version_id}` URL.

The default posture (P1-2) uses the same exact URL for each Artifact the turn
produced, but it is **not** a delivery claim: no manifest is built or
committed, no `completion_deliveries` row is written, and nothing is hashed
when the message is composed. A version gets its exact link when its snapshot
is present with the recorded size; otherwise the line reads "this turn's
snapshot is unavailable" (本轮快照不可用) and links the current file
(`/api/v1/artifacts/{artifact_id}`) under a label that is not the filename, so
the message's figure strip never embeds newer bytes under an old answer. The
bytes are verified when the link is read, by the same reader Stage 1 links
use, so a snapshot that is present but corrupt answers
`404 artifact_version_unavailable` then. Known limits: a Stage 4 repair that
replaces the answer text is not checked to keep these URLs (only Stage 1 runs
`assert_review_matches_delivery`); deleting an Artifact deletes its version
rows and snapshots, so its old exact links answer `404 not_found` (unlike a
Stage 1 delivery pin, nothing blocks that delete); and a session package import
stores message content verbatim, so imported default-mode exact links are not
remapped to the imported version ids.

When a Cell captures bytes equal to the current head, the Stage 1 flag-on path
keeps the version count unchanged and writes a durable per-producer capture
observation instead. That row retains the new Cell, environment/source, and
input-version lineage without rewriting the version's original producer. It is
scoped local audit/delivery-delta data in this Stage. There is no standalone
capture-observation route; the latest version's scope-checked observations and
path-free producer frame are nested in the Artifact lineage projection so the
Provenance UI can truthfully identify delegated producers. Session packages,
share snapshots, and Artifact ZIPs do not yet serialize observations as
portable durable records. A client-side metadata export merely mirrors the
current lineage response and is not a portable observation ledger.

| Method & path | Behavior |
| --- | --- |
| `GET /frames/{fid}/artifacts` | **Bare array** of artifact JSON. H-23: each row also carries `exists`, `false` when the file its current version was captured from lay in the session's working directory and is gone (the agent deleted it); a file outside that directory is never judged and reads `true`. Deleted rows are listed after the rest; the version and its snapshot remain readable. A Cell that deleted one of the session's files is followed by a *bare* `artifact_created` (see §3), so the list re-reads. H-38: each row also carries `version_count` (how many versions, i.e. drafts, the file has) and `version_number` (which of them `version_id` is, 1 for the first); an Artifact step's saved record already carries its own `version_number`, so a step can say "draft 2 of 3" or "final" (its `version_id` equals the row's). H-28: a PDF or an empty file's row also carries `kind`, the category decided from its content (a one-page PDF with no text layer, or one a plotting library wrote, is `image`, any other PDF `report`; an empty file is `other`); other rows leave it to the name. `role` is `deliverable` for a file an answer cited or the user asked for (by name, by kind -- a PowerPoint, the notebook, the scripts, the logs -- or "all files"), whatever its name; that mark is kept in settings (`artifact_role:<artifact_id>`) and applies to every listing. A PowerPoint (`pptx`/`ppt`/`odp`), `odt` and `rtf` are `report` in every kind table and filter. H-26: a row so marked also carries `cited: true`; the session's file area lists those first, then figures and reports, and folds only working (`role: "process"`) files. |
| `GET /projects/{pid}/artifacts` | **Bare array** — every artifact across the project's conversations. |
| `GET /frames/{fid}/artifacts.zip` | Raw ZIP of the session's current Artifact versions. |
| `GET /projects/{pid}/artifacts.zip` | Raw ZIP of current Artifact versions across the project. |
| `GET /artifacts/{aid}/lineage?version=` | `{"artifact_id","filename","interactions":[{kind:"cell",…,files_read,read_versions:[{version_id,filename}],unlinked_reads}\|{kind:"save",at}],"dependency_mappings":{"inputs":[…]},"producer"?:{kind:"cell"\|"non_cell",frame_id,frame_kind,producing_cell_id?,cell_recorded},"capture_observations"?:[{observation_id,version_id,capture_kind,producing_cell_id,frame_id,frame_kind,cell_recorded,cell_index?,kernel_id?,language?,inputs,at}]}`. Producer/capture fields are path-free and refer to the requested version, or the latest when `version` is omitted. On the cell interaction, `files_read` keeps its merged meaning (every read the producing Cell observed, plus its edge labels), while `read_versions` lists only the exact input versions the producing Cell's own edges bind to this version and `unlinked_reads` lists the observed reads no bound version covers. Coverage is matched by name, and the bound version's name is its current one: after an Artifact rename (ART-12) the Cell still records the name it read while the version carries the new name, so a read that is bound is also listed in `unlinked_reads` (in the `.ipynb` export metadata too). `read_versions` stays exact; which read bound a version is not recorded, so the two cannot be told apart today. A Notebook read is bound only when its bytes are proven (the file unchanged across the Cell and its digest equal to a version of this session's Artifact at that path, or read-time object provenance); a rewritten, created, aliased, over-budget or unreadable read stays unlinked, which is absence of evidence rather than absence of a dependency. A read-mode open counts as a read. Both fields are additive; older clients can ignore them. An explicit missing version or one belonging to another Artifact returns 404 (`artifact_version_not_found`), with no latest fallback. A delegated Cell is recorded durably in `execution_log` keyed under its own delegate frame (`frame_id = root_frame_id = <delegate frame>`, `origin:"delegate"`), so its producer and capture-observation DTOs report `cell_recorded:true` with the real Cell/frame identity — while the `interactions` list stays save-only for it: child cells never flatten into the root Notebook projection, and no root `"cell"` interaction (which the UI links to a root cell index) is fabricated for them. Legacy sessions whose delegated Cells ran before child-cell recording existed (schema v28) have no such row and keep `cell_recorded:false`; a native writer remains `non_cell` with no fabricated Cell. Unknown artifact → the base shape with nulls/empties and neither optional field, HTTP 200 (**not** 404). |
| `GET /artifacts/{aid}/environment?version=` | Env snapshot captured for the producing run, `{"source":"captured",…}`. An explicit missing/foreign version returns 404 (`artifact_version_not_found`); a valid version without a recorded snapshot returns 404 (`environment_snapshot_unavailable`). Only an unversioned request may fall back to a live freeze `{"source":"live",…}`. |
| `GET /artifacts/{aid}/review?version=` | G-109: the review findings on one version (latest when omitted). `{"artifact_id","version_id","filename","ordinal","reviews":[{step_id,mode:"auto"\|"manual"\|"scientific",created_at,verdict:"pass"\|"issues"\|"incomplete",summary,reviewed_version_id,reviewed_ordinal,resolution:"fixed"\|"not_reproduced"\|"unresolved"\|"in_progress"\|null,findings:[{number,severity,title,detail,evidence,about_file,outcome,note}]}],"earlier":[{…same without findings…,finding_count,about_file_count}]}`. Read from the session's `review` steps; nothing is stored. A missing or foreign version returns 404 (`artifact_version_not_found`). |
| `GET /artifacts/{aid}/reproduction?version=` | G-108: `{"artifact_id","version_id","filename","language","available","reason":null\|"no_cell"\|"unsupported_language"\|"history_damaged"\|"no_model","in_progress","cells":[{cell_index,producing_cell_id}],"input_files":[…],"truncated","script":null\|{code,language,filename,model,generated_at,cell_indices,input_files,truncated,generated:true,prompt_version},"script_outdated"}`. Makes no model call. `cells` are the ones the version depends on: the Cell that wrote it, those that wrote the files it read, and those that its variables come from. A variable comes from the Cells that had run before in the same kernel, so from the history that the Cell's own branch had then, whatever branch is open now; a background Cell neither gives nor takes one. `script_outdated` is `true` when a release up to 1.0.4 made the stored script and it can have a variable from the wrong Cell: the right Cell is missing, or another one after it wrote the same name and the model was not told so. The script's own Cells are judged, so deleting a file that it needs does not set it. `history_damaged`: a checkpoint that the branch of a Cell stands on is not in the database, so the Cells cannot be told; `cells` is empty and a stored script is still in the answer. A missing or foreign version returns 404 (`artifact_version_not_found`). |
| `POST /artifacts/{aid}/reproduction?version=` | G-108: one model call (session model configuration, quota gate, usage meter) builds a standalone script from the selected Cells' code and file names (no file contents, credential-shaped values redacted), caches it with the version and returns the GET shape. `409` `reproduction_unavailable` / `reproduction_history_damaged` / `reproduction_no_model` / `reproduction_in_progress`; `502` `reproduction_model_error` / `reproduction_too_long` / `reproduction_empty`. |
| `POST\|PUT\|PATCH /artifacts/{aid}/priority` | Body `{priority:int}` → `{"ok":true,"artifact":…\|null}`. |
| `GET /projects/{pid}/artifact-index` (H-28) | A PDF or an empty file's row carries `kind`, the category its content decided, exactly as in `GET /frames/{fid}/artifacts`; other rows leave it to the name. `kind=` filters by that same category, so a one-page PDF figure is found under `image` (not `report`) and an empty file under `other`. Content is checked after the read and the read continues until the page is full, so `has_more` stays observed. |
| `GET /projects/{pid}/artifact-index` (R1-UIB-22) | The first page (the request without `cursor`) carries `total`: the number of files the filters match across all pages. A later page leaves it out; a client keeps the first page's. |
| `GET /projects/{pid}/artifact-index`, `GET /frames/{id}/artifacts` (G-105) | Each row may carry `description`: the one-line note on what the file holds, kept with its latest version (`finalize_response` `deliverables`, or `host.save_artifact(..., description=...)`). Absent when there is none. |
| `GET\|HEAD /artifacts/{aid}`, `/artifacts/versions/{version_id}`, `/preview/{aid}`, `/preview/versions/{version_id}` (R1-ART-12, -22, -24) | Reading an Artifact's bytes in part, and asking about them without a body. `GET /artifacts/{aid}` and `GET /artifacts/versions/{version_id}` send `Accept-Ranges: bytes`. A request for one range (`Range: bytes=a-b`, `bytes=a-`, `bytes=-n`) is answered `206` with `Content-Range`; one that cannot be satisfied is `416` with `Content-Range: bytes */<size>` and code `range_not_satisfiable`. Several ranges, or a unit other than `bytes`, get the whole body with `200`. The exact-version read carries `ETag: "sha256-<hex>"` (the hash it has just verified), answers a matching `If-None-Match` with `304`, and keeps a `Range` whose `If-Range` is exactly that tag; any other `If-Range` (a weak or different tag, a date, or any on the current-Artifact route) gets the whole body. All four routes answer `HEAD` with the status and headers the same `GET` sends and no body, after every guard `GET` runs; `HEAD` on any other path is `501`. |
| `GET /artifacts/versions/{version_id}/vector` | G-101: the PDF twin of an auto-captured figure version (`application/pdf`, attachment named after the figure's stem). Team-scope checked like the exact read; a version without a twin answers `404` with code `vector_twin_unavailable`, an unknown one the ordinary `404`. |
| `GET /artifacts/versions/{version_id}/page-preview` | H-90: a PDF figure version's page as a small PNG (`image/png`, longest side at most 480 px), kept at capture when a Cell saved the figure with matplotlib's `savefig` to a `.pdf`. Team-scope checked like the exact read; a version without one answers `404` with code `page_preview_unavailable`, an unknown one the ordinary `404`. Read-only. `GET /frames/{fid}/artifacts` and `GET /projects/{pid}/artifact-index` rows of such a PDF carry `page_preview: true` (absent otherwise), and so does the capture record, so a card asks for it only when it exists. Session deletion removes it with the snapshot; Session packages do not carry it. |
| `GET /artifacts/{aid}/versions` | `{"versions":[{version_id,filename,ordinal,is_latest,size_bytes,content_type,checksum?,producing_cell_id?,created_at,snapshot_available,vector_twin,retrieval_source?}…]}`. `vector_twin` (G-101) is `{format:"pdf",size_bytes}` for a figure version that has a PDF twin (an auto-captured figure, or, H-21, a raster image a Cell saved with matplotlib's `savefig`), else `null`. `snapshot_available` (P1-2) says whether `/artifacts/versions/{version_id}` can serve the version: a recorded snapshot inside trusted storage that is a regular file of the recorded size (checked by stat, not hashed, so a same-size corrupt copy is still refused when read); version history shows 快照不可用 instead of a View link when it is `false`. Retrieval sources are allowlisted, bounded and redacted per version. Their optional `dataset` object carries recorded provider/record/DOI/version/file identity, declared license/access/size/checksum, downloaded bytes, local SHA-256 and import check; null means unknown. `dataset.redacted_fields` identifies values whose public text differs from the stored value; redacted or clipped URLs are not linked. A source-supplied local SHA-256 bypasses opaque-value redaction only when it matches this same version's public checksum. Identifiers with a public grammar are shown as written: a declared checksum of exactly `md5:<32 hex>` or `sha256:<64 hex>`, a DOI whose suffix is not credential-shaped, and a file key that ends in a short alphabetic extension; any other value in those fields is redacted by shape like free text. A `dataset` value that projects to nothing counts toward the top-level `undisclosed_field_count`. `record_count`, `request_url`, and `retrieved_at` are not guaranteed on dataset-only sources; clients should branch on `dataset` rather than assume search-result fields. Source declarations are not an attestation: historical and imported records can carry a claimed `dataset.file_verification`. A matched check records verification at native-import capture time and is projected only with a local Host-owned receipt bound to this exact version, source and captured bytes; it does not rehash the snapshot on each read. Without a receipt the check is `null` (verification status unknown), while stored source JSON stays unchanged. New Cell declarations through `host.save_artifact` still have that field stripped.  Search-source provenance is written with both spellings: a new version's `source` records the historical `endpoint`/`source_checksum` names **and** the canonical `request_url`/`response_sha256` names, while the Artifact file's own JSON layout is unchanged. `public_source` interprets the historical names only for `kind == "science_search"`: when the canonical field is missing the alias is promoted to it and goes through the same `_redact_url`/`redact_text` redaction and 2000-character clipping; when both agree they merge into one shown item and the alias is not counted as undisclosed; when they disagree the canonical value is shown and optional `alias_conflicts` lists the canonical field names, sorted (the alias value is never rendered). No other `kind` has its keys interpreted, and `kind` itself is still counted as an undisclosed field. Historical bytes and the recorded `source` are never rewritten and there is no migration. Two additive fields make the same facts legible: `legacy_normalized` lists canonical fields promoted from an alias, and `response_sha256_state` is `"shown"` or `"hidden"` — a bare 64-hex SHA-256 has a public grammar and is shown as written; `hidden` means any other value was suppressed by the existing redaction, and neither state means verified, and it stays separate from the Artifact version's own `checksum`. Both spellings still go through the same redaction, `truncated_fields` clipping and `undisclosed_field_count` accounting. A version whose figure was too dense for its vector copy to be kept carries `vector_twin_omitted` (R1-ART-19, R1-ART-27): `{reason:"marks"\|"points",count,limit}`, absent when a twin exists or none was attempted. |
| `POST /artifacts/{aid}/versions/{vid}/restore` | Writes that version's bytes back to the live file, as a new latest version → `{"ok":true,"artifact","version_id","restored_from_version_id","snapshot_verified":true}` or `404 {"error":…}`; broadcasts `artifact_created` with the Artifact and both version ids (see §3). |
| `POST\|PUT\|PATCH /artifacts/{aid}/edit` | Body `{content, expected_version_id?}` (text). An omitted version preserves legacy behavior; explicit null, empty/whitespace or non-string versions return `400`. A different current head returns `409` / `artifact_version_conflict` before any byte, version, snapshot or event change. Comparison and publication share the existing execution coordinator and writer lock; a busy workspace still returns its existing `trusted_capture_busy`. Non-text artifact → `415`; unknown → `404` → `{"ok":true,"artifact_id","version_id","size_bytes","unchanged"}`. Matching unchanged content creates no version or event. |
| `POST\|PUT\|PATCH /artifacts/{aid}/rename` | Body `{filename}`; missing → `400`; unknown → `404` → `{"ok":true,"artifact_id","filename","moved"}`. The live workspace file is renamed too (through the pinned no-follow parent) and every version that recorded its path follows; `moved:false` when there was no live file to move. A name without an extension keeps the current one, the file stays in its folder (`400` otherwise; `..`/absolute is `400` as before), and a name another Artifact or workspace file uses is `409 artifact_exists`. |
| `GET /artifacts/{aid}/table` | Stage 9: `{artifact_id,version_id,filename,columns,column_types,rows,total_rows,offset,limit,sorted_by,descending,filters}`. Optional `version_id` selects that exact snapshot. Flag-off → `403 workbench_disabled`. |
| `GET /artifacts/{aid}/table/profile` | Stage 9: `{artifact_id,version_id,checksum,filtered_rows,approximate,schema_version,columns:[{name,type,missing,unique,min,max,mean,histogram}],filters}`. |
| `GET /artifacts/{aid}/table/export.csv` | Stage 9: `text/csv` body of the complete filtered set; `spreadsheet_safe=1` opts into formula neutralization (the Workbench download default), while omission/`0` keeps raw cells; metadata in `X-Artifact-Id`, `X-Version-Id`, `X-Checksum`, `X-Filtered-Rows`, `X-Approximate`. |
| `GET /artifacts/{aid}/diff` | Stage 9: `{artifact_id,from_version_id,to_version_id,changed,diff}`. |
| `POST /artifacts/{aid}/structure` | Stage 9: `{ok,artifact_id,version_id,unchanged,structure}`. Same-checksum save is a no-op. |
| `GET /artifacts/{aid}/pdf-text` | Stage 9: `{artifact_id,version_id,pages:[{page,text}]}`. |
| `GET /artifacts/{aid}/html-outline` | Stage 9: `{artifact_id,version_id,elements:[{id,selector,text,…}]}`. |
| `GET /artifacts/{aid}/preview-table` | ART-11 (flag-independent): `{artifact_id,version_id,filename,kind:"table",format:"csv"\|"tsv"\|"xlsx",delimiter,encoding,compression:null\|"gzip",inner_filename,sheets:[…],sheet,columns:[…],row_numbers:[…]\|null,rows:[[…]],total_rows:int\|null,total_rows_lower_bound:int\|null,total_columns,truncated,size_bytes}`. CSV/TSV `columns` is the header row; xlsx `columns` are column letters, `rows` include every row holding a value (no header is assumed) and `row_numbers` are their sheet row numbers. Dates under a date number format are ISO text (1900 and 1904 systems), and other numbers show at most 15 significant digits, as Excel does. Errors are `{error,code}`. |
| `GET /artifacts/{aid}/word-preview` | H-104 (flag-independent): `{artifact_id,version_id,filename,kind:"word",format:"docx",word_count,paragraphs,tables,images:null,images_omitted:null,excerpt,truncated}`. `word_count` counts each CJK character as one word and every other whitespace-separated token that holds a letter or digit; `excerpt` is the first ≤600 characters of the document's text, one paragraph per line. Errors are `{error,code}`. |
| `GET /artifacts/{aid}/word-preview/document` | H-104 (flag-independent): `text/html; charset=utf-8`, not JSON. Errors are `{error,code}` JSON. |
| `DELETE /artifacts/{aid}` | Deletes rows + snapshot files → `{"ok":true}` and broadcasts a *bare* `artifact_created`. If an exact version is pinned by a completion delivery, returns `409`; delete the owning session instead so the message/manifest relation is removed atomically. |
| `GET /artifacts/{ident}` | **Raw bytes** (see §1). |
| `POST /uploads` | **Base64 JSON upload — not multipart.** Body `{filename?, content_base64` (or `content`, or `content_text`)`, frame_id?, project_id?}`. Supply **exactly one** content field; two is a `400`, because which one is authoritative cannot be guessed. `content_base64`/`content` are strict base64 — whitespace is stripped (line wrapping is transport formatting) and anything else outside the alphabet is a `400`. `content_text` uploads text as UTF-8. A rejected upload writes nothing. This used to decode without `validate=True`, silently discarding stray characters so a corrupted payload decoded to different bytes with no error, and to fall back to storing the raw string's UTF-8 bytes — so a `.npy` that lost one character became an artifact containing base64 text, versioned and checksummed. File lands in the session workspace (or `data_dir/uploads` without `frame_id`), is registered as a versioned artifact (`is_user_upload`), re-upload of the same name in the same frame creates a new version → `{"artifact_id","id","filename"}`. Bytes that start with the gzip magic are typed `application/gzip` whatever the name says, and a compression suffix types the container (`x.csv.gz` → `application/gzip`, not `text/csv`); captured Cell files follow the same rule. Optional `if_exists` decides a taken name: `version` (default, the behaviour above), `error` (`409` with code `artifact_exists`, nothing written -- the workbench sends this and asks the person), or `rename` (stored under the first free `name-2.ext`; the response's `filename` is the stored name). Any other value is a `400`. A file in the workspace that no Artifact names counts as taken. For `error`, a name that is on record without a current version, as another branch of the session or a revert leaves it, is free while the folder has no such file; the upload then gives that Artifact its next version, and the other branch keeps its own. On a disk that does not tell capitals apart, `Data.csv` is the same file as `data.csv`: the upload is a new version of that Artifact, and the response's `filename` is its name. A name that is too long for the disk is a `400`. In team mode a member's `frame_id` has to be a session they control (`404` for one they cannot see, `403` `owner_only` for one they may only read); without one, `project_id` has to be a project they could start a session in, or be left out for the shared `default` one, unless that is closed to them, by an admin who listed members on it or a guest who redeemed an invite for it (`404` otherwise). |

### Skills / agents / specialists / connectors

**Customize skill failures are real failures.** `POST /skills`,
`PUT|PATCH /skills/{name}`, `GET /skills/{name}`, `DELETE /skills/{name}` and
`POST /skills/import` used to answer `200` with `{"error": …}` in the body. The
service returns soft dictionaries by design (`server/skills.py`) and still
does; what changed is that the gateway now projects them to a status. Each
failure carries a stable `code` — the status is derived from the code, never
from the message:

| `code` | Status | When |
| --- | --- | --- |
| `skill_name_required` | `400` | empty name, including an import whose frontmatter has none |
| `skill_name_unsafe` | `400` | the name resolves outside the user skills directory (symlink or traversal). Not `403`: nothing was denied by policy, the name is unusable |
| `skill_name_conflict` | `409` | collides with a bundled skill, which discovery would shadow anyway |
| `skill_not_found` | `404` | no such user skill |
| `skill_read_only` | `403` | a bundled skill cannot be edited or deleted. Not `404` — it plainly exists, and saying otherwise is a lie the user can disprove |
| `skill_no_version_history` | `404` | version history requested for a skill with none |
| `skill_version_storage_unavailable` | `503` | the version store is absent — a missing dependency, not a bad request |
| `skill_write_failed` | `500` | the write itself failed (`OSError`, permissions). Also a `DELETE` after which the skill's directory is still there: it names the reason, and nothing is reported deleted |
| `skill_document_unreadable` | `409` | the skill exists and its `SKILL.md` cannot be read: it is not a regular file (a FIFO, a directory), the daemon may not open it or may not enter the skill's directory, or it is not UTF-8 text. `GET /skills/{name}` answers it with the reason. So does every request that rewrites the document it read, and it then writes nothing: `PUT\|PATCH /skills/{name}`, and `POST /skills` or `POST /skills/import` with `{name, description, body}` when they name that skill — the rewrite keeps the frontmatter the form does not own, and from a document it could not read it would keep none. `POST /skills/import` with a whole document in `content` reads nothing from disk and never answers this: it replaces a `SKILL.md` that is not UTF-8, and where the skill's directory cannot be read as a package (the entry is not a file, or may not be opened, or the directory may not be entered) it answers `skill_write_failed`. None of these requests replaces a directory it could not read. `DELETE` still removes the skill; where the directory cannot be removed it answers `skill_write_failed`. Not `500`: the file on disk refuses the request, the server did not fail |
| `skill_capability_invalid` | `400` | import only: `capabilities.network.mode` is outside the closed set. The document parsed, the declared mode is unusable, nothing was written. The strictness is the import boundary's — the tolerant reader still degrades an already-stored Skill's unknown mode to `unknown` |

Why it mattered beyond tidiness: `api()` in the web client throws only on a
non-2xx, and the Customize editor's save handler does not inspect the body — so
a rejected save closed the modal and told the user "saved" while nothing was
written. These bodies also never reached `public_failure`, so they carried no
`request_id`.

The four sibling routes that already answered a real status —
`GET /skills/{name}/versions` and `POST /skills/{name}/rollback`, plus their
`/projects/{pid}/…` twins — keep the statuses they had (`404` and `409`
respectively, chosen per route) and now carry the specific `code` too. Their
statuses are deliberately **not** re-derived from the code table: that would
change published behaviour for no stated benefit. Branch on `code`.

| Method & path | Behavior |
| --- | --- |
| `GET /skills/catalog` | `{"skills":[{…,enabled}…]}`. |
| `PUT\|PATCH /skills/catalog/{name}/enabled` | Body `{enabled}` → `{"ok":true}`. Skill enablement is persisted through scoped capability state and is enforced by discovery/prompt/runtime loading. |
| `POST /skills` | Create a Web-authored `user` Skill under `<data_dir>/user-skills`: `{name,description?,body\|content}`. Bundled-name collisions and unsafe paths are rejected. |
| `POST /skills/import` | Accepts a raw `SKILL.md` in `content` (frontmatter parsed) or explicit `{name, description, body}`. The pasted frontmatter is kept, not normalized: only `name`, `description` and `origin` are rewritten — `origin` is always `user`, so imported frontmatter cannot claim bundled trust — and `requirements`, `capabilities`, `license`, `category`, comments and unknown nested keys survive verbatim. `capabilities.network` is validated strictly on this path: a `mode` outside the closed set answers `400` `skill_capability_invalid` and writes nothing (no version row, no file). The `200` carries `review` — `{requirements, capabilities, readiness, warnings}`, a safe summary of what the document declares, never an authorization. |
| `GET\|PUT\|PATCH\|DELETE /skills/{name}` | Read / update / delete a user Skill (URL-encoded name). Bundled `openai4s` Skills remain non-editable/non-deletable. `GET` answers `name`, `description` (the catalog line, cut at 200 characters), `full_description` (the whole frontmatter description, whitespace collapsed; the catalog line when there is none), `body` (SKILL.md without its frontmatter), `origin` and `editable`. |
| `GET /skills/{name}/versions` | Personal immutable version/event history plus safe active manifest; never returns stored source bytes. |
| `POST /skills/{name}/rollback` | Body `{version_id}` atomically activates a retained personal version. |
| `GET /projects/{project_id}/skills/catalog` | Project-owned Skill overlays only; personal fallbacks and bundled entries are omitted. |
| `GET /projects/{project_id}/skills/{name}/versions` | Exact project-scoped immutable history. Unknown projects fail closed. |
| `POST /projects/{project_id}/skills/{name}/rollback` | Body `{version_id}` activates a retained version in that project only. In team mode a member may reactivate a recipe-only Web-authored version; versions containing `kernel.py` and un-attributed legacy Host versions require an administrator and otherwise return the route's established `409` envelope with `code: "skill_admin_required"`. |
| `GET /agents` | Bare array of built-in agent descriptors (with `enabled`). |
| `PUT\|PATCH /agents/{name}/enabled` | Body `{enabled}` → `{"ok":true,"name","enabled","scope":"global"}`; a name no known agent has is `404` `unknown agent` — the same body `GET /agents/{name}` answers — and no capability row is written. It used to persist an orphan capability row for any name and answer `{"ok":true}`. The switch is stored as the global state of that Specialist capability, so it survives a restart, and delegation enforces it: a switch of the session wins over one of the project, and that over this one. |
| `GET /agents/{name}` | Agent descriptor or `404 {"error":"unknown agent"}`. |
| `GET /specialists` | `{"builtin":[…],"specialists":[…]}`. |
| `POST /specialists` | Upsert by `name` (400 when missing) → agent row. |
| `GET\|PUT\|PATCH\|DELETE /specialists/{name}` | CRUD; GET 404s with `{"error":"not found"}`. |
| `GET /connectors` | `{"connectors":[…]}` (MCP servers). |
| `POST /connectors` | `{name,command}` required (400) → connector row. |
| `GET /connectors/science-sources` | G-115: `{"sources":[{id,label,description,domains,enabled,offered,status}],"server_switch":{env,extra_sources,governs}}` — every built-in source behind `science_search`. `status` is `on`, `off` (switched off here) or `server_off` (`OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS=0` turned off ClinVar, PubMed and ClinicalTrials.gov for this server). |
| `PUT /connectors/science-sources/{id}` | G-115: `{"enabled":bool}` switches one source (setting `science_sources_disabled`) and answers like the GET. A switched-off source is left out of the catalog the agent is offered and refused when named. Unknown id → `404 science_source_not_found`; a non-boolean → `400`. Admin-only in team mode. |
| `GET /connectors/directory` | `{"directory":[…]}` — the curated install list. The demo MCP server (`example`) is listed only under `OPENAI4S_DEMO_CONNECTOR=1` (G-118). G-117: when a directory URL is set, its valid entries (`source: "remote"`, never an `env`) follow the built-in ones, a built-in id winning a collision, and `remote` says how the sync went: `{status: off\|ok\|cached\|error, url, count?, dropped?, fetched_at?, error?}`. In-tree Python entries use the portable `@openai4s/python` command token; it is resolved to the current daemon interpreter only at spawn time, and matching legacy absolute-path rows are migrated on startup. |
| `GET\|PUT /connectors/directory/settings` | G-117: `{"url": "https://…"}` — the optional directory URL (`""` clears it; no default). Only `https://` with a host and no credentials is stored (`400 invalid_directory_url` / `400 credentials_in_url`). The document is fetched through `webtools.fetch_json` (network switch, egress allowlist, SSRF guard on each hop), capped at 256 KiB, validated per entry and cached for an hour; a failed fetch keeps the last good copy. Admin-only writes in team mode. |
| `PUT\|PATCH /connectors/{id}` | Edit generic connector metadata and launch configuration. Body fields are optional: `{name,description,command,args,enabled,env_updates,remove_env}`. Existing environment values are never returned to the browser; omitted names are retained, `env_updates` explicitly replaces selected values through SecretBroker, and `remove_env` explicitly deletes selected names. The cached process is disconnected after a successful edit so the next call lazily starts the new configuration. DataPro is managed and rejects this route. |
| `PUT\|PATCH /connectors/{id}/enabled` | `{"ok":true}`; an unknown id is `404` `connector not found` — the probe sibling's body; the edit sibling adds `path` and `method` — and nothing is written. It used to answer `{"ok":true}` for an id that matched no row. |
| `POST /connectors/{id}/probe` | Spawns the server, lists tools; unknown id → 404. |
| `POST /connectors/{id}/call` | Body `{tool,args}` → tool result; for the DataPro connector also `frame_id?`, the session its result is indexed under, by the same rule as `POST /datapro/search`; a failing call answers `502` with `code: "connector_failed"` (the MCP server's own message is not echoed — it quotes the argv and env it was launched with). |
| `DELETE /connectors/{id}` | Disconnect + delete → `{"ok":true}`. |

Doubao Search is the primary managed web-search product in Settings →
Network. It shares the brokered Agent Plan credential with Ark and DataPro,
but its dedicated test route is deliberately not the generic multi-engine
search path: a Tavily or keyless result must never make Doubao appear healthy.

| Method + path | Response / semantics |
| --- | --- |
| `GET /doubao-search/config` | Returns `{key_configured,ark_key_reused,provider:"doubao-search",primary:true}`; credential state is boolean and the provider label is non-secret metadata. It never returns the key, an Authorization value, or the fixed upstream endpoint. Configuration is not an authentication verdict. `model_key_available` says whether the model in use is an `ark` model dispatched to Volcengine with a key that could be shared (M-6). |
| `POST /doubao-search/config` | Body `{agent_plan_key}`. Stores the same SecretBroker credential used by DataPro and mirrors it to the active Ark credential/profile when an Ark Agent Plan is selected (never into a Coding Plan or platform key). The response contains booleans and product metadata only. `{"use_model_key": true}` instead saves the key of the model in use (only an `ark` model on a Volcengine endpoint; otherwise `400 model_key_unavailable`); the key is read and stored server-side and never returned. |
| `POST /doubao-search/search` | Body `{query,num_results?}` (`query` 1–100 characters; `num_results` 1–50). Calls Doubao Search directly with no fallback and returns normalized `{query,count,results:[{title,url,snippet}],source:"doubao",available,message}`. `available:true` requires the real response source to be Doubao and at least one usable result with a non-empty URL; an empty response remains unavailable. Reflected credential text is redacted before projection. |

DataPro is the one managed Streamable HTTP connector and has a narrower
product route. It is not editable or deletable through the generic connector
API, and its generic probe is refused because `initialize` plus `tools/list`
does not establish authentication:

| Method + path | Response / semantics |
| --- | --- |
| `GET /datapro/config` | Credential, connector, and bundled-Skill booleans only. No key, broker reference, endpoint header, or header value is returned. An active Ark model key is reported as reused only while the active provider is Ark. `model_key_available` as for `GET /doubao-search/config`. |
| `POST\|PUT\|PATCH /datapro/config` | Body `{agent_plan_key}`. Stores it through SecretBroker, enables the connector, drops the cached MCP session when the effective credential changes, and mirrors it to the active Ark credential/profile when an Ark Agent Plan is selected. The response contains booleans only. `{"use_model_key": true}` as for `POST /doubao-search/config`. |
| `POST /datapro/search` | Body `{query,frame_id?}`. Makes a real `dataPro_search({query})` tool call through the managed connector, fully indexes the redacted result envelope returned by that call (including `structuredContent`, content blocks, text, and future fields), saves a JSON Artifact, and returns `{structuredContent,content,is_error,code,available,message,index,artifact}`. A successful `index` receipt includes `complete:true`, logical `entry_count`, equal `source_leaf_count`/`indexed_leaf_count`, and completeness digests. Only a real integer `structuredContent.code` equal to `0` **and** a complete index transaction let the UI report “专业数据集可用”; `4011` maps to `Key 无效、额度不足，或者专业数据集 Harness 未开启。`. Reflected credential text is redacted before the response, index, or Artifact is written. In team mode a member may save where `POST /uploads` would let them: in the session named or, without `frame_id`, in the shared `default` project. That is checked before the provider is called. |

The completeness receipt covers all redacted content in the result envelope
returned by this specific DataPro call, including content blocks, text,
unrecognized future keys, and nested values; it
does not claim that one query has enumerated or indexed DataPro's entire remote
corpus. The same ingestion boundary is used by the dedicated product route,
the managed connector call, and `host.mcp.call` from the bundled Skill. A
failed or non-integer/nonzero tool code creates no successful index batch, and
an index transaction failure prevents an availability success from being
projected.

### Session sharing (`shares`)

Read-only session sharing over an outbound relay tunnel. The full protocol,
trust model, and operator controls are in [`webshare.md`](webshare.md); this is
the route index so the surface is discoverable from one place.

| Method & path | Behavior |
| --- | --- |
| `GET /shares` | List this daemon's read-only session shares (`shares.list_all()`). |
| `POST /frames/{id}/shares` | Create a share for a session (a `frames`-family route). `403` when sharing is disabled or the relay is unconfigured. |
| `PUT /shares/{id}` | Publish or update a share (optional TTL); ensures the tunnel. Unknown id → `404`. |
| `DELETE /shares/{id}` | Revoke a share and unregister it from the relay (`shares.revoke()`). |

### Compute / environments / kernel packages

| Method & path | Behavior |
| --- | --- |
| `GET /compute/gpu` | Local GPU detection report. |
| `GET /compute/ssh-aliases` | `{"aliases":[…]}` from `~/.ssh/config`. Team mode: admin only (`403 admin_only`) — the file is the daemon account's. |
| `GET /compute/remote` | Registered remote-host info, plus `available_aliases` from the same file. Team mode: admin only (`403 admin_only`). |
| `POST /compute/remote` | Body `{alias,label?}`; alias must exist in `~/.ssh/config` (400 otherwise); probes GPUs over SSH → `{"ok":true,"alias",…,"info"}`. |
| `DELETE /compute/remote/{alias}` | `{"ok":bool}`. |
| `GET /compute/providers` | `{"providers":[…]}`. |
| `GET /compute/local/hostinfo` | Host info snapshot. |
| `GET /compute/jobs` | `{"jobs":[…]}`. |
| `POST /compute/jobs` | Body `{command\|code,kind("bash"),cwd?,deadline_s?}` → job row. `deadline_s` defaults to one hour and must be a finite number in (0, 24 h] (`NaN` included in the refusal); there is no unbounded run. A refusal carries a stable `code` and an HTTP status, projected from `jobs.JOB_FAILURE_STATUS`: `400` for client input (`job_empty_command`, `job_bad_command` — not a string, `job_bad_kind` — neither `bash` nor `python`, where it used to fall back to bash, `job_bad_deadline`, `job_bad_cwd` — not a path string, `job_cwd_escape`), `429` for `job_capacity`, `500` for `job_workspace_unavailable`, `503` for `job_manager_closed`; an error with an unmapped code is `400`, never `200`. They used to answer `200` with the same body, which a client could not tell from an accepted submit. **Local code-exec endpoint** — behind the token gate and the Origin check (§1); in team mode for admins only. |
| `POST /compute/jobs/{id}/cancel` | `{"ok":true,"status"}`. An unknown id is `404` `job_not_found`; a job the stop did not end is `500` `job_cancel_failed` with `{"ok":false,"status"}` naming the state it is still in — it exists and **is still running**. Both used to answer `200` with the same body. |
| `GET /compute/jobs/{id}` | Job row, plus `output`; an unknown id is `404` `job_not_found` (previously `200` with the same body). |
| `GET /frames/{fid}/compute/tasks` | This session's remote compute work (owner-scoped; another session's jobs are neither listed nor counted). Opening it does not contact a provider, harvest, or write anything. Query: `limit` (default and maximum `200`; a non-integer or a value below 1 is `400 invalid_limit`, and a value above 200 is clamped to 200), `state` = `all` (default, the whole record) or `live` (jobs that may still be consuming a remote resource; anything else is `400 invalid_state`), and `cursor` = the opaque `next_cursor` from a previous page. Response: `{"tasks":[…],"live_count":n,"polled":false}` keeps its old meaning — `live_count` counts live jobs **on this page** — and adds `total_live_count` (live jobs for this owner across the whole record, read in the same critical section as the page), `has_more`, and `next_cursor` (`null` on the last page). Rows are ordered by `(created_at, job_id)` descending, so jobs recorded in the same millisecond cannot repeat or be skipped across pages. The cursor is the base64url (unpadded) encoding of `{"fp","id","t"}`, where `fp` is SHA-256 over the canonical JSON `{"frame_id": fid, "state": state}`, `id` is the last row's job id and `t` its creation time; a cursor that cannot be decoded, was minted for another frame or `state`, or whose anchor row is not this session's job (or no longer carries that `created_at`) is `400 invalid_cursor`. The cursor never contains `owner_key`, and the server always scopes the query to the authenticated session. An unknown session is `404 not_found`. An unreadable record is `503` with code `compute_record_unavailable` and the fixed message `compute task records are temporarily unavailable` — never an empty `200`, because "no tasks / zero live" is a claim the daemon cannot make without reading the record — and the body carries no SQL, database path or exception text. An explicit refresh is a new first-page read (no `cursor`); there is no cross-request transaction. |
| `POST /frames/{fid}/compute/tasks/{job_id}/refresh` | Contacts the remote for ONE job because a person asked; the probe is also the harvest. The files it harvested are registered before the answer. So are those that somebody else harvested while it waited, unless a Cell registers them itself when it ends: a foreground Cell does so with whatever came while it was running, and a background Cell with a file that it may have changed since. No others are, since a Cell may be writing in the workspace meanwhile; if the harvest breaks off, those that had arrived are registered, and if it never began, none is. A job of which neither a process nor a readable exit code is found on the host stays `running`, and `reason` says so, unless it says already that a stop was not confirmed. On a `byoc:*` provider such a job becomes `failed` with `termination_reason: no_exit_code`, and so does one whose sandbox has ended; one whose submit had failed and that never started becomes `failed` with `submit_rejected`, or stays `unknown` if no other job has got into its sandbox. One whose sandbox was stopped, or is not known to the provider, keeps its state, and `reason` says which. When the host of an `ssh:` job gives no usable answer, the answer is still 200, with `polled: false` and the job in the state it had; `reason` says so too, unless the record already carries another note. `polled` is also `false` for a job whose record already showed an end, since nobody is asked about it; in every other answer it is `true`. Files that a refresh or a cancel registered are not registered again as the work of a Cell that was running at the time, unless the Cell wrote to them. |
| `POST /frames/{fid}/compute/tasks/{job_id}/cancel` | Body must be `{"confirm": true}` (`400 confirmation_required` otherwise, with zero remote calls). `200 {"outcome":"cancel_confirmed","task"}` only when the provider confirmed the stop; `202 {"outcome":"cancel_indeterminate","reason","hint","task"}` when it could not (`remote_unreachable` / `receipt_unconfirmed` / `provider_cancel_unsupported`) — the job stays live and **may still be running and billing**, and `hint` says why: it is the note on its record, unless that goes on saying something that outlasts this cancel, such as that the sandbox was stopped; the reason `sandbox_unconfirmed` is the exception: that job is over, `task.status` says how, and only the end of its sandbox is unconfirmed, so **the sandbox may still be billing** (the job had already ended, or this cancel ended it on record only, because the provider does not know its sandbox), and `hint` says which of these it is, and whether others still need what is in that sandbox, so that nobody stops it by hand then; `409 already_terminal` when the job reached a terminal state first (the real state rides on `task.status`), whether its record said so, only the remote knew, or it ended while the cancel was on its way. When only the remote knew, its files are harvested and registered before the answer, as a refresh would do it, and a job that left no exit code is `failed` with `termination_reason: no_exit_code`. A cancel registers only the files that it harvested itself. If a sub-agent harvested them while the cancel waited, they are in the workspace but not on the list, and a later refresh does not add them; `host.save_artifact` in a Cell does. If the job's files cannot be fetched the answer is the 202 above; a second cancel tries once more and then records the outcome without them. On a `byoc:*` provider a cancel destroys the sandbox, and the other jobs in it end too: those that had finished are harvested and registered before that, by the same rules, so files that cannot be fetched make the whole cancel a 202 once and leave the sandbox running (with `sandbox_unconfirmed`, if the named job itself had ended), where `hint` names the jobs that they belong to, and the rest become `cancelled` with `termination_reason: sandbox_destroyed`. When nobody can ask about the jobs in that sandbox, because it was stopped or the provider does not know it, a cancel ends them only if their records said so before it began, from a refresh or an earlier stop. Otherwise it is a 202 that writes this on their records and ends nothing. It is also a 202 that ends nothing, and says so, when another request is still at work on the job or its sandbox after 45 seconds, such as a refresh that fetches large files. A cancel that ends them answers 409 once the stopped sandbox is destroyed, and 202 with `sandbox_unconfirmed` for one that the provider does not know. The answer is about the named job only, so read the list again for them; `404 not_found` for a job this session has no record of, another session's included; `503 compute_record_unavailable` when the record cannot be read, or says that the job may still be running although the daemon could not load it. No remote is contacted for a job whose record already shows an end, nor for the 404 and this 503. |

A job row carries `status` from `queued|running|done|failed|cancelled|timeout|abandoned`.
The last two are distinct on purpose: `timeout` is the daemon stopping a job that
outlived its deadline, and `abandoned` is a job the previous daemon was running
when it died — read from its receipt on the next boot, never revived, and never
reported as `failed` (which would blame the job's own command) or `cancelled`
(which would claim somebody meant to stop it).

Output is bounded in bytes as it is read, not trimmed afterwards, so every row
carries `seen_bytes`, `retained_bytes`, `dropped_bytes` and `truncated`. What is
kept is the tail; `output` is prefixed with a notice when anything was dropped.

| Method & path | Behavior |
| --- | --- |
| `GET /environments/status` | `{"environments":[{language,status,python_version,package_count,packages,preinstall}],"standard_profile_readiness":{…}}`. The additive readiness object is always present. Flag off returns `schema_version:1`, `enabled:false`, `profile:"standard"`, `state:"unavailable"`, `ready:false`, `reason:"feature_disabled"`, `checked_locally:false`, `network_contacted:false`, `mutation_performed:false`, `required_environments:["python","r"]`, empty missing/environment rows, null digest/remediation, and performs no discovery. Flag on returns the path-free local projection: `state` (`ready\|needs_setup\|needs_repair\|unavailable`), `reason`, requirement digest, required/missing environments, `missing_packages`, per-environment `{name,state,present,required_package_count,installed_required_package_count,missing_packages,issue}`, and explicit managed `plan`/`apply` remediation commands when repairable. It never contacts the network or mutates an environment. |
| `GET /environments` | Same shape as `GET /frames/{fid}/environments`, without a session. |
| `GET /kernel/packages` | `{"packages":[…],"preinstall":{…}}`. |
| `GET /kernel/environment` | Full env freeze for Provenance → Environment. |
| `POST /kernel/install` | Body `{packages}` or `{package}` → install report (no kernel restart). Admin only in team mode because it mutates the shared runtime environment. A successful report carries `installed_versions:[{name,version}]`, read back from the installed metadata. |

### Memory / network / web-search config

| Method & path | Behavior |
| --- | --- |
| `GET /memory/enabled` | `{"enabled":bool,"override":null}`. G-125: on unless it was turned off (`memory_enabled` absent means on). |
| `PUT\|PATCH\|POST /memory/enabled` | Body `{enabled}` → `{"enabled"}`. |
| `GET /memory/auto` | G-125: automatic capture for the caller — `{"enabled","switch","server_off","calls_today","daily_cap","refused_today"}`; `refused_today` (R1-MEM-22) counts today's proposed memory lines the line filter refused, by reason (`credential`, `too_long`, `multi_line`, `code`), from the capture and from a completion's `project_facts`. After a completed turn at most one metered model call reads the user's message (never the answer beyond its limitations, a file or tool output) and proposes up to three short durable preferences/facts labelled `auto` (H-40: task-only items are not kept, and what is kept is `pending` until confirmed through `/memory/pending`; H-43: each lands in the session's project with its category — `user`/`preference`/`project`/`fact` — as its `block`, and only a statement about the person goes to `global`; H-41: the same call sees the existing memories and merges a near-duplicate into a still-proposed row instead of adding one; H-42: a `user` profile claim is `held` until a second session proposes it, and one resting on a package the message only checked for is dropped; H-49: the call also reads the turn's `limitations` -- never its findings or metrics -- and keeps only project facts from them); credential-shaped lines and repeats are dropped (a data file's name -- a known extension or directories, every piece a name -- is not taken for a credential); at most `daily_cap` calls a day. `OPENAI4S_MEMORY_AUTO_CAPTURE=0` turns it off for the server. In team mode the switch and allowance are the person's own and captures land in the session's project. |
| `PUT /memory/auto` | G-125: `{"enabled":bool}` sets the caller's capture switch → the GET body; a non-boolean is `400`. |
| `GET /memory/search?project_id=&q=` | G-125 / G-126: the scope's effective memories matching any word of `q`, those matching more and rarer words first (R1-MEM-13; a word matches its other forms, Chinese by character pairs), at most 20 → `{"query","memories":[…]}`. `project_id` is required (`400 memory_scope_required`). |
| `POST /memory/clear` | G-125: `{"project_id": scope, "confirm": true}` deletes every memory in the scope (`all` for every scope) → `{"deleted":n,"project_id"}`. Without `"confirm": true` it is `400 memory_clear_unconfirmed` and nothing is deleted. Rows are deleted, not hidden. |
| `GET /memory/pending?project_id=[&frame_id=]` | H-40: what automatic capture proposed and nobody has decided, and (H-46) the `project_facts` a completion listed, proposed the same way with source `agent` → `{"project_id","pending":[…],"held":[…]}`. Each row is a memory row plus `status` and `sessions` (how many independent sessions proposed it). A capture keeps only items the extractor labelled durable, and they start `pending`: not listed by `GET /memory`, not searched, not injected, until confirmed. `held` rows are claims about the person still waiting for a second session. `frame_id` keeps what that session proposed. A project scope includes the global tier, except for a team member, who may not decide global rows and is not shown them. `project_id` is required (`400 memory_scope_required`). R1-MEM-12: a row the capture made from a correction (the extractor merged it into a memory in effect whose value, negation or content word it changes) also carries `replaces: {memory_id, content}`, the memory it would replace, for an old → new display; it is left out once that memory is no longer in effect in the row's scope. |
| `POST /memory/{id}/confirm?project_id=` | H-40: a pending or held row becomes `confirmed` (in effect from the next prompt) → the row. `404 memory_not_found` outside the scope, `409 memory_not_pending` for a row not awaiting review, `400 memory_scope_full` / `memory_scope_full_expired` when the scope already holds its limit of memories in effect (proposals do not count against that limit). R1-MEM-12: confirming a row with `replaces` also takes that memory out of effect (`forgotten`, undone by `POST /memory/{id}/restore`) in the same write, checks no limit (one in, one out), and the answer adds `replaced: {memory_id, content}`. |
| `POST /memory/{id}/dismiss?project_id=` | H-40: a pending or held row becomes `dismissed` → `{"ok":true,"memory_id","status":"dismissed"}`. Hidden everywhere and never proposed again (the newest 100 dismissals per scope are kept for that comparison). Same errors as confirm. |
| `POST /memory/{id}/move?project_id=` | H-47: body `{"to"?: scope, "block"?: category}` files one memory under another scope (`global` or a project), another category, or both, in one write → the row (same id, text and status; `updated_at` set). `project_id` is the row's current scope and is required (`400 memory_scope_required`). `404 memory_not_found` outside that scope or for a dismissed row, `400 memory_no_change` when nothing would change, `400 memory_scope_unknown` for a project that does not exist, `400 memory_scope_invalid` for `all`, and `POST /memory`'s `memory_scope_full` / `memory_scope_full_expired` at the target's cap. The Memory page's Move uses it. |
| `GET /memory?project_id=` | `{"enabled","memories":[…]}`. `project_id` names the scope and defaults to `default`, never to every project. A project id answers what its sessions read: its own memories, and the global ones in a category (`block`) it has none of its own in. `global` is the global tier alone, `all` every scope. G-125: each row carries `source` — `user`, `agent` (`host.remember`), `auto`, or `null` for a row saved before sources were recorded (the source is the id's prefix, so no migration). |
| `POST /memory` | Body `{content,project_id,block?("general")}` → memory row. `project_id` is `global` or a project id and is not defaulted: `400 memory_scope_required` without it, `400 memory_scope_invalid` for `all` (a read-only view), `400 memory_scope_unknown` for a project that does not exist. |
| `GET /memory/categories?project_id=` | `{"categories":[{"block","count"}…]}`, for the same scopes and the same default as `GET /memory`. |
| `GET /memory/context?project_id=` | A preview of the memories a session of that scope is given, for one that has no topic yet (same scopes and default) → `{"context","included_count","omitted":[{reason,limit,chars}],"project_id","inherited_count","overridden_count"}`. `context` is the text: a heading line, one `- …` line per memory, and a note when some were left out; empty when there are none. A real session gets the memories closest to its first message, and none while its memory is off. |
| `PATCH /memory/{id}?project_id=` | Body `{content?,block?}` → the edited row. `project_id` is required and is not defaulted, exactly as for the DELETE: an id is not authority over a project, and a cross-scope edit answers 404 rather than succeeding. Refuses empty or over-long content before the write (`memory_empty`, `memory_too_long`), and refuses a request that changes nothing (`memory_no_change`). Sets `updated_at`, which is what retention measures — an edit is a touch, so a corrected memory does not expire on the clock of the one it replaced. |
| `DELETE /memory/{id}?project_id=` | `{"ok":true}`. `project_id` is required and is not defaulted (`400 memory_scope_required`): the memory's own scope, or `all`. `404 memory_not_found` when the memory is not in that scope. |

`POST /memory` refuses on two distinct codes when a scope is full.
`memory_scope_full` counts memories still inside the retention window;
`memory_scope_full_expired` is the ceiling on rows *stored*, live or not. They
are separate because the remedies are: one asks the user to delete a memory they
are still using, the other rows that are not being injected at all.

| Method & path | Behavior |
| --- | --- |
| `GET\|PUT\|PATCH\|POST /network/status` | Write toggles `OPENAI4S_ALLOW_NETWORK` (process env + setting); always returns `{"enabled":bool}`. |
| `GET /preferences/builtin-allowlist` | `{"enabled","egress_mode","granted":[domains],"groups"}`. |
| `DELETE /frames/{fid}/network-grants/{host}` | R3-NET-3: takes back the network grant bound to that session (an approval given once, unattended or by the Guardian, with no rule saved) for that session alone → the `GET /network/settings` body. Another session's grant of the same host stays. A frame-addressed route behind the session guard, so in team mode whoever controls the session may use it and a member who may not see it gets 404. `404 grant_not_found` when the session holds no grant of that host. `GET /network/settings` lists it as the `revoke` of each such row; a process-wide grant keeps `DELETE /network/grants/{host}` (admin only in team mode, every session). |
| `GET\|PUT\|PATCH\|POST /search/config` | Backup web-search engines behind Doubao. Returns `{endpoint, api_key_configured, doubao_configured, order, engines}`: the first two still describe Tavily for older clients; `engines` lists each backup in order with `{id, enabled, needs_key, accepts_key, api_key_configured, api_key_from_env, usable, endpoint}` (`tavily`, `you`, `builtin`, the opt-in, keyless `parallel` and the opt-in, keyed `specstream` and `tinyfish`, all off by default). A write may carry `{api_key}` / `{clear_api_key}` for `engine` (`tavily`, the default, `you`, `specstream` or `tinyfish`), `{primary}` (first-run setup's choice: that engine first; `builtin` switches the keyed engines off), and/or `{order, enabled}` (a permutation of all six ids and a full on/off map; a legacy permutation that omits opt-in engines, such as `tavily`, `you` and `builtin`, is still accepted and keeps each omitted one (`parallel`, `specstream`, `tinyfish`) behind the engines that outranked it, with its saved on/off state). A write is all or nothing: it is checked against the configuration it would leave before anything is stored, so a 400 changes neither keys nor order. A configuration that leaves no usable engine on (Tavily, SpecStream and TinyFish count only with a key), a `clear_api_key` while the engine needs its key and nothing else is usable, a key that is not a string or contains a line break or NUL, or an unknown engine, is 400 `invalid_search_engines` / `invalid_search_engine`. A clear leaves the key as a restart would find it, so it cannot unset one the server's environment supplies (the env broker, or an exported `OPENAI4S_TAVILY_API_KEY` / `YDC_API_KEY` / `SPECSTREAM_API_KEY` / `TINYFISH_API_KEY`, which a saved key overrides only until it is cleared); `api_key_configured` then stays true, and `api_key_from_env` is true when a clear would leave the key. A clear that would really remove the key the last usable engine needs is still refused. No key is ever echoed. The dedicated Doubao Search route never falls back to these engines. |
| `GET /ollama-web/config` | Independent Ollama web-tool credential state: `{key_configured:bool,available:bool,source:"saved"\|"model"\|"environment"\|""}`. Resolves the currently active model profile rather than the daemon's boot configuration; an independent SecretBroker environment credential also resolves without a settings row. `key_configured` means the independent saved key resolves; `available` means a credential is present, not that authentication has been tested. Neither the secret nor its broker reference is returned. |
| `PUT /ollama-web/config` | Exactly one of `{api_key:string}` or `{clear_api_key:true}`. Stores/removes `ollama_web_api_key` through SecretBroker under scope `ollama_web`, leaving model profiles, the main model, and process environment unchanged. The independent key takes precedence over an active Ollama cloud key and then named Ollama environment keys. Existing sessions re-read it on each web-tool request. Returns the GET shape, including any fallback source after removal. Invalid fields/values are 400; other verbs are 405; writes in team mode are admin-only. |
| `GET /telemetry/consent` | `{"enabled":bool,"env_locked":bool}`. Opt-in anonymous telemetry, off by default; `env_locked` is true when `OPENAI4S_TELEMETRY` vetoes it, so the UI can disable a toggle that would otherwise do nothing. |
| `PUT\|PATCH\|POST /telemetry/consent` | Body `{enabled}`. Granting records consent and mints the anonymous install id; revoking deletes both. Neither ever transmits — see `openai4s/telemetry/`. Returns the same shape as the GET. |
| `GET /experimental/judgment` | Experimental semantic-judgment settings. Returns `{experimental,effective,provider,model,key_configured,disclosure,egress}`. Model, credential readiness, disclosure facts and egress follow the selected provider; `llm` uses the main model configuration. `key_configured` is a boolean and includes keyless local-model readiness; keys are never echoed. `disclosure.acknowledged_capabilities` lists the current-version capabilities acknowledged for this provider. `egress` reports `{host,mode,domain_allowed,remediation}` using `domain_in_allowlist(host)` — it does not add an egress group. `remediation` is null in `off` mode or when the host is already authorized. |
| `PUT\|PATCH /experimental/judgment` | Body may include `enabled`, `capabilities:{name:bool}`, `acknowledge:{version,provider,capabilities}`, `api_key`, `clear_api_key`. The key is stored as secret `typesafe_api_key` / scope `judgment` and is not written to `os.environ`. `acknowledge.version` must equal the current `DISCLOSURE_VERSION` or the write is 400 `disclosure_version_mismatch`. Acknowledgment is provider-bound; omission of `provider` means legacy `typesafe` only. Unknown fields and type errors are 400, with no settings or keys changed. Returns the same shape as GET. |
| `POST /experimental/judgment/test` | Connection probe via `JudgmentService.probe()`. Returns only `{status,error_code,latency_ms,model}`. |

## 3. WebSocket contract (`/api/v1/ws`)

Standard RFC-6455 upgrade (hand-rolled: `Sec-WebSocket-Accept` computed, no
extensions/subprotocols). Messages both ways are JSON text frames. Protocol
`ping` frames (opcode 0x9) are answered with `pong` frames; a JSON
`{"type":"ping"}` is answered with `{"type":"pong"}` (the frontend sends the
JSON form every 25 s).

### Client → server messages

| Message | Effect |
| --- | --- |
| `{"type":"ping"}` | → `{"type":"pong"}`. |
| `{"type":"view_session","root_frame_id":fid}` | Subscribes this connection to `fid`'s events. If a turn is in flight, the buffered current-turn events are replayed (`replay_begin` … events … `replay_end`); any pending `await_permission` prompts are re-sent from durable storage even when no session runtime has been rebuilt after restart. `frame_id` is accepted as an alias. |
| `{"type":"unview_session","root_frame_id":fid}` | Unsubscribes. |
| `{"type":"view_directory","project_id":pid}` | Names the session directory this tab's sidebar lists: a project id, or `null` for every project (Home). The connection then receives `session_status` for every session in it, one it is viewing included. Each event is still checked against this login's session visibility, so naming a project grants nothing. Sent again on every project switch and reconnect; the latest one wins. |
| `{"type":"cancel_execution","root_frame_id":fid,"execution_id", "owner":kind,"owner_id":id}` | Requests exact-ticket cancellation and receives `execution_cancel_result`. `cancel` is accepted as a compatibility type, but missing/stale/mismatched identity fails closed. |

Broadcast events are only delivered to connections subscribed to the event's
`root_frame_id`; one without a `root_frame_id` is dropped. `session_status` is
the exception: it goes to the connections whose `view_directory` lists that
session.

### Server → client events

Every event of a session's stream has `type` and (stamped by the hub) a
`root_frame_id`; most also carry a redundant `frame_id`. `session_status` and
`view_denied` have only the `frame_id`, and so may a question or approval that is
sent again after `view_session`. The frontend keys off
`m.root_frame_id || m.frame_id`.

For a Stage 1 trusted, Artifact-bearing completion, the final text event also
carries `delivery_id`. Its assistant message and verified version manifest are
already durable when that event is sent. If socket delivery is lost, reopening
reads the committed message whose links still name exact versions. A
`committed` ledger row and stable id remain queryable for explicit/future
reconciliation, but the Stage 1 delivery ledger does not drive automatic
re-emission or ask the client to deduplicate such a replay. The ordinary
bounded WS sequence buffer may still replay the event while its turn is live;
after terminal/restart, REST reopen is authoritative. Ordinary prose/tool
chunks and flag-off completion chunks omit `delivery_id`.

| Event `type` | Fields (beyond `root_frame_id`) | Meaning |
| --- | --- | --- |
| `notebook_cell_draft` | `frame_id`, `draft_id`, `revision`, `source`, `status`, `reason` | A Notebook cell the agent is composing, before it runs. Superseded revisions are collapsed in the resume buffer so a reconnect renders only the newest. Emitted by `server/agent_run.py`. |
| `recovery_state` | `branch_id`, `recovery_id`, `state`, `status`, `message` | A kernel-recovery attempt changing state. Emitted by `server/recovery_execution.py`. |
| `recovery_log` | `branch_id`, `recovery_id`, plus the journal entry's own fields | One line of a recovery's journal, as it happens. Emitted by `server/recovery_control.py`. |
| `branch_activated` | `branch_id`, `checkpoint_id`, `ok` | A branch became the session's active one. Its runtime state is reconstructed after this event; `branch_activation_state` says how that went. Emitted by `server/session_domain.py`. |
| `cursor_checkpoint_failed` | `branch_id`, `source_kind`, `source_id`, `reason`, `ok: false` | A cell or message completed but its cursor checkpoint could not be captured — so forking from that point will 409 rather than reconstruct state it does not have. With `source_kind: "branch"` a switch could not keep the branch it left, or the one it opened (`source_id` is the branch): the branch opens from an earlier checkpoint, with the files that are in its folder. Emitted by `server/session_domain.py`. |
| `delegation_child_event` | `event`, `at`, `child` (a browser-safe projection: identity, lifecycle `status`, machine-readable `task_status`, progress, steering counters, and the bounded override summary — never result/output bodies or steering text), plus per-event extras | A sub-agent started, progressed, or finished. Emitted by `agent/delegation.py`; the Web wiring (`gateway._wire_delegation`) routes it through `workbench_state.delegation_event_projection`, which owns the output exclusion server-side. Carries no `frame_id` of its own; the hub's emitter attaches `root_frame_id`. When the child snapshot includes `artifact_evidence`, the browser child carries that object capped at 12 items (`truncated` is set when items are dropped). `checked_at` is the completion-time check, not a live re-check. |
| `replay_begin` / `replay_end` | — | Bracket the buffered-event replay after `view_session` mid-turn. `replay_begin` carries `from_seq`, `to_seq`, the daemon run's `epoch`, and `gap`. |
| `user_message` | `frame_id`, `message_id`, `role:"user"`, `content`, `created_at`, `request_id`, `execution_id?`, `artifact_refs?`, `annotations?`, `attachments?`, `memories?` (as on `GET /frames/{fid}/messages`) | The request a turn starts from, broadcast once its row is stored (before the turn's `text_reset`). Every tab viewing the session shows the question, not only the one that sent it. `request_id` is the id the submit 202 returned (a client's own `X-Request-Id`), so the sending tab adopts its optimistic bubble instead of showing it twice; `message_id` is the stored row's, so a transcript that already rendered it from `GET /frames/{fid}/messages` (a reload, a replay) keeps one copy. Kept in the turn's resume buffer across its `text_reset`, so a reconnect replays it. |
| `text_reset` | `frame_id` | Start of a fresh streamed assistant message (clears the live bubble). |
| `text_chunk` | `frame_id`, `block_type` (`"text"` for prose, `"tool"` for code-cell echo/stdout/errors), `chunk`; a code-cell start also carries `cell_index`, canonical `kernel_id`, and `language`; every Stage 4 gated prose chunk also carries `provisional: true`, `review_status: "candidate"`, `turn_id`, and `execution_id`; the stopped marker that ends a cancelled turn is a `"text"` chunk that also carries `cancelled: {request_id, execution_id, reason}` | Incremental stream. The frontend uses the start metadata directly so live Notebook grouping matches the persisted execution log without a status-cache race. A gated chunk remains visibly provisional until exact durable resolution. A chunk carrying `cancelled` is the same marker `GET /frames/{fid}/messages` reopens with, so a client can render it as a stopped marker rather than prose; the completion text of a turn that already streamed prose starts with a paragraph break (`\n\n`), because clients join consecutive text chunks into one markdown block. |
| `model_wait` | `frame_id`, `state:"retrying"`, `attempt` (the send about to be made, from 2), `attempts` (how many sends the logical call may make in all), `reason` (`connection`, `busy`, `rate_limited`, `stream_timeout`, or `header_timeout`: the request got no byte of a response before the read timeout and is sent once more), `status?` (the HTTP status, when there was one); or `frame_id`, `state:"thinking"`, `summary` (the latest line of the model's streamed reasoning, plain text, at most 160 characters) | `retrying`: a model request is being sent again (G-59). Sent right before the prose retry notice `text_chunk`, so the workbench's status row can say "attempt 2 of 3" and why in the UI language. Fixed words only, never the provider's error text. `thinking`: the model is streaming reasoning (OpenAI-compatible `reasoning_content`, Anthropic thinking, Responses reasoning summaries) and has no reply text yet; at most one per second, a new one only when the line changed. The summary is the model's own words, shown in the status row and never stored in the transcript or the Action Ledger. A blocking (non-streaming) call sends none. Live only: not kept in the resume buffer. |
| `skill_suggestion` | `frame_id`, `message_id?`, `reason` (`model` or `repeatable`), `cells` | G-107: the answer just delivered looks reusable; the workbench shows a "Save as a skill" chip under it that opens the existing editor. The same object is stored on the answer's row and projected by `GET /frames/{id}/messages` as `skill_suggestion`. Nothing is saved automatically. |
| `candidate_resolved` | `frame_id`, `message_id`, `turn_id`, `execution_id`, `review_status`, `user_truth`, `durable`, `delivered`, `replaced`, `answer_repaired`, `delivery_id?`, `text?` | Stage 4 promotion, emitted only after exact message/delivery promotion and terminal persistence. A successful resolution carries canonical `text` and `replaced:true` so the frontend reconciles incremental live chunks to the exact reviewed row; `answer_repaired` says whether Stage 5 changed the answer. `delivered:false` or `durable:false` cannot replace prose or upgrade its badge. |
| `notebook_cell_start` | `frame_id`, `producing_cell_id`, `cell_index`, `state_revision`, `generation_id`, `kernel_id`, `language`, `origin`, `source`, `title`, `status`, `started_at` (epoch ms; the cell's `⚙` header `text_chunk` carries the same value) | Starts/upserts one immutable Cell identity using the exact attempt-bound runtime generation. |
| `notebook_cell_chunk` | `frame_id`, `producing_cell_id`, `stream`, `chunk` | Appends output to that exact live Cell. Unknown/replayed fields are tolerated. |
| `notebook_cell_finished` | start identity (including the unchanged `state_revision` and `generation_id`) plus complete source/output/error, figures/files, usage and `inlined_script` (see `GET /frames/{fid}/execution-log`); `egress_blocked?` (how many of the Cell's requests the kernel egress proxy refused, present only when it refused some) | Replaces the live projection with the authoritative finished revision. H-64: a Cell with `egress_blocked` gets "N requests blocked by network policy" on its chat card; the execution log stores the same count, so `GET /frames/{fid}/execution-log` returns it as `egress_blocked` and a reopened card says it too, and `openai4s logs` keeps each refusal as a `kernel.egress` event naming `frame_id` and `cell_id`. |
| `step` | `frame_id`, `step_id`, `kind`, `title`, `input`, `status:"running"` | A semantic step began (host call, artifact save, …). |
| `step_update` | `frame_id`, `step_id`, `status`, `output`, `summary` | Step finished/patched. `status` is `done` or `error`; delegate steps may also end `warning` (task not done but not broken: `partial`/`blocked`/stopped/`max_turns`/`no_progress` — green `done` is reserved for a child whose `task_status` is `completed`, and a fan-out takes the worst child's status). A delegate step's `output` is the structured projection `{name, child_id, frame_id, task_status, stop_reason, turns, max_turns, environment, summary, limitations, artifacts, children?, raw}` with the bounded raw string reserved for the details reveal. `raw` is that child result after host paths are removed and only then truncated: absolute paths inside `environment` (interpreter, `env_root`), every `durable_path`, and an absolute `path` or `filename` are omitted, using the same artifact-ref rule as `GET /frames/{fid}/delegations`. The child's output text, completion bullets, and conclusion stay as the child wrote them, so an error message or output text that names a host path still carries it. The structured `environment` and `artifacts` fields use the same cleaned copy. Steps stored before this release are returned as stored. Its `summary` is the task_status word, never a hardcoded "done". Any finished step's `output` may carry `summary_parts`, the structured summary clients word in the UI language. Child steps forwarded from a delegated agent carry the child identity under `input.delegation` and persist root-keyed. Artifact-save steps emit `step`+`step_update` back-to-back. The delegate step projection does not include `artifact_evidence`; that bounded check is on `GET /frames/{fid}/delegations` and `delegation_child_event`. |
| `memory_proposed` | `frame_id`, `memories` (`[{memory_id, project_id, block, content, status:"pending", replaces?:{memory_id, content}}]`; `replaces` only on a proposed correction, R1-MEM-12) | H-51: a completed turn put these to the person. Sent once when the turn completes for the `project_facts` its completion listed (H-46), and again from the automatic capture's background thread once it saved or re-proposed something `pending` (never for `held` rows, which wait for a second session); nothing is sent when nothing was proposed. The workbench lists them under the answer with Keep and Dismiss, which call `POST /memory/{id}/confirm` / `dismiss` with each row's own `project_id` (`global` for a statement about the person). Not stored: a reload reads the same rows from `GET /memory/pending?project_id=&frame_id=`. The agent's own memory changes are `memory` steps (`step` / `step_update`, `output.memory`). |
| `background_exec_finished` | `frame_id`, `message_id`, `background_exec` (`exec_id`, `state`: `completed` / `failed` / `stopped`, `stopped_by` when it was stopped, `duration_ms`, `last_line`) | A background job the agent started with `host.exec_background` has ended. The same record is stored as an assistant message whose `background_exec` field `GET /frames/{fid}/messages` returns, so a reload shows the same note; the model is told at its next call. |
| `plan_ready` | `frame_id`, `plan_id`, `status`, `plan`, `artifact_id` | A plan-mode turn produced a structured plan. |
| `plan_not_captured` | `frame_id`, `request_id`, `reason` (`no_plan_steps`) | A plan-mode turn completed but its reply yielded no plan steps (neither a `json` plan block nor a numbered/bulleted list), so no plan row was stored and there is nothing to approve. Emitted before the turn's terminal `frame_update`; the turn result carries `plan_captured:false`. |
| `plan_progress` | `frame_id`, `plan_id`, `step_id`, `status`, `note` | A plan step ticked during auto-execution. |
| `await_permission` | `frame_id`, `decision_id`, `tool`, `kind`, `title`, `input`, `target`, `suggested_patterns`, `scopes`, `sub_agent`, optional `choices` | A tool call is blocked awaiting user approval (answer via `POST /api/v1/frames/{fid}/decision`). Emitted from `openai4s/permissions.py`. With `choices` (`[{id,label}]`, e.g. tool `web_search_fallback` when Doubao's quota is spent) the decision must send the chosen `id` as `pattern`, for every scope; an allow naming no offered id is recorded as a once-only denial. |
| `permission_resolved` | `frame_id`, `decision_id`, `allow`, `scope`, `state`, `message` (a live denial's typed reason, only when one was given), and after restart: `resolution_context`, `requires_continue`, `original_action_executed`, `continuation_expires_at`, `continuation_authorization` | The pending prompt was answered / timed out. An after-restart event explicitly says the old operation did not execute and whether the user must start a fresh continuation. Inside a running turn both approval events are kept in its resume buffer, so a reopened turn replays its cards in place and a reconnect receives a decision made while the tab was away; outside one they never open a buffer. |
| `frame_update` | `frame_id`, `status`, `request_id`, `code` + `output_committed?` (terminal turn events), `cancelled` (only on a turn's `cancelled` terminal: the stopped marker's `{request_id, execution_id, reason}`), `task_summary` (only with `status:"titled"`) | Turn/session lifecycle. Emitted statuses: `processing`, `completed`, `failed`, `cancelled`, `success` (a finished REPL cell; an interrupted or cancelled REPL cell ends `cancelled` instead), `updated` (rename/PATCH), and `titled` — the background auto-title thread's upgrade of the placeholder session title, which carries an extra `task_summary` field (the new title) that no other status has. Every turn event — `processing`, the single terminal form, and the turn's `text_reset`/`text_chunk` — also carries `execution_id`, and that is the field a client filters on. A request id cannot separate two turns: clients may reuse `X-Request-Id`, and the ordering that matters (`processing(A)`, `processing(B)`, `failed(A)` — A unwinding after B was promoted out of the queue) then looks like B's own terminal event. A terminal whose `execution_id` differs from the running turn's must not close it. When one side names no execution the pair falls back to `request_id`, and when neither names anything the event is treated as current: that is the pre-identity contract, and anything stricter strands every turn against an older daemon. The `processing` event carries `request_id` too, and it is the one a queued follow-up depends on: that turn's 202 resolved while an earlier turn still owned the screen, so `processing` — "your turn is running now" — is the first moment its id is current. Under an HTTP job it is the same string the 202 returned; a direct call (CLI, recovery replay) mints one rather than emitting an empty field. A terminal turn event also carries `request_id` — the same id the submit 202 returned — and, when the turn failed, a stable `code` (`max_turns` for turn-limit exhaustion; `no_progress` when the progress circuit tripped — the Engine forced `completion=None`, so the turn is `failed` rather than left at the `completed` default, and the streamed prose reads "Stopped repeating actions. The repetition context is recorded. Continue to ask the model to use existing results and choose a different approach, or edit the prompt."; `llm_request_burst`, `llm_rate_limited`, or `llm_upstream_overloaded` for controlled LLM capacity failures; `llm_stream_timeout` and `llm_stream_interrupted` when the upstream stopped sending or the stream broke, and `llm_deadline_exceeded` / `llm_response_too_large` when this daemon's own total-time or size limit cut the reply off; otherwise the projector's, defaulting to `turn_failed`). The four codes in that second group are the ones `agent/recovery.py` answers with a `[Stopped turn recovery]` note and the workbench offers an explicit Continue for; a continuation is a fresh, user-initiated turn, never a replay. These local codes never expose the provider's raw error code or message. `output_committed:true` is added only when the failure happened after bytes were streamed or a tool ran: `llm/models.py` calls it the retry veto, because a transparent retry there duplicates visible output or re-fires a side effect however retryable the status looks. It is never emitted as `false` — absent is "no claim", and a `false` would assert a safety the projector cannot know. The frontend treats `completed\|failed\|cancelled\|success\|done` as terminal. A gated turn sends exactly one terminal frame event, after `candidate_resolved`, and includes `review_status` plus `user_truth`; the durable stored frame status remains `done` for a completed turn. |
| `kernel_status` | `frame_id`, `status` ∈ `restarted\|stopped\|started\|env_changed\|packages_installed\|ended`, plus per-status extras (`generation`, `env`, `installed`, `ok`, `state`, `ended_reason`, `requires_kernel_recovery`) | Kernel lifecycle changes. A successful branch revert emits `ended` after invalidating both language slots. |
| `execution_state` | `frame_id`, `execution_id`, `owner:{kind,id}`, `status` (`queued\|running\|finalizing\|completed\|failed\|cancelled`), `queue_position`, `reason` | One exact ticket changed state. |
| `execution_queue` | authoritative snapshot fields from `GET /frames/{fid}/execution` | Queue/position projection; also sent immediately after `view_session`. |
| `steering_delivered` | `frame_id`, `execution_id`, `message_id` | G-48: a queued message marked "Insert at next step" joined the running turn; it follows that message's `user_message` (which carries `steering:true` and the same `execution_id`). The queued ticket then leaves the queue as `cancelled` (reason `delivered to the running turn`); a client must not show it as dropped. Kept in the resume buffer. |
| `model_fallback` | `frame_id`, `reason` (`refusal`, `empty` or `transport`), `from_model`, `to_profile_id`, `to_provider`, `to_model` | G-53: the turn's model declined a request, stopped empty, or could not be reached after its retries (with nothing streamed), and the turn continues once on the profile's `fallback_profile_id`. Preceded by a `text_chunk` that says so in the turn's language; that sentence is also stored as the turn's prose. At most one per turn; the fallback's own fallback is never followed. |
| `execution_owner` | `execution_id`, `owner`, previous identity, `reason` | Active writer changed. |
| `execution_cancel_result` | scoped cancellation result | Direct reply to a WS cancellation request. In team mode a cancellation aimed at a session the caller may not see answers `ok:false` with `reason:"session not found"` — the same sentence an unknown session gets, because which sessions exist is itself protected. |
| `session_status` | `frame_id`, `project_id`, `status` (a root `frame_update` status, `deleted`, `approval`, or `question`), `awaiting_approval` (only with `status:"approval"`), `awaiting_answer` (only with `status:"question"`) | Directory event for connections that sent `view_directory` naming this session's project (or `null`): a root session started, stopped, finished, was renamed or titled, or was deleted; or an approval request in it opened, was answered, cancelled or timed out (`awaiting_approval` says whether one is still waiting); or a question the agent put to the person was asked, answered, cancelled or timed out (`awaiting_answer` says the same of questions). Lets every sidebar follow sessions it is not viewing (before, a session stopped in one tab still showed as running in the others). Unsequenced: it is not a position in any session stream. Sub-agent frame updates are not forwarded. |
| `view_denied` | `frame_id`, `reason` | Team mode only: `view_session` named a session this login may not see (another member's, or one with no ownership row). Refused before subscription, so neither the replay buffer, pending `await_permission` prompts, nor the queue snapshot leak. The reason is always `"session not found"`. |
| `checkpoint_created` | `branch_id`, `checkpoint_id`, `reason` | An immutable checkpoint committed. |
| `branch_created` | `branch_id`, `from_checkpoint_id` | A checkpoint-backed branch committed. |
| `branch_deleted` | `branch_id`, `ok` | A branch was deleted (tombstoned); clients must refresh their branch list. |
| `branch_revert_conflict` | `branch_id`, `operation_id`, `target_checkpoint_id`, `reason` | Revert was recorded but not applied because the conflict check failed. |
| `branch_reverted` | `branch_id`, `operation_id`, `target_checkpoint_id`, `checkpoint_id`, `undo_checkpoint_id`, `ok`, `requires_kernel_recovery` | Revert committed append-only state; clients must refresh branch/recovery projections. Full previews/checkpoint records stay in the direct REST result and never enter WebSocket. |
| `branch_projection_restored` | `frame_id`, `branch_id`, `checkpoint_id` | The branch-scoped projection was rebuilt (for example after a Revert); clients holding a stale message/Notebook view must refetch it rather than patch. |
| `branch_activation_state` | `frame_id`, `root_frame_id`, `branch_id`, `checkpoint_id`, `status`/`state` | Activation of a branch runtime progressed. `status` and `state` carry the same value — a compatibility duplication kept because both spellings are already consumed. |
| `artifact_created` | **non-uniform — see below** | An artifact was produced, edited, renamed, uploaded, restored, or deleted. |
| `artifact_ref_problems` | `frame_id`, `problems[]` of `{ref, code, message}` (max 8) | One or more `@file` references in the user's message did not resolve. Emitted rather than raised: a user who referenced four files and mistyped one wants an answer about the other three plus a note, not a refusal. Codes: `not_found` (absent, or in another project — deliberately the same answer), `no_frozen_bytes`, `not_text` (a binary artifact, which used to be pasted in as replacement characters), `cross_session_not_allowed`, `materialise_failed`, `too_many_refs`. The previous behaviour was to drop an unresolvable reference silently, so the user asked about a file the model never received. |
| `attachment_problems` | `frame_id`, `problems[]` of `{name, reason, limit?, bytes?}` (max 8) | Pinned figures that exceeded this turn's image budget and were not sent. Reasons: `too_many` (more than 8 images), `too_large` (one image over 4 MiB after the pin markers are drawn), `budget_exhausted` (12 MiB total). None of these limits existed: every pinned figure was attached at full size, so eight pins on a large raster sent ~10 MiB and eighty sent ten times that. The model is told as well as the user — a system note names the missing figures and instructs it to say they were not received, rather than describe a picture it never got. |
| `pong` | — | Reply to JSON ping. |

### `artifact_created` payload non-uniformity (wart, load-bearing)

The gateway emits **four different shapes** under the same event type:

1. **Auto-capture** (a cell wrote a file) — the richest form:
   `{"type":"artifact_created","producing_cell_id","artifact":{"id",
   "artifact_id","version_id","filename","role","content_type","size_bytes",
   "project_id","root_frame_id","producing_cell_id"}}`.
   Note the duplicated `id`/`artifact_id`.
2. **Edit / rename / upload / version restore** — a *partial* `artifact`
   object: edit has `{id,filename,role,version_id,root_frame_id}`; rename has
   `{id,filename,role,root_frame_id}` (**no** `version_id`); upload has
   `{id,filename,content_type,root_frame_id}` (**no** `version_id`); a restore
   has `{id,artifact_id,filename,role,content_type,version_id,root_frame_id,
   restored_from_version_id}`, where `version_id` is the new version it made.
3. **Plan artifact** (`plan_*.json`) — a *flat* event with **no nested
   `artifact` key at all**: `{"type":"artifact_created","frame_id",
   "artifact_id","filename","role":"process"}`.
4. **Delete** — a bare refresh signal:
   `{"type":"artifact_created","root_frame_id"}` with **no artifact info
   whatsoever**. A Cell that removed one of the session's files from the
   folder sends the same signal.

Where the event names its file (auto-capture, edit, rename, version restore,
and the context-output spill) the nested `artifact` also carries `role`
(`deliverable` | `process` | `internal`) from `artifact_paths.artifact_role`,
the same value the list routes return, so a scratch script is folded live as
it is after a reload. Upload omits it: a person's own file is never a process
file.

The event can also be **absent entirely**: the edit/rename/upload/delete/
restore broadcasts only fire when the artifact has a `root_frame_id` (for
uploads, only when `frame_id` was supplied in the request) — an upload
without `frame_id` stores the file but emits no `artifact_created` at all.

Consumers must treat every field as optional. The frontend does exactly this
(`const art = m.artifact || {}; const aid = art.id || art.artifact_id;`):
when `version_id` is present it is used as an image-cache-bust key, otherwise
the event just triggers an artifact-list reload. **Do not** rely on
`artifact_created.artifact.id` being present or stable across emit sites.

## 4. JSON serializers (shared shapes)

Defined at module level in `gateway.py` so tests can import them. All
timestamps are ISO-8601 strings (or null).

- **Frame** (`_frame_json`): `{id, root_frame_id, parent_frame_id, project_id,
  name, task_summary, model, status, folder_id,
  conversation_type:"agent", message_count, input_tokens, output_tokens,
  created_at, updated_at}`, plus `model_profile_id` / `model_profile_revision`
  (the session's pin, or null) — on list rows as on single-frame answers;
  both queries select it. A `failed` frame whose last turn the daemon's
  restart ended (not an error) also carries `status_reason:
  "daemon_restart"`, until its next turn. List rows additionally get
  `running` and `kernel_alive`.
- **Project** (`_project_json`): `{project_id, id, name, description, context,
  folder_path, conversation_count, last_active_at, created_at, updated_at,
  is_example}` (`project_id`/`id` duplicated). `folder_path` is the project's
  linked folder on the computer that runs the daemon, or null.
- **Artifact** (`_artifact_json`): `{id, artifact_id, filename, content_type,
  size_bytes, version_id` (= latest version, the UI cache-bust key)`,
  checksum, project_id, root_frame_id, priority, created_at,
  is_user_upload, role}` (`id`/`artifact_id` duplicated). `role` is
  `deliverable`, `process` or `internal`.
- **Note** (`_note_json`): `{note_id, id, content, created_at, updated_at}`.
- **Annotation** (`_annotation_json`): `{id, annotation_id, root_frame_id,
  artifact_id, artifact_name, x, y` (0–1 fractions)`, number, body, status,
  version_id, kind, locator, created_at, updated_at}`. `status` is `open`,
  `reserved` (a turn holds the pin), `sent`, `resolved` or `dismissed`.
  `version_id` is the artifact version the pin was taken against (`null` on pins
  created before the binding existed, which fall back to the artifact's latest
  version). `kind` is `image`, `pdf` or `html`, and `locator` is the place in
  that kind of file: `{rel_x,rel_y}`, `{page,start,end,quote}` or
  `{selector,quote}`. It is null on a pin made while the Stage 9 workbench was
  off. A pin that came with an imported session has the kind `image` and
  neither a `locator` nor a `version_id`.

The duplicated-key pattern (`id` + a typed id) is deliberate frontend
compatibility; keep both when touching these serializers.

## 5. Known gaps and sharp edges (summary)

- `GET /api/v1/projects` pages by opaque `cursor` (`limit` 1–100) and, for one
  compatibility window, honours `offset`. An unparameterized request still
  returns the full list. Real bounded reads also exist for `from`/`limit` on
  messages, `limit` on frames, and the Timeline's `before_ordinal`/`after_ordinal`
  + `limit` windows (§2).
- `artifact_created` has four payload shapes; every field is optional (§3).
- Uploads are JSON/base64, not multipart, and are strict: exactly one content
  field, whitespace tolerated, anything else outside the base64 alphabet
  refused with `400` rather than decoded to other bytes or stored as text
  (§2).
- Missing resources are inconsistently signaled: some routes 404 with
  `{error}`, others return `{}` (frame/project GET), `{"ok":true}`
  (idempotent deletes), or a nulls-filled 200 (`/artifacts/{aid}/lineage`).
- Malformed JSON request bodies are rejected with `400 malformed_json`.
- Raw-bytes artifact routes return JSON bodies on 404.
- Stage 1 capture observations are durable and scope-filtered in the local
  Store. There is no standalone observation route, but the latest version's
  observations and path-free producer frame are projected by
  `/artifacts/{aid}/lineage` for the Provenance UI. Session packages, share
  snapshots, and Artifact ZIPs still do not carry a portable observation
  ledger; do not infer portable observation provenance from an Artifact version
  or a client-side metadata export alone.
- Skill and agent switches are durable, and the narrower one wins: a session's
  own switch over the project's, and that over the global one, which is the one
  `PUT /agents/{name}/enabled` sets.
- The token gate (§1) cannot be turned off and covers the loopback bind too,
  beside the CSRF Origin check. Kernel execution additionally uses
  environment scrubbing, permission/audit layers, and the configured OS
  sandbox; local `/compute/jobs` is still a privileged surface.
- The WS replay buffer covers only the **current in-flight turn**; a client
  connecting after a turn ends must reload state over REST (the frontend
  does).
- Structured `notebook_cell_*` events are live projections; reconnect safety
  still relies on the compatibility `text_chunk` stream and authoritative
  `/execution-log` reload rather than a durable per-Cell WS backlog.
- The recovery actions `restore` and `retry` run the verified recovery pipeline
  (§2), which puts a recovered kernel in place only when all of it can be
  proved: a namespace without a verified recipe still ends `partial`.
  `restart_fresh` starts an empty Python kernel, stops the R one and brings no
  variables back.
