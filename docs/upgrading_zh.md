# 升级

[English](upgrading.md)

已经装了 1.0.2、要升到 1.0.3 的，读「升级到 1.0.3」；这个版本不改 schema，从更早的版本直接升到它的，读完下面相应各节后再读这一节。已经装了 1.0.1、要升到 1.0.2 的，读「升级到 1.0.2」。已经装了 1.0.0、要升到 1.0.1 的，读「升级到 1.0.1」；从 1.0.0 直接升到 1.0.2 的，「升级到 1.0.1」和「升级到 1.0.2」两节都要读，第一次打开数据库时会把 schema 从 36 一次迁到 45。已经装了 0.3.1、要升到 1.0.0 的，读「升级到 1.0.0」；从 0.3.1 直接升到 1.0.1 的，「升级到 1.0.0」和「升级到 1.0.1」两节都要读，第一次打开数据库时会把 schema 从 35 一次迁到 43。已经装了 0.3.0、要升到 0.3.1 的，读「升级到 0.3.1」。数据库仍在 0.2.x 的，0.3.1 会在一次打开里把它一直迁到 schema 35：到 schema 32 为止的步骤读「从 0.2.x 升级到 0.3.0」，33 到 35 读「升级到 0.3.1」。跨多个版本升级也是一样：第一次打开会跑完中间所有的迁移，所以要从你所装版本的下一个版本那一节读起，一直读到要安装的版本。从 0.3.0 直接升到 1.0.1 的，也会经过改写已落盘 judge 行的 schema 33（见「升级到 0.3.1」）。1.0.1 之后的每个版本发布前都会实测一条升级路径；实测了哪些数据、哪个通道，以及如何回退，见本页末尾的「发版前如何实测升级」。

## 升级到 1.0.3（schema 45 → 45）

1.0.3 是一个安全版本，改的是守护进程自己发出的网络请求：`web_fetch`、`web_download`、`web_probe`、端点的就绪探测、HTTP MCP 连接器和 `openai4s share import`。schema 仍是 45：没有迁移，不写 `.bak` 副本，1.0.2 也能再打开同一个数据目录。升级前照例先复制数据目录（`openai4s stop`，再用 `openai4s status` 确认）：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.3
```

已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.3"`。源码检出：`git fetch --tags && git checkout v1.0.3 && git submodule update --init third_party/OpenMHS`，然后运行 `./setup.sh`。要退回去，装回 1.0.2 即可（`python -m pip install "openai4s[science]==1.0.2"`），数据库不用动。

升级前先看守护进程的环境里有没有下面这些情况：

- **守护进程旁边装了 `requests`。** 装了可选的 `requests` 包时，1.0.2 把每个 `web_fetch` 和 `web_download` 的 `GET` 都交给它发。现在凡是做了地址检查的请求都走标准库，由它去拨检查过的那个地址，所以 `requests` 自己读的那些东西对这些请求不再生效：它自带的 `certifi` 证书包、`REQUESTS_CA_BUNDLE` 和 `CURL_CA_BUNDLE`（请改用 `SSL_CERT_FILE` 指向同一份证书，否则经公司根证书签发的站点会校验失败）、netrc 文件里该主机的凭据、SOCKS 代理，以及 `NO_PROXY` 里写成网段的条目（`10.0.0.0/8`：请按名字或地址逐个列出主机）。`REQUESTS_CA_BUNDLE` 和 `CURL_CA_BUNDLE` 都没设时，这些 `https://` 请求原来按 `certifi` 自带的根证书校验；现在和没装 `requests` 的安装一样，按 OpenSSL 默认找到的根证书或 `SSL_CERT_FILE`、`SSL_CERT_DIR` 指向的根证书校验，在 macOS 上，这两个变量都没设时还加上苹果的根证书。netrc 文件是设了 `NETRC` 时它指定的那个，没设时是 `~/.netrc`，没有 `~/.netrc` 才是 `~/_netrc`；文件里没有该主机时，用其中的 `default` 一项。`NO_PROXY` 里的 IPv6 地址，两边认的写法正好相反：标准库认带方括号的（`[2001:db8::5]`），`requests` 认不带方括号的（`2001:db8::5`），这是用 `requests` 2.34.2 试过的。原来写成不带方括号的，请加上带方括号的写法，不带方括号的也留着：关掉地址检查时，`web_fetch` 的 `GET` 和 `web_download` 取写成方括号地址的 URL 仍由 `requests` 发（见下）。在这些安装上还有四处读法不同：主机末尾带点的 `https://` URL 会校验失败；超时抛出的是 `TimeoutError`，HTTP 错误状态抛出的是 `urllib.error.HTTPError`（报错文字里不带 URL）；返回的 URL 保持输入时的大小写；不构成转义的 `%` 按原样发出，而 `requests` 会把这种 URL 里的每个 `%` 都写成 `%25`。关掉地址检查（`OPENAI4S_ALLOW_PRIVATE_FETCH=1`）时，主机部分是普通名字或方括号地址、端口是数字的 URL 仍由 `requests` 发，上面这些它也照旧自己读：这时只设 `SSL_CERT_FILE` 不够。没装 `requests` 的安装原本就全部走标准库。
- **代理变量。** `HTTP_PROXY` 或 `HTTPS_PROXY` 没有给某个协议指定代理时，`web_fetch`、`web_download`、`web_probe` 和 `web_search` 会用 `ALL_PROXY`。1.0.2 里凡是由标准库发的请求都不读它，直接连出去：没装 `requests` 时全部如此，装了时 `web_probe` 和带密钥的 `web_search` `POST` 如此。三个变量里任何一个写的是 SOCKS 代理，`web_fetch`、`web_download` 和 `web_probe` 会失败，报错里写明是哪个变量，`web_search` 则返回零条结果：请改成 `http://` 代理，或把主机加进 `NO_PROXY`。守护进程自己的其他 HTTP 客户端照旧不读 `ALL_PROXY`，其中有模型客户端、端点探测、HTTP MCP 连接器（以及经它的 Parallel 搜索引擎）、Ollama 网页工具、豆包搜索和 `share import`。
- **URL 以 `https://` 开头的代理。** 经过这种代理时，做了地址检查的请求（除非关掉了地址检查，否则都做）取 `https://` URL，一开头就把 `CONNECT` 明文发给代理，关掉了地址检查、又不再由 `requests` 发的请求也是这样（见上）；代理的 URL 里同时写了用户名和密码时，它们也放在 `Proxy-Authorization` 头里，随 `CONNECT` 一起发出。取 `http://` URL 时，只要这个代理也被指定给 `https://` URL、`NO_PROXY` 又没写代理自己的主机，也是这样。装了 `requests` 2.34.2（`urllib3` 2.8.0）的 1.0.2，`web_fetch` 的 `GET` 和 `web_download` 从第一个字节起就和这种代理走 TLS，`web_search` 自己发的 `GET`（搜索引擎、Crossref、arXiv）和检查更新也是这样（读代码得出；科学数据库查询和数据集导入走的就是前两者）；这两个包的其他版本没有试过。代理由 `HTTP_PROXY` 和 `HTTPS_PROXY` 指定时，没装 `requests` 的 1.0.2 本来就明文发同样的 `CONNECT`，装了时 `web_probe` 和带密钥的 `web_search` `POST` 也是这样。只由 `ALL_PROXY` 指定时，1.0.2 凡由标准库发的请求都直接连出去，`requests` 则和代理走 TLS，所以明文的 `CONNECT` 在每种安装上都是新的。代理由 `HTTP_PROXY` 和 `HTTPS_PROXY` 指定的情形，在本机回环地址上用替身代理试过：`web_fetch` 发的 `GET` 装与不装 `requests` 都试了，`web_download`、`web_probe` 和带密钥的 `POST` 只试了装 `requests`、取 `https://` URL 这一种，都是直接调用的。其余是读代码得出的。1.0.3 没有修这一点。
- **代理与地址检查。** 经代理时，地址检查看的是本机解析器的回答，随后代理会自己再解析一次这个名字。两边回答不一样的名字，会从代理去的地方取回；只有代理解析得了的名字则完全不经检查（`share import` 会拒绝这种名字）。每个版本都是这样，这一版也是；系统网络设置里配的代理（macOS、Windows）同样算数。如果不能让守护进程经代理访问到私网地址，要在代理上拒绝。
- **不属于公共互联网的地址。** 地址检查现在拒绝 100.64.0.0/10，即 RFC 6598 的共享地址空间：运营商级 NAT 分配的地址、某家云的元数据服务（100.100.100.200）、Tailscale 这类组网 VPN 的对端都在这一段。原先的检查只问 `ipaddress` 的六个标志，这一段一个都不命中，所以 URL 直接写这种地址、解析到这种地址或被重定向到这种地址时，请求照发，响应内容交给模型；0.1.0 到 1.0.2 的每个版本都是这样。现在凡不是全球可路由的地址一律拒绝，`web_fetch`、`web_download`、`web_probe`、`web_search` 自己发的请求、检查更新、端点探测、HTTP MCP 连接器（以及经它的 Parallel 搜索引擎）、Ollama 网页工具、豆包搜索和 `openai4s share import` 都一样。确实要访问这一段里的地址（比如组网 VPN 上的 MCP 服务器），和访问其他私网地址一样设 `OPENAI4S_ALLOW_PRIVATE_FETCH=1`。这一段里的端点只有 URL 是 `http://` 时才需要它，好让探测报就绪：URL 是 `https://` 的端点照旧不经探测就报就绪。`share import` 没有这个开关。检查同时拒绝 `fec0::/10`：这是 2004 年就已废弃的 IPv6 站点本地地址段，`ipaddress` 仍把它算作 global，1.0.2 会放行。
- **live 路由会重定向的端点。** 端点就绪探测只在它发往的那个源之内跟随重定向：协议、主机、端口都相同。以前它什么重定向都跟，端点只要对 live 路由回一个 `Location: http://127.0.0.1:<端口>/...`，探测结果就变成“本机这个端口通不通”，而探测的地址检查本来就是为了防这种扫描（0.3.0 和 1.0.2 都这样）。live 路由重定向到别的主机、端口或协议的，现在一律算未就绪：请把 `live` 直接指到最终的 URL。三者按写法比较，所以 `Location` 把协议默认端口写了出来（`https://host:443/...`）而端点的 URL 没写（或者反过来），也算另一个源。URL 不是 `http://` 或 `https://` 的端点永远不算就绪，守护进程自己的端点也一样。
- **`web_fetch` 和 `web_download` 的 allow 规则。** 这两个工具的权限规则现在问的是请求实际去的主机（见下）。以别的写法存下的 allow，对当初存它的那些 URL 不再生效：`Plain.Example` 和 `HTTPS:` 对任何真正发出的请求都不生效，`plain.example:443` 只对 `http://` 下写明 443 端口的 URL 生效，以前的卡片存下的不带端口的方括号 IPv6 地址（`[2606:4700:4700::1111]`）也不再生效。没有别的 allow 兜底时，调用会重新询问，无人应答时则被拒绝：`web_download` 是这样，去掉了自带的 `*` allow 的 `web_fetch` 也是这样。请在「设置 → 权限」里删掉这样的规则，再重新允许该主机。deny 和 ask 管的范围不会比以前小。

