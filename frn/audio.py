"""Bounded stereo/mono PCM16 bridge. All sample math runs on the monitor copy."""

import audioop
from array import array
from threading import Lock
from time import monotonic


def front_pair(pcm, channels):
    """Keep front left/right when a driver requires its native surround format."""
    if channels <= 2:
        return pcm
    samples = array("h", pcm)
    stereo = array("h", [0]) * (2 * len(samples) // channels)
    stereo[::2], stereo[1::2] = samples[::channels], samples[1::channels]
    return stereo.tobytes()


def to_speakers(pcm, channels):
    if channels <= 2:
        return pcm
    stereo = array("h", pcm)
    samples = array("h", [0]) * (len(stereo) // 2 * channels)
    samples[::channels], samples[1::channels] = stereo[::2], stereo[1::2]
    return samples.tobytes()


class AudioBuffer:
    def __init__(self, input_rate, input_channels, output_rate, output_channels, buffer_ms):
        self.input_rate = input_rate
        self.input_channels = input_channels
        self.output_rate = output_rate
        self.output_channels = output_channels
        self.width = output_channels * 2
        self.target = max(1, output_rate * buffer_ms // 1000)
        self.capacity = self.target * 3
        self.data = bytearray()
        self.lock = Lock()
        self.state = None
        self.ready = False
        self.gain = 0.5
        self.peak = 0
        self.prime_deadline = 0.0
        self.output_time = monotonic()
        self.underruns = self.overruns = self.xruns = 0
        self.inserted = self.removed = 0
        self.fill_average = float(self.target)

    def volume(self, percent, muted):
        self.gain = 0.0 if muted else max(0, min(percent, 100)) / 100

    def put(self, pcm, status=0):
        if not pcm:
            return
        peak = audioop.max(pcm, 2)
        if self.input_channels != self.output_channels:
            if self.output_channels == 1:
                pcm = audioop.tomono(pcm, 2, 0.5, 0.5)
            else:
                pcm = audioop.tostereo(pcm, 2, 1, 1)
        if self.input_rate != self.output_rate:
            pcm, self.state = audioop.ratecv(
                pcm, 2, self.output_channels, self.input_rate, self.output_rate, self.state
            )
        with self.lock:
            self.peak = max(peak, self.peak)
            if not self.data and not self.ready:
                self.prime_deadline = monotonic() + self.target / self.output_rate
            self.xruns += bool(status)
            self.data.extend(pcm)
            if len(self.data) > self.capacity * self.width:
                del self.data[: len(self.data) - self.target * self.width]
                self.overruns += 1
                self.fill_average = float(self.target)
            self.ready |= len(self.data) >= self.target * self.width

    def take(self, frames, status=0):
        nbytes = frames * self.width
        with self.lock:
            self.output_time = monotonic()
            self.xruns += bool(status)
            if not self.ready:
                if not self.data or self.output_time < self.prime_deadline:
                    return bytes(nbytes)
                self.ready = True
            available = len(self.data) // self.width
            # Smooth callback scheduling jitter before correcting independent clocks.
            self.fill_average += 0.02 * (available - self.fill_average)
            margin = max(2, self.target // 5)
            slip = 0
            if frames > 2 and available >= frames + 1 and self.fill_average > self.target + margin:
                slip = 1
                self.removed += 1
            elif (
                frames > 2 and available >= frames - 1 and self.fill_average < self.target - margin
            ):
                slip = -1
                self.inserted += 1
            size = (frames + slip) * self.width
            pcm = bytes(self.data[:size])
            del self.data[:size]
            if len(pcm) < size:
                self.ready = False
                self.fill_average = float(self.target)
                self.underruns += 1
        if slip:
            # Interpolate at the join rather than introduce a sharp step.
            mid = (frames // 2) * self.width
            left = pcm[mid - self.width : mid]
            right = pcm[mid : mid + self.width]
            mean = audioop.add(audioop.mul(left, 2, 0.5), audioop.mul(right, 2, 0.5), 2)
            if slip > 0:
                pcm = pcm[: mid - self.width] + mean + pcm[mid + self.width :]
            else:
                pcm = pcm[:mid] + mean + pcm[mid:]
        gain = self.gain
        if gain == 0:
            return bytes(nbytes)
        if gain != 1:
            pcm = audioop.mul(pcm, 2, gain)
        return pcm.ljust(nbytes, b"\0")

    def snapshot(self):
        with self.lock:
            peak, self.peak = self.peak, 0
            return dict(
                peak=peak,
                queued=len(self.data) // self.width,
                under=self.underruns,
                over=self.overruns,
                flags=self.xruns,
                inserted=self.inserted,
                removed=self.removed,
            )
