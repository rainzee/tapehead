# 宿主接入

写给把 TapeHead 接进自己服务的人。1.0.0 之前，API、契约和磁带的格式都不承诺稳定。

## Model

Model 是一个函数：给它上下文和工具定义，它流出一次生成的增量。

内网的模型都部署在 vLLM 上，用 `vllm` 得到一个，随 `tapehead[vllm]` 安装：

```python
from openai import AsyncOpenAI

from tapehead import Head
from tapehead.models.vllm import vllm

client = AsyncOpenAI(base_url=..., api_key=...)
head = Head(vllm(client, "qwen", max_tokens=8192), tools=[...])
```

模型名之后的参数原样交给每一次请求，输出上限、`extra_body` 里的部署开关都从这里给。

别的服务，自己写一个 async 生成器函数，把上游的分块转成 Delta：

```python
async def model(messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
    async for chunk in ...:
        yield TextDelta(chunk=chunk)
```

工具调用的每一片增量都要带 id。输入超出窗口，而且服务端明确这样报告时，抛出 `ContextOverflow`。

## 结构化输出

一段输入进去，一个校验过的对象出来，用 `once`：

```python
from pydantic import BaseModel

from tapehead import Head, Silo
from tapehead.media.mem import MemMedium
from tapehead.structured import InvalidOutput, once


class Weather(BaseModel):
    city: str
    celsius: float


head = Head(vllm(client, "qwen", max_tokens=1024, response_format=Weather), system_prompt="从用户的描述里提取天气")


async def weather(text: str) -> Weather:
    tape = await Silo(MemMedium()).create("weather")
    try:
        return await once(head, tape, text, Weather)
    except InvalidOutput as invalid:
        log.error("模型输出不合类型", raw=invalid.text, cause=invalid.__cause__)
        raise
```

类型出现两次，各管一件事。给 `vllm` 的 `response_format`，让服务端按它的 JSON Schema 约束解码；给 `once` 的，在一轮结束后校验模型最后一次生成的正文。Head 不认识输出类型，两处由宿主保持一致。`response_format` 也可以给一个字典，原样交给请求。

校验是严格的，不做隐式转换，`"21.5"` 不能当 `float`。多余的字段收不收，由类型自己的配置决定。校验不过时抛出 `InvalidOutput`，`text` 是模型的原文，`__cause__` 是 pydantic 的 `ValidationError`；最常见的原因是输出被 `max_tokens` 截断。模型调用本身的失败照旧原样抛出。

Tape 总是要给的，存不存由介质决定。上面每次给一盘内存带，请求结束就丢，不要把 `MemMedium` 放在模块级共用，它会一直攒着。想留下这些调用用来比较模型和提示词，换成真实介质上的带。

还要增量时用 `structured`，它包在 `run` 交出的流外面，帧和增量原样交出，正常结束时在末尾多交出一条 `Structured`：

```python
async for item in structured(head.run(tape, prompt), Weather):
    match item:
        case TextDelta(chunk=chunk):
            print(chunk, end="")
        case Structured(value=weather):
            print(weather.celsius)
```

带着输出约束的那一步，模型发不出工具调用。要先调工具再给结论，就在同一盘带上用两个 Head：前一个带工具，后一个带约束。

## 磁带存进自己的数据库

宿主已经用 SQLAlchemy 管着业务表时，把 engine 和 `MetaData` 交给 `SqlalchemyMedium`，随 `tapehead[sqlalchemy]` 安装，驱动用宿主自己的：

```python
from tapehead import Silo
from tapehead.media.sqlalchemy import SqlalchemyMedium

silo = Silo(SqlalchemyMedium(engine, Base.metadata))
```

支持 PostgreSQL 和 SQLite。没有要打开和关闭的东西，可以和 engine 一样放在模块级。

磁带的两张表在这一行登记进 `MetaData`，跟着 `create_all` 或 Alembic 建出来。Alembic 的 `env.py` 要导入这一行所在的模块，否则表已经在库里而 `MetaData` 里没有，自动生成的迁移会把它们删掉。

磁带和业务共用一个连接池。每次录入都要借一条连接，一轮里如果还有会话占着连接不放，并发一高，所有请求都占着一条等第二条，直到超时。所以不要让会话的事务跨过整轮，用完就结束。做不到时，给介质单独一个 engine。

## 工具与宿主的依赖

`tool()` 把函数的每个参数都当成模型要填的。数据库、当前用户这类只有宿主才有的东西，不走参数，在构造工具时绑上。

最直接的写法是闭包：一个接收依赖的函数，在里面用 `@tool` 定义工具并返回。

```python
def segment_tools(sessions: async_sessionmaker[AsyncSession], user_id: int) -> list[FunctionTool]:
    @tool
    async def list_segments(keyword: str) -> str:
        """列出已保存的客群"""
        async with sessions() as session:
            ...

    return [list_segments]


async def chat(name: str, prompt: str, sessions: async_sessionmaker[AsyncSession], user_id: int):
    head = Head(model, tools=segment_tools(sessions, user_id), system_prompt=SYSTEM_PROMPT)
    async for item in head.run(await silo.open(name), prompt):
        yield item
```