以前会发出、现在在解析和发送之前就被拒绝的 URL：

- 重定向到不是 `http://` 或 `https://` 的 URL。以前重定向到 `file:///...` 会像普通的一跳那样被打开，于是守护进程所在机器上的那个文件被当成网页返回：交给模型、写进会话记录、发给模型服务商。`data:` 会被当成页面返回，`ftp://` 会被拨号，`Location: URL:http://127.0.0.1:8760/...` 会被跟到本机。凡是由标准库发请求的安装都是如此，也就是没装可选的 `requests` 包的安装（`science` extra 不装它，`singlecell` 会带上它）；0.2.0 到 1.0.2 之间实测过的版本（0.2.0、0.3.0、1.0.2）都是如此。`file:` 和 `URL:` 这两种在任何出网模式下都会被跟随；白名单模式会拦下 `data:`，并拿 `ftp://` 那一跳的主机去问白名单。`requests` 不认别的协议：装了 `requests` 2.34.2 的 1.0.2 会停在这样的重定向上。
- 地址检查和实际发请求的客户端读出不同主机的 URL。现在检查的就是请求要拨的那个主机。端口前的冒号写成转义（`http://127.0.0.1%3A8760/`）时，以前检查的是一个谁也解析不了的名字，然后标准库从 127.0.0.1 取回；没装 `requests` 的 0.2.0、0.3.0、1.0.2 都是这样（`requests` 会拿原样的文字去问解析器，得不到回答）。主机前带用户名（`http://a@host/`）时，以前检查的是 `host`，urllib 解析的却是 `a@host`。这样的 URL 不再请求；主机里的转义解出 `/`、`@` 或空格的，以及没有主机的，也一样。凭据请放在请求头里。主机里带其他转义的，按它真正的主机检查：`http://gr%61nted.example/` 以前在出网白名单里按 `gr%61nted.example` 检查，却从 `granted.example` 取回。
- 装了 `requests` 时，主机部分带反斜杠的 URL。`http://127.0.0.1:8760\@public.example/` 以 `public.example` 通过了回环检查，而 `requests` 把反斜杠当作主机部分的结尾，从 127.0.0.1 取回了页面（0.2.0 和 1.0.2 都会这样返回本机页面，用 `requests` 2.34.2 实测）。
- 用数字写、又不是点分形式地址的主机。解析器会把 `16843009`、`0x01010101`、`1.1.257`、`01.01.01.01` 读成 1.1.1.1（把 `2130706433`、`127.1` 读成回环地址）并去拨那个地址，而规则读到的只是这串文字。请把地址写成 `a.b.c.d`；名字里带数字的（`3com.example`）照旧。
- 端口不是 ASCII 数字，或大于 65535。以前端口用 `int` 读，它接受数字两边的空白、正负号和下划线：`http://host:%208080/`、`http://host:+8080/`、`http://host:8_080/` 都会拨 8080 端口，发给服务器的名字却是原样的文字；`http://host:%0D%0A%098080/` 会让 `Host` 头折成两行。大于 65535 的端口在 Linux（glibc）上按模 65536 拨号，在 macOS 上解析失败。1.0.2 的 `web_probe`，以及没装 `requests` 时的 `web_fetch` 都是这样。端点就绪探测遇到这种 URL 报未就绪。
- 主机和端口不是 ASCII、又不能写成下面所说的 ASCII 名字的：名字旁边带转义（`https://bücher%65.example/`）、带不换行空格或 `!` 之类的字符、用不是 UTF-8 的转义写成（`https://b%FCcher.example/`），或者端口用的不是 ASCII 数字。没装 `requests` 的 1.0.2 里，这五种里有三种带着原始字节的 `Host` 头发了出去，两种要到后面才失败（`UnicodeEncodeError`），那时已经问过解析器；装了 `requests` 时没有一种这样失败，有的还被取了回来。请用 ASCII 写主机，国际化域名写成它的 `xn--` 形式。这一种只有 `web_fetch`、`web_download` 和 `web_probe` 会拒绝；端点探测和 HTTP MCP 连接器仍按原样发送这样的主机。
- 比域名允许的长度（253 个字符）更长的主机。这样的主机不会被拿去问规则，也不会被请求；1.0.2 会把它交给解析器，而解析器对它没有回答。

以上各条在 `OPENAI4S_ALLOW_PRIVATE_FETCH=1` 时同样成立：这个开关关掉地址检查，装了 `requests` 时还会把请求重新交给 `requests` 发（见上），别的都不关。

其他变化：

