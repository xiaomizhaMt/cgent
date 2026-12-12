"""组装层：唯一决定使用哪个模型、消息适配器和终端界面的地方。

配置由外部入口显式传入，内部模块不反向导入 config.py 或 chat.py。
具体适配器按运行场景延迟导入，QQ 组不加载 Jinja2、GGUF 读取器或模型引擎。
"""

import asyncio
from dataclasses import replace
from .contracts import GenerationOptions


def console_log(message):
    print(message, flush=True)


def llama_settings(config, model_path):
    from .adapters.llama_cpp import LlamaSettings
    return LlamaSettings(
        model_path=model_path, work_dir=config.PROJECT_DIR, executable=config.LLAMA_EXE,
        context_size=config.NUM_CTX, max_tokens=config.NUM_PREDICT,
        thinking=config.THINK, reasoning_effort=config.REASONING_EFFORT,
        preserve_thinking=config.PRESERVE_THINKING, temperature=config.TEMPERATURE,
        top_p=config.TOP_P, top_k=config.TOP_K, min_p=config.MIN_P,
        gpu_layers=config.GPU_LAYERS, cpu_threads=config.CPU_THREADS,
        flash_attention=config.FLASH_ATTN, timeout=config.MODEL_TIMEOUT,
        keep_alive_seconds=getattr(config, "MODEL_KEEP_ALIVE_SECONDS", 60),
    )


def build_answerer(config, model, log=console_log, *, reply_char_limit=None, for_messages=False):
    """同一个回答策略用于本地终端和 QQ；搜索容器仍由用户独立启停。"""
    from .application.web_search import SearchPolicy, WebSearchAnswerer
    policy = SearchPolicy(
        enabled=getattr(config, "WEB_SEARCH_ENABLED", False) and getattr(config, "WEB_SEARCH_BUDGET_OK", True),
        unavailable_reason=("当前上下文留给搜索资料的空间不足，请调大上下文或减少输出上限。"
                            if not getattr(config, "WEB_SEARCH_BUDGET_OK", True) else ""),
        auto_search=getattr(config, "WEB_SEARCH_AUTO_ENABLED", False),
        command_prefix=getattr(config, "WEB_SEARCH_PREFIX", "/search"),
        max_query_chars=getattr(config, "WEB_SEARCH_MAX_QUERY_CHARS", 500),
        max_results=getattr(config, "WEB_SEARCH_MAX_RESULTS", 5),
        max_pages=getattr(config, "WEB_SEARCH_MAX_PAGES", 3),
        max_page_chars=getattr(config, "WEB_SEARCH_PAGE_CHARS", 2500),
        max_context_chars=getattr(config, "WEB_SEARCH_CONTEXT_CHARS", 6000),
        max_prompt_chars=getattr(config, "WEB_SEARCH_PROMPT_CHARS", 16000),
        retrieval_timeout=getattr(config, "WEB_SEARCH_TOTAL_TIMEOUT", 35.0),
    )
    search = reader = None
    if policy.enabled:
        from .adapters.searxng import SearXNGClient
        from .adapters.web_pages import PublicWebReader
        timeout = getattr(config, "WEB_SEARCH_REQUEST_TIMEOUT", 12.0)
        max_bytes = getattr(config, "WEB_SEARCH_MAX_BYTES", 1024 * 1024)
        search = SearXNGClient(
            config.SEARXNG_URL, timeout=timeout, max_bytes=max_bytes,
            language=getattr(config, "WEB_SEARCH_LANGUAGE", "zh-CN"), log=log,
        )
        if policy.max_pages:
            reader = PublicWebReader(timeout=timeout, max_bytes=max_bytes, max_chars=policy.max_page_chars)
    decider = None
    if policy.enabled and policy.auto_search:
        from .application.search_decision import DecisionPolicy, ModelSearchDecider
        decision_policy = DecisionPolicy(
            max_tokens=getattr(config, "WEB_SEARCH_DECISION_MAX_TOKENS", 192),
            timeout=getattr(config, "WEB_SEARCH_DECISION_TIMEOUT", 90.0),
            context_chars=getattr(config, "WEB_SEARCH_DECISION_CONTEXT_CHARS", 4000),
            max_query_chars=policy.max_query_chars,
        )
        if decision_policy.context_chars > policy.max_prompt_chars:
            raise ValueError("联网判断上下文不能超过 WEB_SEARCH_PROMPT_CHARS。")
        decider = ModelSearchDecider(model, decision_policy, for_messages=for_messages)
    return WebSearchAnswerer(model, search, reader, policy, log,
                            reply_char_limit=reply_char_limit, decider=decider)


