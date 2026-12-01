# frontend/src/features/examples

[中文说明](README_zh.md)

G-29: example sessions from fields other than biology, and one starter prompt per field. The Example project's empty session lists the five examples that `GET /example/disciplines` reports (chemistry, clinical research, physics, social science, engineering), the researcher's own field first (`features/onboarding/profile.ts`, G-30), with an Open button for each that exists and one button that adds the missing ones. The examples run real code in new sessions on the daemon's computer; no model is called.

## Files

| File | Responsibility |
| --- | --- |
| [`copy.ts`](copy.ts) | `examplesT` (zh/en card copy) and `fieldStarters()`, one starter prompt per field with the fields and data it suits; the empty session shows them behind the four general starters until a profile moves one forward. |
| [`disciplines.test.ts`](disciplines.test.ts) | Well-formed rows only; ordering by the researcher's field; the card lists the examples in that order, opens a seeded one in the Example project, posts `{confirm, lang, order}` for the missing ones and follows the run; the button hides once all exist; an unreadable list shows nothing. Per-field starters cover six fields, the researcher's comes first, and they are worded in Chinese in a Chinese UI. |
| [`disciplines.ts`](disciplines.ts) | `sanitizeDisciplines`, `orderedExamples`, `readDisciplines` / `requestDisciplines` (`GET` / `POST /example/disciplines`), and `mountDisciplineCard`, the card mounted by `messages/list.ts` in the Example project's empty session. |
| [`examples.css`](examples.css) | The card's layout; items wrap at phone width. |