- 做了地址检查的请求，拨的就是检查过的那个地址。以前地址检查解析一次主机名，随后打开 URL 的客户端又解析一次：一个名字第一次回答公网地址（或什么都不回答）、第二次回答 169.254.169.254，就能通过检查并从元数据地址取回内容。0.1.0 到 1.0.2 的每个版本里 `web_fetch` 都会返回这样的页面；0.2.0 到 1.0.2 里，端点探测会对这样的名字报就绪，HTTP MCP 连接器会把它的 `initialize` POST 连同为它配置的请求头发到那个地址。现在 `web_fetch`、`web_download`、`web_probe`、端点探测和连接器都拨检查返回的地址，检查时没有解析结果的名字在拨号时再检查一次。HTTPS 仍按主机名校验证书。经代理时以上都不适用：名字照旧由代理解析（见上）。
- 主机是国际化域名的 URL，`web_fetch`、`web_download` 和 `web_probe` 按这个名字的 ASCII 形式请求，也就是规则读到的那个名字：`https://例子.example/` 会按 `https://xn--fsqu00a.example/` 请求，抓取结果里返回的也是这个 URL。主机用 UTF-8 字节的百分号转义写成的，以及 `Location` 里写着这样的主机的重定向，也按这个名字请求。1.0.2 只有装了 `requests` 才到得了这样的主机；没装时，Latin-1 之外的名字在发出任何东西之前就失败，Latin-1 之内的（`bücher.example`）则带着原始字节的 `Host` 头发出去。名字按 IDNA 2003 拼写，和标准库一致：`straße.de` 按 `strasse.de` 请求，而装了 `requests` 的 1.0.2 请求的是 `xn--strae-oqa.de`。要访问 2008 拼写的那个主机，请直接用那个 ASCII 名字写 URL。`NO_PROXY` 按 ASCII 名字匹配。端点探测、HTTP MCP 连接器和 `share import` 按原样发送主机：它们的主机请用 ASCII 写。
- 路径或查询里带空格或非 ASCII 字符的 URL，会把这些字符写成百分号转义再请求（`https://zh.wikipedia.org/wiki/蛋白质`）；没装 `requests` 的 1.0.2 在发出任何东西之前就失败。带 ``"<>\^`{|}`` 中任何一个字符的 URL 也一样，老式 DOI（`...35:4<425::AID-JBM3>3.0.CO;2-G`）和不少查询串里都有这些字符：`requests` 会把它们转义后发出，没装它的 1.0.2 则原样发出，有的服务器对此回 400。这样改写的 URL 是按各部分重新拼起来的，所以其中的制表符和换行会被去掉，和浏览器的读法一致。带制表符或换行、又没有别的东西需要改写的 URL 会失败（`InvalidURL`），和以前没装 `requests` 时一样；`requests` 会把制表符发成 `%09`。
- 对出网白名单和权限规则来说，一个 IPv6 地址不论怎么写都是同一个主机：`2606:4700:4700::1111`、把零全写出来的同一个地址，以及映射的 IPv4 地址（`[::ffff:1.1.1.1]` 读作 `1.1.1.1`）。0.1.0 到 1.0.2 的每个版本里，出网白名单根本不认 IPv6 地址：读到的只是第一个冒号之前的文字，以 `::` 开头的地址被读成没有主机，不用授权就通过了白名单。打开白名单、1.1.1.1 不在名单上时，这些版本的 `web_fetch` 取 `http://[::ffff:1.1.1.1]/` 都会去连 `::ffff:1.1.1.1`；在 macOS 上，连 `::ffff:127.0.0.1` 的连接到达了 127.0.0.1 上的监听，所以这种连接按 IPv4 送出（没有向 1.1.1.1 发过任何东西）。从 0.3.0 起，不论出网模式，出网检查还把请求限制在绑定了 `host_only` 的 Skill 声明的域名里（到 1.0.1 为止是 Host 为绑定了这个 Skill 的 frame 发出的每个请求，1.0.2 起只是这个 Skill 自己的辅助代码发出的请求），读成没有主机的地址同样通过了这道限制。这道限制管哪些请求，是读代码得出的；读成没有主机的地址能通过它，是只单独问这道检查试出来的，域名是手动设的，没有真的绑定 Skill。权限规则问的则是连方括号在内的原样地址。
- `web_fetch` 或 `web_download` 的权限规则，问的是请求实际去的主机。以前问的是 URL 的原样文字：小写的 `http://` 或 `https://`（以及 `www.`）之后、第一个斜杠之前的那一段。所以 deny `plain.example` 拒得了 `https://plain.example/x`，同一个主机换个写法就放过去了：带 `:443`、大写、末尾带点、不带斜杠直接跟 `?x` 或 `#x`、某个字母写成转义、或者写在 `HTTPS://` 之后。写在 `HTTPS://` 之后的 URL，这段文字是 `HTTPS:`：审批卡片上的目标就是它，「始终允许」存下的也是它，之后这条规则对所有这样写的 URL 都生效，不管主机是谁。到 1.0.2 为止的每个版本都拿这段文字去问规则（`web_download` 从 0.2.0 起）。现在这段文字是出网白名单读到的主机：小写、ASCII、不带 `www.`，URL 写了端口且不是该协议默认端口时带上端口（`plain.example`、`plain.example:8443`、`[::1]:8080`）。卡片显示的是它，更大的授权范围存下的也是它。deny 和 ask 不论规则里的主机怎么拼写都按这个主机匹配（不带协议的规则里的百分号转义，比如 `pl%61in.example`，以及写成一串数字、不是点分形式的主机，比如 `16843009`，这两种除外）：规则没写端口就管所有端口，写了端口就只管那个端口；规则写的是 80 或 443 时，也管没写端口的 URL；规则带 `www.` 时，也管不带它的主机（deny `www.plain.example` 会拒绝 `https://plain.example/`）。为了让 deny 和 ask 管的范围不比以前小，还会再拿两段文字去问：带着请求里那个 `www.` 的主机，以及各个版本一直在用的原样文字。因此 deny `*.plain.example` 现在也管 `https://www.plain.example/`（1.0.2 只有写成 `WWW.` 或不带协议时才拒绝）；从以前的卡片留下来的 deny（`pl%61in.example`、`plain.example?x`、`HTTP:`），或者端口里带通配的 deny（`plain.example:4*` 对写了 `:443` 的 URL），原来管得到的 URL 现在仍然管得到。存下时前后带空白的 deny 或 ask（`' *'`）按去掉空白来读。在「设置 → 权限」和审批卡片上键入的规则会去掉首尾空白；发给 `POST /permissions` 或 `POST /frames/<id>/decision` 的规则，以及随导入的会话带进来的规则，会保留空白；1.0.2 里不带规则发出的决定，存下的是从 URL 里截出来的调用目标，连空白一起（`' plain.example'`）。1.0.2 里这样的规则只在被问到的那段文字同一端也带同样的空白时才匹配（`' *'` 匹配 `https:// plain.example/x`）；现在按它的文字匹配。
- 给带端口的 IPv6 地址存下的 `web_fetch` 或 `web_download` allow，只对这个地址生效。这样的 URL，卡片上的目标是 `[2001:db8::1]:8443`，「始终允许」存下的也是它。规则的文字是通配模式，方括号在模式里表示一组字符，所以这条 allow 还会放行名字恰好是地址里某一个字符、端口相同的主机（`http://d:8443/`、`http://b:8443/`），到 1.0.2 为止的每个版本都是这样。现在，以方括号地址开头的 allow 必须在把方括号当作普通文字读时也匹配。它不会比写下的模式更宽：地址后面再跟通配（`[::1]:*`）的，以前不对任何地址生效，现在也不。要允许一个地址的所有端口，把左方括号写成文字：`[[]::1]:*`；用协议默认端口时，目标文字是不带方括号的地址 `::1`：以前的卡片给不带端口的 URL 存下的 allow `[2606:4700:4700::1111]`，现在不对任何请求生效。deny 和 ask 仍把方括号读成一组字符，同时也按地址来读，所以 deny `[::1]:*` 现在也管 `http://[::1]:8080/` 和 `http://[::1]/`。
- 重定向到 `web_fetch` 或 `web_download` 的 deny 所指的主机时，不再跟随。以前工具的规则只问一次调用的第一个 URL，所以规则放行的服务器可以回一个指向被 deny 主机的 `Location`，请求就过去了。现在每一次重定向都会拿同样的几段文字去问 deny。ask 针对的是整次调用，只问第一个 URL。守护进程替其他工具发的抓取，重定向照旧。配置了 Ollama 网页工具时，经它抓取的页面也照旧：重定向是那个服务在它自己那边跟的，工具的 deny 问不到。
- `openai4s share import` 自己逐跳检查下载过程中的每一次重定向，最多跟三次。以前下载交给一个会自己跟重定向的客户端，所以只有输入的那个链接被检查过：分享服务器可以回一个指向明文 `http://`、`ftp://`，或回环、私网、元数据地址的 `Location`，导入就过去了（有这个命令的每个版本都是这样，直到 1.0.2）。导入现在也拨它检查过的地址，所以一个名字对检查回答公网地址、对客户端回答另一个地址时，不会被带过去，除非请求经代理发出：那时由代理自己解析这个名字（见上）。`OPENAI4S_SHARE_ALLOW_INSECURE=1` 的回环豁免只属于输入的链接，以及回环服务器发出的重定向；公网服务器把请求重定向进本机会被拒绝。重定向指向的路径保持原样；`Location` 里的主机不是 ASCII 的重定向不会被跟随，`Location` 根本不是 URL 时导入就此结束。
- 在声明的长度之前就结束的响应是错误（`ResponseCutShort`），不是一个更短的页面。标准库会把到手的部分原样交回，所以没装 `requests` 的 1.0.2 会把半个文件当成整个文件返回，`web_download` 还会用它替换原有的文件；装了 `requests` 的 1.0.2 会在这里失败，现在所有安装都是如此。分块发送的响应和没有声明长度的响应，读法不变。
- 带换行的 `user_agent` 在发出任何东西之前就被拒绝，其他请求头也一样。标准库会拒绝单独的换行，但换行后紧跟空格或制表符的会放行，发出去就成了第二行。
- `science_import_dataset` 在开始之前，按工具本身的读法去读 `web_download` 的 deny：把仓库主机写成 `ZENODO.ORG`、`zenodo.org:443`、`www.zenodo.org` 或 `zenodo.org.` 的 deny 现在会拒绝这次导入。1.0.2 认不出这是对 `zenodo.org` 的 deny，接着走导入自己的许可检查：询问，或者在有 `science_import_dataset` 的 allow 规则时不问就放行。

