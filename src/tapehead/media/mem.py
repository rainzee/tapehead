from collections.abc import Sequence

from tapehead.tape import TapeConflict, TapeExists, TapeNotFound


class MemMedium:
    """内存介质, 随进程消失"""

    def __init__(self) -> None:
        self.tapes: dict[str, tuple[bytes, list[bytes]]] = {}

    async def create(self, name: str, label: bytes) -> None:
        if name in self.tapes:
            raise TapeExists(name)
        self.tapes[name] = (label, [])

    async def labels(self) -> list[bytes]:
        return [label for label, _ in self.tapes.values()]

    async def load(self, name: str) -> tuple[bytes, list[bytes]]:
        if name not in self.tapes:
            raise TapeNotFound(name)

        return self.tapes[name]

    async def append(self, name: str, position: int, frames: Sequence[bytes]) -> None:
        if name not in self.tapes:
            raise TapeNotFound(name)
        stored = self.tapes[name][1]
        if position != len(stored):
            raise TapeConflict(name)
        stored.extend(frames)

    async def delete(self, name: str) -> None:
        self.tapes.pop(name, None)
