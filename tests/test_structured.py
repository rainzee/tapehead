from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from tapehead import (
    Delta,
    Frame,
    Head,
    Message,
    Model,
    Silo,
    TextDelta,
    ToolCallDelta,
    tool,
)
from tapehead.event import Yielded
from tapehead.media.mem import MemMedium
from tapehead.models.vllm import vllm
from tapehead.structured import InvalidOutput, Structured, once, structured
from tapehead.tape import Tape
from tapehead.tool import ToolDefinition


class Weather(BaseModel):
    city: str
    celsius: float


def saying(*texts: str) -> Model:
    """每次调用依次说出一段正文的模型, 正文拆成两片增量"""

    remaining = list(texts)

    async def generate(messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        text = remaining.pop(0)
        yield TextDelta(chunk=text[:5])
        yield TextDelta(chunk=text[5:])

    return generate


async def blank() -> Tape:
    return await Silo(MemMedium()).create("once")


@pytest.mark.asyncio
async def test_once_returns_the_validated_output() -> None:
    """一轮正常结束, 正文合乎类型, 得到的就是那个类型的实例"""

    weather = await once(Head(saying('{"city": "上海", "celsius": 21.5}')), await blank(), "上海天气", Weather)

    assert weather == Weather(city="上海", celsius=21.5)


@pytest.mark.asyncio
async def test_structured_passes_everything_through_and_ends_with_the_output() -> None:
    """帧和增量原样交出, Structured 排在 Yielded 之后, 是最后一条"""

    head = Head(saying('{"city": "上海", "celsius": 21}'))
    tape = await blank()
    items = [item async for item in structured(head.run(tape, "上海天气"), Weather)]

    assert items[-1] == Structured(value=Weather(city="上海", celsius=21.0))
    assert [item for item in items if isinstance(item, Frame)] == await tape.read()
    assert "".join(item.chunk for item in items if isinstance(item, TextDelta)) == '{"city": "上海", "celsius": 21}'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        '{"city": "上海", "celsius": "21.5"}',
        '{"city": "上海"}',
        '{"city": "上海", "celsius": 21.',
        "上海今天 21.5 度",
    ],
)
async def test_output_that_does_not_fit_raises_with_the_raw_text(text: str) -> None:
    """不做隐式转换, 字符串不能当数字, 缺字段, 被截断, 不是 JSON 都算不合类型, 原文留在异常上, 带是完整的"""

    tape = await blank()
    with pytest.raises(InvalidOutput) as raised:
        await once(Head(saying(text)), tape, "上海天气", Weather)

    assert raised.value.text == text
    assert isinstance(raised.value.__cause__, ValidationError)
    assert (await tape.read())[-1].event == Yielded(reason="completed")


@pytest.mark.asyncio
async def test_a_turn_that_does_not_complete_has_no_output() -> None:
    """步数用完时模型还在调工具, structured 不交出 Structured 也不抛出, once 没有东西可返回所以抛出"""

    @tool
    async def lookup(city: str) -> str:
        """查天气"""

        return "晴"

    async def calling(messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        yield ToolCallDelta(id=f"call_{len(messages)}", name="lookup", chunk='{"city": "上海"}')

    head = Head(calling, tools=[lookup], max_steps=1)
    items = [item async for item in structured(head.run(await blank(), "上海天气"), Weather)]

    assert not any(isinstance(item, Structured) for item in items)
    with pytest.raises(InvalidOutput) as raised:
        await once(head, await blank(), "上海天气", Weather)
    assert raised.value.__cause__ is None


@pytest.mark.asyncio
async def test_a_failing_model_raises_its_own_error() -> None:
    """模型调用本身的失败原样抛出, 不包成 InvalidOutput"""

    async def failing(messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        raise ConnectionError("上游断开")
        yield

    with pytest.raises(ConnectionError):
        await once(Head(failing), await blank(), "上海天气", Weather)


class Completions:
    """记下请求参数的假接口, 流里什么都没有"""

    def __init__(self) -> None:
        self.request: dict[str, Any] = {}

    async def create(self, **request: Any) -> AsyncIterator[Any]:
        self.request = request

        async def chunks() -> AsyncIterator[Any]:
            return
            yield

        return chunks()


class Chat:
    def __init__(self) -> None:
        self.completions = Completions()


class Client:
    def __init__(self) -> None:
        self.chat = Chat()


async def request_of(**params: Any) -> dict[str, Any]:
    """用给定的参数造一个 vLLM 模型, 调用一次, 给出它发出的请求"""

    client = Client()
    async for _ in vllm(client, "qwen", **params)([], []):  # ty: ignore[invalid-argument-type]
        pass

    return client.chat.completions.request


@pytest.mark.asyncio
async def test_vllm_turns_a_type_into_a_json_schema_constraint() -> None:
    """给类型时按它的 JSON Schema 约束输出, 名字取类名"""

    request = await request_of(response_format=Weather, max_tokens=64)

    assert request["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Weather", "schema": Weather.model_json_schema()},
    }
    assert request["max_tokens"] == 64


@pytest.mark.asyncio
async def test_vllm_passes_a_dict_through_and_sends_nothing_by_default() -> None:
    """给字典时原样交给请求, 不给时请求里没有这个键"""

    assert (await request_of(response_format={"type": "json_object"}))["response_format"] == {"type": "json_object"}
    assert "response_format" not in await request_of()