## 升级到 1.0.2（schema 43 → 45）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，包括 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.2
```

数据目录在哪里、容器要备份什么，与下面「升级到 1.0.1」一节相同。已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.2"`。源码检出：`git fetch --tags && git checkout v1.0.2 && git submodule update --init third_party/OpenMHS`，然后运行 `./setup.sh`。

第一个打开数据库的命令会把它从 schema 43 迁到 45。迁移 44 新增一个可为空的列，迁移 45 新建一张表（一开始是空的），两者各在 `schema_migrations` 里记一行；1.0.1 存下的任何行都不会被改写或删除：

| 版本 | 新增内容 |
| --- | --- |
| 44 | `execution_log_inlined_script`：`execution_log` 的 `inlined_script` 列。代码只是运行一个工作区脚本的单元（`exec(open("x.py").read())`、`runpy.run_path`、`%run`、R 的 `source("x.R")`）会记下该脚本运行时的内容（最多 256 KB），所以文件之后被改写或删除，Notebook 和两种 `.ipynb` 导出仍能显示并重新运行它。升级前记录的单元保持 NULL |
| 45 | `message_admissions`：普通消息的提交回执。`POST /frames/{fid}/message` 的应答丢失时，浏览器据此查询结果，而不是把这一轮再发一次 |

这条升级路径——1.0.1 的 Linux x86_64 安装包写入数据，1.0.2 的安装包迁移并回读，再把迁移前的副本恢复、由 1.0.1 重新读取——就是发布前实测的那一条，见本页末尾的「发版前如何实测升级」。

和每次升级一样，迁移会先把数据库复制成一个以旧 schema 命名的文件（1.0.1 的数据库是 `openai4s.db.v43.bak`），迁移成功后会删除这份副本，所以不能靠它回退。不支持降级：1.0.1 遇到 schema 45 的数据库会在写入任何内容之前以 `future_schema` 拒绝打开。要回到 1.0.1：先停掉 1.0.2，再恢复你复制的那份数据目录：

```bash
mv ~/.openai4s ~/.openai4s-1.0.2
cp -a ~/.openai4s-before-1.0.2 ~/.openai4s
```

在任何程序打开恢复出来的副本之前，先装回 1.0.1：PyPI 用 `python -m pip install "openai4s[science]==1.0.1"`。在 1.0.2 下新建的内容不在这份副本里。

API 客户端能看到的变化：

- `GET /frames/{fid}/execution-log` 的每个条目和每个 `notebook_cell_finished` 事件都带 `inlined_script`，其他单元为 null。
- `POST /frames/{fid}/message` 可选接收 `client_request_id`（32 位小写十六进制，须 `wait:false`，且不带 `annotation_ids`），此时 202 会带上 `admission_state`；`GET /frames/{fid}/message-admissions/{client_request_id}` 回答它后来怎样了。不带这个字段的请求得到与 1.0.1 完全相同的响应。
- 模型服务拒绝请求时，公开失败信息的 `code` 改为按能证实的原因命名：`llm_authentication_failed`（HTTP 401）、`llm_access_denied`（403）、`llm_model_unavailable`（404 且服务的机器码为 `model_not_found`）、`llm_request_target_not_found`（其他 404）、`llm_endpoint_unreachable`（请求发出前连接被拒绝或域名无法解析）。1.0.1 里 401 和 403 都是 `llm_auth_rejected`，404 是 `llm_model_not_found`；这两个旧码只在同样的服务机器码出现在其他状态码上时保留。1.0.1 已存下的失败记录保持原来的码。
- `GET /onboarding` 新增 `completed_explicitly`；`complete` 的含义不变。
- 安装软件包改为每次单独批准。1.0.1 存下的「始终允许安装」规则不再生效，`POST /permissions` 新建这类规则会得到 400 `install_rule_refused`。

## 升级到 1.0.1（schema 36 → 43）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，包括 `openai4s.db` 旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.1
```

数据目录默认是 `~/.openai4s`，除非 `OPENAI4S_DATA_DIR` 指定了别的位置。容器镜像把数据放在 `/data`（`OPENAI4S_DATA_DIR=/data`），也就是 `compose.yaml` 里名为 `openai4s-data` 的命名卷，或 `deploy/kubernetes.yaml` 里名为 `openai4s-data` 的 PersistentVolumeClaim。请先停止容器（或把 Deployment 缩容到 0），备份这个卷或 PVC，再启动 1.0.1 的镜像。

已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.1"`。源码检出：`git fetch --tags && git checkout v1.0.1 && git submodule update --init third_party/OpenMHS`，然后运行 `./setup.sh`。

第一个打开数据库的命令会把它从 schema 36 迁到 43。`doctor` 和 `diagnostics` 只检查 schema，不会升级它：`doctor` 把待执行的升级报告为警告，`diagnostics` 把它记进支持包。迁移 37 到 43 属于 Agentic RL 运行时（见 [rl/README_zh.md](rl/README_zh.md)），只创建 `rl_*` 表和索引（这些表一开始是空的），并在 `schema_migrations` 里各记一行；1.0.0 存下的任何表、索引或行都不会被改动或删除。每一步新增的内容：

| 版本 | 新增内容 |
| --- | --- |
| 37 | `rl_runtime`：trajectory 相关的表（episode、observation、decision、segment、执行事件、reward 标注、成本记录）和 run receipt 表 |
| 38 | `rl_dataset_snapshots`：数据集 snapshot 元数据 |
| 39 | `rl_segment_parent`：`rl_segments` 的 `parent_segment_id` 列及其索引，只在缺失时添加；迁移 37 已经建好了这两者，所以这次升级里它什么也不加 |
| 40 | `rl_budget_ledger`：预算账本及其 allocation |
| 41 | `rl_resource_admission`：resource admission 及其 allocation |
| 42 | `rl_phase_bindings`：带 owner 校验（owner-fenced）的阶段绑定 |
| 43 | `rl_run_results`：run request、冻结的 run 结果和 step receipt |

其中唯一的 `ALTER TABLE` 在迁移 39，只在 `rl_segments` 缺少 `parent_segment_id` 时执行。迁移 37 在同一次升级里创建的 `rl_segments` 已经带着这一列，所以这条 `ALTER TABLE` 不会执行。表定义在 `openai4s/storage/rl.py` 和 `openai4s/storage/rl_runs.py`。

