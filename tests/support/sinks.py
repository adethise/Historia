"""A chunk sink that writes real files without the full session vault."""

from __future__ import annotations

from pathlib import Path

from historia.capture.track_recorder import ChunkFile, ClosedChunk
from historia.storage.atomic import PartialChunk


class DirSink:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.dir = directory
        self.closed: list[ClosedChunk] = []

    def path(self, seq: int) -> Path:
        return self.dir / f"{seq:06d}.ogg"

    def open_chunk(self, seq: int) -> ChunkFile:
        return PartialChunk(self.path(seq))

    def chunk_committed(self, chunk: ClosedChunk) -> None:
        self.closed.append(chunk)
