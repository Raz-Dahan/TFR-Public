"""Run a WinMemoryCleaner optimization from TFR, without a UAC prompt each time.

WinMemoryCleaner needs admin rights to optimize. TFR registers a Windows
scheduled task that runs it "with highest privileges"; starting that task needs
no prompt. Creating or updating the task needs one UAC approval.

The memory areas are the ones ticked in WinMemoryCleaner itself (it keeps them
in the registry), so an optimization from TFR does what the app's Optimize
button does. If the ticked areas change, the task is updated (one approval).
"""

import ctypes
import logging
import os
import re
import subprocess
import tempfile
import time
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from xml.sax.saxutils import escape, unescape

import psutil


log = logging.getLogger("TFR")


# Where WinMemoryCleaner.exe is unless setup found or downloaded it elsewhere
# (config.json "wmc_path"). WinMemoryCleaner is not part of TFR.
DEFAULT_PATH = r"%USERPROFILE%\WinMemoryCleaner.exe"
TASK_NAME = r"\TFR\WinMemoryCleaner optimize"

# WinMemoryCleaner's memory areas and their bit values (Enums.Memory.Areas in
# its source code). Each name is also its command-line argument, e.g. /StandbyList
AREAS = {
    "CombinedPageList": 1,
    "ModifiedFileCache": 2,
    "ModifiedPageList": 4,
    "RegistryCache": 8,
    "StandbyList": 16,
    "StandbyListLowPriority": 32,
    "SystemFileCache": 64,
    "WorkingSet": 128,
}
ALL_AREAS = sum(AREAS.values())
FALLBACK_AREAS = ALL_AREAS & ~AREAS["StandbyListLowPriority"]

ERROR_CANCELLED = 1223  # The user clicked "No" on the UAC prompt


class WmcError(Exception):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details


class SetupCancelled(Exception):
    """The UAC prompt for setting up the task was declined."""


# =========================
# Memory areas
# =========================

