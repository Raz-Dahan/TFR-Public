"""Bluetooth Auto-Off: turn Bluetooth off when it has been on with nothing connected.

Event-driven, inside TFR's own process:
- Windows reports when Bluetooth turns on or off (Radio.StateChanged) and when
  a paired device connects or disconnects (a DeviceWatcher on the paired
  Bluetooth and Bluetooth LE devices, watching their IsConnected property).
- While Bluetooth is on and nothing is connected, one tkinter timer counts
  down. Any change cancels it. When it runs out, the radio and the connections
  are checked once more, straight from Windows, and Bluetooth is switched off
  with Radio.SetStateAsync: the same switch as in Windows Settings. TFR never
  turns Bluetooth on.
- Sleep and hibernation cancel the countdown; after waking it starts over.

No polling, no scanning, and no lasting thread of TFR's own: Windows calls back
on its thread pool, and each callback is handed to the tkinter thread, where all
the state lives. (Only sleep and wake pass through a short-lived thread: see
_PowerNotification.) Never wait for a Windows call on the tkinter thread (.get() or
.wait() of an async call): Tk makes it a single-threaded COM apartment, where
Windows refuses that. Every call here reports back through a callback instead. The Windows Runtime packages (pywinrt) are loaded only once the
feature is on. Whenever the connection state is not known for sure,
Bluetooth is left on.
"""

import ctypes
import functools
import logging
import queue
import threading
import time
import types
from ctypes import wintypes


log = logging.getLogger("TFR")


# Idle times offered in the settings, in minutes
TIMEOUT_OPTIONS = (10, 20, 30, 40, 50, 60, 90, 120)

# The paired Bluetooth Classic and Bluetooth LE devices (the ones in Settings >
# Bluetooth & devices). These are the strings that BluetoothDevice and
# BluetoothLEDevice.GetDeviceSelectorFromPairingState(true) return, written out
# so the large Bluetooth package is not needed. IssueInquiry false: Windows
# reads its list of paired devices and does not scan for new ones.
_PAIRED = (
    'System.Devices.DevObjectType:=5 AND System.Devices.Aep.ProtocolId:="{%s}" AND '
    '(System.Devices.Aep.IsPaired:=System.StructuredQueryType.Boolean#True OR '
    'System.Devices.Aep.Bluetooth.IssueInquiry:=System.StructuredQueryType.Boolean#False)'
)
PAIRED_DEVICES = "({}) OR ({})".format(
    _PAIRED % "E0CBF06C-CD8B-4647-BB8A-263B43F0F974",   # Bluetooth Classic
    _PAIRED % "BB7BB05E-5972-42B5-94FC-76EAA7084D49")   # Bluetooth LE
IS_CONNECTED = "System.Devices.Aep.IsConnected"

# A countdown that ends this much later than planned means TFR was frozen
# (sleep or hibernation that Windows did not report): start over instead
LATE_LIMIT_S = 120


def _load_windows_runtime():
    """The Windows Runtime classes used here (pywinrt), imported on first use.

    PyInstaller packs them through pywinrt's own hook, which also adds the
    namespaces loaded only while running (like Windows.Foundation).
    """
    from winrt.windows.devices import enumeration, radios

    return types.SimpleNamespace(
        DeviceInformation=enumeration.DeviceInformation,
        DeviceInformationKind=enumeration.DeviceInformationKind,
        DeviceWatcherStatus=enumeration.DeviceWatcherStatus,
        Radio=radios.Radio,
        RadioAccessStatus=radios.RadioAccessStatus,
        RadioKind=radios.RadioKind,
        RadioState=radios.RadioState,
    )


def _read_connected(properties):
    """IsConnected from a device's properties: True, False, or None if Windows did not say."""
    value = properties.get(IS_CONNECTED)
    if value is None or isinstance(value, bool):
        return value
    from winrt.system import unbox_boolean  # A boolean wrapped as a Windows object
    return unbox_boolean(value)


