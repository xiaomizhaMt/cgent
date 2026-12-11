"""只有最终的文本生成接收本轮补充要求。检索、规划和发件工具各自只执行一次。"""

from contextvars import ContextVar

guidance = ContextVar("cgent_turn_guidance", default=None)


async def generate_final(model, messages, options=None):
    generate = guidance.get()
    if generate is not None:
        return await generate(model, messages, options)
    return await model.generate(messages, options)
