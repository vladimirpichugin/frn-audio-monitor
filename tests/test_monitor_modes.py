from array import array
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from frn.devices import CaptureDevice, Device, resolve_route
from frn.settings import Settings
from frn.worker import STOP, stream


def route(settings):
    endpoints = [
        Device("rig", "Radio", 1, 48000, 2, 11, 48000, 2),
        Device("pc", "Speakers", 3, 48000, 2, None, 0, 0),
    ]
    return resolve_route(endpoints, [CaptureDevice("mic", "Input", 12, 44100, 1)], settings)


@pytest.mark.parametrize(
    ("mode", "indices", "expected"),
    [("tx", [11], [10000, -2000]), ("rx", [12], [6000, 6000]), ("both", [11, 12], [8000, 2000])],
)
def test_worker_callbacks_route_mix_and_mute(monkeypatch, mode, indices, expected):
    settings = Settings(mode=mode, source="rig", output="pc", recording="mic", buffer_ms=20)
    opened = []
    control = SimpleNamespace(value=100)
    endpoint = MagicMock()
    endpoint.GetState.return_value = 1
    enum = MagicMock()
    enum.GetDevice.return_value = endpoint
    monkeypatch.setattr("pycaw.utils.AudioUtilities.GetDeviceEnumerator", lambda: enum)
    monkeypatch.setattr("frn.worker.sleep", lambda _: None)

    def open_stream(**kw):
        handle = MagicMock()
        handle.__enter__.return_value = handle
        opened.append((kw, handle))
        return handle

    def receive(event):
        topic, value = event
        if topic == "running":
            assert [kw["input_device_index"] for kw, _ in opened[:-1]] == indices
            assert opened[-1][0]["output_device_index"] == 3
            assert set(value) == {*sources, "out"}
            for kw, _ in opened[:-1]:
                samples = [10000, -2000] if kw["input_device_index"] == 11 else [6000]
                frames = kw["rate"] * 3 // 100
                kw["stream_callback"]((array("h", samples) * frames).tobytes(), frames, {}, 0)
            render = opened[-1][0]["stream_callback"]
            pcm, _ = render(None, 480, {}, 1)
            assert pcm == (array("h", expected) * 480).tobytes()
            control.value = 0
            assert render(None, 480, {}, 0)[0] == bytes(480 * 4)
        elif topic == "stats":
            assert {k: b["peak"] for k, b in value["buffers"].items()} == {
                k: 10000 if k == "TX" else 6000 for k in sources
            }
            assert value["output_flags"] == 1
            assert all(b["flags"] == 0 for b in value["buffers"].values())
            control.value = STOP

    sources, output = route(settings)
    stream(
        SimpleNamespace(open=open_stream),
        SimpleNamespace(send=receive),
        settings,
        sources,
        output,
        control,
    )
    for _, handle in opened:
        handle.start_stream.assert_called_once()
        handle.__exit__.assert_called_once()


def test_second_input_failure_closes_first(monkeypatch):
    settings = Settings(mode="both", source="rig", output="pc", recording="mic")
    sources, output = route(settings)
    monkeypatch.setattr("pycaw.utils.AudioUtilities.GetDeviceEnumerator", MagicMock())
    closed = []
    first = ExitStack()
    first.callback(closed.append, True)
    audio = MagicMock()
    audio.open.side_effect = [first, OSError("Input unavailable")]
    with pytest.raises(OSError, match="Input unavailable"):
        stream(audio, MagicMock(), settings, sources, output, SimpleNamespace(value=25))
    assert closed == [True]
