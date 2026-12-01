from collections.abc import AsyncIterator
from typing import Any, cast

from openai import AsyncOpenAI, BadRequestError, omit
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam

from tapehead.delta import Delta, ReasoningDelta, TextDelta, ToolCallDelta, UsageDelta
from tapehead.message import AssistantMessage, Message, SystemMessage, ToolMessage, UserMessage
from tapehead.provider import ContextOverflow
from tapehead.tool import ToolDefinition


def to_openai(message: Message) -> ChatCompletionMessageParam:
    """把回放得出的消息转成 OpenAI 的消息, 推理从 reasoning 字段来, 也从这个字段回传"""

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


class OpenAIProvider:
    """OpenAI 兼容接口的模型提供方, 按内网网关的现实写成: vLLM 部署, 推理收发都在 reasoning 字段"""

    def __init__(self, client: AsyncOpenAI, model: str, **params: Any) -> None:
        """
        参数
        - client: OpenAI 客户端, 由宿主提供和关闭
        - model: 模型名
        - params: 每次调用都带上的请求参数, 原样交给 chat.completions.create, 如 max_tokens 和 extra_body
        """

        self.client = client
        self.model = model
        self.params = params

    async def stream(self, messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        try:
            chunks = await self.client.chat.completions.create(
                model=self.model,
                messages=[to_openai(message) for message in messages],
                tools=[to_openai_tool(definition) for definition in tools] or omit,
                stream=True,
                stream_options={"include_usage": True},
                **self.params,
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
                    name = call.function.name if call.function else None
                    arguments = call.function.arguments if call.function else None
                    yield ToolCallDelta(id=call_id, name=name, chunk=arguments or "")