迁移改动任何东西之前，会先把数据库复制成以正在离开的 schema 命名的文件（1.0.0 的库是 `openai4s.db.v36.bak`）。迁移成功后会删除这份副本，所以它不是退路。某一步失败时，数据库回滚到升级前的 schema（1.0.0 的库是 36），副本保留，命令以一行 `error:` 停止，并给出副本位置；此时 `openai4s serve` 和 `openai4s run` 的退出码是 2，重新跑升级是安全的。升级成功之前，`doctor` 的 data 检查会失败（退出码 2），并指出保留下来的副本。

不支持降级。把 1.0.0 的守护进程指到已升级的数据库上时，它会在写入之前停下，并报告 `future_schema` 和两个版本号。这次停下不会恢复以前的行。先停掉 1.0.1。要回到升级前的数据，只能用你自己在升级前复制的那份数据目录：

```bash
mv ~/.openai4s ~/.openai4s-1.0.1
cp -a ~/.openai4s-before-1.0.1 ~/.openai4s
```

在任何命令打开恢复后的副本之前，先重新装回 1.0.0：PyPI 安装运行 `python -m pip install "openai4s[science]==1.0.0"`；源码检出按下一节的 `v1.0.0` 步骤操作；容器用恢复后的卷启动 1.0.0 镜像。1.0.1 的命令一打开这份副本，就会再次把它迁到 schema 43。在 1.0.1 里创建的内容都不在那份副本里。

## 升级到 1.0.0（schema 35 → 36）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，
包括 `openai4s.db` 旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.0
```

已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.0"`。
源码检出：`git fetch --tags && git checkout v1.0.0 && git submodule update --init third_party/OpenMHS`，
然后运行 `./setup.sh`。

第一个打开数据库的命令会把它从 schema 35 迁到 36。schema 36 新增 `dataset_verification_receipts` 表：
只有绑定到确切版本、来源和字节的 Host 回执，才会显示为数据集已校验。历史制品来源保持不变，也不会为它们
推断回执，所以它们的校验状态显示为未知。`doctor` 和 `diagnostics` 只检查 schema，不会升级它。不支持降级：
0.3.1 会拒绝 schema 36，你自己复制的那份数据目录才是退路。

OpenMHS 实验室需要主动启用。从不运行 `openai4s lab` 的安装不会有其他变化；`OPENAI4S_OPENMHS=off` 可以关闭
OpenMHS 查找。详见 [openmhs_zh.md](openmhs_zh.md)。

## 升级到 0.3.1（schema 32 → 35）

schema 33 会改写已经落盘的 judge 审计行，迁移成功之后还会删掉它自己的升级前副本。那份副本不是退回上一版本的办法。升级前请自己复制整个数据目录。

### 先停守护进程，并自己复制数据目录

安装或首次启动 0.3.1 之前，先停掉守护进程。运行 `openai4s stop`，或退出应用，再用 `openai4s status` 确认没有守护进程仍在运行。如果还有进程在跑带 `host.judge`、但没有本版审计投影的构建（例如 0.3.1 开发期间版本号仍显示 0.3.0 的早期源码构建），它可能在这次升级提交之后才写入一条带着原始参数的 `judge` 行，而第 33 步不会再跑。已发布的 0.3.0 安装包没有 `host.judge`，不写 `judge` 行。提交后的 `user_version` 是 35。

