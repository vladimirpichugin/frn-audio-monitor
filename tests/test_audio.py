import audioop
import struct

import pytest

from frn.audio import AudioBuffer, ClockResampler, front_pair, to_speakers


def test_native_multichannel_driver_uses_only_front_pair():
    stereo = struct.pack("<4h", 100, -100, 50, -70)
    wide = to_speakers(stereo, 8)
    assert struct.unpack("<16h", wide) == (100, -100, *([0] * 6), 50, -70, *([0] * 6))
    assert front_pair(wide, 8) == stereo


def test_short_transmission_before_silence_is_played(monkeypatch):
    now = [1.0]
    monkeypatch.setattr("frn.audio.monotonic", lambda: now[0])
    buf = AudioBuffer(48000, 1, 48000, 1, 30)
    buf.volume(100, False)
    packet = struct.pack("<h", 400) * 120
    buf.put(packet)
    assert buf.take(480) == bytes(960)
    now[0] += 0.04
    assert buf.take(480) == packet.ljust(960, b"\0")


@pytest.mark.parametrize("src,dst", [(44100, 48000), (48000, 44100), (48000, 48000)])
@pytest.mark.parametrize("inc,outc", [(1, 2), (2, 1), (1, 1), (2, 2)])
def test_formats_and_chunk_continuity(src, dst, inc, outc):
    buf = AudioBuffer(src, inc, dst, outc, 30)
    # Non-constant waveform detects resets at fractional resampling boundaries.
    raw = b"".join(struct.pack("<h", (i % 47) * 100 - 2000) * inc for i in range(800))
    for pos in range(0, len(raw), 74 * inc):
        buf.put(raw[pos : pos + 74 * inc])
    expected = raw
    if inc != outc:
        expected = audioop.tostereo(raw, 2, 1, 1) if outc == 2 else audioop.tomono(raw, 2, 0.5, 0.5)
    if src != dst:
        expected, _ = audioop.ratecv(expected, 2, outc, src, dst, None)
    assert bytes(buf.data) == expected


def test_mute_gain_and_input_meter_are_independent():
    buf = AudioBuffer(48000, 1, 48000, 1, 20)
    data = struct.pack("<h", 8000) * 960
    buf.put(data)
    buf.volume(25, False)
    assert buf.take(480) == struct.pack("<h", 2000) * 480
    buf.volume(25, True)
    assert buf.take(480) == bytes(960)
    assert buf.snapshot()["peak"] == 8000
    assert buf.snapshot()["peak"] == 0
    assert struct.unpack_from("<h", data)[0] == 8000


def test_underflow_reprime_and_overflow_discards_old_audio():
    buf = AudioBuffer(48000, 1, 48000, 1, 30)
    buf.volume(100, False)
    for _ in range(100):
        assert buf.take(480) == bytes(960)
    assert buf.underruns == 0
    buf.put(struct.pack("<h", 101) * 1500, 2)
    assert len(buf.take(1600)) == 3200
    assert buf.underruns == 1
    assert buf.take(480) == bytes(960)
    buf.put(struct.pack("<h", 313) * 10000)
    assert buf.overruns == 1 and buf.xruns == 1
    assert buf.take(480) == struct.pack("<h", 313) * 480
    assert len(buf.data) <= buf.target * 2


@pytest.mark.parametrize(
    ("input_rate", "ppm"), [(48000, -4167), (48000, 4167), (44100, 520), (44100, -520)]
)
def test_independent_clocks_correct_without_xruns(input_rate, ppm):
    buf = AudioBuffer(input_rate, 1, 48000, 2, 30)
    buf.put(bytes(input_rate // 50 * 2))
    # Separate hardware clocks deliver whole input packets. Vary their ordering
    # at a few boundaries so the controller also sees one-packet scheduling jitter.
    packet = bytes(input_rate // 100 * 2)
    phase = 0
    settled_ppm = []
    for i in range(18000):
        phase += 1_000_000 + ppm
        while phase >= 1_000_000 and i % 127 != 1:
            buf.put(packet)
            phase -= 1_000_000
        assert len(buf.take(480)) == 480 * 4
        # Average two minutes after settling: at 520 ppm the clocks gain
        # only one full callback every 19 s.
        if i >= 6000:
            settled_ppm.append(buf.correction_ppm)
    assert buf.overruns == buf.underruns == 0
    assert abs(sum(settled_ppm) / len(settled_ppm) - ppm) < 200
    assert buf.snapshot()["queued_ms"] <= 40


@pytest.mark.parametrize("rate", [44100, 48000])
def test_resampler_changes_ratio_continuously_across_packet_boundaries(rate):
    coarse = ClockResampler(rate, 48000, 2)
    fine = ClockResampler(rate, 48000, 2)
    output = bytearray()
    for i, ppm in enumerate((0, 0, 1300, 2600, 0, -3000, 20)):
        # A ramp with a different slope on each channel exposes a dropped or
        # duplicated frame at a ratio change, even on a constant DC background.
        block = b"".join(struct.pack("<hh", n * 10, -n * 8) for n in range(i * 320, (i + 1) * 320))
        rendered = coarse.convert(block, ppm)
        assert rendered == b"".join(
            fine.convert(block[p : p + 92], ppm) for p in range(0, len(block), 92)
        )
        output.extend(rendered)
    samples = list(struct.iter_unpack("<hh", output))
    for a, b in zip(samples[:-1], samples[1:], strict=True):
        assert 8 <= b[0] - a[0] <= 11
        assert 6 <= a[1] - b[1] <= 9
