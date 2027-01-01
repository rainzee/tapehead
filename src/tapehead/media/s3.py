import asyncio
from collections.abc import Sequence

from obstore import delete_async, get_async, list_with_delimiter_async, put_async
from obstore import list as list_objects
from obstore.exceptions import AlreadyExistsError
from obstore.store import S3Store

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound


class S3Medium:
    """S3 介质, 标签存在 labels/{name}.json, 一批帧是一个对象, 以补零到 20 位的第一帧位置为键, 存在 frames/{name}/{position}.jsonl

    每个对象都用 If-None-Match: * 条件写入, 一个 PUT 不可分, 返回即落带, 位置已被占用时服务端拒绝,
    跨进程的单写也由服务端保证, 要求对象存储支持条件写入, AWS S3, Ceph RGW, MinIO 都支持

    冲突时一帧不写, 带下不会有链外的对象, 读带时按列出的字典序读出全部对象, 就是位置顺序

    删除先删标签再列出帧, 录入先写帧再读标签, 标签还在, 这一批就一定会被之后的删除列到, 不在就由录入方自己删掉,
    录入方恰好在两步之间崩溃会留下没有标签的帧, 再删一次可以清掉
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
        labels = await asyncio.gather(*(self._read(path) for path in paths))
        return [label for label in labels if label is not None]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        listed = await list_with_delimiter_async(self.store, f"frames/{name}/")
        batches = await asyncio.gather(*(self._read(meta["path"]) for meta in listed["objects"]))
        # 标签最后读, 它还在, 说明读帧时删除没有开始, 读到的帧没有缺口
        label = await self._read(f"labels/{name}.json")
        if label is None:
            raise TapeNotFound(name)
        frames = [frame for data in batches if data is not None for frame in data.split(b"\n")]

        return label, frames

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        path = f"frames/{name}/{position:020d}.jsonl"
        data = b"\n".join(frames)

        try:
            await put_async(self.store, path, data, mode="create")
        except AlreadyExistsError:
            # obstore 在 5xx 或断连后会重试 PUT, 上一次可能已经写入, 内容逐字节相同说明落带的就是这一批
            if await self._read(path) != data:
                raise TapeConflict(name) from None

        if await self._read(f"labels/{name}.json") is None:
            await delete_async(self.store, path)
            raise TapeNotFound(name)

    async def delete(self, name: str) -> None:
        await delete_async(self.store, f"labels/{name}.json")
        # 只列这一层, 名字以它加斜杠开头的是别的带
        listed = await list_with_delimiter_async(self.store, f"frames/{name}/")
        await delete_async(self.store, [meta["path"] for meta in listed["objects"]])

    async def _read(self, path: str) -> bytes | None:
        """读出 store 内一个对象的全部字节, 不存在时返回 None"""

        try:
            result = await get_async(self.store, path)
        except FileNotFoundError:
            return None
        return bytes(await result.bytes_async())
