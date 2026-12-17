"""Per-user File Explorer commands for the running FootageFinder installation."""

import sys
from pathlib import Path

from . import APP_ICON


def install():
    import winreg
    from ctypes import windll

    launcher = Path(sys.executable).with_name("pythonw.exe")
    commands = {}
    for context, target in (
        ("Directory", "%1"),
        (r"Directory\Background", "%V"),
        ("Drive", "%1"),
    ):
        path = rf"Software\Classes\{context}\shell\FootageFinder"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as menu:
            winreg.SetValueEx(menu, "", 0, winreg.REG_SZ, "Open in FootageFinder")
            winreg.SetValueEx(menu, "Icon", 0, winreg.REG_SZ, f'"{APP_ICON}"')
            with winreg.CreateKey(menu, "command") as command:
                # Keep a drive root's trailing backslash away from the closing quote.
                value = rf'"{launcher}" -I -m footagefinder "{target}\."'
                winreg.SetValueEx(command, "", 0, winreg.REG_SZ, value)
                commands[path] = value
    windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    return commands
