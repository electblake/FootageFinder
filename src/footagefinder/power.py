"""Per-process Windows execution-speed policy."""
import ctypes
from ctypes import wintypes

POWER_THROTTLING = 4
EXECUTION_SPEED = 1
PREFERENCE = "performance/disableWindowsPowerSaving"


class PowerState(ctypes.Structure):
    _fields_ = [("version", wintypes.ULONG), ("control", wintypes.ULONG), ("state", wintypes.ULONG)]


def execution_policy(disabled):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    process = kernel.GetCurrentProcess()
    state = PowerState(1, EXECUTION_SPEED if disabled else 0, 0)
    for operation in (kernel.SetProcessInformation, kernel.GetProcessInformation):
        operation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(PowerState), wintypes.DWORD]
        operation.restype = wintypes.BOOL
        if not operation(process, POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)):
            raise ctypes.WinError(ctypes.get_last_error())
    if not state.control & EXECUTION_SPEED:
        return "system managed"
    return "enabled" if state.state & EXECUTION_SPEED else "disabled"
