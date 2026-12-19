from collections.abc import AsyncIterator
from typing import Any, cast

from openai import AsyncOpenAI, BadRequestError, omit
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam
from pydantic import BaseModel

from tapehead.delta import Delta, ReasoningDelta, TextDelta, ToolCallDelta, UsageDelta
from tapehead.message import AssistantMessage, Message, SystemMessage, ToolMessage, UserMessage
from tapehead.model import ContextOverflow, Model
from tapehead.tool import ToolDefinition


def to_openai(message: Message) -> ChatCompletionMessageParam:
    """把回放得出的消息转成 OpenAI 的消息, vLLM 的推理在 reasoning 字段, 也从这个字段回传"""

    match message:
        case SystemMessage(content=content):
            return {"role": "system", "content": content}
        case UserMessage(content=content):
            return {"role": "user", "content": content}
        case AssistantMessage(content=content, reasoning=reasoning, tool_calls=calls):
            assistant: dict[str, Any] = {"role": "assistant", "content": content}
            if reasoning:
                assistant["reasoning"] = reasoning
            if calls:
                assistant["tool_calls"] = [
                    {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
                    for call in calls
                ]
            # NOTE reasoning 不在 OpenAI 的类型里
            return cast("ChatCompletionMessageParam", assistant)
        case ToolMessage(call_id=call_id, content=content):
            return {"role": "tool", "tool_call_id": call_id, "content": content}


def to_openai_tool(definition: ToolDefinition) -> ChatCompletionToolParam:
    """把工具定义转成 OpenAI 的函数工具"""

    return {
        "type": "function",
        "function": {"name": definition.name, "description": definition.description, "parameters": definition.parameters},
    }


def vllm(
    client: AsyncOpenAI, name: str, *, response_format: type[BaseModel] | dict[str, Any] | None = None, **params: Any
) -> Model:
    """vLLM 上的一个模型, 走它的 OpenAI 兼容接口

    参数
    - client: OpenAI 客户端, 由宿主提供和关闭
    - name: 模型名
    - response_format: 输出约束, 给 pydantic 的类型时按它的 JSON Schema 约束输出, 给字典时原样交给请求,
      带着约束的那一步模型发不出工具调用
    - params: 每次生成都带上的请求参数, 原样交给 chat.completions.create, 如 max_tokens 和 extra_body
    """

    if isinstance(response_format, type):
        schema = {"name": response_format.__name__, "schema": response_format.model_json_schema()}
        params["response_format"] = {"type": "json_schema", "json_schema": schema}
    elif response_format is not None:
        params["response_format"] = response_format

    async def generate(messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        try:
            chunks = await client.chat.completions.create(
                model=name,
                messages=[to_openai(message) for message in messages],
                tools=[to_openai_tool(definition) for definition in tools] or omit,
                stream=True,
                stream_options={"include_usage": True},
                **params,
            )
        except BadRequestError as error:
            if error.code == "context_length_exceeded" or "maximum context length" in error.message:
                raise ContextOverflow(error.message) from error
            raise
        # NOTE 上游只在工具调用的第一片给 id, 之后只给 index
        call_ids: dict[int, str] = {}
        async for chunk in chunks:
            if usage := chunk.usage:
                details = usage.prompt_tokens_details
                cached = details.cached_tokens if details else None
                yield UsageDelta(
                    input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens, cached_tokens=cached or 0
                )
            for choice in chunk.choices:
                delta = choice.delta
                # NOTE reasoning 是 vLLM 的扩展字段, 不在 OpenAI 的类型里
                if reasoning := (delta.model_extra or {}).get("reasoning"):
                    yield ReasoningDelta(chunk=reasoning)
                if delta.content:
                    yield TextDelta(chunk=delta.content)
                for call in delta.tool_calls or []:
                    call_id = call_ids.setdefault(call.index, call.id or "")
                    function = call.function
                    yield ToolCallDelta(
                        id=call_id,
                        name=function.name if function else None,
                        chunk=(function.arguments if function else None) or "",
                    )

    return generate
