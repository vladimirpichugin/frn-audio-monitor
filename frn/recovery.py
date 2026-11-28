"""Supervise the audio worker without blocking the GUI on a missing USB driver."""

import logging
import multiprocessing as mp
from time import monotonic

from .worker import STOP, worker


class Supervisor:
    def __init__(self, settings, notify, clock=monotonic):
        self.settings = settings
        self.notify = notify
        self.clock = clock
        self.process = self.pipe = self.control = None
        self.wanted = False
        self.mode = ""
        self.retry_at = None
        self.stop_by = None
        self.failure = ""
        self.errors = 0
        self.counts = (0, 0, 0)
        self.logged_counts = self.counts
        self.latest_stats = None
        self.log_time = 0.0
        self.connected = False
        self.last_message = 0.0

    def _launch(self, mode):
        self.mode, self.failure = mode, ""
        self.counts = self.logged_counts = (0, 0, 0)
        self.latest_stats = None
        self.log_time = self.clock()
        self.retry_at = self.stop_by = None
        self.connected = False
        self.last_message = self.clock()
        self.notify("state", "Поиск устройств…" if mode == "scan" else "Подключение…")
        self.pipe, child = mp.Pipe(duplex=False)
        # One writer, one aligned signed byte on Windows. UI writes never wait for a reader.
        self.control = mp.RawValue("b", 0)
        self.volume()
        self.process = mp.Process(
            target=worker, args=(child, mode, self.settings, self.control), daemon=True
        )
        try:
            self.process.start()
        except Exception as exc:
            self.pipe.close()
            self.process = self.pipe = self.control = None
            self.failure = str(exc)
            self._finished()
        finally:
            child.close()

    def scan(self):
        if self.process is None and not self.wanted:
            self._launch("scan")

    def start(self):
        if self.process is not None or self.wanted:
            return
        self.wanted = True
        self.errors = 0
        self._launch("run")

    def volume(self):
        if self.control is not None and self.stop_by is None:
            self.control.value = 0 if self.settings.muted else self.settings.volume

    def stop(self):
        self.wanted = False
        self.retry_at = None
        if self.process:
            if self.stop_by is None:
                self.stop_by = self.clock() + 2
            self.control.value = STOP
            self.notify("state", "Остановка…")
        else:
            self.notify("state", "Остановлен")

    def _handle(self, topic, value):
        self.last_message = self.clock()
        if topic in ("error", "invalid"):
            if topic == "invalid":
                self.wanted = False
            self.failure = value
            if self.stop_by is None:
                self.stop_by = self.clock() + 2
        elif topic == "running":
            if not self.wanted:
                return
            self.connected = True
            logging.info(
                "Мост запущен: %s → %s, параметры %s, буфер %s мс",
                " + ".join(
                    label
                    for label, enabled in (
                        (f"TX {self.settings.source_name}", self.settings.tx_enabled),
                        (f"RX {self.settings.recording_name}", self.settings.rx_enabled),
                    )
                    if enabled
                ),
                self.settings.output_name,
                value,
                self.settings.buffer_ms,
            )
            self.notify("running", value)
        elif topic == "stats":
            self.latest_stats = value
            buffers = value["buffers"].values()
            current = (
                sum(b["under"] for b in buffers),
                sum(b["over"] for b in buffers),
                sum(b["flags"] for b in buffers) + value["output_flags"],
            )
            self.errors += sum(current) - sum(self.counts)
            self.counts = current
            interval = 10 if current != self.logged_counts else 60
            if self.clock() - self.log_time >= interval:
                self._log_counts()
            self.notify("stats", value)
        elif topic in ("devices", "recordings"):
            devices, skipped = value
            logging.info(
                "Обнаружены устройства %s: %s; пропущены: %s",
                "записи" if topic == "recordings" else "воспроизведения",
                [(d.name, d.id) for d in devices],
                skipped,
            )
            self.notify(topic, value)

    def _log_counts(self):
        if self.latest_stats is None:
            return
        log = logging.info if self.counts == self.logged_counts else logging.warning
        for key, buf in self.latest_stats["buffers"].items():
            log(
                "%s: очередь %.1f мс, коррекция %+d ppm, опустошений %d, переполнений %d, флагов входа %d",
                key,
                buf["queued_ms"],
                buf["ppm"],
                buf["under"],
                buf["over"],
                buf["flags"],
            )
        log("Общий выход: флагов PortAudio %d", self.latest_stats["output_flags"])
        self.logged_counts = self.counts
        self.log_time = self.clock()

    def _finished(self):
        self._log_counts()
        self.latest_stats = None
        self.connected = False
        if self.failure:
            self.errors += 1
            logging.warning("Ошибка WASAPI / устройства: %s", self.failure)
        if self.mode == "run":
            logging.info("Мост остановлен")
        if self.wanted and self.settings.reconnect:
            self.retry_at = self.clock() + self.settings.retry_seconds
            self.notify(
                "state",
                f"{self.failure or 'Связь потеряна'} Повтор через {self.settings.retry_seconds} с.",
            )
        else:
            self.wanted = False
            self.notify("state", self.failure or "Остановлен")

    def tick(self):
        if self.process is None:
            if self.retry_at is not None and self.clock() >= self.retry_at:
                logging.info("Попытка восстановления")
                self._launch("run")
            return
        alive = self.process.is_alive()
        try:
            while self.pipe.poll():
                self._handle(*self.pipe.recv())
        except (EOFError, OSError):
            pass
        if not alive:
            if not self.failure and (self.process.exitcode or (self.mode == "run" and self.wanted)):
                self.failure = "Звуковой процесс завершился."
            self.process.join()
            self.process.close()
            self.pipe.close()
            self.process = self.pipe = self.control = None
            self._finished()
        elif self.stop_by is not None:
            if self.clock() >= self.stop_by:
                self.process.terminate()
        elif self.clock() - self.last_message > 12:
            self.failure = "Драйвер WASAPI перестал отвечать."
            self.process.terminate()

    def close(self):
        self.stop()
        if self.process:
            self.process.join(1)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(2)
            self.process.close()
            self.pipe.close()
            self.process = self.pipe = self.control = None
            if self.mode == "run":
                logging.info("Мост остановлен при выходе")
        self._log_counts()
