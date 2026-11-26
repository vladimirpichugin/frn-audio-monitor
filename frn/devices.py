"""Resolve a fresh PortAudio snapshot against active Windows render endpoint IDs."""

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    output: int
    rate: int
    channels: int
    loopback: int | None
    capture_rate: int
    capture_channels: int


def gateway_output(name):
    label = name.casefold()
    return "usb audio device" in label or "usb2rig" in label


def match_devices(endpoints, records):
    names = defaultdict(list)
    outputs = defaultdict(list)
    captures = defaultdict(list)
    for endpoint_id, name in endpoints:
        names[name].append(endpoint_id)
    for record in records:
        if record["isLoopbackDevice"]:
            captures[record["name"].removesuffix(" [Loopback]")].append(record)
        elif record["maxOutputChannels"]:
            outputs[record["name"]].append(record)
    devices, skipped = [], []
    for name, ids in names.items():
        if len(ids) != 1 or len(outputs[name]) != 1:
            skipped.append(name)
            continue
        out = outputs[name][0]
        cap = captures[name][0] if len(captures[name]) == 1 else None
        devices.append(
            Device(
                ids[0],
                name,
                out["index"],
                int(out["defaultSampleRate"]),
                out["maxOutputChannels"],
                cap["index"] if cap else None,
                int(cap["defaultSampleRate"]) if cap else 0,
                cap["maxInputChannels"] if cap else 0,
            )
        )
    return devices, skipped


def enumerate_devices(audio):
    import pyaudiowpatch as pa
    from pycaw.utils import AudioUtilities

    endpoints = [(d.id, d.FriendlyName) for d in AudioUtilities.GetAllDevices(0, 1)]
    if not endpoints:
        return [], []
    records = audio.get_device_info_generator_by_host_api(host_api_type=pa.paWASAPI)
    return match_devices(endpoints, records)


def resolve(devices, source_id, output_id):
    if not source_id or not output_id:
        raise ValueError("Выберите источник и динамики.")
    if source_id == output_id:
        raise ValueError("Выберите разные устройства. Этот маршрут создаёт звуковую петлю.")
    lookup = {d.id: d for d in devices}
    if source_id not in lookup or lookup[source_id].loopback is None:
        raise OSError("Источник loopback отключён или недоступен.")
    if output_id not in lookup:
        raise OSError("Устройство прослушивания отключено или недоступно.")
    if gateway_output(lookup[output_id].name):
        raise ValueError("Выход радиошлюза нельзя использовать как динамики прослушивания.")
    return lookup[source_id], lookup[output_id]
