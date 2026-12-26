# frontend/src/features

[English](README.md)

按车道划分的功能模块。每个 F 系列工作项只在自己的子目录里加文件，不改其他车道的文件。
按车道划分的领域模块。F-08 加入纯函数内核；后续工作项在旁边加 `components/<area>/` 和 `islands/`，对 `stores/`（F-05）只 import、不改本体。

## 子目录

| 目录 | 职责 |
| --- | --- |
| [`csv/`](csv/) | CSV/TSV 解析：`parseDelimited`、`delimiterFor` 与 `parseTable` 共用同一个单元格读取函数。 |
| [`credentials/`](credentials/) | G-94 设置 → 凭据：所有已保存凭据的统一列表及其管理位置；本页自己的条目只写不读。 |
| [`customize/`](customize/) | F-19 Customize 的 tab 状态机、定时器租约、API 客户端、vendor 辅助函数。 |
| [`licensing/`](licensing/) | G-97 设置 → 许可：用途、有商用限制的技能及许可确认、第三方许可。 |
| [`md/`](md/) | renderMd / mdInline / esc 全链，以及统一的 mdHighlight 扫描器。 |
| [`messages/`](messages/) | F-10 消息流：分帧历史、Markdown 双节点、StreamingPre、rAF 滚动。 |
| [`scrub/`](scrub/) | publicText 凭证涂抹。 |
| [`sessions/`](sessions/) | F-13 仪表盘 / 项目 / 会话、分页、分享/导入导出、hint + 断连横幅。 |
| [`stream/`](stream/) | appendLiveOutput 的 1MB 截断。 |
| [`theme/`](theme/) | 浅色/深色/跟随系统。运行时的唯一真值源是 `data-theme`。 |
| [`icons/`](icons/) | sessions 与 chrome 图标辅助函数共用的唯一线性图标表，以及覆盖所有已绘制图标名的测试。 |
| [`chrome/`](chrome/) | F-20：团队面、模态焦点陷阱、⌘K palette、上传/笔记/麦克风、布局、列宽拖拽。 |
| [`ws/`](ws/) | WebSocket 游标协议、handler 注册表、`connectWS`。 |
| [`artifacts/`](artifacts/) | F-17 Files + 版本缓存 + 科学渲染器胶水（M-03）。 |
| [`notebook/`](notebook/) | Notebook 面板：cell 合并/live 协议、按 producing_cell_id 键控的 CellList、kernel chips/REPL。 |
| [`cloud/`](cloud/) | G-84：从产物菜单「导出到云存储」——把确切版本上传到 设置 → 存储 中设置的 S3 兼容存储桶，显示进度和预签名的结果链接。 |
| [`compute/`](compute/) | G-72：「计算」停靠面板，即内核监视器——每个运行中内核的内存与 CPU（趋势线）、状态、空闲时长、运行过的单元数、最近的单元、「内存持续增长」徽标，以及按会话停止。 |
| [`lab/`](lab/) | 与 Notebook 并列的实验室面板：OpenMHS 模拟实验室（设备与接入方式、实时回执、结果图表、证据校验、操作员急停/复位）。 |
| [`usage/`](usage/) | G-128 设置 → 用量：调用者的模型调用按天、会话和模型汇总，新输入、缓存输入和输出分开。 |
| [`timeline/`](timeline/) | F-15 Action Timeline：sanitize* / merge、虚拟化 ledger 孤岛、工作台 WS。 |
| [`autocomplete/`](autocomplete/) | F-12 作曲框（`@/#/`）与编辑器自动补全。关键词表来自 F-08 `editorKeywords`。 |
| [`send/`](send/) | F-11 发送全链、turn ticket、步骤/计划/权限/候选卡片、admission 追踪器。 |
| [`receipts/`](receipts/) | 发送路径与 Notebook 共用的提交回执工具（CSPRNG id、按键记录的 localStorage 时间戳、队列位置）；纯函数，两边因此不必互相导入。 |
| [`attention/`](attention/) | M-02 仪表盘「需要处理」卡片：B-05 `GET /attention`、闭集本地导航、可见页 4 秒轮询。 |
| [`examples/`](examples/) | G-29 其他学科的示例会话（示例项目里的卡片），以及每个学科一条起始提示。 |
| [`execution/`](execution/) | F-16 executed-code 视图、变量检查器、Provenance tab、fork 409 呈现。 |
| [`onboarding/`](onboarding/) | M-01 首次运行向导：四步状态机、skip/清单、能力 badge。 |
| [`table/`](table/) | M-04 表格结构 / 分布 / 导出。B-07 `/table/profile` + `/table/export.csv`；approximate 明示；flag=0 回退 sheet。 |
| [`judgment/`](judgment/) | 实验性语义判断层的功能本地文案与 `search_skills` 推荐 chip。 |
| [`automode/`](automode/) | 会话选项菜单里只读的 Auto Mode 状态区块及其审计视图：只读 `GET /auto-mode` 与 `GET /auto-audits`，由规范事件提示触发刷新。 |
