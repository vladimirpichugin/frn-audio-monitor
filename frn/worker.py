"""A disposable worker owns PortAudio and COM, including driver shutdown."""

from contextlib import ExitStack
from time import monotonic

from .devices import enumerate_devices, resolve


def worker(pipe, mode, settings):
    try:
        import pyaudiowpatch as pa

        with pa.PyAudio() as audio:
            devices, skipped = enumerate_devices(audio)
            pipe.send(("devices", (devices, skipped)))
            if mode == "run":
                try:
                    source, output = resolve(devices, settings.source, settings.output)
                except ValueError as exc:
                    pipe.send(("invalid", str(exc)))
                    return
                stream(audio, pipe, settings, source, output)
    except (EOFError, BrokenPipeError):
        return
    except Exception as exc:
        try:
            pipe.send(("error", f"{type(exc).__name__} · {exc}"))
        except OSError:
            pass
    finally:
        pipe.close()


def stream(audio, pipe, settings, source, output):
    import pyaudiowpatch as pa
    from pycaw.utils import AudioUtilities

    from .audio import AudioBuffer, front_pair, to_speakers

    devices = AudioUtilities.GetDeviceEnumerator()
    endpoints = [devices.GetDevice(d.id) for d in (source, output)]
    buffer = AudioBuffer(
        source.capture_rate,
        min(2, source.capture_channels),
        output.rate,
        min(2, output.channels),
        settings.buffer_ms,
    )
    buffer.volume(settings.volume, settings.muted)

    def capture(data, frames, times, status):
        buffer.put(front_pair(data, source.capture_channels), status)
        return None, pa.paContinue

    def render(data, frames, times, status):
        return to_speakers(buffer.take(frames, status), output.channels), pa.paContinue

    with ExitStack() as stack:
        inp = stack.enter_context(
            audio.open(
                format=pa.paInt16,
                input=True,
                start=False,
                rate=source.capture_rate,
                channels=source.capture_channels,
                frames_per_buffer=max(1, source.capture_rate // 100),
                input_device_index=source.loopback,
                stream_callback=capture,
            )
        )
        out = stack.enter_context(
            audio.open(
                format=pa.paInt16,
                output=True,
                start=False,
                rate=output.rate,
                channels=output.channels,
                frames_per_buffer=max(1, output.rate // 100),
                output_device_index=output.output,
                stream_callback=render,
            )
        )
        inp.start_stream()
        out.start_stream()
        pipe.send(
            (
                "running",
                (
                    source.capture_rate,
                    source.capture_channels,
                    output.rate,
                    output.channels,
                    round(inp.get_input_latency() * 1000),
                    round(out.get_output_latency() * 1000),
                ),
            )
        )
        next_check = next_stats = monotonic()
        while True:
            if pipe.poll(max(0, next_stats - monotonic())):
                command, value = pipe.recv()
                if command == "stop":
                    return
                if command == "volume":
                    buffer.volume(*value)
            now = monotonic()
            if now >= next_check:
                if now - next_check > 6:
                    raise OSError("Длительная пауза системы. Требуется повторное открытие WASAPI.")
                for endpoint, d in zip(endpoints, (source, output), strict=True):
                    if endpoint.GetState() != 1:
                        raise OSError(f"Отключено устройство «{d.name}»")
                if not inp.is_active() or not out.is_active() or now - buffer.output_time > 5:
                    raise OSError(
                        "Поток WASAPI остановлен или устройство перестало принимать звук."
                    )
                next_check = now + 1
            if now >= next_stats:
                pipe.send(("stats", buffer.snapshot()))
                next_stats = now + 0.15
