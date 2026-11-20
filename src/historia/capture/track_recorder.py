"""Turns one track's timeline into bounded, independently playable Ogg Opus chunks.

Chunks cover fixed windows of the timeline (default 30 s). Pages are written and
fsynced about once a second, so a crash loses roughly a second of the open chunk, and
the open chunk's ``.partial`` file stays recoverable. A chunk is renamed to its final
name and indexed only after it is complete.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from historia.capture.ogg import OggOpusStream
from historia.capture.timeline import TrackTimeline
from historia.core.models import SAMPLE_RATE


class ChunkFile(Protocol):
    byte_length: int

    def write(self, data: bytes) -> None: ...

    def sync(self) -> None: ...

    def commit(self) -> str: ...

    def abandon(self) -> None: ...


@dataclass(frozen=True)
class ClosedChunk:
    seq: int
    file: ChunkFile
    sha256: str
    start_sample: int
    sample_count: int
    packet_count: int
    silence_frames: int


class ChunkSink(Protocol):
    def open_chunk(self, seq: int) -> ChunkFile: ...

    def chunk_committed(self, chunk: ClosedChunk) -> None: ...


class WriteFault(Exception):
    """Raised when evidence could not be written; the recorder is then dead."""


class _OpenChunk:
    def __init__(self, seq: int, file: ChunkFile, start_sample: int, channels: int):
        self.seq = seq
        self.file = file
        self.start_sample = start_sample
        self.samples = 0
        self.packets = 0
        self.silence = 0
        self.stream = OggOpusStream(secrets.randbits(32), channels)
        file.write(self.stream.headers())


class TrackRecorder:
    def __init__(
        self,
        sink: ChunkSink,
        start_sample: int,
        chunk_samples: int = 30 * SAMPLE_RATE,
        page_packets: int = 50,
        channels: int = 2,
    ):
        if chunk_samples <= 0:
            raise ValueError("chunk_samples must be positive")
        self._sink = sink
        self._chunk_samples = chunk_samples
        self._page_packets = page_packets
        self._channels = channels
        self._chunk: _OpenChunk | None = None
        self._next_seq = 1
        self.failed = False
        self.closed = False
        self.chunks_committed = 0
        self.timeline = TrackTimeline(start_sample, self._on_frame)

    @property
    def position(self) -> int:
        return self.timeline.position

    def _guard(self) -> None:
        if self.failed:
            raise WriteFault("track recorder already failed")
        if self.closed:
            raise RuntimeError("track recorder is closed")

    def push(self, ssrc: int, seq: int, rtp_ts: int, arrival_sample: int, data: bytes) -> None:
        self._guard()
        self._run(lambda: self.timeline.push(ssrc, seq, rtp_ts, arrival_sample, data))

    def advance_to(self, sample: int) -> None:
        self._guard()
        self._run(lambda: self.timeline.advance_to(sample))

    def close(self) -> None:
        """Commit the open chunk (if any). Safe to call once; raises WriteFault on failure."""
        if self.closed:
            return
        if self.failed:
            self.closed = True
            raise WriteFault("track recorder already failed")
        try:
            self._run(self._commit_open)
        finally:
            self.closed = True

    def _run(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except OSError as e:
            self.failed = True
            if self._chunk is not None:
                self._chunk.file.abandon()
                self._chunk = None
            raise WriteFault(str(e)) from e

    def _on_frame(self, data: bytes, samples: int, silence: bool) -> None:
        chunk = self._chunk
        if chunk is not None and chunk.samples + samples > self._chunk_samples:
            self._commit_open()
            chunk = None
        if chunk is None:
            start = self.timeline.position  # emit happens before position advances
            chunk = _OpenChunk(
                self._next_seq, self._sink.open_chunk(self._next_seq), start, self._channels
            )
            self._next_seq += 1
            self._chunk = chunk
        chunk.stream.add(data, samples)
        chunk.samples += samples
        chunk.packets += 1
        chunk.silence += int(silence)
        if chunk.stream.pending_packets >= self._page_packets:
            chunk.file.write(chunk.stream.take_pages())
            chunk.file.sync()

    def _commit_open(self) -> None:
        chunk = self._chunk
        if chunk is None:
            return
        chunk.file.write(chunk.stream.take_pages(eos=True))
        digest = chunk.file.commit()
        self._chunk = None
        self.chunks_committed += 1
        self._sink.chunk_committed(
            ClosedChunk(
                seq=chunk.seq,
                file=chunk.file,
                sha256=digest,
                start_sample=chunk.start_sample,
                sample_count=chunk.samples,
                packet_count=chunk.packets,
                silence_frames=chunk.silence,
            )
        )
