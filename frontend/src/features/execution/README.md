# frontend/src/features/execution

[中文说明](README_zh.md)

F-16 execution view. Executed-code history, the variable inspector, the artifact Provenance tab, and 409 presentation for fork-without-checkpoint. Sanitize of recovery/branch payloads stays in F-15 `features/timeline/sanitize.ts`; this lane wires the REST mutations and surfaces a missing cursor checkpoint as HTTP 409 without retry or rewrite.

F-14 already gates `toggleExecutedCode` / `buildExecutedCodeView` through `isReady`. F-17 Viewer calls `window.renderProvenanceInto` when `provMode` is set. This lane assigns those names and composes F-14 `renderNotebook` with the inspector.

Does not edit `stores/` or `compat/window-exports.ts` above the lane-additions marker.

## Files

| File | Responsibility |
| --- | --- |
| [`types.ts`](types.ts) | Executed-code / lineage / env snapshot records. |
| [`api.ts`](api.ts) | Same-origin fetch that keeps HTTP status on `ApiError` (409 vs other). |
| [`conflict.ts`](conflict.ts) | Fork 409 presentation: no retry, server sentence intact. |
| [`lineage.ts`](lineage.ts) | Provenance chain transforms (cell / captures / env honesty). `envPackageCount` is null when the record's list was never read (`packages_unavailable` with no packages). |
| [`exec.ts`](exec.ts) | `execSourcesState` / `toggleExecutedCode` / `buildExecutedCodeView` (app.js:10148-10229). Each cell is followed by the files it wrote (`wrote.ts`, H-39). |
| [`wrote.ts`](wrote.ts) | H-39: under each cell of the execution log, "Wrote: a.csv, b.png" (`.nb-exec-wrote`) from the record's `files_written` and `figures`. A file the capture bound to an artifact version (`output_artifacts`, through `notebookArtifactState`) is a button that opens that exact version in the dock; one with no binding is plain text titled "not saved as an artifact". Separators and words in the UI language (`copy.ts` `wrote*`). R1-UIB-13: past the first 12 names (never one an answer cited) the rest fold behind "+N more", which lists them in place. |
| [`wrote.h39.test.ts`](wrote.h39.test.ts) | H-39: a cell's written files and figures are listed once each under it and a cell that wrote nothing has no row; a saved file opens its bound artifact version; an unsaved one is not a link and says so; the row reads in Chinese with 、. |
| [`wrote.r1.test.ts`](wrote.r1.test.ts) | R1-UIB-13: a cell that wrote 1,000 files shows 12 and the cited one in its Wrote row, then all of them on request, the unsaved wording unchanged; the provenance view's "wrote" row shows 12 pills and "+988 more", then all of them. |
| [`branch.ts`](branch.ts) | Fork / recovery REST with 409 presentation. What a branch switch left the kernel with (`kernelOutcome`: which variables did not come back) and "Restart kernel and restore" (`restoreBranchKernel`, which reads a partial restore answered with 409 as an outcome). The recovery card's and branch panel's words: `recoveryActionWords` (what an action does, or why it cannot run, never the server's raw reason) and `checkpointLabel` (when and why a checkpoint was taken) (M-64). `forkFromMessage` (VIEW-2, owner decision 35): where the session can switch branches, one click asks the switch's own confirm, then creates the branch (named with the question's first 20 characters, `questionBranchName`), switches to it through the window's `activateSessionBranch`, and puts the question back in the composer; a cancel creates nothing. That fork sends `before_source`, so the branch ends just before the question instead of already holding it (VIEW-2b); `checkpointLabel` calls that boundary "Just before a question". |
| [`inspector.ts`](inspector.ts) | Variable inspector (app.js:10265-10332). Labels through the Notebook's `nbLabelT` (变量查看器 in Chinese). A list the reader loaded is read again when a run ends (`refreshLoadedInspector`, M-77). |
| [`provenance.ts`](provenance.ts) | Provenance tab (app.js:10631-10833). An unread package list shows "Packages unknown" ("n/a" for a non-Python kernel) and no "No packages to report."; the reason stays as the warn note. A file the download tool saved (lineage `download`, SCI-10) shows "Saved by the download tool, not by code" with its source URL (a link only for http/https), download time, size, SHA-256 and how it was approved, in Code and Review, instead of "No producing code" and "produced by a non-Cell action". G-56: the Messages tab says the platform's own progress lines in the UI language through `messages/progress.ts` `resayProgress`, as the conversation does (decision 30), and names the roles in the UI language (`copy.ts` `roleUser` / `roleAssistant` / `roleSystem`); the stored rows are unchanged. H-96: the Execution Log of an artifact opened from the library or another session reads that artifact's source session (its root frame) through `GET /frames/{fid}/execution-log` and shows it read-only, with the notebook download and "Open in the original session"; nothing opens, subscribes to or marks that session seen, and a session the reader may not see (team mode 404) is said to be unavailable. R1-UIB-13: a row of file pills (`provRow`) shows its first 12, then "+N more", which lists the rest in place. R1-UIB-14: the Execution Log tab puts H-39's "Wrote" row under each cell (`execLogCell`), for the open session and for another session's log. |
| [`provenance.css`](provenance.css) | H-96: the read-only source-session note and its "Open in the original session" button. R1-UIB-13: the "+N more" pill. |
| [`provenance.h96.test.ts`](provenance.h96.test.ts) | H-96: another session's log is read (one GET, nothing marked seen) and shown read-only without touching the open session's Notebook; the button opens that session; a 404 says unavailable. |
| [`provenance.r1.test.ts`](provenance.r1.test.ts) | R1-UIB-14: the Execution Log tab lists the files each cell wrote, in the open session and in another session's log; a cell that wrote nothing has no row. |
| [`provenance-messages.test.ts`](provenance-messages.test.ts) | G-56: Provenance → Messages says a stored progress line in the UI language (Chinese in an English UI and the reverse), leaves the user's and the model's words as written, and labels the roles in the UI language. |
| [`boot.ts`](boot.ts) | Window names + notebook/viewer composition. |
| [`index.ts`](index.ts) | Public re-exports. |
| [`lineage.test.ts`](lineage.test.ts) | Provenance chain data transforms; the Environment panel rendered for a legacy 0.2.x snapshot, a really empty Python list and an R kernel. |
| [`conflict.test.ts`](conflict.test.ts) | 409 presentation; `forkOnce` is single-shot; the branch-error banner is published as a new object; the kernel outcome after a branch switch or a restore; a fork from a question asks first, creates, switches and prefills, and a cancel creates nothing (VIEW-2). |
| [`exec.test.ts`](exec.test.ts) | Notebook dock chrome: opening executed code removes the variable inspector; the snapshot is re-read on every open and after a finished cell. |
| [`inspector.test.ts`](inspector.test.ts) | Variable inspector refresh publishes loading and results as new state objects. |

- [`copy.ts`](copy.ts): Bilingual provenance read-state and evidence copy; the branch switch confirmation, outcome and restore words (`branchT`); the execution log's "Wrote:" row (`wrote`, `wroteOpen`, `wroteNotSaved`, H-39).
- [`validation.ts`](validation.ts): Strict network lineage/environment validation, with historical nullable fields preserved.
- [`provenance.test.ts`](provenance.test.ts): Read retries, out-of-order results, artifact owner and exact Cell navigation; a downloaded file's URL, size, digest and approval (SCI-10).
