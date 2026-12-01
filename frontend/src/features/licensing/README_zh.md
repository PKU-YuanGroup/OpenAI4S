# frontend/src/features/licensing

[English](README.md)

G-97：设置 → 许可（`components/customize/LicensingTab.tsx`）背后的数据与文案：用途（非商用、商用或未说明），已安装技能中声明了商用限制的（SKILL.md 中的 `commercial_use: restricted`）及逐个技能的许可确认，以及这个版本随附内容的第三方许可。`GET/PUT /licensing`；团队模式下只有管理员可以修改。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`copy.ts`](copy.ts) | `licT`：页面的中英文文案。 |
| [`licensing.test.ts`](licensing.test.ts) | 「许可」是每个读者都有的标签页；未知的用途会被丢弃；页面提供三种用途选项，并为每个受限技能提供带说明的许可确认；第三方表列出每个组件、许可和来源；团队成员的控件被禁用；修改以 `PUT /licensing` 发出。 |
| [`licensing.ts`](licensing.ts) | `sanitizeLicensing`、`readLicensing`、`setUseIntent`、`confirmSkill`。 |