def _guarded(func, *args):
    """Run func, logging any error instead of losing it in a callback."""
    try:
        func(*args)
    except Exception:
        log.exception("Bluetooth Auto-Off: unexpected error")


def _from_windows(method):
    """For methods that Windows calls on its own threads: log errors, never raise."""
    @functools.wraps(method)
    def wrapper(*args):
        _guarded(method, *args)
    return wrapper


_radio_checks = {}  # Calls in flight, kept alive until Windows answers


def check_radio(call_in_ui, on_result):
    """Find out whether this computer has Bluetooth (for setup).

    on_result(True or False) runs on the tkinter thread, through call_in_ui;
    on_result(None) if Windows could not tell.
    """
    try:
        rt = _load_windows_runtime()
        operation = rt.Radio.get_radios_async()
    except Exception as e:   # A missing package, or Windows refused
        log.warning("Could not check for Bluetooth: %s", e)
        call_in_ui(lambda: on_result(None))
        return

    key = id(operation)
    _radio_checks[key] = operation

    @_from_windows
    def completed(op, _status):
        _radio_checks.pop(key, None)
        try:
            found = any(radio.kind == rt.RadioKind.BLUETOOTH for radio in op.get_results())
        except Exception as e:
            log.warning("Could not check for Bluetooth: %s", e)
            found = None
        call_in_ui(lambda: on_result(found))

    operation.completed = completed


# =========================
# Sleep and wake
# =========================

DEVICE_NOTIFY_CALLBACK = 2
PBT_APMSUSPEND = 4
PBT_APMRESUMEAUTOMATIC = 18

_PowerCallback = ctypes.WINFUNCTYPE(
    wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p)


class _SubscribeParameters(ctypes.Structure):   # DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS
    _fields_ = [("Callback", _PowerCallback), ("Context", ctypes.c_void_p)]


