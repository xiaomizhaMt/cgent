"""项目配置的唯一入口：修改后重启对应进程组。

此文件只保存配置和读取环境变量，不创建模型、网络连接或子进程。
模型组和 QQ 组仍分别运行 chat.py 与 qq_bot.py。
"""
import os
import json
from pathlib import Path

# 一、模型与本地聊天：修改参数后重启 chat.py。
PROJECT_DIR = Path(__file__).resolve().parent  # 项目根目录，不受终端工作路径影响。
MODELS_DIR = PROJECT_DIR.parent / "models"  # 模型保留在 cgent 的同级目录，设置页可更换。

_bundled_llama = PROJECT_DIR / "tools" / "llama-b13024-vulkan" / "llama-completion.exe"
_app_llama = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WindowsApps/llama.exe"
LLAMA_EXE = str(_app_llama) if _app_llama.is_file() else str(_bundled_llama) if _bundled_llama.is_file() else "llama-completion"
MODEL_FILE = "Qwen4-35B-A3B-UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
SELECT_MODEL_ON_START = True  # 启动时显示模型选择菜单。
SHARE_MODEL_SERVICE = True  # True 提供 QQ 模型接口；False 仅原生终端聊天。
MODEL_HOST = "127.0.0.1"  # 模型接口只监听本机。
MODEL_PORT = 8766  # 模型 JSON 接口端口，不是网页端口。
MODEL_TIMEOUT = 3600.0  # 单轮模型生成超时（秒）。
MODEL_KEEP_ALIVE_SECONDS = 60  # 连续推理复用本机模型，空闲后卸载权重。设为 0 使用逐次启动模式。
LIGHT_MODEL_FILE = ""  # 由桌面设置显式选定分类模型，留空使用主模型。
MODEL_QUEUE_LIMIT = 8  # 模型请求总数上限。

# 本地聊天和 QQ 共用的系统提示，影响角色与风格。
SYSTEM_PROMPT = '请用简体中文清楚地回答问题。'  # 本机取值可由忽略上传的 config.local.json 覆盖。

# 上下文容纳系统提示、历史、输入和新输出；token 不等于字符。
NUM_CTX = 98304  # 总上下文 token 数，其他容量按此联动。
NUM_PREDICT = NUM_CTX // 4  # 本地生成 token 上限，思考与回答共用。

THINK = True  # 本地终端的思考开关；QQ 使用 BOT_THINK。
REASONING_EFFORT = None  # 思考强度，需模板支持；None 使用默认。
PRESERVE_THINKING = False  # 历史思考的模板选项；当前程序仅保存历史最终回答。

# 采样参数由本地聊天和 QQ 共用，不修改模型权重。
TEMPERATURE = 1.0  # 随机性；越高通常越发散。
TOP_P = 0.95  # 累计概率筛选；1 表示关闭此限制。
TOP_K = 20  # 保留最高概率的 K 个候选；0 表示关闭。
MIN_P = 0.0  # 相对最高概率的筛选阈值；0 表示关闭。

# 模型加载与计算。
GPU_LAYERS = "auto"  # auto 自动分配；0 使用 CPU；整数指定层数。
CPU_THREADS = None  # CPU 计算线程数；None 自动选择，与 QQ 账号数无关。
FLASH_ATTN = "auto"  # Flash Attention：auto / on / off。

# 以下两项仅用于原生终端模式（SHARE_MODEL_SERVICE=False）。
SIMPLE_IO = True  # 使用基础终端输入输出。
DEBUG = False  # 打印详细命令、加载日志和性能统计。

