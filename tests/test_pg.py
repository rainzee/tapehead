import asyncio
import os
import sys
from uuid import uuid4

import pytest
from asyncpg import UniqueViolationError, create_pool

from tapehead.event import Prompted, Yielded
from tapehead.media.pg import PgSilo
from tapehead.message import UserMessage

DSN = os.environ.get("TAPEHEAD_PG_DSN")

CRASH = """
import asyncio, os, sys, time
from asyncpg import create_pool
from tapehead.event import Prompted
from tapehead.media.pg import PgSilo
from tapehead.message import UserMessage
from tapehead.tape import Label

async def main() -> None:
    pool = await create_pool(sys.argv[1])
    tape = await PgSilo(pool).create(Label(name=sys.argv[2], created_at=time.time()))
    await tape.record(Prompted(message=UserMessage(content="杭州天气")))
    os._exit(1)

asyncio.run(main())
"""


@pytest.mark.asyncio
@pytest.mark.skipif(DSN is None, reason="需要 TAPEHEAD_PG_DSN 指向一个真实的 PostgreSQL")
async def test_a_tape_survives_a_crash_and_refuses_a_second_writer() -> None:
    """一个进程录下一帧后没有 flush 也没有关带就崩溃, 另一个进程打开时这一帧还在, 接着录位置连续, 另一个写入方占用同一位置时整批被拒绝"""

    assert DSN is not None
    name = f"test-{uuid4()}"
    pool = await create_pool(DSN)
    silo = PgSilo(pool)
    await silo.prepare()

    try:
        crashed = await asyncio.create_subprocess_exec(sys.executable, "-c", CRASH, DSN, name)
        assert await crashed.wait() == 1

        tape, other = await silo.open(name), await silo.open(name)
        assert [frame.event for frame in await tape.read()] == [Prompted(message=UserMessage(content="杭州天气"))]

        await tape.record(Yielded(reason="interrupted"))
        with pytest.raises(UniqueViolationError):
            await other.record(Yielded(reason="interrupted"), Prompted(message=UserMessage(content="再问一次")))

        tape = await silo.open(name)
        assert [type(frame.event) for frame in await tape.read()] == [Prompted, Yielded]
    finally:
        await pool.execute("DELETE FROM tape_frames WHERE tape = $1", name)
        await pool.execute("DELETE FROM tape_labels WHERE name = $1", name)
        await pool.close()
