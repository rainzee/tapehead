import asyncio
import os
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from asyncpg import connect, create_pool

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
from tapehead.media.fs import FsMedium
from tapehead.media.mem import MemMedium
from tapehead.media.pg import PgMedium
from tapehead.media.sqlite import SqliteMedium
from tapehead.message import SystemMessage, ToolMessage, UserMessage
from tapehead.tape import Frame, Label, Silo, TapeConflict, TapeExists, TapeNotFound
from tapehead.tool import ToolDefinition

CRASH = """
import asyncio, os, sys, time
from pathlib import Path
from tapehead.event import Prompted
from tapehead.message import UserMessage
from tapehead.tape import Label, Silo

async def main() -> None:
    kind, where, schema = sys.argv[1:]
    if kind == "fs":
        from tapehead.media.fs import FsMedium
        medium = FsMedium(Path(where))
    elif kind == "sqlite":
        from tapehead.media.sqlite import SqliteMedium
        medium = SqliteMedium(Path(where))
    else:
        from asyncpg import create_pool
        from tapehead.media.pg import PgMedium
        medium = PgMedium(await create_pool(where, server_settings={"search_path": schema}))
        await medium.prepare()
    tape = await Silo(medium).create(Label(name="chat", created_at=time.time()))
    await tape.record(Prompted(message=UserMessage(content="杭州天气")))
    os._exit(1)

asyncio.run(main())
"""


@dataclass
class Storage:
    """一份空的存储"""

    connect: Callable[[], Awaitable[Silo]]
    """每次调用得到一个连到这份存储的磁带库, 持久介质每次都是新的介质实例, 相当于另一个进程"""

    location: tuple[str, str, str] | None = None
    """交给 CRASH 脚本的参数, 让另一个进程连到同一份存储, 非持久介质没有"""


@pytest_asyncio.fixture(params=["mem", "fs", "sqlite", "pg"])
async def storage(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Storage]:
    """每个用例一份空的存储, pg 需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL, 每个用例在自己的 schema 里跑, 结束时删掉"""

    match request.param:
        case "mem":
            silo = Silo(MemMedium())

            async def mem() -> Silo:
                return silo

            yield Storage(mem)
        case "fs":

            async def fs() -> Silo:
                return Silo(FsMedium(tmp_path))

            yield Storage(fs, ("fs", str(tmp_path), ""))
        case "sqlite":
            media: list[SqliteMedium] = []

            async def sqlite() -> Silo:
                media.append(SqliteMedium(tmp_path / "tapes.db"))

                return Silo(media[-1])

            try:
                yield Storage(sqlite, ("sqlite", str(tmp_path / "tapes.db"), ""))
            finally:
                for medium in media:
                    medium.close()
        case _:
            dsn = os.environ.get("TAPEHEAD_PG_DSN")
            if dsn is None:
                pytest.skip("需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL")

            schema = f"test_{uuid4().hex}"
            admin = await connect(dsn)
            await admin.execute(f"CREATE SCHEMA {schema}")
            pools = []

            async def pg() -> Silo:
                pools.append(await create_pool(dsn, server_settings={"search_path": schema}))
                medium = PgMedium(pools[-1])
                await medium.prepare()

                return Silo(medium)

            try:
                yield Storage(pg, ("pg", dsn, schema))
            finally:
                for pool in pools:
                    await pool.close()
                await admin.execute(f"DROP SCHEMA {schema} CASCADE")
                await admin.close()


def new_label() -> Label:
    return Label(name="chat", created_at=time.time())


def sample_events() -> list[Event]:
    """覆盖每一类事件和每一类增量的样本, 工具结果里带着 NUL 字节, 引号和反斜杠"""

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
        Returned(message=ToolMessage(call_id="call-1", content='杭州: 晴\x00 "引号" \\ 换行\n😀')),
        Returned(message=ToolMessage(call_id="call-2", content="工具没有执行", is_error=True)),
        Generated(stream=answering, message=settle(answering)),
        Yielded(reason="completed"),
        Compacted(start=1, message=UserMessage(content="之前的对话摘要: 问过杭州天气")),
        Pruned(target=5, message=ToolMessage(call_id="call-1", content="[已裁剪]")),
    ]


@pytest.mark.asyncio
async def test_a_label_means_a_tape(storage: Storage) -> None:
    """建带之后 list 能看到它的标签, open 得到一盘空带, 同名的带不能再建, 没建过的带打不开"""

    silo = await storage.connect()
    label = new_label()
    await silo.create(label)

    assert await silo.list() == [label]
    tape = await silo.open(label.name)
    assert tape.label == label
    assert await tape.read() == []

    with pytest.raises(TapeExists):
        await silo.create(new_label())
    with pytest.raises(TapeNotFound):
        await silo.open("nope")


@pytest.mark.asyncio
async def test_frames_are_contiguous_and_stamped(storage: Storage) -> None:
    """分几批录入后, read 按录入顺序给出全部帧, 就是 record 返回的那些, 录入时间不随位置倒退, 切片符合 [start, stop)"""

    tape = await (await storage.connect()).create(new_label())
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


@pytest.mark.asyncio
async def test_recorded_frames_are_seen_by_another_process(storage: Storage) -> None:
    """录入一返回, 另一个库实例打开同名带就能读回全部帧, 每一类事件都原样往返, 接着录时位置从原长度继续"""

    label = new_label()
    events = sample_events()
    tape = await (await storage.connect()).create(label)
    before = await tape.record(*events[:6])

    tape = await (await storage.connect()).open(label.name)
    assert await tape.read() == before
    after = await tape.record(*events[6:])

    tape = await (await storage.connect()).open(label.name)
    assert await tape.read() == before + after


@pytest.mark.asyncio
async def test_a_stale_tape_cannot_record(storage: Storage) -> None:
    """两个写入方打开同一盘带, 一个录入之后, 另一个手里的带已经过期, 它的整批录入被拒绝, 一帧不留, 重新打开后才能接着录"""

    label = new_label()
    await (await storage.connect()).create(label)
    tape = await (await storage.connect()).open(label.name)
    stale = await (await storage.connect()).open(label.name)
    recorded = await tape.record(Prompted(message=UserMessage(content="杭州天气")))

    with pytest.raises(TapeConflict):
        await stale.record(Prompted(message=UserMessage(content="上海天气")), Yielded(reason="completed"))
    assert await stale.read() == []
    assert await (await (await storage.connect()).open(label.name)).read() == recorded

    fresh = await (await storage.connect()).open(label.name)
    recorded += await fresh.record(Yielded(reason="completed"))
    assert await (await (await storage.connect()).open(label.name)).read() == recorded


@pytest.mark.asyncio
async def test_recorded_frames_survive_a_crash(storage: Storage) -> None:
    """一个进程录下一帧后什么都没来得及做就崩溃, 另一个进程打开时这一帧还在, 接着录位置连续"""

    if storage.location is None:
        pytest.skip("非持久介质随进程消失")

    crashed = await asyncio.create_subprocess_exec(sys.executable, "-c", CRASH, *storage.location)
    assert await crashed.wait() == 1

    tape = await (await storage.connect()).open("chat")
    assert [frame.event for frame in await tape.read()] == [Prompted(message=UserMessage(content="杭州天气"))]
    await tape.record(Yielded(reason="interrupted"))

    tape = await (await storage.connect()).open("chat")
    assert [type(frame.event) for frame in await tape.read()] == [Prompted, Yielded]
