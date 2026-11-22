"""A scripted stand-in for the Discord capture adapter."""

from __future__ import annotations

from functools import lru_cache

from historia.capture.port import Member, OpusPacket
from historia.core.clock import FakeClock
from historia.recording.session import RecordingSession
from tests.support.audio import encode_tone

FRAME_NS = 20_000_000


class FakeControl:
    def __init__(self) -> None:
        self.subscribed: set[str] = set()
        self.calls: list[tuple[str, str]] = []
        self.disconnected = False

    def subscribe(self, user_id: str) -> None:
        self.subscribed.add(user_id)
        self.calls.append(("subscribe", user_id))

    def unsubscribe(self, user_id: str) -> None:
        self.subscribed.discard(user_id)
        self.calls.append(("unsubscribe", user_id))

    def disconnect(self) -> None:
        self.disconnected = True
        self.calls.append(("disconnect", ""))


@lru_cache(maxsize=8)
def tone(seconds: float, freq: float) -> tuple[bytes, ...]:
    return tuple(encode_tone(seconds, freq))


class Speaker:
    """One Discord user sending packets; sequence and RTP advance like a real client."""

    def __init__(self, user_id: str, name: str, ssrc: int, freq: float = 440.0):
        self.member = Member(user_id, name)
        self.ssrc = ssrc
        self.freq = freq
        self.seq = 1000
        self.rtp = 50_000

    @property
    def user_id(self) -> str:
        return self.member.user_id

    def packet(self, data: bytes, at_ns: int) -> OpusPacket:
        p = OpusPacket(
            self.user_id, self.ssrc, self.seq & 0xFFFF, self.rtp & 0xFFFFFFFF, at_ns, data
        )
        self.seq += 1
        self.rtp += 960
        return p

    def reconnect(self) -> None:
        """A rejoining Discord client gets a new SSRC."""
        self.ssrc += 1000


def play(
    session: RecordingSession, clock: FakeClock, speaker: Speaker, packets: list[bytes]
) -> None:
    """``speaker`` sends ``packets`` one per 20 ms of fake time."""
    for i, data in enumerate(packets):
        clock.advance(ns=FRAME_NS)
        session.handle(speaker.packet(data, session.offset_now()))
        if i % 50 == 49:
            session.tick()
    session.tick()


def run(
    session: RecordingSession,
    clock: FakeClock,
    seconds: float,
    speakers: list[Speaker] = (),  # type: ignore[assignment]
) -> None:
    """Advance time by ``seconds``; each speaker in ``speakers`` talks the whole time."""
    frames = round(seconds * 50)
    streams = {s.user_id: tone(seconds, s.freq) for s in speakers}
    for i in range(frames):
        clock.advance(ns=FRAME_NS)
        for s in speakers:
            session.handle(s.packet(streams[s.user_id][i], session.offset_now()))
        if i % 50 == 49:
            session.tick()
    session.tick()
