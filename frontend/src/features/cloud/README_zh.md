# frontend/src/features/cloud

[English](README.md)

G-84：产物菜单（`islands/viewer.ts`）里的「导出到云存储」。它把查看器当前显示的确切版本导出到 设置 → 存储 中设置的 S3 兼容存储桶（`components/customize/CloudStorageSettings.tsx`）：调用 `POST /object-storage/exports`，每半秒查询一次 `GET /object-storage/exports/{id}`，在共用的弹窗里先显示进度，完成后显示对象的 `s3://` 地址和一个预签名链接（7 天内有效），可以打开或复制。还没有设置云存储时，告诉用户去哪里设置。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`export.ts`](export.ts) | `exportToCloud`（开始、轮询、绘制）、`parseExport`（不是 http(s) 的链接会被丢弃）、`paintExport`（用普通 DOM 画进共用弹窗：一行状态、运行中显示 `<progress>`、完成后显示链接和「复制」），以及中英文文案 `cloudT`。 |
| [`export.test.ts`](export.test.ts) | 按缺省处理读取任务，拒绝非 http 链接；导出运行时每个状态都画出进度条，结束时显示地址和带 `noopener` 的链接；未设置时指向 设置 → 存储；设置表单只在输入了密钥时才发送密钥。 |
| [`cloud.css`](cloud.css) | 弹窗面板里的状态行、进度条和按钮，基于工作台变量。 |
