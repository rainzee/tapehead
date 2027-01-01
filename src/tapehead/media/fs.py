import os
from collections.abc import Sequence
from pathlib import Path

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound


class FsMedium:
    """文件系统介质, 一盘带是目录下的一个标签文件和一个 JSONL 帧文件, 每帧一行

    一批帧一次写入并 fsync, 进程崩溃不会留下半批, 断电时可能只留下这一批靠前的几帧,
    最后一行没有换行说明这一帧没有写完, 读带时截掉

    另有写入方是靠帧数和文件长度对不上发现的, 同一进程内是准确的, 不同进程之间检查和写入不是原子的,
    两个进程恰好同时录入, 或一个录入一个删除时发现不了, 需要多个进程写同一批带时换用数据库介质
    """

    def __init__(self, directory: Path) -> None:
        """
        参数
        - directory: 存放磁带的目录, 不存在时创建
        """

        self.directory = directory
        self.tails: dict[str, tuple[int, int]] = {}
        directory.mkdir(parents=True, exist_ok=True)

    async def create(self, name: str, label: bytes) -> None:
        try:
            with (self.directory / f"{name}.label.json").open("xb") as file:
                file.write(label)
                file.flush()
                os.fsync(file.fileno())
        except FileExistsError:
            raise TapeExists(name) from None
        self.tails[name] = (0, 0)

    async def labels(self) -> list[bytes]:
        return [path.read_bytes() for path in self.directory.glob("*.label.json")]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        try:
            label = (self.directory / f"{name}.label.json").read_bytes()
        except FileNotFoundError:
            raise TapeNotFound(name) from None

        path = self.directory / f"{name}.jsonl"
        data = path.read_bytes() if path.exists() else b""
        complete = data[: data.rfind(b"\n") + 1]
        if len(complete) < len(data):
            with path.open("r+b") as file:
                file.truncate(len(complete))
        frames = complete.splitlines()
        self.tails[name] = (len(frames), len(complete))

        return label, frames

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        if not (self.directory / f"{name}.label.json").exists():
            raise TapeNotFound(name)

        path = self.directory / f"{name}.jsonl"
        count, size = self.tails[name]
        if position != count or (path.stat().st_size if path.exists() else 0) != size:
            raise TapeConflict(name)

        data = b"".join(frame + b"\n" for frame in frames)
        with path.open("ab") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        self.tails[name] = (count + len(frames), size + len(data))

    async def delete(self, name: str) -> None:
        (self.directory / f"{name}.label.json").unlink(missing_ok=True)
        (self.directory / f"{name}.jsonl").unlink(missing_ok=True)
