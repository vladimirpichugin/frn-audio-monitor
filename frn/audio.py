"""Bounded stereo/mono PCM16 bridge. All sample math runs on the monitor copy."""

import audioop
from array import array
from math import gcd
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


class ClockResampler:
    """Streaming PCM16 interpolation with a variable input step and continuous phase."""

    # Prime output timebase. Coprime steps keep ratecv's internal phase units
    # constant across rate changes and bound its native scratch allocation.
    TICKS = 32749

    def __init__(self, input_rate, output_rate, channels):
        self.input_rate = input_rate
        self.output_rate = output_rate
        self.channels = channels
        self.state = None
        self.adaptive = False

    def convert(self, pcm, ppm):
        inrate, outrate = self.input_rate, self.output_rate
        if self.adaptive or abs(ppm) >= 1:
            if not self.adaptive and self.state is not None:
                # CPython 3.12 ratecv stores time to the next sample in units
                # of its GCD-reduced output rate, alongside both sample histories.
                phase, history = self.state
                old_ticks = outrate // gcd(inrate, outrate)
                self.state = (min(-1, round(phase * self.TICKS / old_ticks)), history)
            self.adaptive = True
            outrate = self.TICKS
            step = outrate * self.input_rate / self.output_rate * (1 + ppm / 1_000_000)
            inrate = max(1, round(step))
            if inrate % outrate == 0:
                inrate += 1 if step >= inrate else -1
        pcm, self.state = audioop.ratecv(pcm, 2, self.channels, inrate, outrate, self.state)
        return pcm


class AudioBuffer:
    MAX_PPM = 5000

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
        self.resampler = ClockResampler(input_rate, output_rate, output_channels)
        self.ready = False
        self.gain = 0.5
        self.peak = 0
        self.prime_deadline = 0.0
        self.output_time = monotonic()
        self.underruns = self.overruns = self.xruns = 0
        self._reset_clock()

    def _reset_clock(self):
        self.filtered_error = 0.0
        self.integral_ppm = 0.0
        self.correction_ppm = 0.0

    def _track_clock(self, queued, frames):
        # A slow PI loop tracks persistent fill error in seconds. Time steps
        # come from rendered frames, independent of callback size and wall-clock jitter.
        dt = frames / self.output_rate
        # Sample the midpoint of the block: the pre-read depth includes the
        # entire block and overestimates the average queue by half a callback.
        error = (queued - 0.5 * frames - self.target) / self.output_rate
        self.filtered_error += dt / (0.4 + dt) * (error - self.filtered_error)
        proportional = 600_000 * self.filtered_error
        increment = 120_000 * self.filtered_error * dt
        demand = proportional + self.integral_ppm
        if abs(demand) < self.MAX_PPM or demand * increment < 0:
            self.integral_ppm = max(-self.MAX_PPM, min(self.MAX_PPM, self.integral_ppm + increment))
        demand = max(-self.MAX_PPM, min(self.MAX_PPM, proportional + self.integral_ppm))
        slew = 2500 * dt
        self.correction_ppm += max(-slew, min(slew, demand - self.correction_ppm))

    def volume(self, percent, muted):
        self.gain = 0.0 if muted else max(0, min(percent, 100)) / 100

    def put(self, pcm, status=0):
        if not pcm:
            if status:
                with self.lock:
                    self.xruns += 1
            return
        peak = audioop.max(pcm, 2)
        if self.input_channels != self.output_channels:
            if self.output_channels == 1:
                pcm = audioop.tomono(pcm, 2, 0.5, 0.5)
            else:
                pcm = audioop.tostereo(pcm, 2, 1, 1)
        # Only the capture callback owns resampler state. The output callback
        # publishes a single correction value for the next capture packet.
        pcm = self.resampler.convert(pcm, self.correction_ppm)
        with self.lock:
            self.peak = max(peak, self.peak)
            if not self.data and not self.ready:
                self.prime_deadline = monotonic() + self.target / self.output_rate
            self.xruns += bool(status)
            self.data.extend(pcm)
            if len(self.data) > self.capacity * self.width:
                del self.data[: len(self.data) - self.target * self.width]
                self.overruns += 1
                self._reset_clock()
            self.ready |= len(self.data) >= self.target * self.width

    def take(self, frames):
        nbytes = frames * self.width
        with self.lock:
            self.output_time = monotonic()
            if not self.ready:
                if not self.data or self.output_time < self.prime_deadline:
                    return bytes(nbytes)
                self.ready = True
            available = len(self.data) // self.width
            pcm = bytes(self.data[:nbytes])
            del self.data[:nbytes]
            if available < frames:
                self.ready = False
                self._reset_clock()
                self.underruns += 1
            else:
                self._track_clock(available, frames)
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
                queued_ms=round(1000 * len(self.data) / self.width / self.output_rate, 1),
                ppm=round(self.correction_ppm),
            )
