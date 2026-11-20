"""Adapts the session vault to the track recorder's ChunkSink port."""

from __future__ import annotations

from collections.abc import Callable

from historia.capture.track_recorder import ChunkFile, ClosedChunk
from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.core.models import ChunkRecord, samples_to_ns
from historia.storage.atomic import PartialChunk
from historia.storage.vault import SessionVault


class VaultTrackSink:
    def __init__(
        self,
        vault: SessionVault,
        participant_id: str,
        track_id: str,
        clock: Clock,
        on_commit: Callable[[ChunkRecord], None] | None = None,
    ):
        self._vault = vault
        self._pid = participant_id
        self._tid = track_id
        self._clock = clock
        self._on_commit = on_commit

    def open_chunk(self, seq: int) -> ChunkFile:
        return self._vault.open_chunk(self._pid, self._tid, seq)

    def chunk_committed(self, chunk: ClosedChunk) -> None:
        assert isinstance(chunk.file, PartialChunk)
        record = ChunkRecord(
            id=new_id(),
            track_id=self._tid,
            seq=chunk.seq,
            path=self._vault.relative(chunk.file.final),
            start_sample=chunk.start_sample,
            sample_count=chunk.sample_count,
            start_offset_ns=samples_to_ns(chunk.start_sample),
            duration_ns=samples_to_ns(chunk.sample_count),
            byte_length=chunk.file.byte_length,
            sha256=chunk.sha256,
            packet_count=chunk.packet_count,
            silence_frames=chunk.silence_frames,
            committed_utc=iso_utc(self._clock.utc_now()),
        )
        self._vault.record_chunk(self._pid, self._tid, record)
        if self._on_commit is not None:
            self._on_commit(record)
