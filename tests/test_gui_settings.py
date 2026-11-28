import tkinter as tk
from pathlib import Path

import pytest

from frn.devices import CaptureDevice, Device
from frn.gui import Window
from frn.recovery import Supervisor
from frn.settings import Settings


@pytest.fixture
def open_window(monkeypatch, tmp_path):
    monkeypatch.setattr(Supervisor, "scan", lambda self: None)
    monkeypatch.setattr("frn.gui.launches_at_login", lambda: False)
    root = tk.Tk()
    root.withdraw()
    yield lambda: Window(root, tmp_path)
    try:
        root.destroy()
    except tk.TclError:
        pass  # The test already closed the window.


@pytest.mark.parametrize("change_volume", [False, True])
def test_startup_read_error_preserves_route_on_close(
    open_window, tmp_path, monkeypatch, change_volume
):
    path = tmp_path / "settings.json"
    Settings(source="rig", output="pc", muted=True, volume=87).save(path)
    original = path.read_bytes()
    with monkeypatch.context() as blocked:

        def deny_read(*args, **kwargs):
            raise PermissionError("temporarily unavailable")

        blocked.setattr(Path, "read_text", deny_read)
        window = open_window()
    window.root.update()
    try:
        assert not window.changed_fields and window.save_job is None
        if change_volume:
            window.on_volume("37")
    finally:
        window.close()
    if not change_volume:
        assert path.read_bytes() == original
    else:
        saved = Settings.load(path)
        assert (saved.source, saved.output, saved.muted, saved.volume) == ("rig", "pc", True, 37)
        assert saved.gateway_ids == ["rig"]


def test_ui_keeps_assigned_source_out_of_outputs(open_window, tmp_path):
    window = open_window()
    try:
        devices = [
            Device(uid, name, i, 48000, 2, i + 2, 48000, 2)
            for i, (uid, name) in enumerate([("rig", "FRN TX"), ("pc", "Speakers")])
        ]
        window.on_event("devices", (devices, []))
        window.rows["source"].current(0)
        window.select("source")
        assert window.names["output"] == ["pc"]
        window.rows["source"].current(1)
        window.select("source")
        assert "rig" not in window.names["output"]
    finally:
        window.close()
    assert Settings.load(tmp_path / "settings.json").gateway_ids == ["rig", "pc"]


def test_switch_to_recording_without_tx_then_enable_both(open_window, tmp_path, monkeypatch):
    window = open_window()
    try:
        devices = [
            Device("rig", "Radio", 0, 48000, 2, 2, 48000, 2),
            Device("pc", "Speakers", 1, 48000, 2, 3, 48000, 2),
        ]
        window.on_event("devices", (devices, []))
        window.on_event("recordings", ([CaptureDevice("mic", "Line In", 4, 44100, 1)], []))
        assert window.rows["recording"].instate(["disabled"])
        window.mode.set("rx")
        window.select_mode()
        assert window.rows["source"].instate(["disabled"])
        assert window.rows["recording"].instate(["readonly", "!disabled"])
        for key, uid in (("recording", "mic"), ("output", "pc")):
            window.rows[key].current(window.names[key].index(uid))
            window.select(key)
        starts = []
        monkeypatch.setattr(window.bridge, "start", lambda: starts.append(window.settings.mode))
        window.start()
        window.mode.set("both")
        window.select_mode()
        assert window.settings.selection_error()
        window.rows["source"].current(0)
        window.select("source")
        window.start()
        assert starts == ["rx", "both"]
        base = dict(queued_ms=30, ppm=20, over=0, under=0, flags=0)
        window.on_event(
            "stats",
            {
                "buffers": {"TX": dict(base, peak=8192), "RX": dict(base, peak=16384, over=3)},
                "output_flags": 0,
            },
        )
        assert [v.get() for v in window.levels.values()] == [25, 50]
        tx, rx = window.buffer_stats.get().splitlines()
        assert "переполнений 0" in tx and "переполнений 3" in rx
    finally:
        window.close()
    saved = Settings.load(tmp_path / "settings.json")
    assert (saved.mode, saved.recording, saved.recording_name) == ("both", "mic", "Line In")
