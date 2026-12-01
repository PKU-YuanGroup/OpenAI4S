# frontend/src/features/credentials

[中文说明](README_zh.md)

G-94: the data and words behind Settings -> Credentials (`components/customize/CredentialsTab.tsx`). `GET /credentials` lists every credential the installation holds -- what it is for, whether it is set and from where, and the Settings tab that manages it -- and never a value. The page saves only its own entries (a GitHub token, scholarly API keys, literature access, custom entries) through the same SecretBroker as every other page.

## Files

| File | Responsibility |
| --- | --- |
| [`copy.ts`](copy.ts) | `credT`: the page's zh/en strings, including the one-line link other Settings pages show. |
| [`credentials.test.ts`](credentials.test.ts) | Rows are sanitized and grouped in a fixed order; Credentials is an operator's tab; a credential managed elsewhere opens its tab, one saved here has a write-only password field that never starts filled, Remove only when set, and the host it is sent to; writes go out as PUT / DELETE / POST and only the list comes back; the link on other pages is hidden from a team member. |
| [`credentials.ts`](credentials.ts) | `sanitizeCredentials`, `groupCredentials` and the four requests (`readCredentials`, `saveCredential`, `removeCredential`, `addCustomCredential`). G-95: `PROXY_ID`, the only row whose `display` (the library proxy prefix) is kept. |
| [`literature.test.ts`](literature.test.ts) | G-95: the Elsevier and Wiley keys and the library proxy prefix sit under Literature access; the keys stay write-only (a `display` the server should not send is dropped), and the proxy prefix is shown and edited as a URL with the note that OpenAI4S cannot sign in to the library. |
