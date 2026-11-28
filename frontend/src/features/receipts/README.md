# frontend/src/features/receipts

[中文说明](README_zh.md)

Submission-receipt helpers shared by the chat send path (`send/admission.ts`) and the Notebook (`notebook/receipt.ts`). Pure and free of feature imports, because `send/` already imports `notebook/kernel` and the Notebook importing `send/` for these would close a cycle. A receipt key is a 128-bit id minted from the platform CSPRNG and stored before dispatch, one independent localStorage key per submission holding only its mint time; every storage access is guarded, so a private window or blocked site data leaves the page working with nothing remembered.

## Files

| File | Responsibility |
| --- | --- |
| [`receipts.ts`](receipts.ts) | `mintClientRequestId` (32 lowercase hex, throws rather than fall back without `crypto.getRandomValues`) and `executionPosition` (0 running, n queued, null gone), moved here from `send/admission.ts`, which re-exports them; per-key stamps `rememberStamp` / `forgetStamp` / `outstandingStamps` (oldest first, ties on the id) and `stampWithinGrace` / `stampGraceLeft`, where a missing, corrupt or future stamp confers no lease. |
| [`receipts.test.ts`](receipts.test.ts) | Ids are 32-hex and distinct, minting refuses without a CSPRNG, the send path re-exports the same functions, snapshot positions, stamp ordering, grace and its edge cases, and storage that refuses every access. |
