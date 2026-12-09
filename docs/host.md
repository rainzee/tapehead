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

## 同一盘 Tape 上的两个请求

单写保证两轮不会交错，但不替宿主决定谁让谁。

两个请求都打开了 Tape，又都还没录入，后录入的一方在第一帧就得到 `TapeConflict`，这时还没有调用模型，它的帧一帧不留。这个窗口只有从打开到第一次录入那么长，不值得专门处理。

一轮正在运行时来了新请求，后来者接管：它把没结束的那一轮当作中断补写，然后开始自己的一轮。原来那一轮在下一次录入时得到 `TapeConflict`，流就此中断，它已经执行的工具不会撤回。

Tape 只记事实，分不清没结束的一轮是还在运行，还是进程已经崩溃。崩溃之后必须有人能接着录，所以后来者总能接管。

想让后来者被拒绝，需要知道谁还活着，那是状态，由宿主持有：一轮期间拿着一把以 Tape 名为键的锁，拿不到就拒绝。拿锁在发出响应之前，拒绝可以是一个正常的状态码，重复提交也在这里拦下。用数据库的会话级锁，进程崩溃时锁随连接释放，正好分清了上面那两种情况。

## 把 Frame 推给前端

Frame 和 Delta 可以原样编码后推给前端，回显历史时直接返回读出的 Frame。前端看到的就是事实本身，中间没有转换。

代价是前端跟着 TapeHead 的词汇走。1.0.0 之前词汇会变，变的时候前端一起变。不愿意承担，就在宿主里包一层自己的事件格式。
