# 宿主接入

写给把 TapeHead 接进自己服务的人。1.0.0 之前，API、契约和磁带的格式都不承诺稳定。

## Provider

Provider 不在 TapeHead 里。推理字段叫什么，要不要回传，用量从哪里取，是每一家部署自己的事，内核不替任何一家做决定。

下面这份对接的是 OpenAI 兼容接口，取自第一个宿主，在 vLLM 部署的 Qwen 上跑通。照抄之后按自己的部署改。

```python
from collections.abc import AsyncIterator
from typing import Any, cast

from openai import AsyncOpenAI, omit
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam

from tapehead import (
    AssistantMessage,
    Delta,
    Message,
    ReasoningDelta,
    SystemMessage,
    TextDelta,
    ToolCallDelta,
    ToolDefinition,
    ToolMessage,
    UsageDelta,
    UserMessage,
)


def to_openai(message: Message) -> ChatCompletionMessageParam:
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
            return cast("ChatCompletionMessageParam", assistant)
        case ToolMessage(call_id=call_id, content=content):
            return {"role": "tool", "tool_call_id": call_id, "content": content}


def to_openai_tool(definition: ToolDefinition) -> ChatCompletionToolParam:
    return {
        "type": "function",
        "function": {"name": definition.name, "description": definition.description, "parameters": definition.parameters},
    }


class OpenAIProvider:
    def __init__(self, client: AsyncOpenAI, model: str) -> None:
        self.client = client
        self.model = model

    async def stream(self, messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
        chunks = await self.client.chat.completions.create(
            model=self.model,
            messages=[to_openai(message) for message in messages],
            tools=[to_openai_tool(definition) for definition in tools] or omit,
            stream=True,
            stream_options={"include_usage": True},
        )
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
                if reasoning := (delta.model_extra or {}).get("reasoning"):
                    yield ReasoningDelta(chunk=reasoning)
                if delta.content:
                    yield TextDelta(chunk=delta.content)
                for call in delta.tool_calls or []:
                    call_id = call_ids.setdefault(call.index, call.id or "")
                    name = call.function.name if call.function else None
                    arguments = call.function.arguments if call.function else None
                    yield ToolCallDelta(id=call_id, name=name, chunk=arguments or "")
```

容易错的几处：

| TapeHead | OpenAI 兼容接口 | 注意 |
|---|---|---|
| `AssistantMessage.reasoning` | 各家不同，vLLM 收发都是 `reasoning` | 不在 OpenAI 的类型里，是否回传、是否要额外的开关，由部署决定 |
| `AssistantMessage.tool_calls` | `tool_calls` | 为空时省略这个字段，不能传空数组 |
| 没有工具 | `tools` | 同样省略，不能传空数组 |
| `ToolCallDelta.id` | `delta.tool_calls[].id` | 上游只在第一片给 id，之后只给 `index`，Provider 要给每一片补上 id，漏了会把一次调用结算成好几个 |
| `UsageDelta` | `chunk.usage` | 要打开 `stream_options.include_usage`，`prompt_tokens_details` 经常没有 |
| `ContextOverflow` | 输入超出窗口的报错 | 只在服务端明确报告时抛出，怎么判别因部署而异，上面的实现没有做 |

## 同一盘 Tape 上的两个请求

单写保证两轮不会交错，但不替宿主决定谁让谁。

两个请求同时到达，后录入的一方在第一帧就得到 `TapeConflict`，这时还没有调用模型。先取流的第一项，再发响应头，就能把它变成一个正常的拒绝。

一轮正在运行时来了新请求，后来者接管：它把没结束的那一轮当作中断补写，然后开始自己的一轮。原来那一轮在下一次录入时得到 `TapeConflict`，流就此中断，它已经执行的工具不会撤回。

Tape 只记事实，分不清没结束的一轮是还在运行，还是进程已经崩溃。崩溃之后必须有人能接着录，所以后来者总能接管。

想让后来者被拒绝，需要知道谁还活着，那是状态，由宿主持有：一轮期间拿着一把以 Tape 名为键的锁，拿不到就拒绝。用数据库的会话级锁，进程崩溃时锁随连接释放，正好分清了上面那两种情况。

## 把 Frame 推给前端

Frame 和 Delta 可以原样编码后推给前端，回显历史时直接返回读出的 Frame。前端看到的就是事实本身，中间没有转换。

代价是前端跟着 TapeHead 的词汇走。1.0.0 之前词汇会变，变的时候前端一起变。不愿意承担，就在宿主里包一层自己的事件格式。