class _PowerNotification:
    """Calls on_sleep() / on_wake() when the computer sleeps or hibernates / wakes.

    Windows calls them on its own thread, and close() waits for calls still
    running. So they must return at once and never wait for the thread that
    calls close(), or both wait forever.
    """

    def __init__(self, on_sleep, on_wake):
        def callback(_context, event, _setting):
            if event == PBT_APMSUSPEND:
                _guarded(on_sleep)
            elif event == PBT_APMRESUMEAUTOMATIC:
                _guarded(on_wake)
            return 0

        # Own library handle, so these declarations do not clash with others
        powrprof = ctypes.WinDLL("powrprof")
        register = powrprof.PowerRegisterSuspendResumeNotification
        register.argtypes = (wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        register.restype = wintypes.DWORD
        self._unregister = powrprof.PowerUnregisterSuspendResumeNotification
        self._unregister.argtypes = (ctypes.c_void_p,)
        self._unregister.restype = wintypes.DWORD

        # Both must stay alive while registered: Windows calls through them
        self._callback = _PowerCallback(callback)
        self._parameters = _SubscribeParameters(self._callback, None)
        self._handle = ctypes.c_void_p()

        error = register(DEVICE_NOTIFY_CALLBACK, ctypes.byref(self._parameters),
                         ctypes.byref(self._handle))
        if error:
            raise ctypes.WinError(error)

    def close(self):
        if self._handle:
            self._unregister(self._handle)
            self._handle = ctypes.c_void_p()


# =========================
# Bluetooth Auto-Off
# =========================

class _Session:
    """What exists while the feature is on. Turning it off drops the whole session,
    so late replies from Windows for an old session are ignored."""

    def __init__(self):
        self.radio = None
        self.radio_token = None
        self.radio_on = False
        self.watcher = None
        self.watcher_tokens = {}
        self.asleep = False
        self.watcher_failed = False
        self.devices = {}               # Device id -> connected (True, False or None: unknown)
        self.devices_known = False      # The watcher has listed every paired device
        self.switching_off = False      # Waiting for Windows to turn Bluetooth off
        self.denied = False             # Windows refused to let TFR switch Bluetooth
        self.pending = {}               # Async Windows calls in progress, kept alive


class _Countdown:
    def __init__(self, deadline):
        self.deadline = deadline        # time.time() when it ends
        self.timer = None               # tkinter after() id while it runs


class AutoOff:
    """Bluetooth Auto-Off. Lives on the tkinter thread: create it, and call
    configure() and close(), only there.

    call_in_ui(func) must run func on the tkinter thread; Windows calls it from
    its own threads.
    """

    def __init__(self, root, call_in_ui):
        self.root = root
        self.call_in_ui = call_in_ui
        self.timeout_minutes = None
        self._retry = None
        self._failures = 0
        self._rt = None             # Windows Runtime classes, once loaded
        self._session = None        # Set while the feature is on
        self._power = None          # Sleep and wake reports, kept through every restart
        self._power_events = queue.SimpleQueue()
        self._countdown = None      # Set while counting down (and during the last checks)

    # ---------- Settings ----------

    def configure(self, enabled, timeout_minutes):
        """Apply the settings: start or stop watching, or restart the countdown with a new time."""
        timeout_changed = (self.timeout_minutes is not None
                           and timeout_minutes != self.timeout_minutes)
        self.timeout_minutes = timeout_minutes

        try:
            if enabled and self._session is None:
                self._failures = 0
                self._start()
            elif not enabled and self._session is not None:
                self._stop("turned off in the settings")
                self._close_power()
                log.info("Bluetooth Auto-Off turned off")
            elif enabled and timeout_changed:
                log.info("Bluetooth Auto-Off: idle time changed to %g min", timeout_minutes)
                self._restart_countdown("idle time changed")
        except Exception:
            log.exception("Bluetooth Auto-Off: could not apply the settings")

    def close(self):
        """Release everything (TFR exits)."""
        if self._session is not None:
            try:
                self._stop("TFR is closing")
            except Exception:
                log.exception("Bluetooth Auto-Off: could not clean up")
        self._close_power()

    # ---------- Start / stop ----------

    def _recover(self, session):
        """Two delayed attempts per enable or wake. No periodic polling."""
        delays = (5000, 30000)
        if (session is not self._session or session.asleep or self._retry is not None
                or self._failures >= len(delays) or session.denied):
            return

        def restart():
            self._retry = None
            if session is self._session and not session.asleep and not session.denied:
                self._stop("retrying Bluetooth initialization")
                self._start()

        delay = delays[self._failures]
        self._failures += 1
        log.info("Bluetooth Auto-Off: retrying in %d seconds", delay // 1000)
        self._retry = self.root.after(delay, restart)

    def _cancel_retry(self):
        if self._retry is not None:
            self.root.after_cancel(self._retry)
            self._retry = None

    def _start(self):
        try:
            if self._rt is None:
                self._rt = _load_windows_runtime()
        except ImportError as e:
            log.error("Bluetooth Auto-Off is unavailable, a package is missing: %s", e)
            return

        session = self._session = _Session()
        log.info("Bluetooth Auto-Off turned on (%g min)", self.timeout_minutes)

        if self._power is None:
            try:
                self._power = _PowerNotification(
                    lambda: self._power_event("sleep"), lambda: self._power_event("wake"))
            except OSError as e:
                # A countdown that ends late after sleep still starts over (LATE_LIMIT_S)
                log.warning("Bluetooth Auto-Off: sleep and wake will not be noticed: %s", e)

        self._when_done(session, self._rt.Radio.get_radios_async,
                        lambda radios, error: self._on_radios(session, radios, error))

    def _stop(self, reason):
        self._cancel_retry()
        session, self._session = self._session, None
        if self._countdown is not None:
            self._cancel_countdown(reason)

        self._stop_watcher(session)
        if session.radio_token is not None:
            try:
                session.radio.remove_state_changed(session.radio_token)
            except (OSError, RuntimeError):
                log.warning("Bluetooth Auto-Off: could not unsubscribe from the radio",
                            exc_info=True)
        session.radio = session.radio_token = None
        for operation in list(session.pending.values()):
            try:
                operation.cancel()
            except (AttributeError, OSError, RuntimeError):
                # Some WinRT operations may already be completed.
                pass
        session.pending.clear()

    # ---------- Windows: radio ----------

    def _on_radios(self, session, radios, error):
        if error is not None:
            log.error("Bluetooth Auto-Off: could not read the radios, Bluetooth stays on: %s", error)
            self._recover(session)
            return

        rt = self._rt
        radio = next((r for r in radios if r.kind == rt.RadioKind.BLUETOOTH), None)
        if radio is None:
            log.warning("Bluetooth Auto-Off: this computer has no Bluetooth radio")
            self._recover(session)
            return

        session.radio = radio
        try:
            session.radio_token = radio.add_state_changed(
                functools.partial(self._radio_event, session))
        except (OSError, RuntimeError):
            log.exception("Bluetooth Auto-Off: could not subscribe to radio changes")
            self._recover(session)
            return
        self._read_radio(session)
        self._start_watcher(session)

    @_from_windows
    def _radio_event(self, session, _radio, _args):
        self._post(session, self._on_radio_changed, session)

    def _on_radio_changed(self, session):
        if not session.asleep and self._read_radio(session):
            # Windows stopped the device watcher earlier: try again on a real change
            if session.watcher_failed:
                self._start_watcher(session)
            self._evaluate()

    def _read_radio(self, session):
        """Update radio_on from Windows; return True if it changed.

        If the state cannot be read, Bluetooth counts as off: nothing is done on a guess.
        """
        try:
            on = session.radio.state == self._rt.RadioState.ON
        except OSError as e:
            log.warning("Bluetooth Auto-Off: could not read the Bluetooth state: %s", e)
            on = False
            self._recover(session)

        changed = on != session.radio_on
        session.radio_on = on
        return changed

    # ---------- Windows: device connections ----------

    def _start_watcher(self, session):
        rt = self._rt
        self._stop_watcher(session)
        session.devices = {}
        session.devices_known = False
        session.watcher_failed = False

        try:
            watcher = rt.DeviceInformation.create_watcher(
                PAIRED_DEVICES, [IS_CONNECTED], rt.DeviceInformationKind.ASSOCIATION_ENDPOINT)
            session.watcher = watcher
            # Record each subscription before attempting the next. Use the
            # token dictionary as a generation marker for queued callbacks.
            tokens = session.watcher_tokens
            for event, callback in (
                ("added", self._device_added),
                ("updated", self._device_updated),
                ("removed", self._device_removed),
                ("enumeration_completed", self._devices_listed),
                ("stopped", self._watcher_stopped),
            ):
                subscribe = getattr(watcher, "add_" + event)
                tokens[event] = subscribe(functools.partial(callback, session, tokens))
            watcher.start()
        except (OSError, RuntimeError) as e:
            log.error("Bluetooth Auto-Off: could not watch device connections, "
                      "Bluetooth stays on: %s", e)
            self._stop_watcher(session)
            session.watcher_failed = True
            self._recover(session)

    def _stop_watcher(self, session):
        watcher, session.watcher = session.watcher, None
        tokens, session.watcher_tokens = session.watcher_tokens, {}
        if watcher is None:
            return

        for event, token in tokens.items():
            try:
                getattr(watcher, "remove_" + event)(token)
            except (OSError, RuntimeError):
                log.exception("Bluetooth Auto-Off: could not unsubscribe %s", event)

        try:
            running = (self._rt.DeviceWatcherStatus.STARTED,
                       self._rt.DeviceWatcherStatus.ENUMERATION_COMPLETED)
            if watcher.status in running:
                watcher.stop()
        except (OSError, RuntimeError):
            log.warning("Bluetooth Auto-Off: could not stop the device watcher", exc_info=True)

    def _post_device(self, session, tokens, callback, *args):
        def deliver():
            if tokens is session.watcher_tokens and not session.asleep:
                callback(*args)
        self._post(session, deliver)

    @_from_windows
    def _device_added(self, session, tokens, _watcher, device):
        self._post_device(session, tokens, self._on_device, session, device.id,
                          _read_connected(device.properties))

    @_from_windows
    def _device_updated(self, session, tokens, _watcher, update):
        if IS_CONNECTED in update.properties:
            self._post_device(session, tokens, self._on_device, session, update.id,
                              _read_connected(update.properties))

    @_from_windows
    def _device_removed(self, session, tokens, _watcher, update):
        self._post_device(session, tokens, self._on_device_removed, session, update.id)

    @_from_windows
    def _devices_listed(self, session, tokens, _watcher, _args):
        self._post_device(session, tokens, self._on_devices_listed, session)

    @_from_windows
    def _watcher_stopped(self, session, tokens, _watcher, _args):
        self._post_device(session, tokens, self._on_watcher_stopped, session)

    def _on_device(self, session, device_id, connected):
        if device_id in session.devices and session.devices[device_id] == connected:
            return
        session.devices[device_id] = connected
        if session.devices_known:
            self._evaluate()

    def _on_device_removed(self, session, device_id):
        # A device was unpaired
        if device_id in session.devices:
            del session.devices[device_id]
            if session.devices_known:
                self._evaluate()

    def _on_devices_listed(self, session):
        session.devices_known = True
        if session.radio_on:
            self._cancel_retry()
        connected = sum(1 for state in session.devices.values() if state is not False)
        log.info("Bluetooth Auto-Off: %d paired devices, %d connected",
                 len(session.devices), connected)
        self._evaluate()

    def _on_watcher_stopped(self, session):
        session.devices_known = False
        session.watcher_failed = True
        self._stop_watcher(session)
        log.warning("Bluetooth Auto-Off: Windows stopped reporting device connections")
        self._recover(session)
        self._evaluate()

    # ---------- Sleep and wake ----------

    def _power_event(self, event):
        """From Windows' thread: hand the event over without waiting for the
        tkinter thread. call_in_ui() waits for it, so another thread does that."""
        self._power_events.put(event)
        threading.Thread(target=self.call_in_ui, args=(self._handle_power_events,),
                         name="power-event", daemon=True).start()

    def _handle_power_events(self):
        # The queue keeps Windows' order, whichever thread gets here first
        while True:
            try:
                event = self._power_events.get_nowait()
            except queue.Empty:
                return
            session = self._session
            if session is not None:
                _guarded(self._on_sleep if event == "sleep" else self._on_wake, session)

    def _close_power(self):
        power, self._power = self._power, None
        if power is not None:
            power.close()

    def _on_sleep(self, session):
        session.asleep = True
        self._cancel_retry()
        if self._countdown is not None:
            self._cancel_countdown("the computer is going to sleep")

    def _on_wake(self, session):
        # Refresh both the radio and the device snapshot. Pending callbacks
        # from the pre-sleep session can no longer change the countdown.
        denied = session.denied
        self._stop("the computer woke up")
        self._failures = 0
        self._start()
        if self._session is not None:
            self._session.denied = denied

    # ---------- Countdown ----------

    def _evaluate(self):
        """Start or cancel the countdown to match what is known now."""
        session = self._session
        if session is None or session.asleep or session.switching_off:
            return

        if session.denied:
            reason = "Windows does not let TFR switch Bluetooth"
        elif not session.radio_on:
            reason = "Bluetooth is off"
        elif not session.devices_known:
            reason = "device connections are unknown"
        elif any(state is not False for state in session.devices.values()):
            reason = "a device is connected"
        else:
            reason = None   # On, and nothing connected

        if reason is None and self._countdown is None:
            self._start_countdown()
        elif reason is not None and self._countdown is not None:
            self._cancel_countdown(reason)

    def _start_countdown(self):
        minutes = self.timeout_minutes
        countdown = self._countdown = _Countdown(time.time() + minutes * 60)
        countdown.timer = self.root.after(
            round(minutes * 60_000), lambda: _guarded(self._on_countdown_end, countdown))
        log.info("Bluetooth Auto-Off: nothing connected, Bluetooth turns off in %g min", minutes)

    def _cancel_countdown(self, reason):
        countdown, self._countdown = self._countdown, None
        if countdown.timer is not None:
            self.root.after_cancel(countdown.timer)
            countdown.timer = None
        log.info("Bluetooth Auto-Off: countdown cancelled (%s)", reason)

    def _restart_countdown(self, reason):
        if self._countdown is not None:
            self._cancel_countdown(reason)
        self._evaluate()

    def _on_countdown_end(self, countdown):
        countdown.timer = None
        if countdown is not self._countdown:
            return

        late = time.time() - countdown.deadline
        if late > LATE_LIMIT_S:
            self._restart_countdown(f"it ended {late / 60:.0f} min late, after sleep")
            return

        # Last check straight from Windows, in case an event was missed
        rt, session = self._rt, self._session
        self._when_done(
            session,
            lambda: rt.DeviceInformation.find_all_async(
                PAIRED_DEVICES, [IS_CONNECTED], rt.DeviceInformationKind.ASSOCIATION_ENDPOINT),
            lambda devices, error: self._on_last_check(countdown, devices, error))

    def _on_last_check(self, countdown, devices, error):
        if countdown is not self._countdown:
            return  # Something changed meanwhile
        session = self._session

        try:
            if error is not None:
                raise error
            connected = [d.name for d in devices if _read_connected(d.properties) is not False]
        except Exception as e:
            self._countdown = None
            log.warning("Bluetooth Auto-Off: could not check the connections, "
                        "Bluetooth stays on: %s", e)
            self._evaluate()   # Counts down again, to try once more later
            return

        self._read_radio(session)
        if connected or not session.radio_on:
            self._countdown = None
            log.info("Bluetooth Auto-Off: not turning off, %s",
                     f"connected: {', '.join(connected)}" if connected else "Bluetooth is off")
            self._evaluate()
            return

        self._when_done(session, self._rt.Radio.request_access_async,
                        lambda access, error: self._on_access(countdown, access, error))

    def _on_access(self, countdown, access, error):
        if countdown is not self._countdown:
            return
        session, rt = self._session, self._rt
        self._countdown = None

        if error is not None or access != rt.RadioAccessStatus.ALLOWED:
            session.denied = True
            log.error("Bluetooth Auto-Off: Windows does not let TFR switch Bluetooth (%s). "
                      "Turn the feature off and on to try again.",
                      error if error is not None else access.name)
            return

        session.switching_off = True
        self._when_done(session, lambda: session.radio.set_state_async(rt.RadioState.OFF),
                        lambda result, error: self._on_switched(session, result, error))

    def _on_switched(self, session, result, error):
        session.switching_off = False

        if error is None and result == self._rt.RadioAccessStatus.ALLOWED:
            log.info("Bluetooth Auto-Off: Bluetooth turned off after %g min with nothing connected",
                     self.timeout_minutes)
        else:
            session.denied = True
            log.error("Bluetooth Auto-Off: could not turn Bluetooth off (%s). "
                      "Turn the feature off and on to try again.",
                      error if error is not None else result.name)

        self._read_radio(session)
        self._evaluate()

    # ---------- Talking to Windows ----------

    def _post(self, session, func, *args):
        """From any thread: run func(*args) on the tkinter thread, unless the
        feature was turned off (or on again) since."""
        if session is not self._session:
            return

        def run():
            if session is self._session:
                _guarded(func, *args)
        self.call_in_ui(run)

    def _when_done(self, session, begin, on_done):
        """Call on_done(result, error) on the tkinter thread when an async Windows call ends."""
        # Starting a WinRT operation can fail synchronously too.
        try:
            operation = begin()
        except Exception as error:
            on_done(None, error)
            return
        key = id(operation)
        session.pending[key] = operation

        @_from_windows
        def completed(op, _status):
            try:
                result, error = op.get_results(), None
            except Exception as e:   # Failed or cancelled
                result, error = None, e
            self._post(session, finish, result, error)

        def finish(result, error):
            session.pending.pop(key, None)
            on_done(result, error)

        try:
            operation.completed = completed
        except Exception as error:
            finish(None, error)
