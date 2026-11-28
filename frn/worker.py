"""A disposable worker owns PortAudio and COM, including driver shutdown."""

from contextlib import ExitStack
from time import monotonic, sleep

from .devices import enumerate_devices, enumerate_recordings, resolve_route

STOP = -1


def worker(pipe, mode, settings, control):
    try:
        import pyaudiowpatch as pa

        with pa.PyAudio() as audio:
            devices, skipped = enumerate_devices(audio)
            pipe.send(("devices", (devices, skipped)))
            recordings = []
            if mode == "scan" or settings.rx_enabled:
                recordings, skipped = enumerate_recordings(audio)
                pipe.send(("recordings", (recordings, skipped)))
            if mode == "run" and control.value != STOP:
                try:
                    sources, output = resolve_route(devices, recordings, settings)
                except ValueError as exc:
                    pipe.send(("invalid", str(exc)))
                    return
                stream(audio, pipe, settings, sources, output, control)
    except (EOFError, BrokenPipeError):
        return
    except Exception as exc:
        try:
            pipe.send(("error", f"{type(exc).__name__} · {exc}"))
        except OSError:
            pass
    finally:
        pipe.close()


def stream(audio, pipe, settings, sources, output, control):
    import audioop

    import pyaudiowpatch as pa
    from pycaw.utils import AudioUtilities

    from .audio import AudioBuffer, front_pair, to_speakers

    devices = AudioUtilities.GetDeviceEnumerator()
    endpoints = [(devices.GetDevice(d.id), d.name) for d in (*sources.values(), output)]
    buffers = {
        key: AudioBuffer(
            source.rate,
            min(2, source.channels),
            output.rate,
            min(2, output.channels),
            settings.buffer_ms,
        )
        for key, source in sources.items()
    }

    def capture_callback(buffer, channels):
        def capture(data, frames, times, status):
            buffer.put(front_pair(data, channels), status)
            return None, pa.paContinue

        return capture

    output_flags = 0

    def render(data, frames, times, status):
        nonlocal output_flags
        output_flags += bool(status)
        volume = control.value / len(buffers)
        mixed = None
        for buffer in buffers.values():
            buffer.volume(volume, False)
            pcm = buffer.take(frames)
            mixed = pcm if mixed is None else audioop.add(mixed, pcm, 2)
        return to_speakers(mixed, output.channels), pa.paContinue

    with ExitStack() as stack:
        inputs = {}
        for key, source in sources.items():
            inputs[key] = stack.enter_context(
                audio.open(
                    format=pa.paInt16,
                    input=True,
                    start=False,
                    rate=source.rate,
                    channels=source.channels,
                    frames_per_buffer=max(1, source.rate // 100),
                    input_device_index=source.index,
                    stream_callback=capture_callback(buffers[key], source.channels),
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
        if control.value == STOP:
            return
        for inp in inputs.values():
            inp.start_stream()
        out.start_stream()
        pipe.send(
            (
                "running",
                {
                    key: (d.rate, d.channels, round(inputs[key].get_input_latency() * 1000))
                    for key, d in sources.items()
                }
                | {"out": (output.rate, output.channels, round(out.get_output_latency() * 1000))},
            )
        )
        next_check = monotonic()
        while control.value != STOP:
            now = monotonic()
            if now >= next_check:
                if now - next_check > 6:
                    raise OSError("Длительная пауза системы. Требуется повторное открытие WASAPI.")
                for endpoint, name in endpoints:
                    if endpoint.GetState() != 1:
                        raise OSError(f"Отключено устройство «{name}»")
                if not all(s.is_active() for s in (*inputs.values(), out)) or any(
                    now - b.output_time > 5 for b in buffers.values()
                ):
                    raise OSError(
                        "Поток WASAPI остановлен или устройство перестало принимать звук."
                    )
                next_check = now + 1
            pipe.send(
                (
                    "stats",
                    {
                        "buffers": {k: b.snapshot() for k, b in buffers.items()},
                        "output_flags": output_flags,
                    },
                )
            )
            sleep(0.15)