然后在没有任何进程运行时复制整个数据目录。里面有 Artifact、日志和访问令牌，不只有数据库。请把 `openai4s.db` 旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`（如果存在）一起复制：

```bash
cp -a ~/.openai4s ~/.openai4s-before-0.3.1
```

数据目录默认是 `~/.openai4s`，除非 `OPENAI4S_DATA_DIR` 指定了别的位置。

容器镜像把数据放在 `/data`（`OPENAI4S_DATA_DIR=/data`），也就是 `compose.yaml` 里名为 `openai4s-data` 的命名卷，或 `deploy/kubernetes.yaml` 里名为 `openai4s-data` 的 PersistentVolumeClaim。请先停止容器（或把 Deployment 缩容到 0），备份这个卷或 PVC，再启动 0.3.1 的镜像。

本版止于 schema 35。后续版本继续往上：1.0.0 打开的是 schema **36**，1.0.1 打开的是 schema **43**。第 36 步新增 `dataset_verification_receipts` 表（见上文 1.0.0 一节）；第 37 到 43 步新增 Agentic RL 运行时的 `rl_*` 表（见上文 1.0.1 一节）。它们都是加法迁移，接在 0.3.1 的 schema 35 边界之后执行。

### 备份后安装 0.3.1

已有 PyPI 安装时，先激活其虚拟环境，再安装 [0.3.1 包](https://pypi.org/project/openai4s/0.3.1/)：

```bash
source ~/.venvs/openai4s/bin/activate   # 请使用已有环境的实际路径
python -m pip install --upgrade "openai4s[science]==0.3.1"
openai4s --version
```

新建环境或从旧 macOS 应用迁移时，请按[上手指南](startup-guide.md#zh)操作。仅安装核心时使用 `openai4s==0.3.1`；还需要 RDKit 时使用 `openai4s[science,chemistry]==0.3.1`。

Linux 与 Windows/WSL2 安装包、`SHA256SUMS` 和验证资料归档均在 [GitHub release](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v0.3.1)。停止旧守护进程后，按 [Linux 安装说明](../README_zh.md#linux-应用无需任何工具链)或 [Windows/WSL2 指南](windows-wsl.md#中文)操作。发布版 ZIP 已完整，无需合并分卷。macOS 请使用 PyPI，因为 0.3.1 不含 DMG。

容器使用公开的 [`ghcr.io/pku-yuangroup/openai4s:0.3.1`](https://github.com/orgs/PKU-YuanGroup/packages/container/package/openai4s) 镜像（`linux/amd64`）。使用已备份的同一数据卷重新创建已停止的容器；配置见 [Docker 指南](docker.md#zh)。需要固定版本时，请使用 `0.3.1` 标签，而不是 `latest`。

安装后，`openai4s --version` 应显示 `0.3.1`。完成备份后才启动新守护进程；第一次打开数据库时会执行下述迁移。

### schema 33 到 35 改了什么

0.3.1 里第一个打开数据库的命令会把 `<data_dir>/openai4s.db` 从 schema 32 迁到 schema **35**。启动守护进程和运行 `openai4s run` 都会触发。`openai4s doctor` 和 `openai4s diagnostics` 仍然只读取 schema 版本。这次升级在一个事务里提交新 schema。失败时数据库回滚到升级前的 schema。

数据库旁边的副本，文件名是正在离开的那个 schema。schema 32 的库会被复制为 `openai4s.db.v32.bak`。迁移成功后会删除 `openai4s.db.v32.bak`。仍低于 schema 32 的库使用 0.2.x 那一节里的文件名（离开 schema 27 时仍是 `openai4s.db.v27.bak`），并在同一次打开里一直迁到新 schema。失败时数据库留在原来的 schema，副本保留，命令以一行 `error:` 停止，并给出副本位置。此时 `openai4s serve` 和 `openai4s run` 的退出码是 2。重新跑升级是安全的。

这份副本里有未脱敏的 judge 原文。升级成功之后它就不在了。如果还需要旧数据，请保留上一节里你自己复制的那份数据目录。

| 版本 | 变化 |
| --- | --- |
| 33 | `redact_judge_host_call_args`：改写 `host_call_log` 里已经落盘的 `judge` 行 |
| 34 | `background_exec_receipts`：新增表；已有行保持原样 |
| 35 | `project_source_folder`：新增可为空的 `projects.folder_path` 列；已有项目默认不绑定文件夹 |

改写期间连接会执行 `PRAGMA secure_delete = ON`，并在事务提交前按名字恢复原先的模式（`OFF`、`ON` 或 `FAST`）。开着 `secure_delete` 时，SQLite 会用零覆盖这次 `UPDATE` 换下来的旧字节。

与新写入逐字节相同的预览保持不变，包括 `<invalid template>`、`<unknown template>` 和 params 标记。写着模板 id 的预览，只有注册表仍能解析这个 id 时才算投影；否则按原文处理，记为 `<unknown template>`，并丢掉 params 标记。原文预览若以注册表能解析的模板 id 开头，保留该 id，state 换成 `<redacted judge state>`，并丢掉 params。原文预览若以匹配 `^[A-Za-z0-9_.:-]{1,100}$`、但注册表解析不了的 id 开头，记为 `<unknown template>`。其余原文变成只含 state 标记的 `[{"state": "<redacted judge state>"}]`。

升级前已删除的行，旧字节可能还在空闲页里。这次迁移不读那些页。若必须清掉这些残留字节，先停守护进程，再对数据库执行 `VACUUM`：

```bash
sqlite3 ~/.openai4s/openai4s.db 'VACUUM'
```

容器镜像里没有 `sqlite3` 命令。请在服务停止时，从一个挂载同一个卷的临时容器里，用 Python 的 `sqlite3` 模块对 `/data/openai4s.db` 执行 `VACUUM`。

### 降级

不支持降级到上一版本。

把 0.3.0 的守护进程指到已升级的数据库上时，它会在写入之前停下，并报告 `future_schema` 和两个版本号。这次停下不会恢复以前的行。0.2.0 不检查 schema 版本，所以指到这个数据库时它会打开并写入。先停掉 0.3.1。要回到升级前的数据，只能用你自己在升级前复制的那份数据目录：

```bash
mv ~/.openai4s ~/.openai4s-0.3.1
cp -a ~/.openai4s-before-0.3.1 ~/.openai4s
```

在 0.3.1 里创建的内容都不在那份副本里。迁移失败时留下来的 `.v32.bak` 只是那次失败尝试之前的文件。不要把它当作回滚副本：迁移成功后它会被删除，在那之前它装着未脱敏的 judge 原文。

### 本地项目源文件夹

单机回环地址运行的 daemon 现在可以给项目绑定一个本地源文件夹。已有项目在你选择文件夹之前保持未绑定。授权为只读：可以浏览和读取子文件夹，再把选中的文件导入独立的会话工作区进行 Python/R 分析。删除项目不会移动或删除源文件夹。团队模式与远程部署不能绑定主机文件夹。操作见[工作台指南](webapp.md)。

### 出口 allowlist

`OPENAI4S_EGRESS=allowlist` 仍把宿主侧的 `web_fetch`、`web_search` 和已授权的 `host.bash` 预检留在域名 allowlist 上。新的 Python 或 R Cell 只有在该 Cell 的 kernel 已经测到原始网络被阻断时才放行：`enforced` 为真、`self_test_passed` 为真，且 `network_policy` 为 `blocked`。否则这个 Cell 以 `egress_boundary_unavailable` 结束。

`OPENAI4S_KERNEL_SANDBOX=auto` 在自测通过且仍报告 `network_policy=blocked` 时放行。`enforce` 会拒绝启动 kernel，而不是降级后继续。远端 kernel 报告的 `network_policy` 是 `unproven`，只要 allowlist 开着就会被拒绝。默认的 `OPENAI4S_EGRESS=off` 不加这道关卡。已经在跑的 Cell 不受影响；下一次 Cell 会重新读这个模式。

在非特权容器里，bubblewrap 拿不到命名空间，于是 `auto` 会降级，allowlist 会拒绝每一个新的 Python 和 R Cell。那里若要放行 Cell，把 `OPENAI4S_EGRESS` 设为 `off`，或者给容器足够的权限，让 `enforce` 能建立这道边界。见 [docker.md](docker.md)。

Web Agent Cell 的结果里带 `egress_boundary`。Notebook REPL 路由只返回以 `egress_boundary_unavailable:` 开头的 `error`。在 daemon 内部，Python 在发布 worker 之前失败时抛出的错误以 `kernel bootstrap failed: egress_boundary_unavailable:` 开头；新 R worker 的拒绝以 `R kernel unavailable: R kernel bootstrap failed: egress_boundary_unavailable:` 交给 Cell 服务。allowlist 开着时，两者都让这个 Cell 以 `egress_boundary_refused` 结束。

下面这些限制与 [security.md](security.md) 一致，留到以后的版本：

- 生命周期入口不投影 `egress_boundary_refused`。`start_kernel` 和 `set_env` 遇到这道边界拒绝时回答一个普通的 HTTP 500。对仍在运行的 worker 调用 `restart_kernel` 会报告成功，下一个 Cell 才被拒绝。Agent 回合开始时若有待应用的环境变更，这一回合会失败。
- 恢复回放、Jupyter bridge 和 benchmark 步骤把 `EgressBoundaryUnavailable` 当作普通错误传出去。
- 某个 Cell 第一次因这道边界被拒绝时，集群分配会被释放。
- Web daemon 里的委派子代理可能把拒绝行写到 stderr。
- 这道关卡按 Cell 生效。解释器在 worker 进程启动期间运行的代码，包括 `.pth` 和 `sitecustomize`，不在 Cell 准入检查之内。

### 日志和启动器里的访问令牌

启动日志和容器日志不再包含访问令牌。监听行、已经在运行的提示，以及 daemon 日志，打印的都是不带令牌的源地址。这一行下面，单人模式会让你去运行 `openai4s url`，团队模式会打印 `/login`。

单人模式下，`openai4s url` 会打印登录地址。这个地址带有 `?token=`。团队模式打印 `/login`。在容器里运行 `docker exec <container> openai4s url`。以前从日志里解析令牌的脚本，要改成调用 `openai4s url`。

除非设置了 `OPENAI4S_NO_OPEN` 或传了 `--no-open`，`openai4s serve` 仍会打开本地浏览器。单人模式打开带令牌的地址。团队模式打开 `/login`。

桌面应用再次打开、且端口上已经有进程在听时，只有 `openai4s status` 验证通过这个数据目录的 daemon（pidfile、进程启动令牌，以及 `/health`），才会打开 `openai4s url` 给出的登录地址（单人模式带令牌，团队模式是 `/login`）。否则打开的是裸地址。

### judge 审计行

新写入的 `method="judge"` 的 `host_call_log` 行，在落盘前由 `HostCallRepository.log` 投影。模板 id 只在判断注册表能解析时保留。匹配 `^[A-Za-z0-9_.:-]{1,100}$` 但未注册的字符串记为 `<unknown template>`。其他模板值（包括没有模板）记为 `<invalid template>`。state 总是 `<redacted judge state>`。调用带了 params 时，记为 `<redacted judge params>`。参数不是「只含一个对象的列表」时，只存 state 标记。

`result_preview` 不变。judge 的 soft-fail 错误结果不再记 `result_digest`：错误文本可能复述调用方的模板 id 或 params，短 id 能从 SHA-256 枚举出来。其他结果仍记摘要。

原文仍可能留在这一行之外。[security.md](security.md) 列出的位置是：回滚日志或 WAL 文件、空闲页、你自己做的备份、在设置了 `OPENAI4S_RECORD_TAPE` 时写下的 `openai4s_tape.json`、升级前导出的会话包，以及在迁移成功并删除之前的 `openai4s.db.v32.bak`。这个构建把 `journal_mode` 留在回滚日志上。空闲页里的字节若必须清掉，按上面 schema 一节的做法停掉守护进程再跑 `VACUUM`。

### 后台 Cell 收据

Web 会话的后台 Cell 在 worker 启动之前把一行写进 `background_exec_receipts`。这一行只留代码的 SHA-256 和字符数，不存源码。失败 Cell 存下的 traceback，以及它打印的输出，仍可能引用源码行。

每个 job 的 stdout 头部最多 256 KiB。任务持续输出时，这段头部至少每秒落盘一次。

某个会话 runtime 在 daemon 进程里第一次用到后台执行（`exec_background`、`exec_peek`、`exec_list` 或 `exec_interrupt`）时跑一次清理；之后每写成一条终态收据还会再跑一次，同一进程里最多每十分钟一次。每次清理先把其他 daemon 进程留下的未结束行落盘为 `outcome_unknown`，`ended_at` 记为这次清理的时间，此后它们和其他终态行一样处理；然后按所属用户分别清掉最老的终态行的输出，直到该用户存下的输出不超过 128 MiB，并删除结束时间早于七天的终态行。输出配额按所属用户计算：团队模式下，一个成员的后台任务不会清掉另一个成员存下的输出。清理不会删除未结束的行。两次清理之间，表可以暂时超过这两个上限。

尚未终态的行在两种情况下读作 `outcome_unknown`：这一行是另一个 daemon 记下的（重启之后就是这样），或者本进程已经不再持有这个 job。daemon 不会重放它，也不会接回仍在运行的 worker。

CLI 和子代理的后台 job 不入库，结果里是 `persistent: false`。Web 的 `exec_*` 结果带有 `persistent`。只从收据读出的结果还有 `source: "receipt"`、`output_truncated`、`code_sha256` 和 `created_at`。收据写入失败时，`exec_peek` 带 `receipt_degraded: true`。这个键只在那种情况下出现。

`exec_interrupt` 只找到收据时，`interrupt_undelivered` 和 `reason` 是同一句话：收据由另一个 daemon 进程记下时是 `the daemon has restarted; delivery cannot be confirmed`；job 仍在本进程的另一个会话 runtime 里运行时是 `another session runtime in this process holds this job; this session cannot deliver the stop`；其他情况是 `this process no longer has a handle for this job; delivery cannot be confirmed`。活着的 worker 没有收到停止请求时，`interrupt_undelivered` 是这次投递的 reason，或者是 `the stop request did not reach the worker`。

这张表在 `QUERY_DENYLIST` 上。删除会话时会一并删掉这些行。数据目录的模式是 `0700`，数据库文件的模式是 `0600`。

### REST 客户端

`GET /frames/{fid}/delegations` 的形状变了。子代理对象不再包含 `result` 和 `output` 这两个键。这两个键是缺省，不是 `null`：按 `child["result"]` 取值或用 `=== null` 判断的客户端，要改成判断键是否存在。`artifact_refs` 去掉 `durable_path`，也去掉绝对的 `path` 或 `filename`。存储的结果里有证据时，子代理带上 `artifact_evidence`，其中包含 `checked_at`。结果里没有证据时，这个键不出现。

`POST /frames/{fid}/delegations/{child}/stop` 和 `POST /frames/{fid}/delegations/{child}/continue` 返回同一个投影。continue 返回的是存储里的子代理，而不是这次运行的结果信封。

子代理的步骤卡（WebSocket 事件 `step_update` 和 `GET /frames/{fid}/steps`）键不变。其中的 `raw` 字符串现在先去掉主机路径再截断：`environment` 里的绝对路径（解释器、`env_root`）、所有 `durable_path`，以及绝对的 `path` 或 `filename`。子代理的输出正文、完成要点和结论按子代理写的原样保留，所以其中提到的主机路径也会保留。升级前已存下的步骤不会被改写。

`docs/response-schemas.json` 已按真实响应重新采集。

### 工作台

从用户消息创建分支的按钮，只在会话能力 `fork_from_message` 为真时显示。工作台把 `documentElement.dataset.forkFromMessage` 设为 `on` 或 `off`，`.msg-fork` 规则按这个标志显示按钮。请求是 `POST /frames/{fid}/branches/fork`，正文恰好是 `{from_message_id}`。没有检查点的消息返回 409。按钮保持不可用，并显示服务器原句；消息为空时显示「无法从此问题创建分支。」新分支有自己的工作区，在你激活之前保持不激活。

`@` 补全按文件名向项目的 artifact-index 要一页（20 行），再并上本会话的文件。`priority` 低于 0 的隐藏产物不会出现。弹出列表最多 8 条。搜索在途时，Enter、Tab 和发送按钮都会等这一页，再补全按下时所在的那个 token。请求超过 8 秒时显示「项目文件搜索失败，仅显示本会话文件」。本会话自己的文件仍在列表里。

子代理证据面板是子代理结束时做的记录一致性核对。它对照版本记录、校验和、快照文件是否存在及其大小，以及产出它的 Cell。宿主把产出它的 Cell 记为读到这次调用时正在执行的 Cell，前提是 worker 自己声称的 Cell 为空或与之相同；声称不一致时记为 `unattributed`，永远不会被核对通过。它不授权这个子代理，之后再打开面板看到的是当时存下的记录（`checked_at`），不会在面板开着的时候重算。条目最多 12 条。超出时，面板会标明只显示前 12 条。

### Auto Mode

这一版只带规格。[auto-mode.md](auto-mode.md) 末尾的「Workbench status surface (specification — not shipped)」写的是：这一节规定默认工作台将如何显示 Auto Mode。它还没有实现。这一版不增加控件，不增加菜单行，也不调用 `/auto-mode` 或 `/auto-audits`。

### 留给以后版本的已知限制

- Windows 启动器在 `openai4s url` 的查询串为空时会提示这个地址没有登录令牌。团队模式的 `/login` 正是这种空查询。
- 出口关卡按 Cell 生效。worker 启动期间运行的 `.pth` 和 `sitecustomize` 不受它约束，`start_kernel`、`set_env` 和 `restart_kernel` 也不投影 `egress_boundary_refused`。
- 在 `OPENAI4S_KERNEL_SANDBOX=enforce` 下，R 没有一项自动化测试能把原始网络阻断，和未加沙箱的 Rscript 在连接被拒绝时打印的那句话区分开。

## 从 0.2.x 升级到 0.3.0

首次启动 0.3.0 之前请先读完本页。有两项变化无法靠重装旧版本撤销：0.3.0 会原地升级数据库，并且移除了让本地守护进程不带访问令牌运行的开关。

### 1. 先备份数据库

0.3.0 中第一个打开数据库的命令会把 `<data_dir>/openai4s.db` 从 schema **27** 迁移到 schema **32**。启动守护进程和运行 `openai4s run` 都会触发迁移。`openai4s doctor` 不会：它不以写方式打开数据库，只读取 schema 版本，把待进行的升级报告为警告（因此退出码不为 0），数据库保持不变。`openai4s diagnostics` 也不会：它生成的诊断包在 `report.json` 里记录待进行的升级，数据库同样保持不变。数据目录默认是 `~/.openai4s`，除非用 `OPENAI4S_DATA_DIR` 指定了别的位置。`pip` 安装、Linux tarball 和 macOS 应用都使用这个默认位置。

迁移开始前会先把数据库复制为 `openai4s.db.v27.bak`。迁移失败时保留这份副本，**迁移成功后会删除它**。所以一次正常的升级之后，不会留下任何 0.2.x 数据库的副本。

如果迁移失败，数据库会回滚并保持在 schema 27，这份副本会保留，命令以一行 `error:` 信息停止，并给出副本所在位置。此时 `openai4s serve`（无论是否带 `--detached`）和 `openai4s run` 的退出码为 2。在升级成功之前，`openai4s doctor` 的 data 检查会失败（退出码 2），并给出保留的副本位置。

如果你之后可能想退回 0.2.x，请先自己备份：

1. 停止 OpenAI4S：运行 `openai4s stop` 或退出应用，再用 `openai4s status` 确认没有守护进程仍在运行。
2. 复制整个数据目录。里面不只有数据库，还有 Artifact、日志和访问令牌：

   ```bash
   cp -a ~/.openai4s ~/.openai4s-0.2-backup
   ```

   如果目录太大无法整体复制，至少要把 `openai4s.db` 连同旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`（如果存在）一起复制，并且在没有任何进程运行时复制。
