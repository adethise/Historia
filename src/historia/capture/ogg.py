"""Minimal Ogg Opus muxer (RFC 3533, RFC 7845) for pass-through archival.

Each chunk is an independent, playable Ogg Opus file: its own serial number, header
pages, and granule positions starting at zero. Pre-skip is 0 so that decoded sample
N of a chunk sits exactly at ``chunk.start_sample + N`` on the session timeline;
Discord packets come from a running encoder, so there is no stream-start priming to
skip.
"""

from __future__ import annotations

import struct

_CRC_TABLE = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7) if _r & 0x80000000 else (_r << 1)
    _CRC_TABLE.append(_r & 0xFFFFFFFF)


def ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


HEADER_CONTINUED = 0x01
HEADER_BOS = 0x02
HEADER_EOS = 0x04
MAX_SEGMENTS = 255


def _lacing(packet: bytes) -> list[int]:
    n = len(packet)
    return [255] * (n // 255) + [n % 255]


def build_page(
    serial: int, page_seq: int, granule: int, packets: list[bytes], header_type: int = 0
) -> bytes:
    segments: list[int] = []
    for p in packets:
        segments.extend(_lacing(p))
    if len(segments) > MAX_SEGMENTS:
        raise ValueError("too many segments for one Ogg page")
    header = struct.pack(
        "<4sBBqIIIB",
        b"OggS",
        0,
        header_type,
        granule,
        serial,
        page_seq,
        0,
        len(segments),
    ) + bytes(segments)
    page = bytearray(header + b"".join(packets))
    struct.pack_into("<I", page, 22, ogg_crc(bytes(page)))
    return bytes(page)


def opus_head(channels: int = 2, pre_skip: int = 0, input_rate: int = 48_000) -> bytes:
    return struct.pack("<8sBBHIhB", b"OpusHead", 1, channels, pre_skip, input_rate, 0, 0)


def opus_tags(vendor: str = "historia") -> bytes:
    v = vendor.encode("utf-8")
    return b"OpusTags" + struct.pack("<I", len(v)) + v + struct.pack("<I", 0)


class OggOpusStream:
    """Accumulates Opus packets and renders Ogg pages on request."""

    def __init__(self, serial: int, channels: int = 2):
        self.serial = serial & 0xFFFFFFFF
        self.channels = channels
        self._page_seq = 0
        self._granule = 0
        self._pending: list[bytes] = []
        self._pending_segments = 0
        self._ready: list[bytes] = []  # pages completed because the segment table filled

    @property
    def granule(self) -> int:
        return self._granule

    def headers(self) -> bytes:
        head = build_page(self.serial, 0, 0, [opus_head(self.channels)], HEADER_BOS)
        tags = build_page(self.serial, 1, 0, [opus_tags()])
        self._page_seq = 2
        return head + tags

    def add(self, packet: bytes, samples: int) -> None:
        need = len(_lacing(packet))
        if self._pending_segments + need > MAX_SEGMENTS:
            self._ready.append(self._render(0))
        self._pending.append(packet)
        self._pending_segments += need
        self._granule += samples

    @property
    def pending_packets(self) -> int:
        return len(self._pending)

    def _render(self, header_type: int) -> bytes:
        # Granule of a page is the end position of the last packet completed on it.
        # When a page is cut early (segment table full) the packet that did not fit
        # has not been added to _granule yet, so _granule is correct here.
        page = build_page(self.serial, self._page_seq, self._granule, self._pending, header_type)
        self._page_seq += 1
        self._pending = []
        self._pending_segments = 0
        return page

    def take_pages(self, *, eos: bool = False) -> bytes:
        """Return all finished pages plus the pending packets as a final page."""
        out = self._ready
        self._ready = []
        if self._pending or eos:
            out.append(self._render(HEADER_EOS if eos else 0))
        return b"".join(out)


# -- reading (recovery) ---------------------------------------------------------------


class OggPage:
    __slots__ = ("end", "granule", "header_type", "offset", "serial")

    def __init__(self, offset: int, end: int, header_type: int, granule: int, serial: int):
        self.offset = offset
        self.end = end
        self.header_type = header_type
        self.granule = granule
        self.serial = serial


def read_pages(data: bytes) -> list[OggPage]:
    """Parse consecutive valid pages from the start of ``data``.

    Stops at the first page that is truncated, malformed, or fails its CRC, which is
    exactly where a crash interrupted the writer.
    """
    pages: list[OggPage] = []
    pos = 0
    while pos + 27 <= len(data):
        if data[pos : pos + 4] != b"OggS" or data[pos + 4] != 0:
            break
        header_type = data[pos + 5]
        granule, serial, _seq, crc = struct.unpack_from("<qIII", data, pos + 6)
        nseg = data[pos + 26]
        seg_end = pos + 27 + nseg
        if seg_end > len(data):
            break
        end = seg_end + sum(data[pos + 27 : seg_end])
        if end > len(data):
            break
        page = bytearray(data[pos:end])
        page[22:26] = b"\0\0\0\0"
        if ogg_crc(bytes(page)) != crc:
            break
        pages.append(OggPage(pos, end, header_type, granule, serial))
        pos = end
    return pages


def salvage_opus(data: bytes) -> tuple[bytes, int] | None:
    """Return ``(complete_pages, sample_count)`` for an interrupted Ogg Opus file.

    Needs the two header pages and at least one audio page; returns None otherwise.
    With pre-skip 0 (ADR 0004) the last page's granule is the decodable length.
    """
    pages = read_pages(data)
    if len(pages) < 3 or not data.startswith(b"OggS") or b"OpusHead" not in data[: pages[0].end]:
        return None
    last = pages[-1]
    return data[: last.end], last.granule