# 二、QQ 与 SnowLuma：修改参数后重启 qq_bot.py。
AUTO_START_SNOWLUMA = True  # 自动管理本组的 SnowLuma 进程。
SNOWLUMA_DIR = PROJECT_DIR / "tools" / "SnowLuma-v1.14.15-win-x64"  # SnowLuma 安装目录。
SNOWLUMA_WEBUI_URL = "http://127.0.0.1:5099"  # 期望管理地址；自动换端口时跟随启动日志。
ONEBOT_WS_URL = 'ws://127.0.0.1:3001/'  # 本机取值可由忽略上传的 config.local.json 覆盖。
ONEBOT_TOKEN_SOURCE = "snowluma"  # snowluma 自动读本机 Token；environment 读环境变量。
ONEBOT_TOKEN = os.environ.get("QQ_ONEBOT_TOKEN", "")  # 仅 environment 模式使用，不要填写示例提示文字。
EXPECTED_SELF_ID = None  # 本机取值可由忽略上传的 config.local.json 覆盖。

# 私聊和群聊分别判断：留空允许全部，填写则限制范围。
ALLOWED_PRIVATE_IDS = set()  # 本机取值可由忽略上传的 config.local.json 覆盖。
ALLOWED_GROUP_IDS = set()  # 本机取值可由忽略上传的 config.local.json 覆盖。
DRY_RUN = True  # 本机取值可由忽略上传的 config.local.json 覆盖。
AUTO_REPLY_ENABLED = False  # 本机取值可由忽略上传的 config.local.json 覆盖。

GROUP_TRIGGER_PREFIX = "/ai"  # 群聊需明确 @ 本账号；此时可在正文前加此前缀。
# 仅 @ 时补给模型的输入；空字符串关闭仅 @ 触发。
GROUP_MENTION_PROMPT = "对方在群聊中 @ 了你，没有附加文字。请根据当前聊天上下文简短回应。"
# 被戳且无附言时的模型输入；空字符串关闭戳触发。
POKE_PROMPT = "对方戳了戳你，请根据当前聊天上下文简短回应。"
PRIVATE_TRIGGER_PREFIX = ""  # 私聊文字触发前缀；空字符串无需前缀。
AUTO_PAUSE_ON_MANUAL = False  # True 时，本人手动发言会暂停该会话。
REPLY_PREFIX = ""  # QQ 回复前缀；空字符串取消。

# QQ 思考与显示独立控制；完整生成后才显示思考内容。
BOT_THINK = False  # QQ 请求的思考开关，不影响本地终端。
BOT_SHOW_THINKING = True  # 在 QQ 终端显示思考，不发给联系人。
BOT_MAX_TOKENS = NUM_PREDICT  # QQ 生成 token 上限，默认跟随 NUM_PREDICT。
QQ_MODEL_TIMEOUT = MODEL_TIMEOUT + 240.0  # QQ 等待超时（秒），大于模型生成超时。

# 字符长度限制与生成 token 预算分别生效。
MAX_INPUT_CHARS = NUM_CTX // 16  # 单条提问字符上限，超出则忽略。
MAX_REPLY_CHARS = MAX_INPUT_CHARS  # QQ 发送字符上限（含前缀），超出则截断。

# QQ 历史按会话保存，超限删除最旧整轮；重启 QQ 组或 /clear 清空。
MAX_HISTORY_TURNS = NUM_CTX // 1024  # 最近问答轮数上限，一问一答算一轮。
MAX_HISTORY_CHARS = MAX_INPUT_CHARS * 3 // 2  # 历史字符上限；系统提示与当前新消息另计。

MAX_QUEUE_SIZE = 8  # QQ 等待队列上限，满后忽略新任务。
MAX_EVENT_AGE = QQ_MODEL_TIMEOUT + 600.0  # 消息/任务有效期（秒），大于 QQ 等待超时。
MIN_REPLY_INTERVAL = 2.0  # 同一会话两次回复的最小间隔（秒）。

