# Property tests

[中文说明](README_zh.md)

Vitest property tests for the workbench, written with fast-check. Each one states a rule over generated inputs and names the fix commits it generalises, so a bug that was fixed once for one input stays fixed for the whole class. They run with the rest of the suite: `npm test --prefix frontend`.

| File | What it holds |
| --- | --- |
| [`fc.ts`](fc.ts) | fast-check configured once for this directory: a fixed seed and 100 runs, so the gate gives the same verdict on every run. `OPENAI4S_FC_RUNS` and `OPENAI4S_FC_SEED` (a number, or `random`) widen the search; more runs get more time in proportion. |
| [`fc.test.ts`](fc.test.ts) | Checks that profile: two runs draw the same examples, and the seed and run count are the gate's. Also checks that every `fc.assert` in the workbench's tests is awaited: the failure of a dropped one shows beside no test. |
| [`ws.prop.test.ts`](ws.prop.test.ts) | The socket sequence gate applies each position once, in order. |
| [`plan.prop.test.ts`](plan.prop.test.ts) | Plan completion, point clipping, and the level badge's wording. |
| [`cellOutput.prop.test.ts`](cellOutput.prop.test.ts) | Cell output line count and terminal digest for any chunking. |
| [`steps.prop.test.ts`](steps.prop.test.ts) | Counted step titles in Chinese; restart and refusal wording. |
| [`cardState.prop.test.ts`](cardState.prop.test.ts) | A live Cell card settles once, by its own cell's first end. |
| [`sessions.prop.test.ts`](sessions.prop.test.ts) | Tab title, state word, # picker, Markdown export fencing. |
| [`tokenChip.prop.test.ts`](tokenChip.prop.test.ts) | The token chip adds up from the session's own timeline. |
| [`attention.prop.test.ts`](attention.prop.test.ts) | Home board: decisions once, above ended turns. |
| [`autocomplete.prop.test.ts`](autocomplete.prop.test.ts) | / and @ pickers, message pins, trigger at the caret. |
| [`timeline.prop.test.ts`](timeline.prop.test.ts) | Remote-task paging and revert-preview carry. |
| [`turnStatus.prop.test.ts`](turnStatus.prop.test.ts) | The running turn's status row follows its latest event. |
| [`messages.prop.test.ts`](messages.prop.test.ts) | Step groups fold and add up; a failure's one way out. |
| [`permission.prop.test.ts`](permission.prop.test.ts) | Approval card default scope and suggested rule. |
| [`md.prop.test.ts`](md.prop.test.ts) | Markdown renderer: inline TeX vs prose dollars, intraword underscores, nesting bound, task lists, footnotes, link targets and the base path, and the renderer's placeholder characters typed by hand. |
| [`artifacts.prop.test.ts`](artifacts.prop.test.ts) | Artifact viewers and the dock: text decoding, table cells, column order and sorting, Files order and counts, version deep links, tab labels and order, igv popups, structures, relative pictures. |
| [`csv.prop.test.ts`](csv.prop.test.ts) | Delimited and JSON tables read back cell for cell; the Files tile shape agrees; a repeated name takes the first suffix that is free; the first record is the header and nothing of the rows below; behind a first name with a line break stands the delimiter; a quote inside a cell is text and a stray opening quote hides no row; a prefix of a delimited or a JSON table gives its whole rows and no more; the columns of a JSON table stand as its records write them; the share page's own reader draws the same rows. |
| [`scrub.prop.test.ts`](scrub.prop.test.ts) | Provider key shapes are hidden; model ids are shown as written. |
| [`genome.prop.test.ts`](genome.prop.test.ts) | BED stays BED; tracks show each file's own coordinates. |
| [`shell.prop.test.ts`](shell.prop.test.ts) | Base path, API request paths, search-link schemes, page language. |
| [`notebook.prop.test.ts`](notebook.prop.test.ts) | A cell groups as a retry only when its code is similar. |
| [`customize.prop.test.ts`](customize.prop.test.ts) | Permission rules: pattern as sent, grouping and group headings. |
| [`onboarding.prop.test.ts`](onboarding.prop.test.ts) | First-run ticks only for decided steps; tested models are never called untested. |
| [`dismiss.prop.test.ts`](dismiss.prop.test.ts) | A dialog closes from its backdrop only for a press and click there. |
| [`filesPanel.prop.test.ts`](filesPanel.prop.test.ts) | Files panel counts and lists only what the open listing matches. |
| [`editor.prop.test.ts`](editor.prop.test.ts) | The editor keeps a BOM out of the draft, bounds reads, keeps no dead draft, and leaves one open when the session was busy. |
| [`reads.prop.test.ts`](reads.prop.test.ts) | Artifact reads are honest prefixes, keep their status, sniff binary by content. |
| [`notebookKernel.prop.test.ts`](notebookKernel.prop.test.ts) | Kernel descriptions agree; Cell receipts; per-session kernel reads; sandbox writes. |
| [`notebookCells.prop.test.ts`](notebookCells.prop.test.ts) | A cell shows each file it touched once. |
| [`team.prop.test.ts`](team.prop.test.ts) | Team login returns to its page; audit times read as instants. |
| [`i18nLabels.prop.test.ts`](i18nLabels.prop.test.ts) | Untranslated labels keep readable text; Copy buttons are labelled in words. |
| [`executionErrors.prop.test.ts`](executionErrors.prop.test.ts) | A refused branch, fork, recovery or folder action is said by its code in the UI language. |
| [`messagesHistory.prop.test.ts`](messagesHistory.prop.test.ts) | A reopened conversation: each Cell once, items in time order, the typed words. |
| [`messagesReplay.prop.test.ts`](messagesReplay.prop.test.ts) | A reopened running session draws each step once, however much is replayed. |
| [`messagesFold.prop.test.ts`](messagesFold.prop.test.ts) | A long file list keeps its first and pinned entries and folds the rest. |
| [`sendDelegation.prop.test.ts`](sendDelegation.prop.test.ts) | Sub-agents of one kind are named by their tasks on cards and steps. |
| [`sendPlanTurn.prop.test.ts`](sendPlanTurn.prop.test.ts) | Plan approval appears at the plan turn's own end, only after it finished. |
| [`sendQuestionCard.prop.test.ts`](sendQuestionCard.prop.test.ts) | A question card sends one answer at a time. |
| [`sessionsShare.prop.test.ts`](sessionsShare.prop.test.ts) | A share link's expiry reads as its instant; counts show only when sent. |
| [`timelineEvidence.prop.test.ts`](timelineEvidence.prop.test.ts) | Provenance claims only what it recorded: checksum, package count, tool time. |
| [`mdAttr.prop.test.ts`](mdAttr.prop.test.ts) | A link target or alt text written with a code span, a formula or a footnote stays text: every tag is well formed. |
| [`scrubJoined.prop.test.ts`](scrubJoined.prop.test.ts) | A key joined to a name by an underscore is hidden; a word that only ends in a key prefix is shown. |
