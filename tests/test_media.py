import asyncio
import os
import sys
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import boto3
import duckdb
import pytest
import pytest_asyncio
from moto.server import ThreadedMotoServer
from obstore import delete_async
from obstore import list as list_objects
from obstore.store import S3Store
from sqlalchemy import MetaData, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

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
from tapehead.media.duckdb import DuckdbMedium
from tapehead.media.fs import FsMedium
from tapehead.media.mem import MemMedium
from tapehead.media.s3 import S3Medium
from tapehead.media.sqlalchemy import SqlalchemyMedium
from tapehead.media.sqlite import SqliteMedium
from tapehead.message import SystemMessage, ToolMessage, UserMessage
from tapehead.tape import Frame, Silo, TapeConflict, TapeExists, TapeNotFound
from tapehead.tool import ToolDefinition

CRASH = """
import asyncio, os, sys
from pathlib import Path
from tapehead.event import Prompted
from tapehead.message import UserMessage
from tapehead.tape import Silo

async def main() -> None:
    kind, where, schema = sys.argv[1:]
    if kind == "s3":
        from obstore.store import S3Store
        from tapehead.media.s3 import S3Medium
        bucket, prefix = schema.split("/", 1)
        medium = S3Medium(S3Store(
            bucket,
            prefix=prefix,
            endpoint=where,
            access_key_id=os.environ.get("TAPEHEAD_S3_ACCESS_KEY", "testing"),
            secret_access_key=os.environ.get("TAPEHEAD_S3_SECRET_KEY", "testing"),
            client_options={"allow_http": True},
        ))
    elif kind == "duckdb":
        import duckdb
        from tapehead.media.duckdb import DuckdbMedium
        medium = DuckdbMedium(duckdb.connect(where))
    elif kind == "fs":
        from tapehead.media.fs import FsMedium
        medium = FsMedium(Path(where))
    elif kind == "sqlite":
        from tapehead.media.sqlite import SqliteMedium
        medium = SqliteMedium(Path(where))
    else:
        from sqlalchemy import MetaData
        from sqlalchemy.ext.asyncio import create_async_engine
        from tapehead.media.sqlalchemy import SqlalchemyMedium
        engine, metadata = create_async_engine(where), MetaData(schema=schema or None)
        medium = SqlalchemyMedium(engine, metadata)
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
    tape = await Silo(medium).create("chat")
    await tape.record(Prompted(message=UserMessage(content="杭州天气")))
    os._exit(1)

asyncio.run(main())
"""


def s3_store(endpoint: str, bucket: str, prefix: str) -> S3Store:
    """连到测试桶里的一个前缀

    凭证取自 TAPEHEAD_S3_ACCESS_KEY 和 TAPEHEAD_S3_SECRET_KEY, 没有时用 moto 接受的任意值,
    moto 的开发服务器会关掉空闲连接, 复用到它时请求被重置, 所以不留空闲连接
    """

    return S3Store(
        bucket,
        prefix=prefix,
        endpoint=endpoint,
        access_key_id=os.environ.get("TAPEHEAD_S3_ACCESS_KEY", "testing"),
        secret_access_key=os.environ.get("TAPEHEAD_S3_SECRET_KEY", "testing"),
        client_options={"allow_http": True, "pool_max_idle_per_host": "0"},
    )


@pytest.fixture(scope="session")
def moto() -> Iterator[str]:
    """本地的 S3 模拟服务, 给出端点, 桶名是 tapehead"""

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    endpoint = f"http://127.0.0.1:{server.get_host_and_port()[1]}"
    boto3.client(
        "s3", endpoint_url=endpoint, aws_access_key_id="testing", aws_secret_access_key="testing", region_name="us-east-1"
    ).create_bucket(Bucket="tapehead")
    try:
        yield endpoint
    finally:
        server.stop()


@dataclass
class Storage:
    """一份空的存储"""

    connect: Callable[[], Awaitable[Silo]]
    """每次调用得到一个连到这份存储的磁带库, 持久介质每次都是新的介质实例, 相当于另一个进程"""

    location: tuple[str, str, str] | None = None
    """交给 CRASH 脚本的参数, 让另一个进程连到同一份存储, 非持久介质没有"""