3. 安装 0.3.0 并启动。

容器镜像把数据目录放在 `/data`（`OPENAI4S_DATA_DIR=/data`），也就是 `compose.yaml` 里名为 `openai4s-data` 的命名卷，或 `deploy/kubernetes.yaml` 里名为 `openai4s-data` 的 PersistentVolumeClaim。0.3.0 镜像会以同样的方式迁移其中的数据库。使用 Docker 或 Kubernetes 时，请先停止容器（或把 Deployment 缩容到 0），备份这个卷或 PVC，再启动 0.3.0 镜像。

迁移 28 到 32 只新增表、列和索引，不删除任何东西：

| 版本 | 新增内容 |
| --- | --- |
| 28 | 执行记录上的 generation id，以及委派子任务的任务状态 |
| 29 | Auto Mode 预算准入 |
| 30 | 委派请求与尝试 |
| 31 | 模型能力回执 |
| 32 | 用于浏览 Artifact 的索引 |

### 2. 不支持退回 0.2.x

0.2.0 不检查它打开的数据库的 schema 版本：只要库里记录的版本不低于它所知道的版本，它就跳过迁移。如果让它打开一个已经被 0.3.0 升级过的数据目录，它会不给任何警告地启动并写入这个数据库，但不会维护迁移 28 到 32 新增的任何内容。这些迁移只新增表、列和索引，但这并不让这种组合变成受支持的：没有任何机制检查两个版本对它们都会写的那些行理解一致。

