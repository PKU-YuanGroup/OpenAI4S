# frontend/src/features/credentials

[English](README.md)

G-94：设置 → 凭据（`components/customize/CredentialsTab.tsx`）背后的数据与文案。`GET /credentials` 列出这台安装保存的所有凭据——用途、是否已设置及其来源，以及管理它的设置页——从不返回值。这一页只保存自己的条目（GitHub 令牌、学术 API key、文献获取、自定义条目），与其他页面一样经由同一个 SecretBroker 保存。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`copy.ts`](copy.ts) | `credT`：页面的中英文文案，包括其他设置页显示的那一行链接。 |
| [`credentials.test.ts`](credentials.test.ts) | 行经过清洗并按固定顺序分组；「凭据」是运维者的标签页；在别处管理的凭据会打开对应标签页，在这里保存的凭据只有一个只写的密码框（从不预先填值），已设置时才有「移除」，并写明会发送到哪个主机；写入以 PUT / DELETE / POST 发出，返回的只有列表；其他页面上的链接对团队成员隐藏。 |
| [`credentials.ts`](credentials.ts) | `sanitizeCredentials`、`groupCredentials` 以及四个请求（`readCredentials`、`saveCredential`、`removeCredential`、`addCustomCredential`）。 G-95：`PROXY_ID`，唯一保留 `display`（图书馆代理前缀）的一行。 |
| [`literature.test.ts`](literature.test.ts) | G-95：Elsevier 和 Wiley 的 key 以及图书馆代理前缀归在「文献获取」下；key 只写不读（服务器本不该发来的 `display` 会被丢弃），代理前缀以 URL 形式显示和编辑，并说明 OpenAI4S 无法替用户登录图书馆。 |
