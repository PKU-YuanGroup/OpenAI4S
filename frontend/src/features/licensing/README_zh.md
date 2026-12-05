# frontend/src/features/licensing

[English](README.md)

G-97：设置 → 许可（`components/customize/LicensingTab.tsx`）背后的数据与文案：用途（非商用、商用或未说明），已安装技能中声明了商用限制的（SKILL.md 中的 `commercial_use: restricted`、`no` 或 `non-commercial`）及每份文档一个的许可确认（技能名加上它 SKILL.md 的 SHA-256 `digest`），以及这个版本随附内容的第三方许可。`GET/PUT /licensing`；团队模式下只有管理员可以修改。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`copy.ts`](copy.ts) | `licT`：页面的中英文文案。 |
| [`licensing.test.ts`](licensing.test.ts) | 「许可」是每个读者都有的标签页；未知的用途会被丢弃；没有 `digest` 的受限行无法确认，会被丢弃；同名的两个技能是两行，各有自己的说明，勾选其中一行发出的 `PUT /licensing` 带着它的 digest；页面提供三种用途选项，并为每份受限文档提供带说明的许可确认；第三方表列出每个组件、许可和来源；团队成员的控件被禁用；修改以 `PUT /licensing` 发出，确认带着它的 digest。 |
| [`licensing.ts`](licensing.ts) | `sanitizeLicensing`、`readLicensing`、`setUseIntent`、`confirmSkill`。 |
