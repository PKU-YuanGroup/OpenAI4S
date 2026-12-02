# frontend/src/features/examples

[English](README.md)

G-29：生物学以外学科的示例会话，以及每个学科一条起始提示。示例项目的空会话列出 `GET /example/disciplines` 报告的五个示例（化学、临床研究、物理、社会科学、工程），研究者自己的学科排在最前（`features/onboarding/profile.ts`，G-30）；已存在的示例各有一个「打开」按钮，另有一个按钮添加尚未存在的示例。示例在守护进程所在的电脑上、在新会话里运行真实代码，不调用模型。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`copy.ts`](copy.ts) | `examplesT`（卡片的中英文文案）和 `fieldStarters()`：每个学科一条起始提示，并标明适合的学科和数据；在研究者填写回答之前，空会话把它们排在四条通用起始提示之后。 |
| [`disciplines.test.ts`](disciplines.test.ts) | 只保留格式正确的行；按研究者的学科排序；卡片按该顺序列出示例，在示例项目里打开已添加的示例，为缺少的示例发送 `{confirm, lang, order}` 并跟踪运行；全部存在后按钮隐藏；列表读不到时什么都不显示。各学科起始提示覆盖六个学科，研究者的学科排在最前，中文界面下用中文表述。 |
| [`disciplines.ts`](disciplines.ts) | `sanitizeDisciplines`、`orderedExamples`、`readDisciplines` / `requestDisciplines`（`GET` / `POST /example/disciplines`），以及 `mountDisciplineCard`：由 `messages/list.ts` 挂在示例项目空会话里的卡片。 |
| [`examples.css`](examples.css) | 卡片布局；手机宽度下条目会换行。 |
