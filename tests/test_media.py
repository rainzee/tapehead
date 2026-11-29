import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from tapehead.delta import Delta, ReasoningDelta, TextDelta, ToolCallDelta, UsageDelta, settle
from tapehead.event import (
    Aborted,
    Compacted,
    Configured,
    Dispatched,
    Event,
    Generated,
    Prompted,
    Pruned,
    Returned,
    Yielded,
)
from tapehead.media.fs import FsSilo
from tapehead.media.mem import MemSilo
from tapehead.message import SystemMessage, ToolMessage, UserMessage
from tapehead.tape import Frame, Label, Silo
from tapehead.tool import ToolDefinition

type Connect = Callable[[], Awaitable[Silo]]


@pytest_asyncio.fixture(params=["mem", "fs", "sqlite", "pg"])
async def connect(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Connect]:
    """一份空的存储, 每次调用得到一个连到它的磁带库, 持久介质每次都是新的实例, 相当于另一个进程

    sqlite 和 pg 在模块或驱动不存在时跳过, pg 还需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL,
    每个用例在自己的 schema 里跑, 结束时删掉
    """

    match request.param:
        case "mem":
            silo = MemSilo()

            async def same() -> Silo:
                return silo

            yield same
        case "fs":

            async def fs() -> Silo:
                return FsSilo(tmp_path)

            yield fs
        case "sqlite":
            module = pytest.importorskip("tapehead.media.sqlite")

            async def sqlite() -> Silo:
                return module.SqliteSilo(tmp_path / "tapes.db")

            yield sqlite
        case _:
            asyncpg = pytest.importorskip("asyncpg")
            module = pytest.importorskip("tapehead.media.pg")
            dsn = os.environ.get("TAPEHEAD_PG_DSN")
            if dsn is None:
                pytest.skip("需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL")

            schema = f"test_{uuid4().hex}"
            admin = await asyncpg.connect(dsn)
            await admin.execute(f"CREATE SCHEMA {schema}")
            pools = []

            async def pg() -> Silo:
                pools.append(await asyncpg.create_pool(dsn, server_settings={"search_path": schema}))
                silo = module.PgSilo(pools[-1])
                await silo.prepare()

                return silo

            try:
                yield pg
            finally:
                for pool in pools:
                    await pool.close()
                await admin.execute(f"DROP SCHEMA {schema} CASCADE")
                await admin.close()


def new_label() -> Label:
    return Label(name="chat", created_at=time.time())


def sample_events() -> list[Event]:
    """覆盖每一类事件和每一类增量的样本"""

    tools = [ToolDefinition(name="lookup", description="查询城市天气", parameters={"type": "object", "properties": {}})]
    calling: list[Delta] = [
        ReasoningDelta(chunk="先查天气"),
        ToolCallDelta(id="call-1", name="lookup", chunk='{"city": '),
        ToolCallDelta(id="call-1", chunk='"杭州"}'),
        UsageDelta(input_tokens=12, output_tokens=5, cached_tokens=3),
    ]
    answering: list[Delta] = [TextDelta(chunk="杭州"), TextDelta(chunk="晴"), UsageDelta(input_tokens=20, output_tokens=2)]

    return [
        Configured(message=SystemMessage(content="你是天气助手"), tools=tools),
        Prompted(message=UserMessage(content="杭州天气")),
        Aborted(stream=[TextDelta(chunk="半截")], error="ConnectionError: 429 rate limited"),
        Generated(stream=calling, message=settle(calling)),
        Dispatched(call_id="call-1"),
        Returned(message=ToolMessage(call_id="call-1", content="杭州: 晴")),
        Returned(message=ToolMessage(call_id="call-2", content="工具没有执行", is_error=True)),
        Generated(stream=answering, message=settle(answering)),
        Yielded(reason="completed"),
        Compacted(start=1, message=UserMessage(content="之前的对话摘要: 问过杭州天气")),
        Pruned(target=5, message=ToolMessage(call_id="call-1", content="[已裁剪]")),
    ]


@pytest.mark.asyncio
async def test_a_label_means_a_tape(connect: Connect) -> None:
    """建带之后 list 能看到它的标签, open 得到一盘空带, 同名的带不能再建"""

    silo = await connect()
    label = new_label()
    await (await silo.create(label)).close()

    assert await silo.list() == [label]
    tape = await silo.open(label.name)
    assert tape.label == label
    assert await tape.read() == []
    await tape.close()

    with pytest.raises(FileExistsError):
        await silo.create(new_label())


@pytest.mark.asyncio
async def test_frames_are_contiguous_and_stamped(connect: Connect) -> None:
    """分几批录入后, read 按录入顺序给出全部帧, 就是 record 返回的那些, 录入时间不随位置倒退, 切片符合 [start, stop)"""

    tape = await (await connect()).create(new_label())
    events = sample_events()
    recorded: list[Frame] = []
    for batch in (events[:1], events[1:4], [], events[4:]):
        recorded += await tape.record(*batch)

    frames = await tape.read()
    assert [frame.event for frame in frames] == events
    assert frames == recorded
    assert [frame.recorded_at for frame in frames] == sorted(frame.recorded_at for frame in frames)
    for start in range(len(frames) + 1):
        for stop in (None, *range(start, len(frames) + 2)):
            assert await tape.read(start, stop) == frames[start:stop]
    await tape.close()


@pytest.mark.asyncio
async def test_flushed_frames_are_seen_by_another_process(connect: Connect) -> None:
    """flush 之后不关带, 另一个库实例打开同名带就能读回全部帧, 每一类事件都原样往返"""

    label = new_label()
    tape = await (await connect()).create(label)
    recorded = await tape.record(*sample_events())
    await tape.flush()

    other = await (await connect()).open(label.name)
    assert await other.read() == recorded
    await other.close()
    await tape.close()


@pytest.mark.asyncio
async def test_a_reopened_tape_goes_on_where_it_stopped(connect: Connect) -> None:
    """关带时已录的帧都落盘, 重新打开后接着录, 位置从原长度继续, 不覆盖也不留空洞"""

    label = new_label()
    events = sample_events()
    tape = await (await connect()).create(label)
    before = await tape.record(*events[:4])
    await tape.close()

    tape = await (await connect()).open(label.name)
    assert await tape.read() == before
    after = await tape.record(*events[4:])
    assert await tape.read() == before + after
    await tape.close()

    tape = await (await connect()).open(label.name)
    assert await tape.read() == before + after
    await tape.close()
