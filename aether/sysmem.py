"""Free physical memory, without third-party packages.

Windows uses GlobalMemoryStatusEx through ctypes (the memory the system can give a new program without paging, which
includes reclaimable cache). Linux reads MemAvailable from /proc/meminfo. Anywhere else, or on any error, the answer is
None ("unknown") and callers must treat that as "cannot check", never as "enough".
"""

import ctypes
import os
import sys

GIB = 1024 ** 3


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory_gb() -> tuple[float, float] | None:
    """(available, total) physical memory in GiB, or None if it cannot be read."""
    try:
        if sys.platform == "win32":
            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.ullAvailPhys / GIB, status.ullTotalPhys / GIB
        if os.path.exists("/proc/meminfo"):
            values = {}
            with open("/proc/meminfo", encoding="ascii") as handle:
                for line in handle:
                    key, _, rest = line.partition(":")
                    values[key] = int(rest.split()[0]) * 1024
            return values["MemAvailable"] / GIB, values["MemTotal"] / GIB
    except (OSError, ValueError, KeyError, AttributeError, IndexError):
        pass
    return None


def free_ram_gb() -> float | None:
    reading = memory_gb()
    return None if reading is None else reading[0]