要退回，请停止 0.3.0，再恢复升级前自己做的那份备份：

```bash
mv ~/.openai4s ~/.openai4s-0.3
cp -a ~/.openai4s-0.2-backup ~/.openai4s
```

在 0.3.0 下创建的内容都不在那份备份里。

从 0.3.0 起才有这道拒绝：0.3.x 版本打开 schema 更新的数据库时，会在写入任何东西之前停下，并报告 `future_schema` 以及两个版本号。

### 3. 访问令牌总是必需

0.2.x 在设置 `OPENAI4S_REQUIRE_TOKEN=0` 时允许 loopback 上的守护进程不带凭据运行，并提示这个开关会在下一个小版本移除。0.3.0 移除了它：该变量会被忽略，每个守护进程都要求访问令牌，包括绑定在 `127.0.0.1` 上的守护进程。

* 通过 `openai4s serve` 打开并打印出来的 URL 进入工作台，或用 `openai4s url` 再打印一次。直接访问 `http://127.0.0.1:8760/` 会得到「需要访问令牌」的页面。
* `openai4s status` 不再打印带令牌的 URL，请改用 `openai4s url`。
* 令牌保存在 `<data_dir>/access-token`，重启后不变。脚本可以用 `Authorization: Bearer <token>` 或 `X-OpenAI4S-Token: <token>` 发送它。会改变状态的请求如果在查询参数里带 `token`，会被拒绝。

### 4. 其他可能会注意到的变化

* **工作台是新的。** 默认 UI 是 Preact/TypeScript 工作台。`OPENAI4S_WEBUI=legacy` 仍可打开旧的 `app.js` UI，但它不再增加新功能。0.2.x 写进聊天消息里的 Artifact 链接（`/api/artifacts/<id>`）只在默认工作台里能打开，工作台会把它们改写到 `/api/v1`；旧 UI 按原样使用这些链接，服务器会返回 404。
* **0.2.x 生成的 Artifact。** 它们的环境溯源现在显示为 Python kernel，包列表未知。0.2.x 用 kernel 的模式 `repl` 记录 Python kernel，也没有读取它的包。0.3.0 在读取这条记录时更正这个标签，但不会重新测量环境，也不会编造包列表。
* **`openai4s run` 的退出码。** 只有当运行提交了结果时，命令才以 `0` 退出。因其他原因停止的运行（例如达到轮数上限、没有进展或被取消）以 `3` 退出。`--json` 输出里仍然带有 `stop_reason`。把「运行结束」一律当作成功的脚本应改为检查退出码。运行开始之前就被拒绝时同样以 `2` 退出：任务为空、`--allow-test-command` 无效、显式代码模式下没有任何途径能授权它的测试命令，或它不会打开的数据库，即比当前版本新的数据库（`future_schema`）或升级失败的数据库（`migration_failed`，见第 1 节）。加 `--json` 时，错误和 code 会打印在 stdout。
* **`openai4s stop` 等得更久。** 0.2.x 只等守护进程大约 5 秒，之后就报告失败，或在加了 `--force` 时发送 SIGKILL。0.3.0 最多会先等 `--timeout`（默认 30 秒）。守护进程过了最初 5 秒仍未退出时，才会在 stderr 打印一行 `shutting down…` 并继续等待；在那之前就退出的，只打印 `daemon stopped`。依赖短等待的脚本可以传 `--timeout 5`（旧的 SIGKILL 行为再加 `--force`）。
* **容器镜像。** 镜像使用 Python 3.14，而 0.2.0 镜像使用 3.12。如果你扩展过镜像，或在运行中的容器里安装过包，请针对 3.14 重新构建或重新安装。
* **macOS 磁盘镜像是预览版。** v0.3.0 附带一个面向 Apple Silicon、只做了 ad-hoc 签名且未经公证的 `.dmg`；Intel Mac 请从 PyPI 安装（见 [上手指南](startup-guide.md#zh)）。用它替换 v0.2.0 应用后，首次启动就会升级数据目录，所以请先备份。v0.2.0 应用仍能打开 0.2.x 的数据目录，但第 2 节同样适用于它：不要让它打开已被 0.3.0 升级过的数据目录。
* **Skill 安装器。** npm 包 `@pku-yuangroup/openai4s-skills@0.2.0` 仍可安装，包含 603 个 Skill；仓库和 0.3.0 wheel 带有 604 个。

## 发版前如何实测升级

1.0.1 之后的版本在发布之前，发布工作流会用新版本打开上一个稳定版写下的数据。这一步在工作流的 Linux x86_64 任务 `linux-runtime-smoke` 里执行：

1. 上一个稳定版的 Linux x86_64 安装包在 `.github/workflows/release.yml` 里按文件名、版本和 SHA-256 固定。任务把它下载到 runner 的临时目录，不放进存放本次发布文件的目录。smoke 先把它复制到自己的目录，核对 SHA-256 与固定值一致之后才解包。旧包和新包分别解包到各自的目录。
2. 旧包在一个空的数据目录上启动，使用与新装检验相同的隔离 `HOME`、环境和回环端口。它创建一个项目和一个会话，运行三个 Cell，写出同一个 CSV 文件的两个版本，然后通过 `openai4s stop` 停止，检验会一直等到它的进程全部退出。
3. 复制整个数据目录。这份副本不会被任何进程打开。
4. 新包在同一个数据目录路径上启动并完成迁移。迁移前后都用 `preflight_schema` 读取 schema。项目和会话的 ID、Cell 记录以及两个 CSV 版本都必须原样读回，逐字节一致。新包重启之后，必须报告相同的执行历史和相同的字节。
5. 新包停止后，用副本替换已迁移的目录（路径不变），旧包必须能从中读回同一个项目、会话、Cell 和两个 CSV 版本。

结果以 `upgrade_readback` 记在 Linux 安装包的构建回执里：两个包的文件名、版本和 SHA-256，两个 schema，每一项检查，以及项目、会话、Cell、Artifact 和 CSV 版本的 ID 与每个版本原始字节的 SHA-256。回执里没有这项记录的 Linux 安装包不会发布。旧包下载不到、SHA-256 与固定值不符，或者任何一项检查失败，同样不会发布，而且每种情况各有自己的错误信息。

实测的数据是固定的上一版（1.0.1，schema 43）写下、由待发布版本打开的数据。实测的通道是 Linux x86_64 安装包。这项检验不覆盖 PyPI wheel、容器镜像、Windows/WSL2 安装包和 macOS 应用，不覆盖比固定版本更早的版本写下的数据，也不覆盖移到其他路径的数据目录。跨多个版本的升级会依次跑完中间的所有迁移，这些步骤由 `tests/test_schema_migrations.py` 单独测试。

按检验中的做法回退 Linux 安装包：先停掉新版本，再把升级前复制的那份数据目录放回原来的路径：

```bash
openai4s stop                                       # 再用 `openai4s status` 确认
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-<新版本> ~/.openai4s
```

请使用数据目录原来的路径（默认是 `~/.openai4s`，除非 `OPENAI4S_DATA_DIR` 指定了别的位置）：检验只验证了恢复到原路径。然后用旧版本自己的启动器启动它，也就是解包目录里的 `bin/openai4s`；或者重新运行旧版本的 `install.sh`，让 `PATH` 上的 `openai4s` 重新指向它。升级之后新建的内容都不在副本里；更新的版本一打开这份副本，就会再次迁移它。
