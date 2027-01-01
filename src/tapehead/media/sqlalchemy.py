from collections.abc import Sequence

from sqlalchemy import Column, Integer, MetaData, Table, Text, delete, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound


class SqlalchemyMedium:
    """SQLAlchemy 介质, 支持 PostgreSQL 和 SQLite, 每帧一行, 主键是磁带名和位置

    一批帧是一个事务, 提交即落带, 位置已被占用时主键冲突, 整个事务回滚,
    连接只在存取时从 engine 借用, 打开着的磁带不占连接
    """

    def __init__(self, engine: AsyncEngine, metadata: MetaData) -> None:
        """
        参数
        - engine: 由宿主提供和关闭, 不能是 AUTOCOMMIT, 那样一批帧不再是一个事务
        - metadata: 磁带的两张表登记在这里, 随宿主自己的表一起建出和迁移
        """

        self.engine = engine
        self.tape_labels = Table(
            "tape_labels",
            metadata,
            Column("name", Text, primary_key=True),
            Column("label", Text, nullable=False),
            keep_existing=True,
        )
        self.tape_frames = Table(
            "tape_frames",
            metadata,
            Column("tape", Text, primary_key=True),
            Column("position", Integer, primary_key=True),
            Column("frame", Text, nullable=False),
            keep_existing=True,
        )

    async def create(self, name: str, label: bytes) -> None:
        try:
            async with self.engine.begin() as connection:
                await connection.execute(insert(self.tape_labels).values(name=name, label=label.decode()))
        except IntegrityError:
            raise TapeExists(name) from None

    async def labels(self) -> list[bytes]:
        async with self.engine.connect() as connection:
            labels = await connection.scalars(select(self.tape_labels.c.label))

            return [label.encode() for label in labels]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        labels, frames = self.tape_labels.c, self.tape_frames.c
        async with self.engine.connect() as connection:
            label = await connection.scalar(select(labels.label).where(labels.name == name))
            if label is None:
                raise TapeNotFound(name)
            rows = await connection.scalars(select(frames.frame).where(frames.tape == name).order_by(frames.position))

            return label.encode(), [frame.encode() for frame in rows]

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        rows = [{"tape": name, "position": position + i, "frame": frame.decode()} for i, frame in enumerate(frames)]
        labels = self.tape_labels.c
        # 锁住标签行, 同时进行的删除等这一批提交后才删帧, 不会漏掉它
        locked = select(labels.name).where(labels.name == name).with_for_update(read=True, key_share=True)
        try:
            async with self.engine.begin() as connection:
                # 先写再查标签, SQLite 没有行锁, 靠第一次写入拿到的写锁挡住删除
                await connection.execute(insert(self.tape_frames), rows)
                if await connection.scalar(locked) is None:
                    raise TapeNotFound(name)
        except IntegrityError:
            raise TapeConflict(name) from None

    async def delete(self, name: str) -> None:
        # 分成两个事务, 宿主用 REPEATABLE READ 时, 同一个事务看不到等锁期间提交的帧
        async with self.engine.begin() as connection:
            await connection.execute(delete(self.tape_labels).where(self.tape_labels.c.name == name))
        async with self.engine.begin() as connection:
            await connection.execute(delete(self.tape_frames).where(self.tape_frames.c.tape == name))
