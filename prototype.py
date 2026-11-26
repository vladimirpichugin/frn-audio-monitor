"""Console WASAPI feasibility probe (Python 3.12, PyAudioWPatch)."""

import argparse
import audioop
import time

import pyaudiowpatch as pa

from frn.devices import enumerate_devices, resolve
from frn.settings import Settings, data_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=int, help="loopback device index")
    parser.add_argument("--output", type=int, help="render device index")
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--mute", action="store_true", help="write silence for a routing test")
    args = parser.parse_args()
    with pa.PyAudio() as audio:
        devices, _ = enumerate_devices(audio)
        try:
            protected = Settings.load(data_dir() / "settings.json", strict=True).gateway_ids
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot read protected gateway IDs: {exc}")
        sources = {d.loopback: d for d in devices if d.loopback is not None}
        outputs = {d.output: d for d in devices if not d.is_gateway(protected)}
        for index, device in sources.items():
            print("loopback", index, device.name, device.capture_rate)
        for index, device in outputs.items():
            print("output", index, device.name, device.rate)
        if args.source is None and args.output is None:
            return
        if args.source not in sources or args.output not in outputs:
            parser.error("Choose both indices from the list")
        try:
            source, sink = resolve(
                devices, sources[args.source].id, outputs[args.output].id, protected
            )
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        rate, out_rate = source.capture_rate, sink.rate
        channels = min(2, source.capture_channels)
        out_channels = min(2, sink.channels)
        if channels not in (1, 2) or out_channels not in (1, 2):
            parser.error("This probe supports mono/stereo")
        block = rate // 100
        with audio.open(
            format=pa.paInt16,
            rate=rate,
            channels=channels,
            input=True,
            input_device_index=args.source,
            frames_per_buffer=block,
        ) as capture:
            with audio.open(
                format=pa.paInt16,
                rate=out_rate,
                channels=out_channels,
                output=True,
                output_device_index=args.output,
            ) as render:
                state = None
                end = time.monotonic() + args.seconds
                while time.monotonic() < end:
                    if capture.get_read_available() < block:
                        time.sleep(0.005)
                        continue
                    data = capture.read(block)
                    if channels != out_channels:
                        data = (
                            audioop.tomono(data, 2, 0.5, 0.5)
                            if out_channels == 1
                            else audioop.tostereo(data, 2, 1, 1)
                        )
                    data, state = audioop.ratecv(data, 2, out_channels, rate, out_rate, state)
                    render.write(bytes(len(data)) if args.mute else data)
                print("Both streams opened and closed normally")


if __name__ == "__main__":
    main()
