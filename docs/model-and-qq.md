# 本地 Qwen 与 QQ 机器人

项目按两组分别启动、分别停止：

| 分组 | 运行入口 | 负责什么 |
| --- | --- | --- |
| 模型与本地聊天组 | chat.py | 选择模型、管理生成请求、在终端聊天 |
| QQ 与 SnowLuma 组 | qq_bot.py | 管理 SnowLuma、接收 QQ 消息、请求模型、发送回复 |

**配置现在统一放在 [config.py](../config.py)。** chat.py 和 qq_bot.py 是薄启动入口，
具体实现在 llm_app 包中。原有配置值已迁移，QQ 组不会代替你启动或停止模型组。

快速导航：[使用说明](#使用说明) · [首次接入-qq](#首次接入-qq) · [配置说明](#配置说明) · [技术栈](#技术栈) · [架构说明](../ARCHITECTURE.md) · [SearXNG 搜索服务](../services/searxng/README.md)

可选的 SearXNG 搜索服务按[独立部署说明](../services/searxng/README.md)启动，访问端口为 8888。
本地聊天与 QQ 支持 `/search 问题` 直接检索，也支持模型判断普通对话是否需要搜索；搜索服务独立启停。

## 使用说明

### 1. 选择 Python 环境

在 VS Code 中打开 项目根目录，选择已有的 Conda **llama** 环境，
当前 Python 为 **3.13.15**。解释器路径：

```text
$env:USERPROFILE\anaconda3\envs\llama\python.exe
```

requirements.txt 中的依赖已经安装。以后重建环境时使用：

```powershell
& "$env:USERPROFILE\anaconda3\envs\llama\python.exe" -m pip install -r "$env:USERPROFILE\VSCode\llm\cgent\requirements.txt"
```

如果终端提示找不到 conda，可以直接使用下面的完整解释器路径运行；
这不要求先执行 conda activate。请在 Terminal 中运行需要输入的程序。

### 2. 先运行模型组

打开 chat.py，点击“在终端中运行 Python 文件”，或者在终端 A 执行：

```powershell
& "$env:USERPROFILE\anaconda3\envs\llama\python.exe" -X utf8 "$env:USERPROFILE\VSCode\llm\cgent\chat.py"
```

选择模型编号，直接回车使用设置中保存的默认模型（首次为 Qwen4-35B-A3B）。看到“模型模块就绪”后，
可以在此终端输入文字聊天，也可以保持运行，供 QQ 组调用。
“就绪”表示调用入口可用，权重在真正生成时加载。

### 3. 在另一个终端运行 QQ 组

保留终端 A，新建终端 B。根据用途选择：

| 用途 | 运行方式 | 回复去向 |
| --- | --- | --- |
| 只本地聊天 | 只运行 chat.py | 模型终端 |
| 演示 QQ 处理流程 | chat.py + qq_bot.py --demo | 终端预览，不连接 QQ |
| 首次配置 SnowLuma | qq_bot.py，地址留空且自动启动开启 | 配置引导，不处理聊天 |
| 接收真实消息并预览 | 两组运行，DRY_RUN=True | QQ 终端预览 |
| 实际回复 | 两组运行，DRY_RUN=False | 按当前私聊和群聊回复范围发送 |

本地演示：

```powershell
& "$env:USERPROFILE\anaconda3\envs\llama\python.exe" -X utf8 "$env:USERPROFILE\VSCode\llm\cgent\qq_bot.py" --demo
```

演示中输入文字会生成一条模拟消息，通过已运行的模型组生成回答。
加上 `--message "1+1等于多少？只输出数字。"` 可处理一条模拟消息后退出 QQ 演示。

实际 QQ 组：

```powershell
& "$env:USERPROFILE\anaconda3\envs\llama\python.exe" -X utf8 "$env:USERPROFILE\VSCode\llm\cgent\qq_bot.py"
```

也可以直接打开 qq_bot.py，点击“在终端中运行 Python 文件”。默认
`ONEBOT_TOKEN_SOURCE = "snowluma"` 会自动读取本机 SnowLuma 的 WS 授权 Token，
无需每次设置 `$env:QQ_ONEBOT_TOKEN`，也不需要单独运行 config.py。

正常使用只运行两个入口，不要逐个运行 llm_app 中的模块。
模型组与 QQ 组可以按任意顺序启动；模型不可用时，QQ 组不会自行加载模型。

### 4. 分别控制启停

| 命令 | chat.py 终端 | qq_bot.py 终端 |
| --- | --- | --- |
| /status | 当前模型、开关和队列 | QQ、SnowLuma、模型连接状态 |
| /pause | 暂停模型请求并取消排队/生成 | 暂停 QQ 自动回复，取消 QQ 自己的请求 |
| /resume | 允许新的模型请求 | 恢复新的 QQ 回复任务 |
| /clear | 清空本地聊天历史 | 清空 QQ 会话历史 |
| /exit、/quit、Ctrl+C | 停止模型组 | 停止 QQ 组及其创建的 SnowLuma |

QQ 终端还支持 `/pause private 123456789`、`/resume group 123456789`、
`/clear private 123456789` 和 `/wait`。全局 /resume 不恢复被单独暂停的会话。
控制命令只在本机终端生效，QQ 联系人不能用这些文字控制进程。

暂停保留进程，退出才结束对应组。QQ 组停止不影响本地聊天；模型组停止后，
QQ 组仍可保持连接，但不能生成回答。重启模型组后只处理新请求，不自动补发失败消息。
本地问题生成期间，普通终端命令要等当前调用结束后读取；立即停止可按 Ctrl+C。

## 首次接入 QQ

在 **config.py 的 QQ 配置部分**设置：

```python
AUTO_START_SNOWLUMA = True
SNOWLUMA_DIR = PROJECT_DIR / "tools" / "SnowLuma-v1.14.15-win-x64"
SNOWLUMA_WEBUI_URL = "http://127.0.0.1:5099"
ONEBOT_WS_URL = ""  # 首次留空，先进入配置引导。
```

1. 运行 qq_bot.py，等待“管理页面已就绪”，访问终端显示的实际管理地址。
2. 首次登录在该终端查找下面的格式，使用 password= 后面的实际值：

   ```text
   initial credentials: user=admin password=<本次生成的初始口令>
   ```

3. 按网页完成首次设置与改密。管理台口令与 OneBot 的 accessToken 是不同凭据。
4. 打开桌面 QQ，在 SnowLuma“进程注入”中加载相应进程，完成账号接入。
5. 在账号的“节点配置”中启用正向 WS 服务端，使用同时提供事件和动作的根接口。

| OneBot 字段 | 本机使用示例 |
| --- | --- |
| host / port / path | 127.0.0.1 / 3001 / / |
| role | Universal |
| messageFormat | array |
| reportSelfMessage | 开启后可帮助识别本人手动回复 |
| accessToken | 保留 SnowLuma 生成的值，Python 默认从本机配置自动读取 |

然后修改 config.py（示例号码必须替换）：

```python
ONEBOT_WS_URL = "ws://127.0.0.1:3001/"
ONEBOT_TOKEN_SOURCE = "snowluma"  # 自动读取本机 SnowLuma，不需要粘贴 Token。
EXPECTED_SELF_ID = None          # 可填机器人登录的 QQ 号，使用整数。
ALLOWED_PRIVATE_IDS = {123456789} # 测试好友的 QQ 号。
ALLOWED_GROUP_IDS = set()        # 全部群的 @、/ai 前缀或戳本账号可触发。
DRY_RUN = True                   # 先在终端预览。
```

保存 config.py，在 QQ 终端输入 /quit，再点击 qq_bot.py 的运行按钮。
程序先启动或复用 SnowLuma，再按地址、端口、路径和 Universal 角色读取匹配的
WS 授权 Token。正常会依次看到：

```text
[OneBot Token] 已自动读取本机 SnowLuma 配置。
[已连接] 登录 QQ：你的账号号码
```

让允许范围内的测试好友发消息，观察“收到”和“预览，不发送”；需要实际回复时再把
DRY_RUN 改为 False 并重启 QQ 组。群聊可 @当前账号、使用 `/ai 内容`，或戳机器人账号。

### 白名单留空与指定对象

ALLOWED_PRIVATE_IDS 和 ALLOWED_GROUP_IDS 分别控制私聊和群聊：

| 私聊名单 | 群聊名单 | 回复范围 |
| --- | --- | --- |
| `set()` | `set()` | 全部私聊、全部群的 @ / 前缀 / 戳机器人 |
| `{123456789}` | `set()` | 仅该 QQ 的私聊、全部群的 @ / 前缀 / 戳机器人 |
| `set()` | `{987654321}` | 全部私聊、仅该群的 @ / 前缀 / 戳机器人 |
| `{123456789}` | `{987654321}` | 仅该 QQ 的私聊、仅该群的 @ / 前缀 / 戳机器人 |

示例号码需替换。多个号码用英文逗号分隔；留空推荐写 `set()`，也兼容空的
`[]`、`{}`、`None` 或未提供该配置。等号后不能直接留白，非空值仍须是号码集合/列表。
群成员是否在私聊名单中不影响群聊判断。群名单为空时仍需 @本账号、使用
GROUP_TRIGGER_PREFIX（当前为 `/ai`）或戳本账号，普通群消息不会自动触发。
自己的消息、暂停状态、去重及长度限制继续生效；需要暂停自动回复可在终端输入 `/pause`。
启动和 `/status` 会显示当前回复范围。修改配置后重启 qq_bot.py 生效。

### 群内只 @、不附加文字

允许范围内的群里，别人通过 QQ 的 @ 功能选中当前账号，即使不附加正文也会触发模型。
程序用 config.py 的 `GROUP_MENTION_PROMPT` 补充本轮输入，再由模型结合
SYSTEM_PROMPT 和该群已有上下文生成简短回应；它不是固定的自动回复文字。

终端会显示“[仅 @ 触发]”和“[收到]”。@其他人、@全体和自己发送的 @ 不会因此触发；
填写群名单时，名单外的群也不会触发。图片内容仍不会传给当前文字模型。
把 GROUP_MENTION_PROMPT 设为 `""` 可以关闭仅 @ 触发。
全局暂停和单个会话暂停仍然有效；仅 @ 不会解除人工暂停。
修改代码或配置后重启 qq_bot.py，再发送一条新的 @ 消息测试，旧消息不会补发。

### 戳一戳触发回复

私聊或群里，别人戳机器人账号也可触发模型，无须再发文字或前缀。
定向通知会核对被戳的 target_id；私聊的戳一戳消息段（手势/窗口抖动）也支持。
群里的无目标戳一戳消息段无法判断戳谁，需要同时 @本账号；普通图片不会当成戳一戳。

POKE_PROMPT 是没有附言时补给模型的输入，回复仍由模型结合系统提示和当前会话历史生成。
设为 `""` 可关闭戳一戳触发，正常文字与 @ 规则仍有效。
终端会显示“[戳一戳触发]”；回复是文字，不会自动回戳。
自己戳人、别人戳其他账号不会触发；白名单、暂停、消息有效期和回复间隔继续生效。
通知没有标准消息 ID，同一会话、发送者和时间戳的重复通知会合并。

保存配置并重启 qq_bot.py，等待连接成功后再戳一次测试；不会补发旧事件。
群通知字段见 [OneBot 戳一戳定义](https://github.com/botuniverse/onebot-11/blob/master/event/notice.md#群内戳一戳)，
私聊 sender_id 和戳一戳消息段按本机 SnowLuma 的转换器适配。

### 在 QQ 终端查看模型思考

在 config.py 中开启 `BOT_THINK = True` 和 `BOT_SHOW_THINKING = True`，
重启 qq_bot.py 后，完整生成的思考内容会显示在该终端，并标明会话、提问者和模型耗时。
BOT_THINK 控制是否生成思考；BOT_SHOW_THINKING 只控制是否在终端显示。
思考标题中的“思考请求=开/关”来自当前进程加载的设置，修改文件后需重启 QQ 组才更新。
开启思考也可能返回空思考文字，例如模型直接结束思考后给出回答；终端会与“未开启思考”分开提示。

当前模型接口一次返回完整结果，因此内容在本轮生成结束后显示，不是逐字实时输出。
如果生成失败、思考尚未结束，仍显示原有错误提示；关闭显示开关不会关闭模型思考。
QQ 联系人和群里只会收到最终回答，思考内容不加入聊天历史，也不另存日志文件。

### Token 来源如何选择

- **本机 SnowLuma（默认）**：保持 `ONEBOT_TOKEN_SOURCE = "snowluma"`。
  程序只读 SNOWLUMA_DIR 下的 config/onebot_账号.json，不修改文件或打印 Token。
  账号文件优先；尚无账号文件时才尝试 config/onebot.json。
  每次重新建立连接都会重新读取，支持断线后使用更新过的 Token。
- 多个账号的配置匹配同一个接口时，填写 `EXPECTED_SELF_ID` 指定登录 QQ 号，
  并确保该账号只有一个匹配的 WS 服务端；程序不会随意选第一个。
- 自动模式只适用于回环地址，例如 127.0.0.1。它不会使用终端里旧的
  QQ_ONEBOT_TOKEN，因此之前误填的中文说明或过期环境变量不会覆盖本机配置。
- **其他 OneBot 工具或远程接口**：改为 `ONEBOT_TOKEN_SOURCE = "environment"`，
  再通过运行进程的 QQ_ONEBOT_TOKEN 环境变量提供真实令牌。此模式才需要手动管理环境变量。

### 三个地址的区别

| 地址 | 用途 |
| --- | --- |
| http://127.0.0.1:5099 | SnowLuma 默认管理页面；自动换端口时以启动日志显示的地址为准 |
| ws://127.0.0.1:3001/ | OneBot 收发接口，端口以实际配置为准 |
| 127.0.0.1:8766 | 项目自定义的模型 JSON 行协议，不能作为网页打开 |

模型接口不使用 HTTP；SnowLuma 的网页管理服务运行在本机。
ONEBOT_WS_URL 不填写管理页面地址，也不使用单独的 /api 或 /event 接口。
管理端口被占用或被 Windows 保留时，SnowLuma 可能改用其他端口，例如 5141。
启动器会识别自己启动的进程报告的实际地址，再通过 HTTP 检查页面；QQ 的 OneBot WS 地址仍由其配置决定。
`/status` 也会显示实际管理地址，不需要跟着每次端口变化修改 config.py。

### 初始口令、进程复用与本地密码规则

- 初始口令直接输出到控制台，不写入普通日志文件；启动器会转发 Node 的输出。
- config/webui.json 中保存的是加盐 scrypt 校验值，passwordHash 不能当作登录口令。
- 首次改密前重启 SnowLuma，会重新生成临时口令；已改密后使用自己设置的密码。
- 本地 v1.14.15 副本的规则已调整为：**至少 8 个字符，不包含空白字符**。
  大小写和特殊符号不再强制，确认密码仍须一致。强度评分与必填规则是两回事。
- 规则改动位于发行包 server-B5iY8OlP.js 的 PASSWORD_RULES，以及
  client/assets/index-Dy34uPjB.js 的默认规则列表；升级/重新解压可能覆盖它。
- 已有网页通过 HTTP 检查时可以复用，但当前终端不会重印原实例的初始口令，也不取得其进程所有权。
- 端口开放但页面超时会明确报错，不会继续报告“就绪”。

如果旧实例占用 5099 却无法访问，可在 PowerShell 查询：

```powershell
Get-NetTCPConnection -LocalPort 5099 -State Listen |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

按 PID 核对它属于本项目 SnowLuma 后，再由你结束旧实例并重启 QQ 组。
如果没有监听进程，但日志仍提示端口不可用，可查看 Windows 的保留端口范围：

```powershell
netsh interface ipv4 show excludedportrange protocol=tcp
```

系统保留范围可能使端口不可绑定。启动器会跟随 SnowLuma 选择的实际端口，
无需结束无关 Node/QQ 进程。若实际页面也不可用，超时提示会包含本次检查的地址和原因。
不要通过删除密码配置解决端口占用。新启动器使用 Windows Job Object
清理明确归属的子进程，不按进程名称批量结束程序。

## 联网搜索

### 如何使用

1. 在 Docker Desktop 中启动 `llm-search`，确认 <http://127.0.0.1:8888/> 能搜索。
2. 保存配置后重新运行 `chat.py`；本地搜索使用 `SHARE_MODEL_SERVICE=True` 的 Python 聊天模式。
3. 需要 QQ 搜索时，再运行 `qq_bot.py`。两个 Python 进程组都不会自动启动或停止 Docker。

在 `chat.py` 终端，或允许回复的 QQ 私聊中输入：

```text
/search Python asyncio 的官方文档在哪里
```

群聊使用 QQ 的真实 @，在同一条消息后附加 `/search 问题`；也可使用 `/ai /search 问题`。
这里的 `/ai` 跟随 `GROUP_TRIGGER_PREFIX`。如果设置了私聊前缀，也需要先带上该前缀。
单独在群里发送 `/search` 不会绕过原有 @ / 群前缀规则；白名单、去重、暂停和人工接管继续生效。
普通对话默认先由本地模型判断是否需要搜索。例如直接问“帮我查找 Python 的官方文档链接”，
模型可决定检索；闲聊、翻译或基础概念通常直接回答。群聊仍需先满足 @ / 群前缀等原有触发条件。

终端会显示“[联网判断] 模型选择搜索”或“模型选择直接回答”。判断只返回短 JSON，不展示为思考或回答，
也不会进入聊天历史。`/search` 始终跳过判断，适合明确需要检索的情况。

设置 `WEB_SEARCH_AUTO_ENABLED=False` 可恢复“普通聊天不联网、仅 /search 搜索”；
设置 `WEB_SEARCH_ENABLED=False` 会关闭全部搜索及自动判断。修改后重启使用中的 Python 入口。
首次更新自动判断功能时，模型组和 QQ 组都需要重新运行，以加载新增的内部任务选项。

回复末尾的“参考来源”由程序根据实际纳入资料的搜索结果附加。
如果本轮没有读取任何正文，来源标题会显示“参考来源（仅搜索摘要）”，不会把摘要当作已阅读全文。
网页无法读取时使用搜索摘要；整个搜索失败或无结果时，终端显示原因，本轮停止生成最终回答。
QQ 的错误诊断显示在 `qq_bot.py` 终端，不把底层错误发给联系人。

终端会显示实际查询词、故障引擎及分类原因，以及 SearXNG 的原始结果数和采用数：

| 日志表现 | 含义 |
| --- | --- |
| 原始结果为 0，且报告验证码、限流或超时 | 上游搜索出现异常，先检查对应引擎与容器网络 |
| 原始结果大于 0，采用为 0 | 返回数据均被网址或格式规则过滤，日志会列出分类计数 |
| 原始结果为 0，未报告上游异常 | 本轮没有匹配结果，可精简关键词或调整搜索范围 |
| 采用结果大于 0，读取正文为 0 | 检索成功，但正文读取未成功，使用搜索摘要回答 |

这些情况分别处理，不再把所有失败统一解释为关键词问题。自动模式已经调用过模型判断，
因此失败提示中的“未生成最终回答”不代表此前完全没有调用模型。

### 配置与边界

| 配置 | 默认值 / 含义 |
| --- | --- |
| `WEB_SEARCH_ENABLED` | `True`，关闭后普通聊天继续可用 |
| `WEB_SEARCH_AUTO_ENABLED` | `True`，普通对话先由模型判断；关闭后保留 /search |
| `WEB_SEARCH_PREFIX` | `/search`，与提问之间保留空白，不能与控制命令或 QQ 触发前缀冲突 |
| `SEARXNG_URL` | `http://127.0.0.1:8888`，SearXNG 服务地址 |
| `WEB_SEARCH_LANGUAGE` | `zh-CN`，查询语言偏好 |
| `WEB_SEARCH_MAX_RESULTS` / `WEB_SEARCH_MAX_PAGES` | 最多 5 个来源，尝试读取前 3 篇网页；后者设 0 时只用摘要 |
| `WEB_SEARCH_MAX_QUERY_CHARS` | 500，手动模式使用命令参数，自动模式使用模型提取的检索词 |
| `WEB_SEARCH_PAGE_CHARS` / `WEB_SEARCH_CONTEXT_CHARS` | 单页最多 2500 字符；资料及元数据合计最多 6000 字符 |
| `WEB_SEARCH_PROMPT_CHARS` | 由上下文、生成预算和系统提示长度计算；搜索时超限先裁剪旧历史 |
| `WEB_SEARCH_REQUEST_TIMEOUT` / `WEB_SEARCH_TOTAL_TIMEOUT` | 单请求 12 秒，整轮检索 35 秒；模型生成另受原有超时控制 |
| `WEB_SEARCH_MAX_BYTES` | 单个 HTTP 响应最多 1 MB |
| `WEB_SEARCH_DECISION_MAX_TOKENS` | 192，联网判断的短 JSON 输出预算，允许 32～512 |
| `WEB_SEARCH_DECISION_TIMEOUT` | 90 秒，包括判断请求等待模型的时间 |
| `WEB_SEARCH_DECISION_CONTEXT_CHARS` | 最多 4000 字符，并受总输入预算限制；仅在本机分析当前提问与最近少量历史 |

SearXNG 容器内部的上游等待时间另在 `services/searxng/config/settings.yml` 设置，目前为 8 秒，
最大请求超时为 10 秒，小于 Python 的 12 秒等待上限。只增加 Python 超时不能改变容器内部的截止时间。

自动判断单独关闭思考、使用温度 0 和固定内部提示，不受聊天人设影响；最终回答仍使用原有系统提示与生成设置。
普通对话每轮最多进行一次判断和一次最终生成、一次搜索；没有多轮自主工具循环。
当前后端每次调用都重新加载模型，所以自动模式会增加一次短模型调用的等待时间。
模型可能误判；需要确保检索时使用 `/search`。判断格式无效、超时或搜索失败会明确报错，
不会以猜测内容冒充成功的联网回答。模型选择直接回答时不依赖 SearXNG 是否在线。

输入预算按每字符最多约 4 个 token 保守估算，并为系统提示与模板预留空间；这不是实际 tokenizer 计数。
检索资料只进入本次模型请求，历史保存原始提问与最终回答，不保存抓取的正文或搜索过程。
QQ 的发送预算先为来源列表保留空间，正文过长会截断，来源链接保持完整。

网页读取支持公开 HTTP/HTTPS 的 HTML、纯文本页面，不执行 JavaScript，也不读取需要登录的网页或 PDF。
HTTP 请求不继承系统代理；网页解析结果和每次重定向都检查公网地址，避免搜索结果访问本机、内网或保留地址。
若代理/DNS 将公网域名映射到保留地址，正文读取会被跳过并使用搜索摘要；不应为此关闭地址检查。
本地 SearXNG 的固定地址属于用户明确配置的接口，与不可信搜索结果的网页读取分别处理。

### 验证与学习

```powershell
Set-Location -LiteralPath "$env:USERPROFILE\VSCode\llm\cgent"
& "$env:USERPROFILE\anaconda3\envs\llama\python.exe" -B -X utf8 -m unittest discover -s "$env:USERPROFILE\VSCode\llm\cgent\tests" -v
```

在项目根目录运行测试。测试使用假模型、假 QQ 连接以及本机 HTTP/TCP 服务，覆盖错误恢复、
取消、预算、完整来源、群聊规则、模型协议和分层约束，不发送真实 QQ 消息。

阅读顺序：`contracts.py` 的搜索接口 → `application/web_search.py` 与 `search_decision.py` 的用例 →
`adapters/searxng.py` 与 `adapters/web_pages.py` 的实现 → `bootstrap.py` 的依赖组装。
未来更换搜索引擎只需实现 `SearchProvider`，不修改 QQ 收发、历史或 llama.cpp 后端。

## 配置说明

所有配置都在 config.py。模型参数修改后重启模型组；QQ 参数修改后重启 QQ 组。
模型接口地址修改后需要重启两组。模型选择菜单的选择只影响本次运行。

| 配置 | 默认值或用途 |
| --- | --- |
| MODEL_FILE / SELECT_MODEL_ON_START | Qwen3.5-9B-Q4_K_M.gguf / True |
| SHARE_MODEL_SERVICE | True，允许本地聊天和 QQ 共同请求模型 |
| MODEL_HOST / MODEL_PORT | 127.0.0.1 / 8766 |
| SYSTEM_PROMPT | 模型端统一注入的系统提示 |
| NUM_CTX / NUM_PREDICT | 98304 / 24576，上下文 96K，生成预算为 NUM_CTX 的 1/4 |
| THINK / REASONING_EFFORT | True / None，本地聊天思考设置 |
| TEMPERATURE / TOP_P / TOP_K / MIN_P | 1.0 / 0.95 / 20 / 0.0 |
| GPU_LAYERS / CPU_THREADS / FLASH_ATTN | auto / None / auto |
| MODEL_TIMEOUT / MODEL_QUEUE_LIMIT | 3600 秒 / 8，模型组的生成超时与请求上限 |
| BOT_THINK / BOT_MAX_TOKENS | False / 24576，QQ 生成预算跟随 NUM_PREDICT；思考开关独立 |
| BOT_SHOW_THINKING | True，完整生成后在 QQ 终端显示思考；不向联系人发送 |
| QQ_MODEL_TIMEOUT | 3840 秒，MODEL_TIMEOUT + 240 秒 |
| MAX_INPUT_CHARS / MAX_REPLY_CHARS | 6144 / 6144，输入为 NUM_CTX 的 1/16，发送字符上限与输入相同 |
| MAX_HISTORY_TURNS / MAX_HISTORY_CHARS | 96 / 9216，轮数为 NUM_CTX 的 1/1024，历史字符数为输入上限的 1.5 倍 |
| MAX_QUEUE_SIZE / MAX_EVENT_AGE | 8 / 4440 秒，有效期为 QQ_MODEL_TIMEOUT + 600 秒 |
| MIN_REPLY_INTERVAL | 2 秒，同一会话两次回复的最小间隔 |
| AUTO_PAUSE_ON_MANUAL | False；改为 True 时，收到可识别的本人手动消息会暂停对应聊天 |

这些容量值使用联动表达式：改变 NUM_CTX 后，生成、输入和历史上限会按比例调整。
本次生成预算从 8192 提高到 24576（3 倍），上下文从 64K 提高到 96K（1.5 倍），
输入与发送上限提高 50%，历史字符预算提高 12.5%，优先把空间留给生成。
QQ 思考与最终回答共用 24576 token；发送前仍按 6144 字符截断。
历史最多 96 轮，同时受 9216 字符限制；字符不等于 token。
按输入与历史每字符最多 4 个 UTF-8 字节保守估算，加生成预算后为 86016，
还为系统提示和聊天模板留下 12288 的余量。此估算不替代模型分词器。
本机 9B Q4_K_M 的分词验证已覆盖满额中文和罕见四字节字符样例，
输入加生成预算分别为 40941、87021 token，均低于 98304；也通过了 96K 短推理加载检查。
极长系统提示、不同模型/模板仍需重新确认预算；这不是运行时按 token 自动裁剪历史。
超时关系为：模型 3600 秒 < QQ 等待 3840 秒 < 消息有效期 4440 秒。
超时包含一定等待余量，持续满队列时仍可能丢弃过期任务，不保证所有积压消息都回复。
上下文增大可能增加内存、显存占用和等待时间。修改模型参数后重启 chat.py，
修改 QQ 参数后重启 qq_bot.py；两组依然分别控制。

原 qq_bot.py 中的 MODEL_TIMEOUT 已更名为 QQ_MODEL_TIMEOUT，原 chat.py 中的
MODEL_TIMEOUT 保留原名。所有用户配置统一在 config.py 管理。
更换模型不会自动清空仍在运行的 QQ 会话历史；需要新对话时在 QQ 终端 /clear。

## 技术栈

| 技术 | 作用 |
| --- | --- |
| Python 3.13.15 / Conda / VS Code | 开发与运行环境 |
| dataclasses、TypedDict、Protocol | 数据契约、状态快照与接口定义 |
| asyncio、threading | 异步收发、串行模型队列与终端事件循环桥接 |
| llama.cpp / llama-completion | 本地模型计算与采样 |
| Qwen / GGUF | 模型权重与元数据格式 |
| Jinja2 3.1.6 | 渲染模型内置聊天模板 |
| 本机 TCP + JSON 行协议 | 模型组与 QQ 组之间的通信，协议标识 llm-local-v1 |
| OneBot v11 / websockets 17.1 | QQ 事件接收与动作调用 |
| SearXNG / Docker Compose | 独立部署的聚合搜索服务 |
| aiohttp 3.14.3 / HTMLParser | 可取消的 HTTP 请求与网页文本提取 |
| SnowLuma / Node.js | QQ 接入与本机 WebUI |
| subprocess / Windows Job Object | 子进程启动、输出转发与异常退出清理 |

Python 负责组织与调度，模型计算在 llama.cpp 中执行。当前不使用模型云 API、
Ollama、PyTorch 或 llama-cpp-python。联网支持显式命令与单次模型判断，尚未加入 MCP 或多轮自主工具调用循环。

## 项目结构与学习顺序

```text
llm/
├─ chat.py、qq_bot.py        两个薄启动入口
├─ config.py                唯一用户配置入口
├─ README.md、ARCHITECTURE.md
├─ requirements.txt、.gitignore
├─ llm_app/
│  ├─ contracts.py          数据与接口契约
│  ├─ bootstrap.py          两组各自的依赖组装
│  ├─ application/
│  │  ├─ models.py          模型排队、系统提示、暂停
│  │  ├─ qq_chat.py         QQ 回复规则与会话状态
│  │  ├─ web_search.py      搜索资料与回答整合
│  │  ├─ search_decision.py 模型判断是否联网及生成检索词
│  │  └─ qq_runtime.py      QQ 组生命周期
│  ├─ adapters/
│  │  ├─ llama_cpp.py、gguf.py、native_cli.py
│  │  ├─ model_rpc.py、onebot.py、demo.py
│  │  ├─ searxng.py、web_pages.py、web_http.py、web_text.py
│  │  ├─ snowluma_token.py   本机凭据读取与接口匹配
│  │  └─ snowluma.py、process_guard.py
│  └─ presentation/
│     ├─ console.py         共用终端事件循环桥接
│     ├─ model_console.py   模型选择和本地对话
│     └─ qq_console.py      QQ 终端控制命令
├─ models/                  本地 GGUF 权重
├─ services/searxng/        独立搜索服务的部署与配置
├─ tests/                   搜索、对话集成和架构约束测试
└─ tools/SnowLuma-v1.14.15-win-x64/
```

建议按“入口 → bootstrap → contracts → application → adapters → presentation”的顺序阅读。
业务规则依赖接口，不依赖具体推理库或 OneBot 原始 JSON。QQ 端导入模型客户端时
不会加载 Jinja2、GGUF 读取器或 llama.cpp 后端。

详细职责、依赖方向、资源所有权和扩展方法见 [ARCHITECTURE.md](../ARCHITECTURE.md)。
.gitignore 排除模型、第三方工具目录、环境密钥文件和 Python 缓存，不移动或删除这些文件。

## 常见问题与实现限制

| 现象 | 处理 |
| --- | --- |
| 一直显示 QQ 配置引导 | config.py 的 ONEBOT_WS_URL 仍为空，完成接口配置后重启 QQ 组 |
| 模型模块未运行 | 启动 chat.py，保持 SHARE_MODEL_SERVICE=True，核对端口 |
| 只有预览没有真实回复 | DRY_RUN=True 的预期行为 |
| 群聊不触发 | 检查群回复范围、暂停状态，以及 @ / 前缀 / 戳本账号是否满足 |
| 戳一戳不回复 | 确认 POKE_PROMPT 非空，目标是机器人账号，消息在允许范围内且会话未暂停 |
| 仅 @ 没有回复 | 确认 GROUP_MENTION_PROMPT 非空、群未暂停，并重启 QQ 组后发送新消息 |
| QQ 终端没有思考输出 | 开启 BOT_THINK 与 BOT_SHOW_THINKING，重启 QQ 组，等待本轮生成完成 |
| 模型没有结束思考 | 检查 NUM_PREDICT 或 BOT_MAX_TOKENS 是否不足 |
| 5099 被占用但网页打不开 | 核对旧实例 PID，结束无响应实例后重启，不删除登录配置 |
| 日志显示 using 5141 instead 等自动换端口 | 启动器会跟随实际地址；更新代码后重新运行 qq_bot.py |
| 修改参数没有生效 | 修改 config.py，并重启对应组；两个入口不再保存参数副本 |
| /search 提示无法访问 SearXNG | 在 Docker 中启动 llm-search，检查 8888 页面和 JSON 接口 |
| 自动判断提示不支持 purpose | 重新运行 chat.py 与 qq_bot.py，确保两组都加载了新代码 |
| 自动判断慢或偶尔判断错误 | 关闭 WEB_SEARCH_AUTO_ENABLED，或用 /search 跳过判断 |
| 搜索有结果但没有读取正文 | 部分网页限流、需要脚本或被地址检查拦截；当前回答使用搜索摘要 |
| Token 含有无效字符 | environment 模式填入了中文提示或空白；本机 SnowLuma 可直接使用 snowluma 自动模式 |
| HTTP 401 / 403 | Token 被接口拒绝，核对令牌来源以及 SnowLuma 保存的 WS 配置 |
| 没有匹配或有多个匹配的 WS 配置 | 检查接口地址、端口、路径和 Universal 角色；多个账号时填写 EXPECTED_SELF_ID |

当前每轮生成都会启动 llama-completion 并加载权重，完成后释放；尚未实现权重常驻。
共享模式收到完整结果后显示，本地聊天保留最近 6 轮，QQ 历史按会话隔离并裁剪。
字符预算不是精确 token 计数。Python 端历史只在内存中，临时提示词完成后清理。
SnowLuma 自身的配置、日志与数据存储由其设置管理。

需要原生终端即时输出时，将 config.py 的 SHARE_MODEL_SERVICE 改为 False。
原生模式使用 --conversation、--interactive-first、--jinja，不提供 QQ 模型接口；
SIMPLE_IO 和 DEBUG 用于这个原生启动器。b10883 的 system-only 模板兼容处理仍只作用于内存副本。

接入示例使用 DRY_RUN=True 先预览，实际是否发送以当前 config.py 为准。
完成账号、接口与白名单配置后，本机 SnowLuma 的 Token 会自动读取。

## 参考文档

- [Python Protocol](https://docs.python.org/3.13/library/typing.html#typing.Protocol)
- [Python asyncio streams](https://docs.python.org/zh-cn/3.13/library/asyncio-stream.html)
- [Python subprocess](https://docs.python.org/zh-cn/3.13/library/subprocess.html)
- [llama-completion](https://github.com/ggml-org/llama.cpp/blob/91f6a6cf3/tools/completion/README.md)
- [OneBot 正向 WebSocket](https://github.com/botuniverse/onebot-11/blob/master/communication/ws.md)
- [SnowLuma 配置](https://snowluma.github.io/zh/docs/guide/configuration)
- [Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
