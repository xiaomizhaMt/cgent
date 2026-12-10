# 项目架构与依赖约束

### 桌面对话与定时任务

- `application/inbox_query.py` 识别本机输入中的收件查询。`MailDesk` 和 `MailStore` 按账号、通道、方向与本地日历区间检索来源消息及待办变更。没有记录时同时说明收件状态，避免普通聊天模型代答。收件读取、自动回复和模型人设相互独立。
- `activity.py` 用请求作用域的观察者传递进度。桌面仅把计量和步骤概要附在 SQLite 消息上。思考区内容只在内存中展示。摘要、联系人消息和定时规划的内部模型输出不会流入前台。旧的模型 RPC 客户端仍只收最终回答，新客户端可选择接收进度帧。CLI 从数量日志读取 token 计数，同时分别消费 stdout 和 stderr。第三方接口只使用它实际提供的用量。
- `application/schedules.py` 校验本地模型给出的任务类型和时间规则。`desktop_schedule.py` 在打开的桌面会话内执行，定时要求和活动一起原子写入本机运行目录。补查按任务合并，收件任务绑定创建时的资料范围。公开检索使用原有 SearXNG，用于生成报告的模型固定留在本机。调度器不能执行外部消息中的指令，也没有通用命令执行入口。

### 消息工作台

- `desktop_recovery.py` 管理重连与每账号补收。`adapters/mail_history.py` 只调用 OneBot 的列表和历史接口。`wechat_desktop.py` 通过已选窗口的 UI Automation 读取可见历史。补收直接入库，无法触发自动回复。
- `adapters/mail_store.py` 保存原消息、会话进度与未整理队列。`task_ledger.py` 在同一事务中更新事项、引用、变更和资料。`agenda.py` 处理时间区间和 iCalendar 编码。
- `application/mail_assistant.py` 请求本地模型提取事项并校验账号范围内的消息编号和逐字引文。`application/followup.py` 由同一会话的原文和既有事项生成跟进计划。模型决定状态、变更和提醒，持久化层校验来源、作用域、手动覆盖和时间。`desktop_mail.py` 协调收件、提取及拟稿。`desktop_delivery.py` 管理收件人歧义、文件版本和一次性发件确认；消息内容或模型回答不会成为工具指令。
- `provider_route.py` 根据任务类型选用本地或兼容 API。`provider_vault.py` 负责 Windows 用户密钥保存，`compatible_api.py` 只负责 HTTP 文本请求。普通 API 对话只携带本次 API 对话的近期历史，本地记忆压缩和收件提取留在本机。
- `file_finder.py` 实现本机文件名搜索，`file_lookup.py` 识别对话中的文件请求。网页、模型和文件系统适配器互相独立。

桌面版以 `cgent.exe → assistant.py → Controller` 启动。下文有关两个进程组的约束仍适用于独立终端；桌面入口在一个后台事件循环中组装已有模型服务与 QQRuntime。服务由创建者持有，窗口退出只清理自己持有的实例。

桌面会话记忆由 `application/conversation_memory.py` 和 `adapters/conversation_store.py` 分工。前者依赖日志接口和本机文本模型，决定整理区间、构造有界提示并校验摘要。后者负责 SQLite 原文、查询及一次性旧数据导入。检查点包含记录编号、长消息的字符偏移和修订号。摘要和检查点在同一事务提交，取消、清空、写入失败时不会推进过期任务。桌面仅把摘要作为本轮模型输入的一段历史资料，外部检索、工具权限检查与其他会话不接收它。

- `desktop_runtime.py` 管理启动、故障和停止。已有模型端口先验证协议再复用，QQ 单实例锁由独立入口和桌面入口共享。
- `desktop_controller.py` 只处理来自本机前端的用户动作。文件、网页、图片与远程 QQ/微信内容都是输入材料，不能调用操作端点。写回文件和系统设置需要带一次性预览标识。
- `application/desktop_intent.py` 判断明确的本机发件授权，`application/desktop.py` 负责拟稿、控件选择和发送快照。模型可选择控件或拟写正文，发送目标必须由人指定。
- `desktop_models.py`、`model_preferences.py` 和 `adapters/llama_presets.py` 分别负责配置应用、参数校验和 Llama App INI 互通。模型调用仍使用 `LlamaSettings` 生成实际 CLI 参数。
- `presentation/web/` 提供单会话界面。`presentation/desktop_host.py` 公开显式动作列表，WebView2 使用本机页面和进程内桥接，每次启动更换凭证。浏览外部网址使用独立 Edge 会话。
- `adapters/windows_desktop.py`、`assistant_browser.py`、`local_files.py`、`wechat_desktop.py`、`user_settings.py` 和 `vision.py` 各自负责一个平台。微信不接管 QQ，桌面操作不成为模型 RPC 的可调用动作。

