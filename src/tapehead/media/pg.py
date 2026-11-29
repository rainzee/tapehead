import time
from collections.abc import Sequence

from asyncpg import Pool, UniqueViolationError
from msgspec.json import Decoder, decode, encode

from tapehead.event import Event
from tapehead.media.mem import MemTape
from tapehead.tape import Frame, Label

SCHEMA = """
CREATE TABLE IF NOT EXISTS tape_labels (name text PRIMARY KEY, label json NOT NULL);
CREATE TABLE IF NOT EXISTS tape_frames (
    tape text NOT NULL REFERENCES tape_labels (name),
    position integer NOT NULL,
    frame json NOT NULL,
    PRIMARY KEY (tape, position)
);
"""


class PgTape(MemTape):
    """PostgreSQL 磁带, 每帧一行, 主键是磁带名和位置

    一次 record 是一个事务, 提交即落带, 这一批帧要么全部录下要么一帧不留, 所以 flush 无事可做,
    位置已被占用说明这盘带另有写入方, 这次录入整体失败,
    连接只在录入时从池里借用, 所以 close 也无事可做
    """

    def __init__(self, label: Label, pool: Pool, frames: Sequence[Frame] = ()) -> None:
        super().__init__(label)
        self.pool = pool
        self.frames = list(frames)

    async def record(self, *events: Event) -> list[Frame]:
        now = time.time()
        recorded = [Frame(recorded_at=now, event=event) for event in events]
        rows = [(self.label.name, len(self.frames) + i, encode(frame).decode()) for i, frame in enumerate(recorded)]
        await self.pool.executemany("INSERT INTO tape_frames VALUES ($1, $2, $3)", rows)
        self.frames.extend(recorded)

        return recorded


class PgSilo:
    """PostgreSQL 介质磁带库, 连接池由宿主提供和关闭"""

    def __init__(self, pool: Pool) -> None:
        """
        参数
        - pool: asyncpg 连接池, 库里要先有 SCHEMA 定义的两张表, 可以调用 prepare 建出来
        """

        self.pool = pool

    async def prepare(self) -> None:
        """建表, 已存在时不动, 没有建表权限的部署由 DBA 执行 SCHEMA"""

        await self.pool.execute(SCHEMA)

    async def create(self, label: Label) -> PgTape:
        try:
            await self.pool.execute("INSERT INTO tape_labels VALUES ($1, $2)", label.name, encode(label).decode())
        except UniqueViolationError:
            raise FileExistsError(label.name) from None

        return PgTape(label, self.pool)

    async def open(self, name: str) -> PgTape:
        label = await self.pool.fetchval("SELECT label FROM tape_labels WHERE name = $1", name)
        if label is None:
            raise FileNotFoundError(name)

        rows = await self.pool.fetch("SELECT frame FROM tape_frames WHERE tape = $1 ORDER BY position", name)
        decoder = Decoder(Frame)

        return PgTape(decode(label, type=Label), self.pool, [decoder.decode(row["frame"]) for row in rows])

    async def list(self) -> list[Label]:
        rows = await self.pool.fetch("SELECT label FROM tape_labels ORDER BY name")

        return [decode(row["label"], type=Label) for row in rows]