# 联网搜索：/search 直接检索；普通对话可让模型判断。SearXNG 独立启停。
WEB_SEARCH_ENABLED = True
WEB_SEARCH_AUTO_ENABLED = True  # False 时保留 /search，普通聊天不做联网判断。
WEB_SEARCH_PREFIX = "/search"
SEARXNG_URL = "http://127.0.0.1:8888"
WEB_SEARCH_LANGUAGE = "zh-CN"
WEB_SEARCH_MAX_RESULTS = 5  # 最多参考的来源数量，1～10。
WEB_SEARCH_MAX_PAGES = 3  # 读取前几条网页正文；0 表示只用搜索摘要。
WEB_SEARCH_MAX_QUERY_CHARS = 500  # 检索词上限；自动模式由模型提取关键词。
WEB_SEARCH_PAGE_CHARS = 2500  # 每篇网页保留的正文字符数。
WEB_SEARCH_CONTEXT_CHARS = 6000  # 本轮资料总字符数，包含标题、网址和 JSON。
WEB_SEARCH_PROMPT_CHARS = (NUM_CTX - max(NUM_PREDICT, BOT_MAX_TOKENS)) // 4 - len(SYSTEM_PROMPT) - 1024  # 预留生成和模板空间；超限裁剪旧历史。
WEB_SEARCH_REQUEST_TIMEOUT = 12.0  # 单次搜索/网页请求超时，秒。
WEB_SEARCH_TOTAL_TIMEOUT = 35.0  # 整轮检索超时，不包含模型生成时间。
WEB_SEARCH_MAX_BYTES = 1024 * 1024  # 单个 HTTP 响应上限，1 MB。

# 自动判断关闭思考、温度为 0；最终回答仍用原有配置。
WEB_SEARCH_DECISION_MAX_TOKENS = 192  # 短 JSON 判断，支持 32～512。
WEB_SEARCH_DECISION_TIMEOUT = 90.0  # 包含等待模型的时间，秒。
WEB_SEARCH_DECISION_CONTEXT_CHARS = min(4000, WEB_SEARCH_PROMPT_CHARS)  # 本机判断使用的当前问题和少量历史。

# 桌面助手的视觉模型和 projector 须来自同一型号；文本模型仍由 MODEL_FILE 指定。
DESKTOP_VISION_MODEL = MODELS_DIR / "Qwen3.5-4B-Q4_K_M.gguf"
DESKTOP_VISION_PROJECTOR = MODELS_DIR / "mmproj-Qwen3.5-4B-F16.gguf"

# 项目模板可以上传。个人 QQ 号、人设和设置面板保存的覆盖值保留在本机。
_local_path = PROJECT_DIR / "config.local.json"
_local = json.loads(_local_path.read_text(encoding="utf-8-sig")) if _local_path.is_file() else {}
for _name in ("EXPECTED_SELF_ID", "SYSTEM_PROMPT", "DRY_RUN", "AUTO_REPLY_ENABLED", "ONEBOT_WS_URL", "MODEL_KEEP_ALIVE_SECONDS", "LIGHT_MODEL_FILE",
              "ALLOWED_PRIVATE_IDS", "ALLOWED_GROUP_IDS", "AUTO_PAUSE_ON_MANUAL", "REPLY_PREFIX"):
    if _name in _local:
        globals()[_name] = _local[_name]
from llm_app.model_preferences import FIELDS, overlay_model_profile
overlay_model_profile(globals(), _local.get("model_profile"))
from llm_app.adapters.llama_presets import LlamaPresets
LLAMA_PRESETS_DIR = Path.home() / ".llama"
SYNC_LLAMA_UI = _local.get("sync_llama_ui", True) is True
if SYNC_LLAMA_UI:
    _profile = {k: globals()[k] for k in FIELDS}
    _shared = LlamaPresets(LLAMA_PRESETS_DIR).read(MODELS_DIR / MODEL_FILE)
    if _shared:
        _profile.update(_shared)
        if "NUM_PREDICT" not in _shared:
            _profile["NUM_PREDICT"] = min(_profile["NUM_PREDICT"], max(32, _profile["NUM_CTX"] // 4))
        overlay_model_profile(globals(), _profile)