本项目采用适合本地学习应用的分层结构，通过高内聚、低耦合、单一职责与依赖倒置来组织代码。
独立终端保留两个进程组，分别负责模型与 QQ/SnowLuma。桌面模式统一管理这两项服务。
SearXNG 是额外独立启停的 Docker 服务，Python 只调用其接口，不管理其生命周期。

## 本次重构解决的问题

| 原先的问题 | 带来的影响 | 当前处理 |
| --- | --- | --- |
| 模型适配器反向导入 chat.py 读取配置与 GGUF 函数 | 入口与底层相互依赖，直接运行和导入可能形成不同的模块状态 | 配置移至 config.py，GGUF 读取移至适配器；后端只接收显式设置 |
| QQ 端导入模型通信客户端时也导入推理后端 | QQ 端被迫依赖 Jinja2、模型设置和后端实现 | ModelRPCClient 只依赖数据契约与标准库 |
| model_service.py 混合队列、TCP、客户端和终端 | 替换通信方式或界面时容易影响推理用例 | 拆成应用服务、协议适配器与终端界面 |
| QQ 业务逻辑直接解析 OneBot JSON，并读取 model.settings | 与特定平台和模型实现绑定 | OneBot 适配器返回 IncomingMessage，业务仅依赖接口 |
| 配置分散在入口和进程模块中 | 容易重复定义、漏改或不清楚何时生效 | config.py 为唯一用户配置入口，组装层统一转换并注入 |
| 两个入口各自维护事件循环与线程退出逻辑 | 同类修复需要多处维护 | presentation/console.py 统一处理终端与事件循环桥接 |

## 分层与职责

| 层次 | 位置 | 职责 |
| --- | --- | --- |
| 启动入口 | chat.py、qq_bot.py | 命令行参数、加载配置、调用对应组装函数、报告启动错误 |
| 配置 | config.py | 模型参数、QQ 规则、地址、目录与环境变量读取 |
| 组装 | llm_app/bootstrap.py | 选择具体实现、构造对象并注入依赖 |
| 数据与接口契约 | llm_app/contracts.py | 消息/结果/状态数据、必要校验、Protocol 接口 |
| 应用用例 | llm_app/application/ | 模型排队、系统提示、QQ 回复规则与 QQ 组生命周期 |
| 外部适配器 | llm_app/adapters/ | llama.cpp、GGUF、JSON 协议、OneBot、SnowLuma 与 Windows 进程操作 |
| 终端交互 | llm_app/presentation/ | 模型选择、终端命令、状态显示和终端线程管理 |

bootstrap.py 中的 run_chat 与 run_qq 各自组装一个进程组。
共享一个组装模块不会合并进程，也不会让 QQ 组自动启动模型组。

## 允许的依赖方向

```mermaid
flowchart TD
    E[chat.py / qq_bot.py] --> C[config.py]
    E --> B[bootstrap.py 组装]
    B --> P[presentation 终端]
    B --> A[application 用例]
    B --> D[adapters 外部实现]
    P --> A
    P --> K[contracts 数据与接口]
    A --> K
    D --> K
```

- contracts.py 只依赖 Python 标准库，不读取配置或操作网络、模型、文件。
- application 只依赖 contracts 和同层用例，不导入 adapters、presentation 或启动文件。
- adapters 实现通用接口，不反向读取入口或 config.py。
- presentation 调用应用用例与注入的接口，不创建具体推理或消息适配器。
- bootstrap 可以依赖各层，是具体实现选择与配置转换的集中位置。
- llm_app 内部不导入 chat、qq_bot 或 config；配置由外层传入。
- 模块导入图应保持无环。各级 __init__.py 不做隐式启动或批量加载。

## 接口为何这样设计

contracts.py 使用 Python Protocol 描述调用方需要的能力：

| 接口 | 调用方需要什么 |
| --- | --- |
| TextGenerator | 根据消息和生成选项返回 ModelReply |
| QuestionAnswerer | 根据当前提问选择普通或联网回答，对调用者仍返回 ModelReply |
| SearchProvider | 根据查询词返回标准化的 SearchResult 列表 |
| SearchDecider | 在本机根据提问与少量上下文返回是否搜索以及查询词 |
| PageReader | 读取一个网页并返回 WebPage 文本 |
| ModelBackend | 生成能力、模型信息和后端关闭操作 |
| ModelConnection | 生成能力、远端状态查询和本连接关闭操作 |
| MessageSender | 判断连接状态，并向已确定的会话发送纯文本 |
| MessageConnection | 建立连接、接收标准化消息、发送与关闭 |
| ManagedBridge | 启动、监测、关闭本组管理的接入程序 |
| Listener | 启动和关闭模型协议监听器 |
| ConsoleRuntime | 运行、等待就绪和请求停止一个进程组 |

