# frontend/src/features/licensing

[中文说明](README_zh.md)

G-97: the data and words behind Settings -> Licensing (`components/customize/LicensingTab.tsx`): the intended use (non-commercial, commercial, or not said), the installed skills that declare a commercial-use restriction (`commercial_use: restricted` in SKILL.md) with a per-skill licence confirmation, and the third-party licences of what this build ships. `GET/PUT /licensing`; changing it is an admin's in team mode.

## Files

| File | Responsibility |
| --- | --- |
| [`copy.ts`](copy.ts) | `licT`: the page's zh/en strings. |
| [`licensing.test.ts`](licensing.test.ts) | Licensing is a tab every reader has; an unknown intent is dropped; the page offers the three intents and one confirmation per restricted skill with its note; the third-party table names each component, licence and source; a team member's controls are disabled; changes go out as `PUT /licensing`. |
| [`licensing.ts`](licensing.ts) | `sanitizeLicensing`, `readLicensing`, `setUseIntent`, `confirmSkill`. |
