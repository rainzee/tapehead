from collections.abc import Sequence
from pathlib import Path
from sqlite3 import IntegrityError, connect

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound

SCHEMA = """
CREATE TABLE IF NOT EXISTS labels (name TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS frames (
    tape TEXT NOT NULL,
    position INTEGER NOT NULL,
    frame TEXT NOT NULL,
    PRIMARY KEY (tape, position)
) WITHOUT ROWID;
"""


class SqliteMedium:
    """SQLite 介质, 所有磁带在同一个数据库文件里, 每帧一行, 主键是磁带名和位置

    一批帧是一个事务, 提交即落带, 位置已被占用时主键冲突, 整个事务回滚
    """

    def __init__(self, path: Path) -> None:
        """
        参数
        - path: 数据库文件, 不存在时创建
        """

        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = connect(path)
        self.connection.executescript(SCHEMA)

    def close(self) -> None:
        """关闭数据库连接, 由创建这个介质的宿主调用"""

        self.connection.close()

    async def create(self, name: str, label: bytes) -> None:
        try:
            with self.connection:
                self.connection.execute("INSERT INTO labels VALUES (?, ?)", (name, label.decode()))
        except IntegrityError:
            raise TapeExists(name) from None

    async def labels(self) -> list[bytes]:
        rows = self.connection.execute("SELECT label FROM labels").fetchall()

        return [label.encode() for (label,) in rows]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        row = self.connection.execute("SELECT label FROM labels WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise TapeNotFound(name)
        rows = self.connection.execute("SELECT frame FROM frames WHERE tape = ? ORDER BY position", (name,)).fetchall()

        return row[0].encode(), [frame.encode() for (frame,) in rows]

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        rows = [(position + i, frame.decode(), name) for i, frame in enumerate(frames)]
        try:
            with self.connection:
                cursor = self.connection.executemany("INSERT INTO frames SELECT name, ?, ? FROM labels WHERE name = ?", rows)
        except IntegrityError:
            raise TapeConflict(name) from None
        if cursor.rowcount == 0:
            raise TapeNotFound(name)

    async def delete(self, name: str) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM labels WHERE name = ?", (name,))
            self.connection.execute("DELETE FROM frames WHERE tape = ?", (name,))
