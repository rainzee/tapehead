import asyncio
from collections.abc import Sequence

from obstore import get_async, put_async
from obstore import list as list_objects
from obstore.exceptions import AlreadyExistsError
from obstore.store import S3Store

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound


class S3Medium:
    """S3 介质, 标签存在 labels/{name}.json, 一批帧是一个对象, 以第一帧的位置为键, 存在 frames/{name}/{position}.jsonl

    每个对象都用 If-None-Match: * 条件写入, 一个 PUT 不可分, 返回即落带, 位置已被占用时服务端拒绝,
    跨进程的单写也由服务端保证, 要求对象存储支持条件写入, AWS S3, Ceph RGW, MinIO 都支持

    读带时从位置 0 沿着对象链读下去, 每个对象的帧数给出下一个对象的位置
    """

    def __init__(self, store: S3Store) -> None:
        """
        参数
        - store: 指向一个桶的 obstore S3Store, 由宿主创建, 可以带 prefix 让多套磁带共用一个桶,
          内网 HTTP 端点要在 client_options 里打开 allow_http
        """

        self.store = store

    async def create(self, name: str, label: bytes) -> None:
        try:
            await put_async(self.store, f"labels/{name}.json", label, mode="create")
        except AlreadyExistsError:
            raise TapeExists(name) from None

    async def labels(self) -> list[bytes]:
        paths = [meta["path"] async for batch in list_objects(self.store, "labels/") for meta in batch]

        return list(await asyncio.gather(*(self.read(path) for path in paths)))

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        try:
            label = await self.read(f"labels/{name}.json")
        except FileNotFoundError:
            raise TapeNotFound(name) from None

        prefix = f"frames/{name}/"
        listed = [meta["path"] async for batch in list_objects(self.store, prefix) for meta in batch]
        paths = [path for path in listed if "/" not in path.removeprefix(prefix)]
        batches = dict(zip(paths, await asyncio.gather(*(self.read(path) for path in paths)), strict=True))
        frames: list[bytes] = []
        while (data := batches.get(self.frames_path(name, len(frames)))) is not None:
            frames += data.split(b"\n")

        return label, frames

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        path = self.frames_path(name, position)
        data = b"\n".join(frames)
        try:
            await put_async(self.store, path, data, mode="create")
        except AlreadyExistsError:
            # 超时重试时, 上一次请求可能已经写入, 内容逐字节相同说明落带的就是这一批
            if await self.read(path) != data:
                raise TapeConflict(name) from None

    async def read(self, path: str) -> bytes:
        """读出一个对象的全部字节, 不存在时抛出 FileNotFoundError

        参数
        - path: 对象在 store 内的路径
        """

        result = await get_async(self.store, path)

        return bytes(await result.bytes_async())

    def frames_path(self, name: str, position: int) -> str:
        """一批帧的对象路径, 位置补零到 20 位, 列出时字典序就是位置顺序

        参数
        - name: 磁带名
        - position: 这一批第一帧的位置
        """

        return f"frames/{name}/{position:020d}.jsonl"
