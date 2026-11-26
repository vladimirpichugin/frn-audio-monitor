"""Console WASAPI feasibility probe (Python 3.12, PyAudioWPatch)."""

import argparse
import audioop
import time

import pyaudiowpatch as pa

from frn.devices import gateway_output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=int, help="loopback device index")
    parser.add_argument("--output", type=int, help="render device index")
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--mute", action="store_true", help="write silence for a routing test")
    args = parser.parse_args()
    with pa.PyAudio() as audio:
        api = audio.get_host_api_info_by_type(pa.paWASAPI)["index"]
        devices = [d for d in audio.get_device_info_generator() if d["hostApi"] == api]
        sources = {d["index"]: d for d in devices if d["isLoopbackDevice"]}
        outputs = {d["index"]: d for d in devices if d["maxOutputChannels"]}
        for role, group in (("loopback", sources), ("output", outputs)):
            for index, device in group.items():
                print(role, index, device["name"], int(device["defaultSampleRate"]))
        if args.source is None and args.output is None:
            return
        if args.source not in sources or args.output not in outputs:
            parser.error("Choose both indices from the list")
        source, sink = sources[args.source], outputs[args.output]
        if gateway_output(sink["name"]):
            parser.error("The gateway cannot be the monitoring output")
        if sink["name"] in source["name"]:
            parser.error("Loopback and output must be different endpoints")
        rate, out_rate = int(source["defaultSampleRate"]), int(sink["defaultSampleRate"])
        channels = min(2, source["maxInputChannels"])
        out_channels = min(2, sink["maxOutputChannels"])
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
