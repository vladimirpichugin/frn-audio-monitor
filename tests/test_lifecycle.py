import json
import multiprocessing as mp
import time
from functools import partial
from pathlib import Path

import pytest

from frn.recovery import Supervisor
from frn.settings import Settings
from frn.worker import STOP


def stalled_worker(release, observed, pipe, mode, settings, control):
    pipe.send(("running", (44100, 1, 48000, 2, 20, 20)))
    release.wait(10)
    observed.value = control.value
    time.sleep(15)


def test_stalled_worker_cannot_block_volume_or_stop(monkeypatch):
    release = mp.Event()
    observed = mp.RawValue("i", -2)
    monkeypatch.setattr("frn.recovery.worker", partial(stalled_worker, release, observed))
    now = [10.0]
    bridge = Supervisor(Settings(), lambda *_: None, lambda: now[0])
    try:
        bridge.start()
        deadline = time.monotonic() + 10
        while not bridge.connected and time.monotonic() < deadline:
            bridge.tick()
            time.sleep(0.01)
        assert bridge.connected and not bridge.pipe.writable
        for i in range(10000):
            bridge.settings.volume = i % 101
            bridge.volume()
        release.set()
        deadline = time.monotonic() + 3
        while observed.value == -2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert observed.value == bridge.settings.volume
        bridge.settings.muted = True
        bridge.volume()
        assert bridge.control.value == 0
        bridge.stop()
        now[0] += 1
        bridge.stop()
        bridge.volume()
        assert bridge.control.value == STOP and bridge.stop_by == 12
        now[0] = 12.1
        bridge.tick()
        bridge.process.join(3)
        assert not bridge.process.is_alive()
        bridge.tick()
        assert bridge.retry_at is None and bridge.process is None
    finally:
        release.set()
        bridge.close()


def unplugged_then_connected(pipe, mode, settings, control):
    marker = Path(settings.source)
    try:
        if not marker.exists():
            marker.touch()
            pipe.send(("error", "USB отключено"))
            return
        pipe.send(("running", (44100, 1, 48000, 2, 20, 20)))
        while control.value != STOP:
            time.sleep(0.01)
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


def test_buffer_log_separates_rx_tx_and_shared_output(caplog):
    bridge = Supervisor(Settings(), lambda *_: None, clock=lambda: 11.0)
    clean = dict(under=0, over=0, flags=0, queued_ms=30.0, ppm=0)
    report = dict(buffers={"TX": clean, "RX": dict(clean, over=7, ppm=310)}, output_flags=2)
    bridge._handle("stats", report)
    bridge._handle("stats", report)
    assert bridge.errors == 9
    assert "TX: очередь 30.0 мс, коррекция +0 ppm, опустошений 0, переполнений 0" in caplog.text
    assert "RX: очередь 30.0 мс, коррекция +310 ppm, опустошений 0, переполнений 7" in caplog.text
    assert "Общий выход: флагов PortAudio 2" in caplog.text


@pytest.mark.parametrize("extra", [{}, {"mode": "invalid"}, {"mode": 1}])
def test_legacy_or_invalid_mode_only_enables_tx(tmp_path, extra):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"source": "rig", "output": "pc", **extra}))
    settings = Settings.load(path)
    assert settings.tx_enabled and not settings.rx_enabled and not settings.selection_error()
    assert settings.gateway_ids == ["rig"]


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
        assert any(key == "recordings" for key, _ in events) == (action == "scan")
        assert bridge.errors == int(action == "start")
    finally:
        bridge.close()
