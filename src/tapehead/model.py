from collections.abc import AsyncIterator
from typing import Protocol

from tapehead.delta import Delta
from tapehead.message import Message
from tapehead.tool import ToolDefinition


class ContextOverflow(Exception):
    """服务端明确报告输入超出上下文窗口, 只在服务端给出这一信号时抛出, 不靠猜测"""


class Model(Protocol):
    """模型, 内核只约定形状, 实现在 tapehead.models 下, 或由宿主提供"""

    def generate(self, messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        """生成一次, 以流的形式返回增量, 用量作为 UsageDelta 给出, 输入超出窗口时抛出 ContextOverflow

        参数
        - messages: 从磁带回放得出的上下文
        - tools: 这次调用可用的工具定义
        """
        ...
