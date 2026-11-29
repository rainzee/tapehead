import asyncio
import sys
from pathlib import Path
from sqlite3 import IntegrityError

import pytest

from tapehead.event import Prompted, Yielded
from tapehead.media.sqlite import SqliteSilo
from tapehead.message import UserMessage

CRASH = """
import asyncio, os, sys, time
from pathlib import Path
from tapehead.event import Prompted
from tapehead.media.sqlite import SqliteSilo
from tapehead.message import UserMessage
from tapehead.tape import Label

async def main() -> None:
    tape = await SqliteSilo(Path(sys.argv[1])).create(Label(name="chat", created_at=time.time()))
    await tape.record(Prompted(message=UserMessage(content="杭州天气")))
    os._exit(1)

asyncio.run(main())
"""


@pytest.mark.asyncio
async def test_a_tape_survives_a_crash_and_refuses_a_second_writer(tmp_path: Path) -> None:
    """进程录下一帧后没有 flush 也没有关带就崩溃, 重开时这一帧还在, 接着录位置连续, 另一个写入方占用同一位置时整批被拒绝"""

    database = tmp_path / "tapes.db"
    crashed = await asyncio.create_subprocess_exec(sys.executable, "-c", CRASH, str(database))
    assert await crashed.wait() == 1

    silo = SqliteSilo(database)
    tape, other = await silo.open("chat"), await silo.open("chat")
    assert [frame.event for frame in await tape.read()] == [Prompted(message=UserMessage(content="杭州天气"))]

    await tape.record(Yielded(reason="interrupted"))
    with pytest.raises(IntegrityError):
        await other.record(Yielded(reason="interrupted"), Prompted(message=UserMessage(content="再问一次")))
    await tape.close()
    await other.close()

    tape = await silo.open("chat")
    assert [type(frame.event) for frame in await tape.read()] == [Prompted, Yielded]
    await tape.close()
