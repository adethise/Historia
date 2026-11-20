"""Guards: chunks that players refuse to open, or whose duration is misreported."""

from pathlib import Path

import pytest

from historia.capture.ogg import OggOpusStream, _lacing, build_page, ogg_crc
from historia.capture.opus import SILENCE_FRAME, InvalidOpusPacket, packet_samples
from tests.support.audio import decode_ogg, encode_tone


def test_silence_frame_is_20ms() -> None:
    assert packet_samples(SILENCE_FRAME) == 960


def test_libopus_packets_are_20ms() -> None:
    packets = encode_tone(0.2)
    assert len(packets) == 10
    assert {packet_samples(p) for p in packets} == {960}


def test_code3_packet_frame_count() -> None:
    toc = (31 << 3) | 0x03  # CELT 20 ms, code 3
    assert packet_samples(bytes([toc, 3, 0, 0])) == 2880


def test_invalid_packets_rejected() -> None:
    with pytest.raises(InvalidOpusPacket):
        packet_samples(b"")
    with pytest.raises(InvalidOpusPacket):
        packet_samples(bytes([(31 << 3) | 0x03, 0]))


def test_lacing_values() -> None:
    assert _lacing(b"x" * 300) == [255, 45]
    assert _lacing(b"x" * 510) == [255, 255, 0]
    assert _lacing(b"") == [0]


def test_page_crc_field_is_consistent() -> None:
    page = bytearray(build_page(1, 0, 0, [b"abc"]))
    stored = int.from_bytes(page[22:26], "little")
    page[22:26] = b"\0\0\0\0"
    assert ogg_crc(bytes(page)) == stored


def test_stream_round_trips_through_ffmpeg(tmp_path: Path) -> None:
    packets = encode_tone(1.0)
    s = OggOpusStream(serial=1234)
    data = s.headers()
    for i, p in enumerate(packets):
        s.add(p, 960)
        if i % 7 == 6:
            data += s.take_pages()
    data += s.take_pages(eos=True)
    path = tmp_path / "t.ogg"
    path.write_bytes(data)
    decoded = decode_ogg(path)
    assert len(decoded) == 48_000
    assert abs(decoded).max() > 0.1


def test_segment_table_overflow_splits_pages(tmp_path: Path) -> None:
    s = OggOpusStream(serial=9)
    data = s.headers()
    for _ in range(600):  # 600 one-segment packets need three pages
        s.add(SILENCE_FRAME, 960)
    data += s.take_pages(eos=True)
    assert data.count(b"OggS") == 2 + 3
    path = tmp_path / "s.ogg"
    path.write_bytes(data)
    assert len(decode_ogg(path)) == 600 * 960
