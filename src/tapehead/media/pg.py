from collections.abc import Sequence

from asyncpg import Pool, UniqueViolationError

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound

SCHEMA = """
CREATE TABLE IF NOT EXISTS tape_labels (name text PRIMARY KEY, label json NOT NULL);
CREATE TABLE IF NOT EXISTS tape_frames (
    tape text NOT NULL,
    position integer NOT NULL,
    frame json NOT NULL,
    PRIMARY KEY (tape, position)
);
"""

APPEND = """
INSERT INTO tape_frames
SELECT name, $2 + ordinality - 1, frame
FROM tape_labels, unnest($3::json[]) WITH ORDINALITY AS batch(frame, ordinality)
WHERE name = $1
FOR KEY SHARE OF tape_labels
"""
"""锁住标签行, 同时进行的删除等这一批提交后才删帧, 不会漏掉它"""


class PgMedium:
    """PostgreSQL 介质, 每帧一行, 主键是磁带名和位置

    一批帧由一条 INSERT 写入, 一条语句即一个事务, 提交即落带, 位置已被占用时主键冲突, 一帧不留,
    连接只在存取时从池里借用, 打开着的磁带不占连接
    """

    def __init__(self, pool: Pool) -> None:
        """
        参数
        - pool: asyncpg 连接池, 由宿主提供和关闭, 库里要先有 SCHEMA 定义的两张表, 可以调用 prepare 建出来
        """

        self.pool = pool

    async def prepare(self) -> None:
        """建表, 已存在时不动, 没有建表权限的部署由 DBA 执行 SCHEMA"""

        await self.pool.execute(SCHEMA)

    async def create(self, name: str, label: bytes) -> None:
        try:
            await self.pool.execute("INSERT INTO tape_labels VALUES ($1, $2)", name, label.decode())
        except UniqueViolationError:
            raise TapeExists(name) from None

    async def labels(self) -> list[bytes]:
        rows = await self.pool.fetch("SELECT label FROM tape_labels")

        return [row["label"].encode() for row in rows]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        label = await self.pool.fetchval("SELECT label FROM tape_labels WHERE name = $1", name)
        if label is None:
            raise TapeNotFound(name)
        rows = await self.pool.fetch("SELECT frame FROM tape_frames WHERE tape = $1 ORDER BY position", name)

        return label.encode(), [row["frame"].encode() for row in rows]

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        try:
            status = await self.pool.execute(APPEND, name, position, [frame.decode() for frame in frames])
        except UniqueViolationError:
            raise TapeConflict(name) from None
        if status == "INSERT 0 0":
            raise TapeNotFound(name)

    async def delete(self, name: str) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute("DELETE FROM tape_labels WHERE name = $1", name)
            await connection.execute("DELETE FROM tape_frames WHERE tape = $1", name)
