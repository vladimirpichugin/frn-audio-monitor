import subprocess
import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP = "FRN Audio Monitor"


def startup_command():
    if getattr(sys, "frozen", False):
        args = [sys.executable]
    else:
        args = [
            str(Path(sys.executable).with_name("pythonw.exe")),
            str(Path(__file__).resolve().parents[1] / "monitor.py"),
        ]
    return subprocess.list2cmdline([*args, "--startup"])


def launches_at_login():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, APP)[0] == startup_command()
    except FileNotFoundError:
        return False


def set_launch_at_login(enabled):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, APP)
            except FileNotFoundError:
                pass


def icon_image():
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((1, 1, 62, 62), radius=13, fill="#163747")
    for x, height in [(12, 12), (22, 29), (32, 45), (42, 23), (52, 14)]:
        draw.rounded_rectangle(
            (x - 3, 32 - height // 2, x + 3, 32 + height // 2), 3, fill="#70e2c4"
        )
    return image
