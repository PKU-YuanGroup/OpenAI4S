# frontend/src/features/attention

[中文说明](README_zh.md)

M-02 Dashboard "needs attention" stream. Cards come from `GET /api/v1/attention` (B-05). Navigation is built locally from the closed `target.surface` + `target.dock` set; server URL fields are ignored. Polling uses the existing 4-second window and only fetches while the dashboard page is visible. retry / approve / restore stay on the existing mutation routes — the card click opens the dock that already owns those checks.

## Files

| File | Responsibility |
| --- | --- |
| [`api.ts`](api.ts) | `GET /attention` page fetch; drops late responses when the page is hidden. Keeps only the cards `needsDecision` accepts. Waits for seen marks in flight first (H-88); puts decisions above the ended-session cards (`decisionsFirst`, H-89). |
| [`boot.ts`](boot.ts) | Mounts `#dash-attention`; its reads ride the dashboard's 4s poll (`onDashPoll` in `sessions/dashboard.ts`), so they start, stop and pause with it; a language switch reads the page again (card labels are built at read time). |
| [`boot.test.ts`](boot.test.ts) | A language switch, and only a switch, reads the attention page again; the reads ride the dashboard's poll. |
| [`cards.test.ts`](cards.test.ts) | Six-kind fixture → one card each; idle/completed → 0; mutation route names. Needs attention keeps decisions only; relative time follows the UI language. |
| [`copy.ts`](copy.ts) | M-02 overlay strings (does not rewrite generated i18n). |
| [`finished.h89.test.ts`](finished.h89.test.ts) | H-89: the `finished` kind (conversation dock, Open, low), its card in English and Chinese, and the board's order: decisions first, then the cards that report how a turn ended, newest first within each. |
| [`index.ts`](index.ts) | Public re-exports. |
| [`mutations.ts`](mutations.ts) | Maps approve/restore/retry hints onto existing POST routes. |
| [`navigate.test.ts`](navigate.test.ts) | Closed-set target → local session path + exact dock; URL fields ignored; an approval opens on its card, not the timeline. |
| [`navigate.ts`](navigate.ts) | `navigationFromTarget` / `applyNavigation` / `localSessionPath`. An approval (`security` dock) opens the session on its card in the conversation, not on the timeline pane. |
| [`parse.ts`](parse.ts) | Closed-set item parse and `cardsFromItems` mapping. `needsDecision`: approvals, recoveries, view-only sessions and remote jobs whose state is unknown; a running or queued session is not a decision. `agoFromMs` is the shared localized relative time. |
| [`poll.ts`](poll.ts) | `shouldFetchAttention`: read only while the dashboard is on screen and the page is visible. |
| [`seen.ts`](seen.ts) | H-88: `POST /frames/{id}/seen` for the session opened, the one left and, on page hide, the one open (`bootSeenMarks`, booted by `boot.ts`); best effort, a refused mark keeps the card. `seenSettled` lets the board's read wait for marks in flight. |
| [`state.ts`](state.ts) | Lane-local signals. Not promoted into `stores/`. |
| [`step.ts`](step.ts) | G-34: what a decision card is stuck on (`parseStep`, `stepLabel` from the item's `step` or its kind) and how long it has waited (`waitedFor`), joined as "Stuck at: … · waiting 9m" (`stuckLine`). R1-UIC-5: `parseStep` keeps the daemon's `asked_by_app` mark as `askedByApp` (through the page parse and the card parse alike), and `cardFromItem` puts it on a question's card model. |
| [`step.test.ts`](step.test.ts) | The stuck line in English and Chinese, the fallback without a step, none for progress cards, a malformed step refused, minutes/hours/days. |
| [`step.h87.test.ts`](step.h87.test.ts) | H-87: a waiting question's card says what it asks ("Stuck at: your answer: Reference genome · waiting 3m"), and still says it waits for an answer without a topic. |
| [`askedByApp.r1.test.ts`](askedByApp.r1.test.ts) | R1-UIC-5: the board's card for the app's own question carries an "OpenAI4S asks" / "由应用询问" badge through the same two parses `api.ts` makes; a model's question with the same header gets the same "Stuck at" line and no badge; only a boolean `true` on a question is the mark. |
| [`types.ts`](types.ts) | B-05 item/target types and closed `SOURCE_KINDS` / `SURFACES` / `DOCKS`. H-88/H-89: the `failed` and `finished` kinds, the `conversation` dock (opens the session, no pane) and `isUnreadEnding` (cards that report how a turn ended, which the header's waiting count leaves out). |
| [`unread.h88.test.ts`](unread.h88.test.ts) | H-88: an ended session's card says how its turn ended in English and Chinese, offers Open, stays on the board and opens the conversation with no pane; the seen mark is written for the session opened and the one left, lands before the board is read again, and a refused one breaks nothing. |
| [`interrupted.r3.test.ts`](interrupted.r3.test.ts) | R3-RUN-3: a `failed` card whose `state` is `interrupted` (a turn the server's restart ended) reads "Interrupted, not seen yet" / "已中断（未读）", stays an unread ending opened with Open, and a state with no line still falls back to the failure wording. |