def desktop_route(config, backend, vault):
    from .adapters.lazy_llama import DeferredLlama
    from .adapters.provider_route import ProviderRoute
    from .adapters.gguf import resolve_model_path
    from pathlib import Path

    light = None
    name = getattr(config, "LIGHT_MODEL_FILE", "")
    if name:
        root = Path(config.MODELS_DIR).resolve()
        path = resolve_model_path(name, root)
        if path.is_relative_to(root) and path.is_file() and path != resolve_model_path(config.MODEL_FILE, root):
            light = DeferredLlama(replace(
                llama_settings(config, path), context_size=min(config.NUM_CTX, 16384),
                max_tokens=min(config.NUM_PREDICT, 512), gpu_layers="auto", thinking=False,
            ))
    return ProviderRoute(backend, vault, light)


def build_model_service(config, model_path, *, reply_persona=None, vault=None):
    from .adapters.llama_cpp import LlamaCppBackend
    from .application.models import ModelService
    if reply_persona is None:
        from .adapters.assistant_store import DesktopStore
        reply_persona=DesktopStore(config.PROJECT_DIR/".assistant-runtime").reply_persona
    settings=llama_settings(config, model_path)
    if vault and vault.remote:
        from .adapters.lazy_llama import DeferredLlama
        backend=DeferredLlama(settings)
    else:backend=LlamaCppBackend(settings)
    if vault:
        backend = desktop_route(config, backend, vault)
    return ModelService(backend, config.SYSTEM_PROMPT, config.MODEL_QUEUE_LIMIT, reply_persona=reply_persona)


def build_model_console(config, model_path, log=console_log):
    from .adapters.model_rpc import ModelRPCServer
    from .presentation.model_console import ModelConsole
    service = build_model_service(config, model_path)
    listener = ModelRPCServer(service, config.MODEL_HOST, config.MODEL_PORT)
    return ModelConsole(service, listener, f"{config.MODEL_HOST}:{config.MODEL_PORT}", log,
                        answerer=build_answerer(config, service, log))


def run_chat(config, *, read_line=None, log=console_log):
    from .adapters.gguf import list_models, resolve_model_path
    from .presentation.model_console import choose_model
    model_path = resolve_model_path(config.MODEL_FILE, config.MODELS_DIR)
    if config.SELECT_MODEL_ON_START:
        model_path = choose_model(list_models(config.MODELS_DIR, model_path), model_path,
                                  config.MODELS_DIR, read_line=read_line, log=log)
    if model_path is None:
        return 0
    log(f"\n模型：{model_path.name}")
    log(f"上下文：{config.NUM_CTX} token | 输出上限：{config.NUM_PREDICT} token")
    log(f"思考：{'开启' if config.THINK else '关闭'} | GPU 层数：{config.GPU_LAYERS}")
    if config.SHARE_MODEL_SERVICE:
        build_model_console(config, model_path, log).start_console(read_line=read_line)
        return 0
    from .adapters.native_cli import run_native_chat
    return run_native_chat(llama_settings(config, model_path), config.SYSTEM_PROMPT,
                           simple_io=config.SIMPLE_IO, debug=config.DEBUG, log=log)


def bot_policy(config):
    from .application.qq_chat import BotPolicy

    def allowlist(name):
        # 未提供配置或显式留空都表示不限制该类对象；格式错误仍应报错。
        value = getattr(config, name, ())
        if value is None or isinstance(value, dict) and not value:
            return frozenset()
        if not isinstance(value, (set, frozenset, list, tuple)):
            raise ValueError(f"{name} 请填写号码集合，例如 {{123456789}}；set() 表示允许全部。")
        return frozenset(value)

    return BotPolicy(
        private_ids=allowlist("ALLOWED_PRIVATE_IDS"), group_ids=allowlist("ALLOWED_GROUP_IDS"),
        dry_run=config.DRY_RUN, initially_enabled=config.AUTO_REPLY_ENABLED,
        group_prefix=config.GROUP_TRIGGER_PREFIX, private_prefix=config.PRIVATE_TRIGGER_PREFIX,
        group_mention_prompt=config.GROUP_MENTION_PROMPT,
        poke_prompt=config.POKE_PROMPT,
        manual_takeover=config.AUTO_PAUSE_ON_MANUAL, reply_prefix=config.REPLY_PREFIX,
        max_input_chars=config.MAX_INPUT_CHARS, max_reply_chars=config.MAX_REPLY_CHARS,
        history_turns=config.MAX_HISTORY_TURNS, history_chars=config.MAX_HISTORY_CHARS,
        queue_size=config.MAX_QUEUE_SIZE, max_event_age=config.MAX_EVENT_AGE,
        reply_interval=config.MIN_REPLY_INTERVAL, expected_self_id=config.EXPECTED_SELF_ID,
    )


