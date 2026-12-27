# frontend/src/features/csv

[English](README.md)

CSV/TSV 解析。`scientific_renderers.js` 一个字都不改。凡是要知道单元格在哪里结束的地方都由 `readCell` 回答，所以表格的行、首条记录和猜出的分隔符不会各读各的。

引号的读法与 Python 的 `csv` 一致，服务端预览 `.csv.gz` 用的就是它：只有在单元格开头，引号才开始引用；其他位置的引号是普通字符（`12" pipe`）。有两处不同：开头的引号前可以有空白；以引号开头、却没有规范闭合的单元格在本行结束，而 Python 会一直读下去，把下面的行藏起来。整份文本没有 LF 时，CR 就是行尾，Excel 的“CSV (Macintosh)”就是这样写的。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`csv.ts`](csv.ts) | `parseDelimited`、`delimiterFor`、`firstFilledRecord`、`parseTable` 和 `keyedRows`（以列名为键的行，另在 `columns` 里带着从左到右的列名，因为对象会把整数排在最前），以及 `tableShape`（行数、列名和开头若干行的单元格，供缩略图用；只有文件开头时也能读）。 |
| [`csv.test.ts`](csv.test.ts) | 引号内换行样本：各条路径读出同一张表；单元格里的引号是普通字符，对照 Python `csv` 给出的行，并固定两处不同的读法；只以 CR 结尾的行；只有前缀时，被截断的那一行（或那条 JSON 记录）不算，但游离的引号后面的行照算，而前缀末尾的长单元格不会被拆成许多行；声明为 CSV 的文件不再被当作 JSON 嗅探，方括号里的列名（包括 `[18F]FDG`）也不会被当成 JSON，除非括号里只有一个数字或 JSON 的关键字；未声明类型的表格，左上角为空、表头单元格内有换行或英寸符号时也能读出；引号只是英寸符号时，首条记录在本行结束；表头的分隔符由它的第一行决定；声明为 JSON 却解析不了的内容不算表格；JSON 对象里有几个列表时，依次取 `rows`、`data`、`candidates`、`items` 中的第一个作表格，同一个列表写了两次则取后一个；重复表头和表头之外的单元格各自保留一列，几千个重名的列也能立即命名；`tableShape` 与 `parseTable` 结果一致。 |
