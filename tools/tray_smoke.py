"""Exercise real popup windows on a private Windows desktop, never the user's UI.

Run this from the project root with a published MicTray executable. The helper
uses in-memory responses. It never registers an icon, global keys or a device.
"""
import argparse
import ctypes as ct
from ctypes import wintypes as w
import msvcrt
import os
from pathlib import Path
import subprocess
import tempfile
import uuid


class Startup(ct.Structure):
    _fields_ = [
        ("size", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
        ("dimensions", w.DWORD * 7), ("flags", w.DWORD), ("show", w.WORD), ("reserved_size", w.WORD),
        ("data", w.LPVOID), ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
    ]


class Child(ct.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def function(lib, name, result, *types):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = types, result
    return fn


kernel = ct.WinDLL("kernel32", use_last_error=True)
user = ct.WinDLL("user32", use_last_error=True)
desktop_create = function(user, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID)
desktop_close = function(user, "CloseDesktop", w.BOOL, w.HANDLE)
spawn = function(kernel, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, w.LPVOID, w.LPVOID, w.BOOL, w.DWORD,
                 w.LPVOID, w.LPCWSTR, ct.POINTER(Startup), ct.POINTER(Child))
wait = function(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
exit_code = function(kernel, "GetExitCodeProcess", w.BOOL, w.HANDLE, ct.POINTER(w.DWORD))
terminate = function(kernel, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
close = function(kernel, "CloseHandle", w.BOOL, w.HANDLE)


def run(executable, simulate_stall=False, popup_stall=False, tracking_stall=False):
    exe = Path(executable).resolve(strict=True)
    if exe.name != "MicTray.exe":
        raise ValueError("Supply the published MicTray.exe path.")
    name = "MicControl.MenuTest." + uuid.uuid4().hex
    # Only this test desktop is created. It is never made the input desktop.
    desktop = desktop_create(name, None, None, 0, 0xC7, None)
    if not desktop:
        raise ct.WinError(ct.get_last_error())
    try:
        args = [str(exe), "--menu-test"]
        if simulate_stall:
            args.append("--simulate-stall")
        if popup_stall:
            args.append("--simulate-popup-stall")
        if tracking_stall:
            args.append("--simulate-tracking-stall")
        with tempfile.TemporaryFile() as errors, open(os.devnull, "rb") as null:
            dest = msvcrt.get_osfhandle(errors.fileno())
            src = msvcrt.get_osfhandle(null.fileno())
            info = Startup(size=ct.sizeof(Startup), desktop=name, flags=0x100, stdin=src, stdout=dest, stderr=dest)
            child = Child()
            os.set_handle_inheritable(dest, True)
            os.set_handle_inheritable(src, True)
            line = ct.create_unicode_buffer(subprocess.list2cmdline(args))
            if not spawn(str(exe), line, None, None, True, subprocess.CREATE_NO_WINDOW, None, None,
                         ct.byref(info), ct.byref(child)):
                raise ct.WinError(ct.get_last_error())
            try:
                code = w.DWORD()
                if wait(child.process, 30000 if simulate_stall else 115000) != 0:
                    terminate(child.process, 1)
                    wait(child.process, 3000)
                    errors.seek(0)
                    print(errors.read().decode("utf-8", errors="backslashreplace").replace("\r", "").strip(), flush=True)
                    raise TimeoutError("Private tray test timed out")
                if not exit_code(child.process, ct.byref(code)):
                    raise ct.WinError(ct.get_last_error())
                errors.seek(0)
                print(errors.read().decode("utf-8", errors="backslashreplace").replace("\r", "").strip(), flush=True)
                expected = 86 if simulate_stall else 87 if popup_stall or tracking_stall else 0
                if code.value != expected:
                    raise RuntimeError(f"Private tray test exited with {code.value}, expected {expected}")
                if simulate_stall:
                    print("Blocked message loop detected. The simulated tray exited for recovery.")
                if popup_stall:
                    print("Stuck popup detected while the UI remained responsive. The simulated tray exited for recovery.")
                if tracking_stall:
                    print("Blocked menu loop detected without another click. The simulated tray exited for recovery.")
            finally:
                close(child.thread)
                close(child.process)
    finally:
        desktop_close(desktop)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("executable", nargs="?", default="tray/bin/MicTray.exe")
    cli.add_argument("--check-recovery", action="store_true", help="Also simulate blocked UI, cancellation and menu loops (about 35 s)")
    options = cli.parse_args()
    run(options.executable)
    if options.check_recovery:
        run(options.executable, True)
        run(options.executable, popup_stall=True)
        run(options.executable, tracking_stall=True)