@asynccontextmanager
async def sqlalchemy_storage(url: str, schema: str | None) -> AsyncGenerator[Storage]:
    """一个数据库里的存储, 每次连接换一个 engine, 表建在 schema 里, 为空时用默认的"""

    engines: list[AsyncEngine] = []

    async def connect() -> Silo:
        engine, metadata = create_async_engine(url), MetaData(schema=schema)
        engines.append(engine)
        medium = SqlalchemyMedium(engine, metadata)
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)

        return Silo(medium)

    try:
        yield Storage(connect, ("sqlalchemy", url, schema or ""))
    finally:
        for engine in engines:
            await engine.dispose()


@pytest_asyncio.fixture(params=["mem", "fs", "sqlite", "duckdb", "sqlalchemy-sqlite", "sqlalchemy-pg", "s3"])
async def storage(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Storage]:
    """每个用例一份空的存储

    sqlalchemy-pg 需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL, 每个用例在自己的 schema 里跑, 结束时删掉,
    s3 默认连本地的 moto, 设置 TAPEHEAD_S3_ENDPOINT, TAPEHEAD_S3_BUCKET 和两个凭证时连真实的对象存储,
    每个用例在自己的前缀里跑, 结束时删掉
    """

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
        case "duckdb":
            connections: list[duckdb.DuckDBPyConnection] = []

            async def duck() -> Silo:
                connections.append(duckdb.connect(tmp_path / "tapes.duckdb"))
                return Silo(DuckdbMedium(connections[-1]))

            try:
                yield Storage(duck, ("duckdb", str(tmp_path / "tapes.duckdb"), ""))
            finally:
                for connection in connections:
                    connection.close()
        case "s3":
            endpoint = os.environ.get("TAPEHEAD_S3_ENDPOINT")
            bucket = os.environ.get("TAPEHEAD_S3_BUCKET", "tapehead")
            if endpoint is None:
                endpoint = request.getfixturevalue("moto")
            prefix = f"test-{uuid4().hex}"

            async def s3() -> Silo:
                return Silo(S3Medium(s3_store(endpoint, bucket, prefix)))

            try:
                yield Storage(s3, ("s3", endpoint, f"{bucket}/{prefix}"))
            finally:
                store = s3_store(endpoint, bucket, prefix)
                async for batch in list_objects(store):
                    await delete_async(store, [meta["path"] for meta in batch])
        case "sqlalchemy-sqlite":
            url = f"sqlite+aiosqlite:///{(tmp_path / 'tapes.db').as_posix()}"
            async with sqlalchemy_storage(url, None) as opened:
                yield opened
        case _:
            dsn = os.environ.get("TAPEHEAD_PG_DSN")
            if dsn is None:
                pytest.skip("需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL")

            url = make_url(dsn).set(drivername="postgresql+asyncpg").render_as_string(hide_password=False)
            schema = f"test_{uuid4().hex}"
            admin = create_async_engine(url)
            async with admin.begin() as connection:
                await connection.execute(CreateSchema(schema))
            try:
                async with sqlalchemy_storage(url, schema) as opened:
                    yield opened
            finally:
                async with admin.begin() as connection:
                    await connection.execute(DropSchema(schema, cascade=True))
                await admin.dispose()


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
    """建带时带库填上创建时间, 之后 list 能看到它的标签, open 得到一盘空带, 同名的带不能再建, 没建过的带打不开"""

    silo = await storage.connect()
    before = time.time()
    label = (await silo.create("chat")).label

    assert label.name == "chat"
    assert before <= label.created_at <= time.time()
    assert await silo.list() == [label]
    tape = await silo.open("chat")
    assert tape.label == label
    assert await tape.read() == []

    with pytest.raises(TapeExists):
        await silo.create("chat")
    with pytest.raises(TapeNotFound):
        await silo.open("nope")


