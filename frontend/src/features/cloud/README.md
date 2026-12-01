# frontend/src/features/cloud

[中文说明](README_zh.md)

G-84: "Export to cloud storage" in an Artifact's menu (`islands/viewer.ts`). It exports the exact version the viewer shows to the S3-compatible bucket set up in Settings → Storage (`components/customize/CloudStorageSettings.tsx`), through `POST /object-storage/exports`, polls `GET /object-storage/exports/{id}` every half second, and shows the progress, then the object's `s3://` address and a presigned link (valid for seven days) to open or copy, in the shared modal. When cloud storage is not set up it says where to set it up.

## Files

| File | Responsibility |
| --- | --- |
| [`export.ts`](export.ts) | `exportToCloud` (start, poll, paint), `parseExport` (a link that is not http(s) is dropped), `paintExport` (plain DOM into the shared modal: a status line, a `<progress>` while running, the link and Copy when done), and `cloudT`, the strings in English and Chinese. |
| [`export.test.ts`](export.test.ts) | A job is read defensively and a non-http link refused; a running export draws a progress bar at every state and ends with the address and a `noopener` link; an unconfigured export points at Settings → Storage; the settings form sends a key only when one was typed. |
| [`cloud.css`](cloud.css) | The modal panel's line, progress bar and actions, on workbench tokens. |
