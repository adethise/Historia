"""Just enough Opus (RFC 6716) to place packets on a timeline without decoding."""

#: A 20 ms CELT fullband silence frame; the frame Discord itself sends for silence.
SILENCE_FRAME = b"\xf8\xff\xfe"
SILENCE_SAMPLES = 960

_SILK = (480, 960, 1920, 2880)
_HYBRID = (480, 960)
_CELT = (120, 240, 480, 960)


class InvalidOpusPacket(ValueError):
    pass


def packet_samples(packet: bytes) -> int:
    """Number of 48 kHz samples one Opus packet decodes to (RFC 6716 section 3.1)."""
    if not packet:
        raise InvalidOpusPacket("empty packet")
    toc = packet[0]
    config = toc >> 3
    if config < 12:
        frame = _SILK[config % 4]
    elif config < 16:
        frame = _HYBRID[config % 2]
    else:
        frame = _CELT[config % 4]
    code = toc & 0x03
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        if len(packet) < 2:
            raise InvalidOpusPacket("code 3 packet without frame count")
        count = packet[1] & 0x3F
        if count == 0:
            raise InvalidOpusPacket("code 3 packet with zero frames")
    total = frame * count
    if total > 5760:  # 120 ms maximum
        raise InvalidOpusPacket(f"packet duration {total} samples exceeds 120 ms")
    return total
