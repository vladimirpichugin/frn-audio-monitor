import ctypes
import logging
import multiprocessing
import sys
from logging.handlers import RotatingFileHandler


def main():
    import tkinter as tk
    from tkinter import messagebox

    from frn.gui import Window
    from frn.settings import data_dir
    from frn.windows import APP

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, r"Local\FrnAudioMonitor.Controller")
    if handle and ctypes.get_last_error() == 183:
        messagebox.showinfo(APP, "Приложение уже открыто. Проверьте окно или системный трей.")
        return
    directory = data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        directory / "monitor.log", maxBytes=512 * 1024, backupCount=3, encoding="utf-8"
    )
    logging.basicConfig(
        level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.info("Запуск приложения")
    try:
        root = tk.Tk()
        root.report_callback_exception = lambda t, v, tb: logging.error(
            "Ошибка интерфейса", exc_info=(t, v, tb)
        )
        Window(root, directory, "--startup" in sys.argv)
        root.mainloop()
    except Exception as exc:
        logging.exception("Ошибка запуска")
        messagebox.showerror(APP, f"Ошибка приложения: {exc}\nЖурнал: {directory}")
        raise
    finally:
        logging.info("Завершение приложения")
        if handle:
            kernel.CloseHandle(ctypes.c_void_p(handle))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