def selected_areas():
    """The areas ticked in WinMemoryCleaner, as its bit flags."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WinMemoryCleaner") as key:
            value = winreg.QueryValueEx(key, "MemoryAreas")[0]
        if isinstance(value, int) and value & ALL_AREAS:
            return value & ALL_AREAS
    except OSError:
        pass

    log.warning("WinMemoryCleaner settings not found, using all memory areas")
    return FALLBACK_AREAS


def arguments(areas):
    """Command-line arguments for these areas, e.g. "/StandbyList /WorkingSet"."""
    return " ".join(f"/{name}" for name, bit in AREAS.items() if areas & bit)


# =========================
# Scheduled task
# =========================

TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>TFR</Author>
    <Description>Started from TFR: runs a WinMemoryCleaner optimization with admin rights, without a UAC prompt each time.</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def task_xml(command, args):
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    return TASK_XML.format(user=escape(user), command=escape(command), arguments=escape(args))


def _schtasks(*args):
    return subprocess.run(
        ["schtasks.exe", *args],
        capture_output=True,
        text=True,
        errors="replace",
        stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=30
    )


def installed_action():
    """(command, arguments) of the registered task, or None if there is none."""
    result = _schtasks("/Query", "/TN", TASK_NAME, "/XML", "ONE")
    if result.returncode != 0:
        return None

    command = re.search(r"<Command>(.*?)</Command>", result.stdout, re.S)
    args = re.search(r"<Arguments>(.*?)</Arguments>", result.stdout, re.S)
    return (unescape(command.group(1)) if command else "",
            unescape(args.group(1)) if args else "")


def install_task(path, args):
    """Register (or replace) the task. Shows one UAC prompt."""
    fd, xml_path = tempfile.mkstemp(prefix="tfr-task-", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml(path, args))

        exit_code = _run_elevated(
            "schtasks.exe", f'/Create /TN "{TASK_NAME}" /XML "{xml_path}" /F')
    finally:
        os.remove(xml_path)

    if exit_code != 0:
        raise WmcError("Could not set up the WinMemoryCleaner task",
                       f"schtasks /Create exit code {exit_code}")
    log.info("WinMemoryCleaner task set up: %s", args)


def remove_task():
    """Delete the task (when uninstalling). Shows one UAC prompt."""
    exit_code = _run_elevated("schtasks.exe", f'/Delete /TN "{TASK_NAME}" /F')
    if exit_code != 0:
        raise WmcError("Could not remove the WinMemoryCleaner task",
                       f"schtasks /Delete exit code {exit_code}")
    log.info("WinMemoryCleaner task removed")


# =========================
# Elevated start (UAC)
# =========================

class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32.ShellExecuteExW.argtypes = (ctypes.POINTER(SHELLEXECUTEINFOW),)
shell32.ShellExecuteExW.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

SEE_MASK_NOCLOSEPROCESS = 0x40
SW_HIDE = 0


def _run_elevated(program, parameters, timeout_s=120):
    """Run a program as administrator (UAC prompt), wait, return its exit code."""
    info = SHELLEXECUTEINFOW(
        cbSize=ctypes.sizeof(SHELLEXECUTEINFOW),
        fMask=SEE_MASK_NOCLOSEPROCESS,
        lpVerb="runas",
        lpFile=program,
        lpParameters=parameters,
        nShow=SW_HIDE,
    )

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == ERROR_CANCELLED:
            raise SetupCancelled()
        raise WmcError("Could not ask Windows for admin rights", str(ctypes.WinError(error)))

    try:
        status = kernel32.WaitForSingleObject(info.hProcess, timeout_s * 1000)
        if status == 258:
            raise WmcError("WinMemoryCleaner task setup timed out")
        if status != 0:
            raise WmcError("Could not wait for task setup", str(ctypes.WinError(ctypes.get_last_error())))
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code)):
            raise WmcError("Could not read task setup result", str(ctypes.WinError(ctypes.get_last_error())))
        return exit_code.value
    finally:
        kernel32.CloseHandle(info.hProcess)


# =========================
# Optimize
# =========================

def _wmc_pids():
    return {
        p.pid for p in psutil.process_iter(["name"])
        if (p.info["name"] or "").lower() == "winmemorycleaner.exe"
    }


def _wait_for_new_wmc(existing, start_timeout=15, run_timeout=120):
    """Wait for the WinMemoryCleaner started by the task to appear and finish."""
    deadline = time.monotonic() + start_timeout
    started = set()
    while not started:
        if time.monotonic() > deadline:
            raise WmcError("WinMemoryCleaner did not start",
                           f"No new WinMemoryCleaner.exe within {start_timeout} s after starting the task")
        time.sleep(0.1)
        started = _wmc_pids() - existing

    deadline = time.monotonic() + run_timeout
    while any(psutil.pid_exists(pid) for pid in started):
        if time.monotonic() > deadline:
            raise WmcError("WinMemoryCleaner is taking too long",
                           f"Still running after {run_timeout} s")
        time.sleep(0.2)


@dataclass
class Result:
    before_percent: int     # RAM in use before the optimization
    after_percent: int      # ...and after it
    freed_gb: float


def optimize(path):
    """Optimize memory like WinMemoryCleaner's Optimize button.

    path: WinMemoryCleaner.exe. Returns a Result. Raises SetupCancelled if the
    one-time UAC prompt was declined, or WmcError if something failed.
    """
    if not os.path.exists(path):
        raise WmcError("WinMemoryCleaner was not found. Run TFR's setup again to find or download it.",
                       path)

    args = arguments(selected_areas())
    if installed_action() != (path, args):
        log.info("Setting up the WinMemoryCleaner task (one UAC prompt)")
        install_task(path, args)

    before = psutil.virtual_memory()
    existing = _wmc_pids()

    started = _schtasks("/Run", "/TN", TASK_NAME)
    if started.returncode != 0:
        raise WmcError("Could not start the WinMemoryCleaner task",
                       (started.stderr or started.stdout).strip())

    _wait_for_new_wmc(existing)

    after = psutil.virtual_memory()
    result = Result(
        before_percent=round(before.percent),
        after_percent=round(after.percent),
        freed_gb=(after.available - before.available) / 2**30,
    )
    log.info("Memory optimized (%s): %d%% -> %d%%, %.2f GB freed",
             args, result.before_percent, result.after_percent, result.freed_gb)
    return result
