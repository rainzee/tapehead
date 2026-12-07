from collections.abc import AsyncIterator, Callable

from tapehead.delta import Delta
from tapehead.message import Message
from tapehead.tool import ToolDefinition

type Model = Callable[[list[Message], list[ToolDefinition]], AsyncIterator[Delta]]
"""模型, 一个函数: 给它从磁带回放得出的上下文和可用的工具定义, 它流出一次生成的增量

用量作为 UsageDelta 给出, 工具调用的每一片增量都带 id, 输入超出窗口时抛出 ContextOverflow,
实现在 tapehead.models 下, 宿主也可以自己写一个 async 生成器函数
"""


class ContextOverflow(Exception):
    """服务端明确报告输入超出上下文窗口, 只在服务端给出这一信号时抛出, 不靠猜测"""
