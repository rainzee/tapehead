from collections.abc import AsyncIterator
from typing import Protocol, Self

from msgspec import Struct

from tapehead.event import Generated, Yielded
from tapehead.head import Head, StreamItem
from tapehead.tape import Frame, Tape


class Output(Protocol):
    """输出的类型, 只约定形状, pydantic 的 BaseModel 就合乎它"""

    @classmethod
    def model_validate_json(cls, json_data: str, *, strict: bool) -> Self:
        """从 JSON 文本得到一个实例, 不合类型时抛出 ValueError

        参数
        - json_data: 模型给出的正文, 未经校验
        - strict: 总是 True, 不做隐式转换
        """
        ...


class Structured[T: Output](Struct, frozen=True):
    """一轮正常结束时, 模型最后一次生成的正文按类型校验后的结果, 不落带"""

    value: T


class InvalidOutput(Exception):
    """一轮没有给出合乎类型的输出, 校验不过时 __cause__ 是输出的类型抛出的异常"""

    def __init__(self, text: str) -> None:
        """
        参数
        - text: 模型最后一次生成的正文, 原样保留
        """

        super().__init__("模型的输出不合类型")
        self.text = text


async def structured[T: Output](
    stream: AsyncIterator[StreamItem], output: type[T]
) -> AsyncIterator[StreamItem | Structured[T]]:
    """包在 Head.run 交出的流外面, 一轮正常结束时在末尾多交出一条 Structured

    帧和增量原样交出, 校验是严格的, 不做隐式转换, 校验不过时抛出 InvalidOutput, 这时 Yielded 已经落带,
    一轮没有正常结束时不交出 Structured, 也不抛出

    参数
    - stream: Head.run 交出的流
    - output: 输出的类型, 模型最后一次生成的正文按它校验
    """

    text = ""
    async for item in stream:
        yield item
        match item:
            case Frame(event=Generated(message=message)):
                text = message.content
            case Frame(event=Yielded(reason="completed")):
                try:
                    value = output.model_validate_json(text, strict=True)
                except ValueError as error:
                    raise InvalidOutput(text) from error
                yield Structured(value=value)


async def once[T: Output](head: Head, tape: Tape, prompt: str, output: type[T]) -> T:
    """在磁带上跑一轮, 返回按类型校验过的输出

    校验不过, 或者这一轮没有正常结束时抛出 InvalidOutput, 模型调用本身的失败原样抛出,
    不想保存这一轮时给一盘内存介质上的带

    参数
    - head: 磁头, 它的模型应当带着与 output 一致的输出约束
    - tape: 磁带, 这一轮录在它上面
    - prompt: 用户输入
    - output: 输出的类型
    """

    text = ""
    value: T | None = None
    async for item in structured(head.run(tape, prompt), output):
        match item:
            case Structured(value=found):
                value = found
            case Frame(event=Generated(message=message)):
                text = message.content

    if value is None:
        raise InvalidOutput(text)

    return value
