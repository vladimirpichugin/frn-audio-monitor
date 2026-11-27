import pytest

from frn.devices import match_devices, match_recordings, resolve, resolve_route
from frn.settings import Settings


def record(name, index, loop=False):
    return dict(
        name=name + (" [Loopback]" if loop else ""),
        index=index,
        isLoopbackDevice=loop,
        maxOutputChannels=0 if loop else 2,
        maxInputChannels=2 if loop else 0,
        defaultSampleRate=44100 if loop else 48000,
    )


def catalog(offset):
    records = [
        record("USB", offset),
        record("USB", offset + 1, True),
        record("Speakers", offset + 2),
    ]
    return match_devices([("a", "USB"), ("b", "Speakers")], records)[0]


def test_reconnect_resolves_new_indices_and_rejects_new_endpoint_with_old_name():
    assert resolve(catalog(0), "a", "b")[0].loopback == 1
    assert resolve(catalog(18), "a", "b")[0].loopback == 19
    with pytest.raises(OSError):
        resolve(catalog(18), "old-usb", "b")


def test_refuse_feedback_missing_and_ambiguous_routes():
    with pytest.raises(ValueError):
        resolve(catalog(0), "a", "a")
    with pytest.raises(OSError):
        resolve(catalog(0), "b", "a")
    devices, skipped = match_devices([("x", "USB"), ("y", "USB")], [record("USB", 0)])
    assert not devices and skipped == ["USB"]
    devices, _ = match_devices([("x", "USB")], [record("USB", 0), record("USB", 1)])
    assert not devices


def test_capture_never_uses_a_microphone():
    mic = dict(record("USB", 3), maxOutputChannels=0, maxInputChannels=2)
    devices, _ = match_devices([("x", "USB")], [record("USB", 0), mic])
    assert devices[0].loopback is None


def test_prevent_reverse_route_to_gateway():
    records = [record("PC", 0), record("PC", 1, True), record("Динамики (USB Audio Device)", 2)]
    devices, _ = match_devices([("p", "PC"), ("u", "Динамики (USB Audio Device)")], records)
    with pytest.raises(ValueError, match="радиошлюза"):
        resolve(devices, "p", "u")


def test_saved_gateway_remains_protected_after_rename_reindex_and_source_change(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"source":"rig","output":"pc"}')
    settings = Settings.load(path)
    settings.source = "pc"
    settings.remember_gateway(settings.source)
    settings.save_changes(path, {"source"})
    protected = Settings.load(path).gateway_ids
    records = [record("Speakers", 5), record("Speakers", 6, True), record("FRN TX", 8)]
    devices, _ = match_devices([("pc", "Speakers"), ("rig", "FRN TX")], records)
    with pytest.raises(ValueError, match="радиошлюза"):
        resolve(devices, "pc", "rig", protected)


def test_adapter_name_protects_renamed_usb_before_assignment():
    devices, _ = match_devices(
        [("pc", "Speakers"), ("rig", "FRN TX")],
        [record("Speakers", 0), record("Speakers", 1, True), record("FRN TX", 2)],
        {"rig": "USB Audio Device"},
    )
    with pytest.raises(ValueError, match="радиошлюза"):
        resolve(devices, "pc", "rig")


def test_recording_match_excludes_render_loopback_and_ambiguous_inputs():
    mic = dict(record("Input", 7), maxOutputChannels=0, maxInputChannels=1)
    endpoints = [("mic", "Input"), ("amb", "Duplicate"), ("missing", "Other")]
    records = [
        record("Input", 1),
        record("Other", 2, True),
        mic,
        dict(mic, name="Duplicate", index=3),
        dict(mic, name="Duplicate", index=4),
    ]
    devices, skipped = match_recordings(endpoints, records)
    assert [(d.id, d.index, d.rate, d.channels) for d in devices] == [("mic", 7, 48000, 1)]
    assert skipped == ["Duplicate", "Other"]
    assert not match_recordings([("x", "Input"), ("y", "Input")], [mic])[0]


def test_rx_uses_saved_endpoint_after_reconnect_and_protects_gateway_in_rx_only():
    mic = dict(record("Input", 7), maxOutputChannels=0, maxInputChannels=1)
    settings = Settings(mode="rx", output="b", recording="mic", gateway_ids=["a"])
    for index in (7, 19):
        inputs, _ = match_recordings([("mic", "Input")], [dict(mic, index=index)])
        sources, output = resolve_route(catalog(0), inputs, settings)
        assert list(sources) == ["RX"] and sources["RX"].index == index and output.id == "b"
    renamed_id, _ = match_recordings([("new", "Input")], [mic])
    with pytest.raises(OSError, match="RX"):
        resolve_route(catalog(0), renamed_id, settings)
    settings.output = "a"
    with pytest.raises(ValueError, match="радиошлюза"):
        resolve_route(catalog(0), inputs, settings)
