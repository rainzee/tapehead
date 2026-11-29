import time
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection, IntegrityError, connect

from msgspec.json import Decoder, decode, encode

from tapehead.event import Event
from tapehead.media.mem import MemTape
from tapehead.tape import Frame, Label

SCHEMA = """
CREATE TABLE IF NOT EXISTS labels (name TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS frames (
    tape TEXT NOT NULL,
    position INTEGER NOT NULL,
    frame TEXT NOT NULL,
    PRIMARY KEY (tape, position)
) WITHOUT ROWID;
"""


def open_database(path: Path) -> Connection:
    """连接数据库文件, 提交即落盘

    参数
    - path: 数据库文件
    """

    connection = connect(path)
    connection.execute("PRAGMA synchronous = FULL")

    return connection


class SqliteTape(MemTape):
    """SQLite 磁带, 每帧一行, 主键是磁带名和位置

    一次 record 是一个事务, 提交即落盘, 这一批帧要么全部录下要么一帧不留, 所以 flush 无事可做,
    位置已被占用说明这盘带另有写入方, 这次录入整体失败
    """

    def __init__(self, label: Label, path: Path) -> None:
        super().__init__(label)
        self.connection = open_database(path)
        rows = self.connection.execute("SELECT frame FROM frames WHERE tape = ? ORDER BY position", (label.name,))
        decoder = Decoder(Frame)
        self.frames = [decoder.decode(frame) for (frame,) in rows]

    async def record(self, *events: Event) -> list[Frame]:
        now = time.time()
        recorded = [Frame(recorded_at=now, event=event) for event in events]
        rows = [(self.label.name, len(self.frames) + i, encode(frame).decode()) for i, frame in enumerate(recorded)]
        with self.connection:
            self.connection.executemany("INSERT INTO frames VALUES (?, ?, ?)", rows)
        self.frames.extend(recorded)

        return recorded

    async def close(self) -> None:
        self.connection.close()


class SqliteSilo:
    """SQLite 介质磁带库, 所有磁带在同一个数据库文件里"""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(open_database(path)) as connection:
            connection.executescript(SCHEMA)

    async def create(self, label: Label) -> SqliteTape:
        with closing(open_database(self.path)) as connection, connection:
            try:
                connection.execute("INSERT INTO labels VALUES (?, ?)", (label.name, encode(label).decode()))
            except IntegrityError:
                raise FileExistsError(label.name) from None

        return SqliteTape(label, self.path)

    async def open(self, name: str) -> SqliteTape:
        with closing(open_database(self.path)) as connection:
            row = connection.execute("SELECT label FROM labels WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise FileNotFoundError(name)

        return SqliteTape(decode(row[0], type=Label), self.path)

    async def list(self) -> list[Label]:
        with closing(open_database(self.path)) as connection:
            rows = connection.execute("SELECT label FROM labels ORDER BY name").fetchall()

        return [decode(label, type=Label) for (label,) in rows]
