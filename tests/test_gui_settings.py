import tkinter as tk
from pathlib import Path

import pytest

from frn.devices import Device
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
