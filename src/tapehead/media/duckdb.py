from collections.abc import Sequence

from duckdb import ConstraintException, DuckDBPyConnection

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound

SCHEMA = """
CREATE TABLE IF NOT EXISTS tape_labels (name VARCHAR PRIMARY KEY, label BLOB);
CREATE TABLE IF NOT EXISTS tape_frames (tape VARCHAR, position INTEGER, frame BLOB, PRIMARY KEY (tape, position));
"""

APPEND = """
INSERT INTO tape_frames
SELECT name, $position + ordinality - 1, frame
FROM tape_labels, unnest($frames) WITH ORDINALITY AS batch(frame, ordinality)
WHERE name = $name
"""


class DuckdbMedium:
    """DuckDB 介质, 每帧一行, 主键是磁带名和位置, 字节原样存成 BLOB

    一批帧由一条 INSERT 写入, 一条语句即一个事务, 提交即落带, 位置已被占用时主键冲突, 一帧不留,
    数据库文件同一时刻只能被一个进程打开, 多个进程写同一批带时换用 SqlalchemyMedium
    """

    def __init__(self, connection: DuckDBPyConnection) -> None:
        """
        参数
        - connection: DuckDB 连接, 由宿主打开和关闭, 可以与宿主自己的表共用一个数据库, 没有 SCHEMA 定义的两张表时建出来
        """

        self.connection = connection
        connection.execute(SCHEMA)

    async def create(self, name: str, label: bytes) -> None:
        try:
            self.connection.execute("INSERT INTO tape_labels VALUES (?, ?)", [name, label])
        except ConstraintException:
            raise TapeExists(name) from None

    async def labels(self) -> list[bytes]:
        rows = self.connection.execute("SELECT label FROM tape_labels").fetchall()
        return [label for (label,) in rows]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        row = self.connection.execute("SELECT label FROM tape_labels WHERE name = ?", [name]).fetchone()
        if row is None:
            raise TapeNotFound(name)

        rows = self.connection.execute("SELECT frame FROM tape_frames WHERE tape = ? ORDER BY position", [name]).fetchall()
        return row[0], [frame for (frame,) in rows]

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        try:
            result = self.connection.execute(APPEND, {"name": name, "position": position, "frames": frames}).fetchone()
        except ConstraintException:
            raise TapeConflict(name) from None
        if result == (0,):
            raise TapeNotFound(name)

    async def delete(self, name: str) -> None:
        # 不开事务, 宿主的连接可能已经在事务里
        self.connection.execute("DELETE FROM tape_labels WHERE name = ?", [name])
        self.connection.execute("DELETE FROM tape_frames WHERE tape = ?", [name])
