import time
from collections.abc import Sequence
from typing import Protocol

from msgspec import Struct
from msgspec.json import Decoder, decode, encode

from tapehead.event import Event


class Label(Struct):
    """磁带标签, 创建时写定, 此后不变, 不读帧即可得到, created_at 由 Silo.create 填写"""

    name: str
    created_at: float


class Frame(Struct):
    """磁带上的一帧, recorded_at 由 Tape.record 填写, 位置就是下标"""

    recorded_at: float
    event: Event


class Medium(Protocol):
    """介质, 只管存取, 不认识标签和帧的内容, 实现由宿主提供

    交给它的标签和每一帧都是一份不含换行的 UTF-8 JSON 文档, 读回时必须逐字节相同
    """

    async def create(self, name: str, label: bytes) -> None:
        """存下一盘新带的标签, 返回时已落带, 同名的带已存在时抛出 TapeExists

        参数
        - name: 磁带名
        - label: 标签
        """
        ...

    async def labels(self) -> list[bytes]:
        """给出所有磁带的标签, 顺序不限"""
        ...

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        """读出一盘带的标签和按位置排好的全部帧, 没有这盘带时抛出 TapeNotFound

        参数
        - name: 磁带名
        """
        ...

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        """把一批帧接在这盘带的末尾, 返回时已落带, 这一批要么全部落带要么一帧不留

        position 上已经有帧, 说明这盘带另有写入方, 抛出 TapeConflict, 一帧不留
        标签不在, 说明这盘带已被删掉, 抛出 TapeNotFound, 一帧不留

        参数
        - name: 磁带名
        - position: 第一帧的位置, 也就是调用方所知的磁带长度
        - frames: 至少一帧
        """
        ...

    async def delete(self, name: str) -> None:
        """删掉一盘带的标签和全部帧, 标签不在时也要清掉残留的帧, 这样中途失败后再删一次就能删完

        同时进行的 append 要么连同这盘带一起被删掉, 要么抛出 TapeNotFound, 不能留下没有标签的帧

        参数
        - name: 磁带名
        """
        ...


class Tape:
    """磁带, 从 Silo 取得

    同一盘带同一时刻只有一个写入方, 另一个写入方录入之后, 这盘带再录入会抛出 TapeConflict,
    被删掉之后再录入会抛出 TapeNotFound
    """

    def __init__(self, label: Label, medium: Medium, frames: list[Frame]) -> None:
        self.label = label
        self.medium = medium
        self.frames = frames

    async def record(self, *events: Event) -> list[Frame]:
        """把事实按顺序录成连续的帧, 返回时已落带, 这一批要么全部录下要么一帧不留

        参数
        - events: 还没落带的事实, 录入时间由磁带填写
        """

        if not events:
            return []

        now = time.time()
        recorded = [Frame(recorded_at=now, event=event) for event in events]
        await self.medium.append(self.label.name, len(self.frames), [encode(frame) for frame in recorded])
        self.frames.extend(recorded)

        return recorded

    async def read(self, start: int = 0, stop: int | None = None) -> list[Frame]:
        """读取 [start, stop) 的帧

        参数
        - start: 起始位置, 含
        - stop: 结束位置, 不含, 省略时读到末尾
        """

        return self.frames[start:stop]


class Silo:
    """带库, 负责磁带在一种介质上的出入库"""

    def __init__(self, medium: Medium) -> None:
        """
        参数
        - medium: 带库建在其上的介质
        """

        self.medium = medium

    async def create(self, name: str) -> Tape:
        """新建一盘带, 创建时间由带库填写, 同名的带已存在时抛出 TapeExists

        参数
        - name: 磁带名, 这盘带在库里唯一的身份
        """

        label = Label(name=name, created_at=time.time())
        await self.medium.create(name, encode(label))

        return Tape(label, self.medium, [])

    async def open(self, name: str) -> Tape:
        """打开已有的一盘带, 没有这盘带时抛出 TapeNotFound

        参数
        - name: 磁带名
        """

        label, frames = await self.medium.load(name)
        decoder = Decoder(Frame)

        return Tape(decode(label, type=Label), self.medium, [decoder.decode(frame) for frame in frames])

    async def list(self) -> list[Label]:
        """列出所有磁带标签, 按名字排序"""

        labels = [decode(label, type=Label) for label in await self.medium.labels()]

        return sorted(labels, key=lambda label: label.name)

    async def delete(self, name: str) -> None:
        """删掉一盘带, 没有这盘带时什么也不做, 中途失败时再删一次即可

        参数
        - name: 磁带名, 删掉之后不要再用来建带, 否则还拿着旧带的一方可能录进新带
        """

        await self.medium.delete(name)


class TapeExists(Exception):
    """同名的磁带已经存在"""


class TapeNotFound(Exception):
    """没有这个名字的磁带"""


class TapeConflict(Exception):
    """要录入的位置上已经有帧, 这盘带另有写入方, 手里的磁带已经过期, 重新打开后再录"""
