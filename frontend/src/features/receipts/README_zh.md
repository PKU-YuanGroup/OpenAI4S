# frontend/src/features/receipts

[English](README.md)

聊天发送（`send/admission.ts`）与 Notebook（`notebook/receipt.ts`）共用的提交回执工具。保持纯函数、不导入任何功能模块：`send/` 已经导入了 `notebook/kernel`，Notebook 若为这些函数再去导入 `send/`，就会形成循环依赖，所以两边都从这里导入。回执键是用平台 CSPRNG 生成的 128 位 id，在发出请求之前写入；每次提交一个独立的 localStorage 键，值只是生成时间。每次存储访问都有保护：隐私窗口或被屏蔽的站点数据下页面照常工作，只是什么也记不住。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`receipts.ts`](receipts.ts) | `mintClientRequestId`（32 位小写十六进制；没有 `crypto.getRandomValues` 时直接抛错，不退而求其次）与 `executionPosition`（0 表示运行中，n 表示排队位置，null 表示已不在队列），从 `send/admission.ts` 移到这里，原处重新导出；按键记录的时间戳 `rememberStamp` / `forgetStamp` / `outstandingStamps`（最早的在前，时间相同按 id 排序），以及 `stampWithinGrace` / `stampGraceLeft`：缺失、损坏或来自未来的时间戳不给宽限。 |
| [`receipts.test.ts`](receipts.test.ts) | id 为 32 位十六进制且互不相同；没有 CSPRNG 时拒绝生成；发送路径重新导出的是同一组函数；队列位置；时间戳排序、宽限及其边界情况；以及每次访问都被拒绝的存储。 |