绑的是会话工厂而不是会话，每次调用自己开关一个，连接不会被占到一轮结束。

几个工具共用一份会变的状态时，用一个持有它的对象，它的方法就是工具，写成 `tool(desk.list_segments)`，`self` 不进给模型看的参数。`tool()` 不接受 `functools.partial`。

依赖是每个请求才有的，工具就每个请求构造，Head 也跟着每个请求构造。Head 不持有状态，状态都在 Tape 上，构造一个的开销可以忽略。

工具有两面。定义是给模型看的，随 Configured 落带；实现是宿主的，可以每个请求各绑各的。同一个工具绑定不同的依赖，定义相同，Configured 也就相同，不会多落配置。

反过来，定义不要随请求变化。名字、描述、参数里一旦带上用户名或日期，每一轮都会多落一条 Configured，而且没有任何提示。

Head 不替宿主把依赖传给工具。那会让一个不来自 Tape、也不落带的值穿过 Core。宿主拥有的东西，由宿主交给自己的工具。

## 取消一轮

取消一轮，就是取消正在消费 `run` 的那个任务。

异步的工具会收到取消，在里面停下手上的活。同步的工具停不下来：它跑在线程里，任务结束了，线程照样跑到完。要能停，就把工具写成异步的，收到取消时自己去打断正在做的事。

取消之后，带上停在那一刻已经录下的帧，没有 Yielded。模型生成到一半的内容不落带。下一轮开场时会补写：没有结果的工具调用补一个出错的结果，再补一条 `Yielded(interrupted)`。

想让带上在取消当时就看得出这一轮已经结束，宿主在取消之后自己补这一笔：

```python
from tapehead.play import mend

await tape.record(*mend(await tape.read()))
```

## 同一盘 Tape 上的两个请求

单写保证两轮不会交错，但不替宿主决定谁让谁。

两个请求都打开了 Tape，又都还没录入，后录入的一方在第一帧就得到 `TapeConflict`，这时还没有调用模型，它的帧一帧不留。这个窗口只有从打开到第一次录入那么长，不值得专门处理。

一轮正在运行时来了新请求，后来者接管：它把没结束的那一轮当作中断补写，然后开始自己的一轮。原来那一轮在下一次录入时得到 `TapeConflict`，流就此中断，它已经执行的工具不会撤回。

Tape 只记事实，分不清没结束的一轮是还在运行，还是进程已经崩溃。崩溃之后必须有人能接着录，所以后来者总能接管。

想让后来者被拒绝，需要知道谁还活着，那是状态，由宿主持有：一轮期间拿着一把以 Tape 名为键的锁，拿不到就拒绝。拿锁在发出响应之前，拒绝可以是一个正常的状态码，重复提交也在这里拦下。用数据库的会话级锁，进程崩溃时锁随连接释放，正好分清了上面那两种情况。

## 删除一段对话

先删 Tape，再删宿主自己表里指向它的那一行：

```python
await silo.delete(name)
await session.delete(conversation)
```

任何一步失败，整个重来即可，删一盘已经不在的 Tape 不会报错。反过来先删自己的行，中途失败时就没有人知道还有一盘 Tape 要删。

正在运行的一轮会在下一次录入时得到 `TapeNotFound`，流就此中断。在那之前，模型的增量还会继续流出，工具也可能正在执行。想立刻停下，先取消那一轮，再删。

删除只到介质为止。数据库的备份、对象存储的历史版本里仍然可能有这盘 Tape，由宿主处理。

## 把 Frame 推给前端

Frame 和 Delta 可以原样编码后推给前端，回显历史时直接返回读出的 Frame。前端看到的就是事实本身，中间没有转换。

它们是 msgspec 的 Struct，FastAPI 不认得。在接口上用 `FrameSchema` 和 `DeltaSchema` 标注，随 `tapehead[schema]` 安装，返回的仍是原来的 Frame 和 Delta：

```python
from fastapi.sse import EventSourceResponse

from tapehead.schema import DeltaSchema, FrameSchema


@app.get("/tapes/{name}/frames")
async def read_frames(name: str) -> list[FrameSchema]:
    return await (await silo.open(name)).read()


@app.post("/tapes/{name}/turns", response_class=EventSourceResponse)
async def create_turn(name: str, prompt: str) -> AsyncIterator[FrameSchema | DeltaSchema]:
    async for item in head.run(await silo.open(name), prompt):
        yield item
```

两个接口的类型因此都在 OpenAPI 里，前端可以从它生成，词汇变了，类型检查就会报错。流里 Frame 和 Delta 混在一起，有 `event` 的是 Frame。openapi-typescript 7 还不认 SSE 的内容类型，流的那一项要前端自己写成 `Frame | Delta`，两个类型都已经生成好了。

代价是前端跟着 TapeHead 的词汇走。1.0.0 之前词汇会变，变的时候前端一起变。不愿意承担，就在宿主里包一层自己的事件格式。
