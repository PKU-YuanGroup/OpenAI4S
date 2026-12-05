# frontend/src/features/licensing

[中文说明](README_zh.md)

G-97: the data and words behind Settings -> Licensing (`components/customize/LicensingTab.tsx`): the intended use (non-commercial, commercial, or not said), the installed skills that declare a commercial-use restriction (`commercial_use: restricted`, `no` or `non-commercial` in SKILL.md) with one licence confirmation per document (the skill's name and the SHA-256 `digest` of its SKILL.md), and the third-party licences of what this build ships. `GET/PUT /licensing`; changing it is an admin's in team mode.

## Files

| File | Responsibility |
| --- | --- |
| [`copy.ts`](copy.ts) | `licT`: the page's zh/en strings. |
| [`licensing.test.ts`](licensing.test.ts) | Licensing is a tab every reader has; an unknown intent is dropped; a restricted row with no `digest` is dropped, as it cannot be confirmed; two skills of one name are two rows, each with its own note, and ticking one sends a `PUT /licensing` that carries its digest; the page offers the three intents and one confirmation per restricted document with its note; the third-party table names each component, licence and source; a team member's controls are disabled; changes go out as `PUT /licensing`, a confirmation with its digest. |
| [`licensing.ts`](licensing.ts) | `sanitizeLicensing`, `readLicensing`, `setUseIntent`, `confirmSkill`. |
