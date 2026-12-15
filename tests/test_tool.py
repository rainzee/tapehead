import functools
from collections.abc import AsyncIterator

import pytest
from msgspec import Struct, ValidationError

from tapehead import Head, tool
from tapehead.delta import Delta
from tapehead.message import Message
from tapehead.tool import FunctionTool, ToolDefinition


class Session:
    """宿主才有的依赖, 模型看不到也填不了"""

    def __init__(self, user: str) -> None:
        self.user = user


class Desk:
    """持有依赖的对象, 它的方法是工具"""

    def __init__(self, session: Session) -> None:
        self.session = session

    async def list_segments(self, keyword: str, limit: int = 5) -> str:
        """列出已保存的客群"""

        return f"{self.session.user}:{keyword}:{limit}"


def segment_tool(session: Session) -> FunctionTool:
    """用闭包绑定依赖的工具"""

    @tool
    async def list_segments(keyword: str, limit: int = 5) -> str:
        """列出已保存的客群"""

        return f"{session.user}:{keyword}:{limit}"

    return list_segments


async def silent(messages: list[Message], tools: list[ToolDefinition]) -> AsyncIterator[Delta]:
    """不会被调用的模型, 只用来构造 Head"""

    return
    yield


def bound(session: Session) -> FunctionTool:
    return tool(Desk(session).list_segments)


BINDINGS = pytest.mark.parametrize("bind", [bound, segment_tool], ids=["method", "closure"])


@BINDINGS
def test_a_bound_dependency_stays_out_of_the_definition(bind) -> None:
    """依赖在构造工具时绑上, 给模型看的定义里只有模型要填的参数"""

    definition = bind(Session("a")).definition

    assert definition.name == "list_segments"
    assert definition.description == "列出已保存的客群"
    assert definition.parameters["properties"] == {"keyword": {"type": "string"}, "limit": {"type": "integer", "default": 5}}
    assert definition.parameters["required"] == ["keyword"]


@BINDINGS
def test_tools_bound_to_different_dependencies_configure_the_same(bind) -> None:
    """同一个工具绑定不同的依赖, 得出的 Configured 相等, 所以每请求构造 Head 不会多落配置"""

    first = Head(silent, tools=[bind(Session("a"))], system_prompt="你是客群助手")
    second = Head(silent, tools=[bind(Session("b"))], system_prompt="你是客群助手")

    assert first.configured == second.configured


def test_a_method_and_a_closure_define_the_same_tool() -> None:
    """两种绑定方式给模型看的定义一致, 换一种写法不改历史"""

    assert bound(Session("a")).definition == segment_tool(Session("a")).definition


@pytest.mark.asyncio
@BINDINGS
async def test_a_call_reaches_the_dependency_it_was_bound_to(bind) -> None:
    """模型给的实参和宿主绑的依赖在调用时汇合, 各自的工具用各自的依赖"""

    assert await bind(Session("a")).call('{"keyword": "vip"}') == "a:vip:5"
    assert await bind(Session("b")).call('{"keyword": "vip", "limit": 2}') == "b:vip:2"


@pytest.mark.asyncio
async def test_arguments_that_do_not_fit_are_rejected_before_the_function_runs() -> None:
    """实参不合参数 Struct 时直接抛异常, 由 Head 作为出错的结果交还模型"""

    with pytest.raises(ValidationError):
        await bound(Session("a")).call('{"limit": 2}')


@pytest.mark.asyncio
async def test_a_sync_function_runs_and_its_result_is_encoded() -> None:
    """同步函数照常执行, 返回值不是 str 时编码成 JSON 文本"""

    @tool
    def count(keyword: str) -> dict[str, int]:
        """数一数"""

        return {keyword: 1}

    assert await count.call('{"keyword": "vip"}') == '{"vip":1}'


class Query(Struct):
    """给出参数 Struct 时函数收到的实参"""

    keyword: str


async def raw_list_segments(session: Session, query: Query) -> str:
    """列出已保存的客群"""

    return f"{session.user}:{query.keyword}"


def test_a_partial_is_refused() -> None:
    """partial 没有名字, 文档是 functools.partial 类自己的, 按关键字绑定的参数还会留给模型覆盖, 所以直接拒绝"""

    with pytest.raises(TypeError, match="不接受 functools.partial"):
        tool(functools.partial(Desk.list_segments, Desk(Session("a"))))

    with pytest.raises(TypeError, match="不接受 functools.partial"):
        tool(name="list_segments", parameters=Query)(functools.partial(raw_list_segments, Session("a")))
