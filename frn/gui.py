import logging
import os
import queue
import tkinter as tk
from tkinter import messagebox, ttk

import pystray
from PIL import ImageTk

from .recovery import Supervisor
from .settings import BUFFER_MS, MODES, RETRY_SECONDS, Settings
from .windows import APP, icon_image, launches_at_login, set_launch_at_login


class Window:
    def __init__(self, root, directory, startup=False):
        self.root = root
        self.directory = directory
        self.config_path = directory / "settings.json"
        self.settings = Settings.load(self.config_path)
        self.bridge = Supervisor(self.settings, self.on_event)
        self.start_after_scan = startup and not self.settings.selection_error()
        self.devices = []
        self.recordings = []
        self.rows = {}
        self.names = {}
        self.actions = queue.SimpleQueue()
        self.tray = None
        self.save_job = None
        self.changed_fields = set()
        self.status = tk.StringVar(value="Поиск устройств…")
        self.details = tk.StringVar(value="—")
        self.volume = tk.IntVar(value=self.settings.volume)
        self.volume_text = tk.StringVar(value=f"{self.settings.volume} %")
        self.muted = tk.BooleanVar(value=self.settings.muted)
        self.reconnect = tk.BooleanVar(value=self.settings.reconnect)
        self.login = tk.BooleanVar(value=launches_at_login())
        self.buffer_ms = tk.StringVar(value=str(self.settings.buffer_ms))
        self.retry = tk.StringVar(value=str(self.settings.retry_seconds))
        self.levels = {key: tk.DoubleVar(value=0) for key in ("TX", "RX")}
        self.buffer_stats = tk.StringVar()
        self.mode = tk.StringVar(value=self.settings.mode)
        self.errors = tk.StringVar(value="0")
        root.title(APP)
        root.configure(bg="#edf2f4")
        root.resizable(True, True)
        self.image = ImageTk.PhotoImage(icon_image())
        root.iconphoto(True, self.image)
        self.draw()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.bridge.scan()
        self.tick()

    def draw(self):
        root = self.root
        root.columnconfigure(0, weight=1)
        style = ttk.Style(root)
        style.configure("TLabelframe.Label", font=("Segoe UI", 10, "bold"))
        header = tk.Frame(root, bg="#163747", padx=20, pady=12)
        header.grid(sticky="ew")
        tk.Label(
            header,
            text="FRN Audio Monitor",
            bg="#163747",
            fg="white",
            font=("Segoe UI", 17, "bold"),
        ).pack(side="left")
        body = ttk.Frame(root, padding=(16, 10, 16, 12))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)

        route = ttk.LabelFrame(body, text="Звуковой маршрут", padding=(12, 6, 12, 10))
        route.grid(row=0, column=0, sticky="ew")
        route.columnconfigure(1, weight=1)
        ttk.Label(route, text="Слушать").grid(row=0, column=0, sticky="w")
        modes = ttk.Frame(route)
        modes.grid(row=0, column=1, sticky="w")
        self.mode_buttons = []
        for key, title in MODES.items():
            button = ttk.Radiobutton(
                modes, text=title, value=key, variable=self.mode, command=self.select_mode
            )
            button.pack(side="left", padx=(0, 6))
            self.mode_buttons.append(button)
        for row, (key, title) in enumerate(
            [
                ("source", "Выход радиошлюза · TX"),
                ("recording", "Устройство записи · RX"),
                ("output", "Динамики прослушивания"),
            ],
            start=1,
        ):
            ttk.Label(route, text=title).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=4)
            box = ttk.Combobox(route, state="readonly", width=43)
            box.grid(row=row, column=1, sticky="ew", pady=4)
            box.bind("<<ComboboxSelected>>", lambda e, k=key: self.select(k))
            self.rows[key] = box
        actions = ttk.Frame(route)
        self.rx_hint = ttk.Label(
            route,
            text="Для RX снимите в Windows флажок «Прослушивать с данного устройства», чтобы избежать эха.",
            wraplength=530,
        )
        self.rx_hint.grid(row=4, columnspan=2, sticky="w", pady=(2, 0))
        actions.grid(row=5, columnspan=2, sticky="ew", pady=(8, 0))
        self.start_btn = ttk.Button(actions, text="Запустить мост", command=self.start)
        self.stop_btn = ttk.Button(actions, text="Остановить мост", command=self.bridge.stop)
        self.refresh_btn = ttk.Button(
            actions, text="Обновить список устройств", command=self.bridge.scan
        )
        self.start_btn.pack(side="left")
        self.stop_btn.pack(side="left", padx=6)
        self.refresh_btn.pack(side="right")

        monitor = ttk.LabelFrame(body, text="Локальное прослушивание", padding=(12, 6, 12, 10))
        monitor.grid(row=1, column=0, sticky="ew", pady=(9, 0))
        monitor.columnconfigure(1, weight=1)
        for row, (key, level) in enumerate(self.levels.items()):
            ttk.Label(monitor, text=f"Уровень {key}").grid(
                row=row, column=0, sticky="w", padx=(0, 12)
            )
            ttk.Progressbar(monitor, variable=level, maximum=100).grid(
                row=row, column=1, columnspan=2, sticky="ew", pady=2
            )
        ttk.Label(monitor, text="Громкость").grid(row=2, column=0, sticky="w")
        ttk.Scale(
            monitor, from_=0, to=100, command=self.on_volume, value=self.settings.volume
        ).grid(row=2, column=1, sticky="ew", pady=5)
        ttk.Label(monitor, textvariable=self.volume_text, width=6, anchor="e").grid(row=2, column=2)
        ttk.Checkbutton(
            monitor, text="Отключить локальный звук", variable=self.muted, command=self.on_volume
        ).grid(row=3, column=1, columnspan=2, sticky="w")

        options = ttk.LabelFrame(body, text="Параметры", padding=(12, 6, 12, 10))
        options.grid(row=2, column=0, sticky="ew", pady=(9, 0))
        options.columnconfigure(0, weight=1)
        ttk.Label(options, text="Буфер прослушивания, мс").grid(row=0, column=0, sticky="w")
        self.buffer_box = ttk.Combobox(
            options, textvariable=self.buffer_ms, state="readonly", values=BUFFER_MS, width=5
        )
        self.buffer_box.grid(row=0, column=1, sticky="e")
        self.buffer_box.bind("<<ComboboxSelected>>", self.set_options)
        ttk.Checkbutton(
            options,
            text="Восстанавливать соединение",
            variable=self.reconnect,
            command=self.set_options,
        ).grid(row=1, column=0, sticky="w", pady=5)
        wait = ttk.Frame(options)
        wait.grid(row=1, column=1, sticky="e")
        ttk.Label(wait, text="Интервал, с  ").pack(side="left")
        retry = ttk.Combobox(
            wait, textvariable=self.retry, state="readonly", values=RETRY_SECONDS, width=5
        )
        retry.pack(side="left")
        retry.bind("<<ComboboxSelected>>", self.set_options)
        ttk.Checkbutton(
            options, text="Запускать вместе с Windows", variable=self.login, command=self.set_login
        ).grid(row=2, columnspan=2, sticky="w")

        state = ttk.Frame(body)
        state.grid(row=3, column=0, sticky="ew", pady=(12, 4))
        state.columnconfigure(1, weight=1)
        self.dot = tk.Label(state, text="●", fg="#707b84", font=("Segoe UI", 13))
        self.dot.grid(row=0, column=0, padx=(0, 5), sticky="nw")
        ttk.Label(state, textvariable=self.status, wraplength=530).grid(row=0, column=1, sticky="w")
        ttk.Label(state, textvariable=self.details).grid(row=1, column=1, sticky="w")
        ttk.Label(state, textvariable=self.buffer_stats, justify="left").grid(
            row=2, column=1, sticky="w"
        )
        footer = ttk.Frame(body)
        footer.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(footer, text="Ошибки потока  ").pack(side="left")
        ttk.Label(footer, textvariable=self.errors).pack(side="left")
        ttk.Button(footer, text="В трей", command=self.hide).pack(side="right")
        ttk.Button(footer, text="Журнал", command=lambda: os.startfile(self.directory)).pack(
            side="right", padx=5
        )
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())

    def set_options(self, event=None):
        self.edit_settings(
            buffer_ms=int(self.buffer_ms.get()),
            retry_seconds=int(self.retry.get()),
            reconnect=self.reconnect.get(),
        )
        if not self.settings.reconnect and self.bridge.retry_at is not None:
            self.bridge.stop()

    def set_login(self):
        try:
            set_launch_at_login(self.login.get())
        except OSError as exc:
            self.login.set(launches_at_login())
            messagebox.showerror(APP, f"Не удалось изменить автозапуск.\n{exc}")

    def on_volume(self, value=None):
        if value is not None:
            self.volume.set(round(float(value)))
        self.edit_settings(volume=self.volume.get(), muted=self.muted.get())
        self.volume_text.set(f"{self.settings.volume} %")
        self.bridge.volume()

    def edit_settings(self, **changes):
        changed = {k for k, v in changes.items() if getattr(self.settings, k) != v}
        if not changed:
            return
        for key in changed:
            setattr(self.settings, key, changes[key])
        self.changed_fields.update(changed)
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(350, self.save)

    def save(self):
        self.save_job = None
        if not self.changed_fields:
            return
        try:
            self.settings.save_changes(self.config_path, self.changed_fields)
            self.changed_fields.clear()
        except (OSError, ValueError) as exc:
            self.status.set(f"Ошибка сохранения настроек · {exc}")
            logging.exception("Сохранение настроек")

    def populate(self):
        for key, box in self.rows.items():
            selected = getattr(self.settings, key)
            old_name = getattr(self.settings, key + "_name")
            devices = self.recordings if key == "recording" else self.devices
            available = {d.id for d in devices}
            if key == "source":
                devices = [d for d in devices if d.loopback is not None]
            elif key == "output":
                devices = [d for d in devices if not d.is_gateway(self.settings.gateway_ids)]
            candidates = {d.id: d.name for d in devices}
            if (
                selected
                and selected not in available
                and (key != "output" or selected not in self.settings.gateway_ids)
            ):
                candidates[selected] = (old_name or selected) + " (недоступно)"
            self.names[key] = list(candidates)
            box.configure(values=list(candidates.values()))
            box.set(candidates.get(selected, ""))

    def select_mode(self):
        self.edit_settings(mode=self.mode.get())
        self.route_state()

    def route_state(self):
        busy = bool(self.bridge.process or self.bridge.wanted)
        for button in self.mode_buttons:
            button.state(["disabled"] if busy else ["!disabled"])
        for key, enabled in (
            ("source", self.settings.tx_enabled),
            ("recording", self.settings.rx_enabled),
            ("output", True),
        ):
            self.rows[key].configure(state="readonly" if enabled and not busy else "disabled")
        if self.settings.rx_enabled:
            self.rx_hint.grid()
        else:
            self.rx_hint.grid_remove()

    def select(self, key):
        index = self.rows[key].current()
        if index < 0:
            return
        uid = self.names[key][index]
        changes = {key: uid}
        devices = self.recordings if key == "recording" else self.devices
        device = next((d for d in devices if d.id == uid), None)
        if device:
            changes[key + "_name"] = device.name
        if key == "source":
            self.settings.remember_gateway(uid)
            if uid == self.settings.output:
                changes.update(output="", output_name="")
        self.edit_settings(**changes)
        self.populate()

    def start(self):
        if error := self.settings.selection_error():
            messagebox.showinfo(APP, error)
        elif self.settings.tx_enabled and self.settings.source == self.settings.output:
            messagebox.showwarning(APP, "Источник и динамики совпадают. Выберите другой выход.")
        else:
            # A transient read error at startup must not erase a previously assigned gateway.
            try:
                saved = Settings.load(self.config_path, strict=True)
            except (OSError, ValueError) as exc:
                messagebox.showerror(APP, f"Не удалось прочитать список защищённых выходов.\n{exc}")
                return
            for endpoint_id in saved.gateway_ids:
                self.settings.remember_gateway(endpoint_id)
            if self.settings.output in self.settings.gateway_ids or any(
                d.id == self.settings.output and d.is_gateway(self.settings.gateway_ids)
                for d in self.devices
            ):
                self.populate()
                messagebox.showwarning(
                    APP, "Выбран выход радиошлюза. Укажите динамики прослушивания."
                )
                return
            self.bridge.start()

    def on_event(self, topic, value):
        if topic in ("devices", "recordings"):
            devices, skipped = value
            if topic == "recordings":
                self.recordings = devices
            else:
                self.devices = devices
            self.populate()
            if skipped:
                logging.warning("Проверьте уникальность имён устройств в Windows: %s", skipped)
        elif topic == "stats":
            lines = []
            for key, level in self.levels.items():
                buf = value["buffers"].get(key)
                level.set(100 * buf["peak"] / 32768 if buf else 0)
                if buf:
                    lines.append(
                        f"{key} · {buf['queued_ms']:.1f} мс · {buf['ppm']:+d} ppm · "
                        f"опустошений {buf['under']} · переполнений {buf['over']} · флагов {buf['flags']}"
                    )
            self.buffer_stats.set("\n".join(lines))
        elif topic == "running":
            formats = [
                f"{key} {rate} Гц · {channels} кан."
                for key, (rate, channels, _) in value.items()
                if key != "out"
            ]
            out_rate, out_channels, _ = value["out"]
            self.details.set(" + ".join(formats) + f"  →  {out_rate} Гц · {out_channels} кан.")
            self.status.set("Мост работает")
            self.dot.configure(fg="#10826b")
        elif topic == "state":
            if value in ("Подключение…", "Поиск устройств…"):
                self.buffer_stats.set("")
            if value == "Остановлен" and self.bridge.mode == "scan":
                value = (
                    "Выберите устройства для прослушивания."
                    if self.devices
                    else "Доступных устройств нет. Проверьте подключение и уникальность имён."
                )
            self.status.set(value)
            self.details.set("—")
            self.dot.configure(fg="#ad671f" if self.bridge.wanted else "#707b84")
            for level in self.levels.values():
                level.set(0)

    def tick(self):
        self.bridge.tick()
        if self.start_after_scan and self.bridge.process is None:
            self.start_after_scan = False
            self.start()
        busy = bool(self.bridge.process or self.bridge.wanted)
        for widget in (self.start_btn, self.refresh_btn):
            widget.state(["disabled"] if busy else ["!disabled"])
        self.route_state()
        self.buffer_box.configure(state="disabled" if busy else "readonly")
        self.stop_btn.state(["!disabled"] if self.bridge.wanted else ["disabled"])
        self.errors.set(str(self.bridge.errors))
        while not self.actions.empty():
            if self.actions.get() == "quit":
                self.close()
                return
            self.root.deiconify()
            self.root.lift()
        self.root.after(100, self.tick)

    def hide(self):
        if self.tray is None:
            menu = pystray.Menu(
                pystray.MenuItem("Открыть", lambda: self.actions.put("show"), default=True),
                pystray.MenuItem("Выйти", lambda: self.actions.put("quit")),
            )
            self.tray = pystray.Icon("frn_audio_monitor", icon_image(), APP, menu)
            self.tray.run_detached()
        self.root.withdraw()

    def close(self):
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save()
        self.bridge.close()
        if self.tray:
            self.tray.stop()
        self.root.destroy()
