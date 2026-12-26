# frontend/src/features

[中文说明](README_zh.md)

Lane-owned feature modules. Each F-series item adds its own subdirectory and does not edit another lane's files.
Per-lane domain modules. F-08 adds the pure-function kernels; later items add `components/<area>/` and `islands/` beside this tree, and only import `stores/` (F-05) rather than editing it.

## Subdirectories

| Directory | Responsibility |
| --- | --- |
| [`csv/`](csv/) | CSV/TSV parser: one cell reader behind `parseDelimited`, `delimiterFor` and `parseTable`. |
| [`credentials/`](credentials/) | G-94 Settings -> Credentials: one list of every stored credential and where it is managed; the page's own entries are saved write-only. |
| [`customize/`](customize/) | F-19 Customize tab state machine, timer lease, API client, vendor helpers. |
| [`licensing/`](licensing/) | G-97 Settings -> Licensing: intended use, commercial-use-restricted skills with a licence confirmation, third-party licences. |
| [`md/`](md/) | renderMd / mdInline / esc chain and the unified mdHighlight scanner. |
| [`messages/`](messages/) | F-10 message stream: framed history, dual-node markdown, StreamingPre, rAF scroll. |
| [`scrub/`](scrub/) | publicText credential redaction. |
| [`sessions/`](sessions/) | F-13 dashboard / projects / sessions, paging, share/import-export, hint + disconnect banner. |
| [`stream/`](stream/) | appendLiveOutput 1MB cap. |
| [`theme/`](theme/) | Light/dark/system preference. `data-theme` is the only runtime source of truth. |
| [`icons/`](icons/) | The one line-icon table the sessions and chrome icon helpers draw from, plus a coverage test over every painted name. |
| [`chrome/`](chrome/) | F-20: team mode, modal focus trap, ⌘K palette, upload/notes/mic, layout, column resizers. |
| [`ws/`](ws/) | WebSocket cursor protocol, handler registry, `connectWS`. |
| [`artifacts/`](artifacts/) | F-17 Files + version cache + scientific renderer glue (M-03). |
| [`notebook/`](notebook/) | Notebook dock: cell merge/live protocol, CellList keyed by producing_cell_id, kernel chips/REPL. |
| [`cloud/`](cloud/) | G-84: "Export to cloud storage" from an Artifact's menu -- the exact version to the S3-compatible bucket set up in Settings → Storage, with progress and a presigned result link. |
| [`compute/`](compute/) | G-72: the Compute dock pane, a kernel monitor -- every live kernel's memory and CPU (sparklines), state, idle time, Cells run, last Cell, a Growing badge, and Stop per session. |
| [`lab/`](lab/) | Lab dock beside the Notebook: the OpenMHS simulated lab (devices and their access paths, live receipts, results charts, evidence verification, operator e-stop/reset). |
| [`usage/`](usage/) | G-128 Settings -> Usage: the caller's model calls by day, session and model, with new input, cached input and output apart. |
| [`timeline/`](timeline/) | F-15 Action Timeline: sanitize* / merge, virtualized ledger island, workbench WS. |
| [`autocomplete/`](autocomplete/) | F-12 composer (`@/#/`) and editor autocomplete. Keywords from F-08 `editorKeywords`. |
| [`send/`](send/) | F-11 send chain, turn tickets, step/plan/permission/candidate cards, admission tracker. |
| [`receipts/`](receipts/) | Submission-receipt helpers the send path and the Notebook share (CSPRNG ids, per-key localStorage stamps, snapshot positions); pure, so neither imports the other. |
| [`attention/`](attention/) | M-02 Dashboard attention cards: B-05 `GET /attention`, closed-set local navigation, 4s visible-page poll. |
| [`examples/`](examples/) | G-29 example sessions from other fields (the Example project's card) and one starter prompt per field. |
| [`execution/`](execution/) | F-16 executed-code view, variable inspector, Provenance tab, fork 409 presentation. |
| [`onboarding/`](onboarding/) | M-01 first-run wizard: four-step machine, skip/checklist, capability badges. |
| [`table/`](table/) | M-04 table Schema / Distribution / Export. B-07 `/table/profile` + `/table/export.csv`; approximate is explicit; flag=0 falls back to the sheet. |
| [`judgment/`](judgment/) | Experimental semantic-judgment copy and `search_skills` recommendation chips. |
| [`automode/`](automode/) | Read-only Auto Mode status block in the session options menu and its Audit view: `GET /auto-mode` and `GET /auto-audits` only, refreshed by canonical event hints. |