def build_qq_runtime(config, *, demo=False, log=console_log, on_incoming=None, autoload=None):
    from .application.qq_chat import QQChatService
    from .application.qq_runtime import QQRuntime
    policy = bot_policy(config)
    setup_only = not demo and not config.ONEBOT_WS_URL
    if setup_only and not config.AUTO_START_SNOWLUMA:
        raise ValueError("请先填写 config.py 的 ONEBOT_WS_URL，或开启 AUTO_START_SNOWLUMA 进行配置。")
    model = gateway = chat = bridge = None
    if not setup_only:
        from .adapters.model_rpc import ModelRPCClient
        model = ModelRPCClient(
            config.MODEL_HOST, config.MODEL_PORT,
            options=GenerationOptions(config.BOT_THINK, config.BOT_MAX_TOKENS, "message_reply"),
            timeout=config.QQ_MODEL_TIMEOUT,
        )
        if demo:
            from .adapters.demo import DemoMessageConnection
            gateway = DemoMessageConnection()
            policy = replace(policy, private_ids=frozenset({10001}), group_ids=frozenset(),
                             dry_run=True, expected_self_id=None, private_prefix="")
        else:
            from .adapters.onebot import OneBotClient
            token_source = config.ONEBOT_TOKEN_SOURCE
            if token_source == "snowluma":
                from .adapters.snowluma_token import SnowLumaTokenSource
                # 注入读取函数，而不是在组装时读取 Token：接入程序稍后才启动。
                provider = SnowLumaTokenSource(
                    config.SNOWLUMA_DIR, config.ONEBOT_WS_URL, config.EXPECTED_SELF_ID, log,
                )
                gateway = OneBotClient(config.ONEBOT_WS_URL, token_provider=provider)
            elif token_source == "environment":
                gateway = OneBotClient(config.ONEBOT_WS_URL, config.ONEBOT_TOKEN)
            else:
                raise ValueError("ONEBOT_TOKEN_SOURCE 只能填写 snowluma 或 environment。")
        on_model_reply = None
        if config.BOT_SHOW_THINKING:
            from .presentation.qq_console import make_thinking_logger
            on_model_reply = make_thinking_logger(log, thinking_requested=config.BOT_THINK)
        answerer = build_answerer(
            config, model, log, reply_char_limit=policy.max_reply_chars - len(policy.reply_prefix), for_messages=True,
        )
        if answerer.policy.enabled and answerer.command_prefix in {policy.group_prefix, policy.private_prefix}:
            raise ValueError("WEB_SEARCH_PREFIX 不能与 QQ 私聊或群聊的触发前缀相同。")
        chat = QQChatService(model, gateway, policy, log, on_model_reply=on_model_reply, answerer=answerer,
                             on_incoming=on_incoming)
    if not demo and config.AUTO_START_SNOWLUMA:
        from .adapters.snowluma import SnowLumaProcess
        bridge = SnowLumaProcess(config.SNOWLUMA_DIR, config.SNOWLUMA_WEBUI_URL, log, autoload=autoload)
    return QQRuntime(chat, model, gateway, bridge, demo=demo,
                     webui_url=config.SNOWLUMA_WEBUI_URL, log=log)


def run_qq(config, *, demo=False, message=None, read_line=None, log=console_log):
    from .presentation.qq_console import QQConsole, demo_once
    from .adapters.instance_lock import InstanceLock
    from contextlib import nullcontext
    with (nullcontext() if demo else InstanceLock(config.PROJECT_DIR, "onebot")):
        runtime = build_qq_runtime(config, demo=demo, log=log)
        if message is not None:
            if not demo:
                raise ValueError("--message 仅用于 --demo。")
            asyncio.run(demo_once(runtime, message))
        else:
            QQConsole(runtime, log).start_console(read_line=read_line)
    return 0