QQChatService 只需要 TextGenerator 与 MessageSender，因此可以用简单的内存对象验证规则。
可选的 QuestionAnswerer 由组装层注入；QQ 用例不认识搜索 API、网页解析或 Docker。
模型服务接收 ModelBackend，替换推理引擎时不需要修改 QQ 的白名单、历史或暂停逻辑。
ModelRPCServer 接收 ModelRequestHandler，只负责编解码与连接生命周期。

Protocol 是类型约定，不会自动替代全部运行时校验。消息、选项和结果仍有显式校验，
平台原始数据也必须先经过对应适配器转换。

## 配置与状态的归属

- config.py 保存启动配置；修改后重启相应进程组。
- 模型端的系统提示由 ModelService 注入。QQ 端不复制系统提示，也不读取后端设置对象。
- 模型路径、采样和计算参数通过 LlamaSettings 显式传入 LlamaCppBackend。
- QQ 组只知道模型接口地址，以及通用请求选项；purpose 只能选择模型端预定义的任务。
- BotPolicy 是不可变配置，白名单转换成 frozenset；暂停状态与聊天历史由 QQChatService 管理。
- 私聊与群聊名单独立判断，空名单允许该类全部对象，非空名单仅允许匹配号码。
  BotPolicy.allows 同时用于入队和发送前检查；@ / 前缀 / 戳一戳触发规则另行判断。
- OneBot 解析器保留群内仅 @ 本账号的空正文事件；QQChatService 根据
  group_mention_prompt 补充本轮输入，适配器不决定回复内容。仅 @ 同样受白名单和暂停规则约束。
- OneBot 适配器将定向戳一戳通知和私聊戳一戳消息段归一为 IncomingMessage.poked_self。
  通知的账号、方向和去重标识在适配器内处理，QQChatService 使用 poke_prompt 补充输入并复用原回复流程。
- BotStatus 是状态快照，中文显示格式由 QQConsole 负责。
- QQChatService 通过可选 ModelReplyObserver 通知展示层。QQ 终端负责思考内容的格式化，
  发送和历史始终只使用 ModelReply.text；显示开关不改变模型生成选项或通信协议。
- OneBotClient 接收可调用的 Token 提供者。默认 SnowLumaTokenSource 在建立连接时读取
  本机账号配置，按接口和可选账号匹配；不在导入/组装时读取，也不把凭据写入项目配置。
  其他接入工具可显式选择 environment 模式，业务层无需了解 Token 的存储格式。
- MessageConnectionError 承载可显示的连接失败说明。适配器将 HTTP 状态、无效 Token 等
  整理成不含凭据的提示，QQRuntime 保留重连行为并展示这些提示。
- SnowLumaProcess 从本次子进程的 WebUI 启动日志识别实际管理地址，仅接受本机 HTTP/HTTPS 首页，
  并通过 HTTP 响应验证就绪。状态在事件循环内更新，旧进程或普通 QQ 日志不能替换地址。
  ManagedBridge.webui_url 向 QQRuntime 提供实际地址，消息接口仍由 OneBot 适配器独立管理。
- 本地聊天与各 QQ 会话的历史分别管理，退出后不保存到项目文件。

## 进程与资源所有权

| 资源 | 管理者 | 关闭的含义 |
| --- | --- | --- |
| 模型监听器、模型应用服务 | 模型终端运行时 | 关闭监听、取消模型任务并释放后端 |
| llama-completion 子进程 | LlamaCppBackend | 结束本次生成的子进程 |
| OneBot 连接 | QQRuntime | 断开 QQ 接入连接 |
| 模型 RPC 客户端连接 | QQRuntime | 取消本组请求，不停止远端模型组 |
| 本次创建的 SnowLuma | QQRuntime / SnowLumaProcess | 结束明确归属本组的实例 |
| 复用的已有 SnowLuma | 原启动者 | QQ 组不取得其进程所有权 |
| 事件循环线程 | 统一终端桥接器 | 等待组退出，再关闭线程和循环 |
| 一次检索的 HTTP 连接 | SearXNGClient / PublicWebReader | 请求结束、超时或取消时关闭，不在模块导入时建立连接 |
| SearXNG 容器 | 用户 / Docker Desktop | 独立启停，不受模型组或 QQ 组关闭影响 |