@pytest.mark.asyncio
async def test_frames_are_contiguous_and_stamped(storage: Storage) -> None:
    """分几批录入后, read 按录入顺序给出全部帧, 就是 record 返回的那些, 录入时间不随位置倒退, 切片符合 [start, stop)"""

    tape = await (await storage.connect()).create("chat")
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

    events = sample_events()
    tape = await (await storage.connect()).create("chat")
    before = await tape.record(*events[:6])

    tape = await (await storage.connect()).open("chat")
    assert await tape.read() == before
    after = await tape.record(*events[6:])

    tape = await (await storage.connect()).open("chat")
    assert await tape.read() == before + after


@pytest.mark.asyncio
async def test_a_stale_tape_cannot_record(storage: Storage) -> None:
    """两个写入方打开同一盘带, 一个录入之后, 另一个手里的带已经过期, 它的整批录入被拒绝, 一帧不留, 重新打开后才能接着录"""

    await (await storage.connect()).create("chat")
    tape = await (await storage.connect()).open("chat")
    stale = await (await storage.connect()).open("chat")
    recorded = await tape.record(Prompted(message=UserMessage(content="杭州天气")))

    with pytest.raises(TapeConflict):
        await stale.record(Prompted(message=UserMessage(content="上海天气")), Yielded(reason="completed"))
    assert await stale.read() == []
    assert await (await (await storage.connect()).open("chat")).read() == recorded

    fresh = await (await storage.connect()).open("chat")
    recorded += await fresh.record(Yielded(reason="completed"))
    assert await (await (await storage.connect()).open("chat")).read() == recorded


@pytest.mark.asyncio
async def test_a_deleted_tape_is_gone_for_its_writer_too(storage: Storage) -> None:
    """删掉之后列不出也打不开, 手里还有这盘带的写入方不论录过没有都录不进去, 也不留下帧, 别的带不受影响, 再删一次无事发生

    有没有残留的帧, 靠用同一个名字再建一盘来看, 宿主不该这样重用名字
    """

    silo = await storage.connect()
    kept = await silo.create("kept")
    frames = await kept.record(Prompted(message=UserMessage(content="上海天气")))
    await silo.create("chat")
    empty = await (await storage.connect()).open("chat")
    writer = await (await storage.connect()).open("chat")
    await writer.record(Prompted(message=UserMessage(content="杭州天气")))

    await silo.delete("chat")
    assert await silo.list() == [kept.label]
    with pytest.raises(TapeNotFound):
        await silo.open("chat")
    for tape in (empty, writer):
        with pytest.raises(TapeNotFound):
            await tape.record(Yielded(reason="completed"))
    await silo.delete("chat")

    await silo.create("chat")
    assert await (await silo.open("chat")).read() == []
    assert await (await silo.open("kept")).read() == frames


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


@pytest.mark.asyncio
async def test_s3_a_resent_batch_lands_once(moto: str) -> None:
    """超时重发的一批与已落带的逐字节相同, 视为落带, 不是冲突, 带上只有一份, 内容不同的一批仍被拒绝"""

    medium = S3Medium(s3_store(moto, "tapehead", f"test-{uuid4().hex}"))
    await medium.create("chat", b'{"name":"chat"}')

    await medium.append("chat", 0, [b"1", b"2"])
    await medium.append("chat", 0, [b"1", b"2"])
    with pytest.raises(TapeConflict):
        await medium.append("chat", 0, [b"1", b"3"])
    assert await medium.load("chat") == (b'{"name":"chat"}', [b"1", b"2"])


@pytest.mark.asyncio
async def test_s3_nested_names_stay_apart(moto: str) -> None:
    """名字是另一盘带名字加斜杠前缀时, 两盘带的帧互不混入, 都能列出, 删掉外层不碰里层"""

    silo = Silo(S3Medium(s3_store(moto, "tapehead", f"test-{uuid4().hex}")))
    outer = await silo.create("team")
    inner = await silo.create("team/alice")
    await outer.record(Prompted(message=UserMessage(content="杭州天气")))
    await inner.record(Prompted(message=UserMessage(content="上海天气")), Yielded(reason="completed"))

    assert sorted(label.name for label in await silo.list()) == ["team", "team/alice"]
    assert len(await (await silo.open("team")).read()) == 1
    assert len(await (await silo.open("team/alice")).read()) == 2

    await silo.delete("team")
    assert len(await (await silo.open("team/alice")).read()) == 2
