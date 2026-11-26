import json
import time
from pathlib import Path

import pytest

from frn.recovery import Supervisor
from frn.settings import Settings


def unplugged_then_connected(pipe, mode, settings):
    marker = Path(settings.source)
    try:
        if not marker.exists():
            marker.touch()
            pipe.send(("error", "USB отключено"))
            return
        pipe.send(("running", (44100, 1, 48000, 2, 20, 20)))
        while pipe.recv()[0] != "stop":
            pass
    finally:
        pipe.close()


def test_usb_returns_during_retry_and_stops_cleanly(monkeypatch, tmp_path):
    monkeypatch.setattr("frn.recovery.worker", unplugged_then_connected)
    events = []
    bridge = Supervisor(
        Settings(source=str(tmp_path / "retry"), retry_seconds=1), lambda *args: events.append(args)
    )

    def until(predicate):
        end = time.monotonic() + 12
        while not predicate() and time.monotonic() < end:
            bridge.tick()
            time.sleep(0.02)
        assert predicate()

    try:
        bridge.start()
        until(lambda: bridge.connected)
        assert bridge.errors == 1
        assert any(t == "state" and "Повтор" in v for t, v in events)
        bridge.stop()
        until(lambda: bridge.process is None)
        assert not bridge.wanted and bridge.retry_at is None
    finally:
        bridge.close()


def test_settings_roundtrip_and_invalid_values(tmp_path):
    path = tmp_path / "settings.json"
    config = Settings(source="id", output_name="Динамики", volume=24, muted=True)
    config.save(path)
    assert Settings.load(path) == config
    path.write_text(
        json.dumps({"buffer_ms": -5, "volume": 120, "reconnect": "false", "retry_seconds": 0})
    )
    assert Settings.load(path) == Settings(volume=100)
    path.write_bytes(b"bad json")
    assert Settings.load(path) == Settings()


def test_reconnect_timer_manual_stop_and_no_retry_on_disabled(monkeypatch):
    now = [20.0]
    bridge = Supervisor(Settings(), lambda *_: None, lambda: now[0])
    attempts = []
    monkeypatch.setattr(bridge, "_launch", attempts.append)
    bridge.start()
    bridge.failure = "USB отключено"
    bridge._finished()
    assert bridge.errors == 1
    now[0] += 2.9
    bridge.tick()
    assert attempts == ["run"]
    now[0] += 0.2
    bridge.tick()
    assert attempts == ["run", "run"]
    bridge.stop()
    bridge.tick()
    assert len(attempts) == 2
    bridge.settings.reconnect = False
    bridge.start()
    bridge._finished()
    assert bridge.retry_at is None and not bridge.wanted


@pytest.mark.parametrize("action", ["scan", "start"])
def test_spawned_worker_enumerates_and_handles_unavailable_usb(action):
    events = []
    bridge = Supervisor(
        Settings(source="absent-source", output="absent-output", reconnect=False),
        lambda *args: events.append(args),
    )
    try:
        getattr(bridge, action)()
        deadline = time.monotonic() + 20
        while bridge.process and time.monotonic() < deadline:
            bridge.tick()
            time.sleep(0.03)
        assert bridge.process is None
        assert any(key == "devices" for key, _ in events)
        assert bridge.errors == int(action == "start")
    finally:
        bridge.close()