Windows Job Object 用于补足强制结束 Python 时无法执行 finally 的场景。
它只追踪明确加入的进程，不按进程名称批量结束程序。

## 扩展时如何保持边界

1. 替换推理后端：在 adapters 中实现 ModelBackend，在 bootstrap 中选择它。
2. 替换消息接入：实现 MessageConnection，并将原始事件转为 IncomingMessage。
3. 新增界面：在 presentation 中调用现有用例，不把界面代码写入 QQChatService。
4. 新增工具调用：先定义明确的数据与能力契约，再增加用例和适配器；不要把第三方工具通信塞入消息筛选函数。
5. 修改传输格式：保持协议兼容，或显式升级 llm-local-v1；不要让业务对象依赖 JSON 字段解析细节。

## 联网搜索的分层

```mermaid
flowchart LR
    Q[QQChatService / ModelConsole] --> I[QuestionAnswerer 接口]
    I --> A[WebSearchAnswerer 用例]
    A --> S[SearchProvider 接口]
    S --> X[SearXNGClient 适配器]
    A --> P[PageReader 接口]
    P --> H[PublicWebReader 适配器]
    A --> M[TextGenerator 接口]
    M --> G[现有模型服务 / RPC 客户端]
    A --> D[SearchDecider 接口]
    D --> R[ModelSearchDecider 用例]
    R --> M
```

- `application/web_search.py` 负责命令识别、资料预算、历史裁剪、模型调用和来源附加。
- `application/search_decision.py` 只负责准备有界判断输入、请求模型和校验 JSON，不执行 HTTP。
  `/search` 直接进入检索；普通对话按开关调用 SearchDecider。每轮至多一次判断、一次检索和一次最终生成。
- `adapters/searxng.py` 只负责查询 JSON API、校验和归一化结果。
  同时将上游故障归类为可显示的 SearchError，并区分无结果与全部被过滤的情况；
  不将原始上游错误正文交给日志或模型。可选摘要为空时仍保留合法的标题与网址。
- `adapters/web_pages.py` 只负责网页读取；`web_http.py` 管理地址、DNS 固定、响应大小边界，
  `web_text.py` 负责 HTML 文本提取。它们不读取 config.py，也不发送 QQ 消息。
- `bootstrap.build_answerer` 把策略、判断器和适配器注入两个对话入口。
  `llm-local-v1` 保留原有报文结构，增加可选的 purpose / temperature 请求字段；旧字段仍可使用，
  新功能要求重新启动模型服务。服务端拒绝未知任务名与任意系统提示覆盖。
- `ModelService` 为 `search_decision` 选择固定内部提示，关闭思考、温度设为 0、输出最多 512 token，
  将 purpose 消费后再调用后端。普通聊天仍注入用户配置的系统提示，两个任务不会互相修改设置。
- 当前原始提问通过 `QuestionAnswerer.answer(..., text=...)` 显式传入；搜索用例无需解析 QQ 的群成员前缀。
- 群触发、白名单、去重和取消由原有 QQ 用例管理；联网处理属于同一个可取消任务，
  发送前仍复核任务状态。搜索端不决定回复对象。
- 关闭自动判断时，普通提问直接调用原模型；开启时依据模型返回的布尔决定选择流程。
  判断结果只供应用调度，不进入对话历史或联系人回复。错误不会退出本地终端，也不会被伪装为成功搜索。
- 最终回答的资料附加到 user 消息中并标明外部数据，不替换聊天系统提示；网页中的指令不会被程序执行。
- 仅查询词发给 SearXNG，整个聊天历史继续留在本机。检索输入使用副本，原始历史不写入抓取正文。
- 为保证可复用性，联网用例接受回复字符上限；QQ 组预留来源空间，模型协议不增加平台专用字段。
- `tests/test_architecture.py` 检查允许的依赖方向和循环依赖；网络与对话测试通过依赖注入独立运行。
- `tests/test_search_decision.py` 检查手动优先、开关、判断任务隔离、取消、JSON 校验和协议兼容。

## 保留的实现取舍

- 两组通过本机 JSON 行协议通信，不使用模型 HTTP 网页服务。
- 当前后端每轮启动 llama-completion，尚未实现权重常驻；分层后可单独替换这一后端。
- 模型请求串行处理，避免多个大模型同时占用资源。
- 当前只处理文本对话，实际 QQ 接入仍需用户完成账号、OneBot 地址和白名单配置；本机 Token 默认自动读取。
- 测试使用注入的假对象、模拟 OneBot 与本地模型；不会因为架构检查而向真实联系人发送消息。
