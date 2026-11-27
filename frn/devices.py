"""Match WASAPI playback, loopback and recording devices to Windows endpoint IDs."""

from collections import defaultdict
from dataclasses import dataclass

# PKEY_DeviceInterface_FriendlyName from FunctionDiscoveryKeys_devpkey.h.
ADAPTER_NAME = "{026E516E-B814-414B-83CD-856D6FEF4822} 2"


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
    adapter_name: str = ""

    def is_gateway(self, gateway_ids):
        labels = (self.name.casefold(), self.adapter_name.casefold())
        return self.id in gateway_ids or any(
            "usb audio device" in label or "usb2rig" in label for label in labels
        )


@dataclass(frozen=True)
class CaptureDevice:
    id: str
    name: str
    index: int
    rate: int
    channels: int


def endpoint_names(endpoints):
    names = defaultdict(list)
    for endpoint_id, name in endpoints:
        names[name].append(endpoint_id)
    return names


def match_devices(endpoints, records, adapter_names=None):
    outputs = defaultdict(list)
    captures = defaultdict(list)
    for record in records:
        if record["isLoopbackDevice"]:
            captures[record["name"].removesuffix(" [Loopback]")].append(record)
        elif record["maxOutputChannels"]:
            outputs[record["name"]].append(record)
    devices, skipped = [], []
    for name, ids in endpoint_names(endpoints).items():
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
                (adapter_names or {}).get(ids[0], ""),
            )
        )
    return devices, skipped


def match_recordings(endpoints, records):
    inputs = defaultdict(list)
    for record in records:
        if record["maxInputChannels"] and not record["isLoopbackDevice"]:
            inputs[record["name"]].append(record)
    devices, skipped = [], []
    for name, ids in endpoint_names(endpoints).items():
        if len(ids) != 1 or len(inputs[name]) != 1:
            skipped.append(name)
            continue
        rec = inputs[name][0]
        devices.append(
            CaptureDevice(
                ids[0], name, rec["index"], int(rec["defaultSampleRate"]), rec["maxInputChannels"]
            )
        )
    return devices, skipped


def enumerate_recordings(audio):
    import pyaudiowpatch as pa
    from pycaw.utils import AudioUtilities

    endpoints = [(d.id, d.FriendlyName) for d in AudioUtilities.GetAllDevices(1, 1)]
    records = audio.get_device_info_generator_by_host_api(host_api_type=pa.paWASAPI)
    return match_recordings(endpoints, records)


def enumerate_devices(audio):
    import pyaudiowpatch as pa
    from pycaw.utils import AudioUtilities

    active = AudioUtilities.GetAllDevices(0, 1)
    endpoints = [(d.id, d.FriendlyName) for d in active]
    if not endpoints:
        return [], []
    records = audio.get_device_info_generator_by_host_api(host_api_type=pa.paWASAPI)
    adapter_names = {d.id: d.properties.get(ADAPTER_NAME) or "" for d in active}
    return match_devices(endpoints, records, adapter_names)


def resolve_output(lookup, output_id, gateway_ids):
    if output_id in gateway_ids or (
        output_id in lookup and lookup[output_id].is_gateway(gateway_ids)
    ):
        raise ValueError("Выход радиошлюза нельзя использовать как динамики прослушивания.")
    if output_id not in lookup:
        raise OSError("Устройство прослушивания отключено или недоступно.")
    return lookup[output_id]


def resolve(devices, source_id, output_id, gateway_ids=()):
    if not source_id or not output_id:
        raise ValueError("Выберите источник и динамики.")
    if source_id == output_id:
        raise ValueError("Выберите разные устройства. Этот маршрут создаёт звуковую петлю.")
    lookup = {d.id: d for d in devices}
    output = resolve_output(lookup, output_id, gateway_ids)
    if source_id not in lookup or lookup[source_id].loopback is None:
        raise OSError("Источник loopback отключён или недоступен.")
    return lookup[source_id], output


def resolve_route(devices, recordings, settings):
    if error := settings.selection_error():
        raise ValueError(error)
    sources = {}
    if settings.tx_enabled:
        tx, output = resolve(devices, settings.source, settings.output, settings.gateway_ids)
        sources["TX"] = CaptureDevice(
            tx.id, tx.name, tx.loopback, tx.capture_rate, tx.capture_channels
        )
    else:
        output = resolve_output({d.id: d for d in devices}, settings.output, settings.gateway_ids)
    if settings.rx_enabled:
        rx = next((d for d in recordings if d.id == settings.recording), None)
        if rx is None:
            raise OSError("Устройство записи RX отключено или недоступно.")
        sources["RX"] = rx
    return sources, output
