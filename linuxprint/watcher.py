"""Background watcher: periodically re-discovers printers and asks the
healer to repair any that drifted, independent of whether the main window is
open. Runs on a QTimer inside a dedicated QThread so it never blocks the UI.
"""

from __future__ import annotations

from copy import deepcopy

from PyQt6.QtCore import QObject, QThread, QTimer, Qt, pyqtSignal, pyqtSlot

from . import config, cups_cli, discovery, healer, identity


class Watcher(QObject):
    """Lives inside its own QThread. All slots run on that thread."""

    printers_updated = pyqtSignal(dict)  # name -> Printer
    discovered_updated = pyqtSignal(list)  # list[DiscoveredPrinter]
    repairs_applied = pyqtSignal(list)  # list[RepairResult]
    unreachable_changed = pyqtSignal(dict)  # name -> bool (True = unreachable)
    supplies_updated = pyqtSignal(dict)  # name -> list[cups_cli.MarkerLevel]
    supplies_low = pyqtSignal(str)
    log_message = pyqtSignal(str)
    error = pyqtSignal(str)
    settings_changed = pyqtSignal(object)
    _interval_changed = pyqtSignal(int)

    def __init__(self, settings: config.Settings | None = None) -> None:
        """
        Initialize the watcher with the provided settings or the application's loaded settings.

        Parameters:
        	settings (config.Settings | None): Optional application settings. When omitted, settings are loaded automatically.
        """
        super().__init__()
        self.settings = deepcopy(settings) if settings is not None else config.load_settings()
        self._timer: QTimer | None = None
        self._low_supplies_notified: set[tuple[str, str]] = set()
        self._failed_repairs: set[tuple[str, str, str]] = set()
        self.settings_changed.connect(self.apply_settings, Qt.ConnectionType.QueuedConnection)
        self._interval_changed.connect(self._apply_interval, Qt.ConnectionType.QueuedConnection)

    def start(self) -> None:
        """
        Start periodic printer checks using the configured interval, with a minimum interval of five seconds, and run an immediate check.
        """
        self._timer = QTimer()
        self._timer.setInterval(max(5, self.settings.check_interval_seconds) * 1000)
        self._timer.timeout.connect(self.run_cycle)
        self._timer.start()
        self.run_cycle()

    def update_interval(self, seconds: int) -> None:
        """Queue a timer interval change onto the watcher thread."""
        self._interval_changed.emit(seconds)

    @pyqtSlot(int)
    def _apply_interval(self, seconds: int) -> None:
        """Apply a queued interval change in the timer owning thread."""
        if self._timer is not None:
            self._timer.setInterval(max(5, seconds) * 1000)

    @pyqtSlot(object)
    def apply_settings(self, settings: config.Settings) -> None:
        """Replace settings on the watcher thread and update its timer."""
        self.settings = deepcopy(settings)
        self._apply_interval(self.settings.check_interval_seconds)

    def run_cycle(self) -> None:
        """
        Run a printer monitoring cycle and report cycle errors through the error signal.
        """
        try:
            self._run_cycle()
        except cups_cli.CupsToolMissing as exc:
            self.error.emit(str(exc))
        except Exception as exc:  # defensive: never let the watcher die silently
            self.error.emit(f"Unexpected error while checking printers: {exc}")

    def _run_cycle(self) -> None:
        """
        Run one printer discovery, reachability, and optional repair cycle.
        
        Emits the current installed printers, discovered printers, and unreachable network-printer statuses. When automatic healing is enabled, plans and applies required repairs and emits their results.
        """
        installed = cups_cli.list_printers()
        self.printers_updated.emit(installed)

        discovered = discovery.discover_all()
        self.discovered_updated.emit(discovered)

        unreachable: dict[str, bool] = {}
        for name, printer in installed.items():
            classified = discovery.classify(printer.uri)
            if classified and classified.category == "network-ip" and classified.host:
                unreachable[name] = not healer.is_host_reachable(classified.host, classified.port or 631)
        self.unreachable_changed.emit(unreachable)

        # None means the query failed (state unknown), as opposed to [] (no markers).
        supplies: dict[str, list[cups_cli.MarkerLevel] | None] = {}
        for name in installed:
            try:
                supplies[name] = cups_cli.get_marker_levels(name)
            except cups_cli.CupsToolMissing:
                supplies[name] = None
        self.supplies_updated.emit({name: markers or [] for name, markers in supplies.items()})
        self._check_low_supplies(supplies)

        if not self.settings.autoheal_enabled:
            return

        identities = identity.load_map()
        repairs = healer.plan_repairs(installed, discovered, identities, unreachable)
        repair_keys = {
            (repair.printer_name, repair.old_uri, repair.new_uri)
            for repair in repairs
        }
        # A failed repair is logged once and retried only after its inputs
        # change. If a planned repair disappears, allow it to be tried again
        # should the same condition recur later.
        self._failed_repairs.intersection_update(repair_keys)
        repairs = [
            repair for repair in repairs
            if (repair.printer_name, repair.old_uri, repair.new_uri)
            not in self._failed_repairs
        ]
        if not repairs:
            return
        results = healer.apply_repairs(repairs)
        succeeded = []
        for result in results:
            key = (result.repair.printer_name, result.repair.old_uri, result.repair.new_uri)
            if result.ok:
                self._failed_repairs.discard(key)
                succeeded.append(result)
            else:
                self._failed_repairs.add(key)
            healer.append_log(result.message)
            self.log_message.emit(result.message)
        if succeeded:
            self.repairs_applied.emit(succeeded)

    def _check_low_supplies(self, supplies: dict[str, list[cups_cli.MarkerLevel] | None]) -> None:
        """Emit :attr:`supplies_low` once per printer/marker that drops to or
        below :data:`cups_cli.LOW_SUPPLY_LEVEL`, and stop re-emitting it once
        the level recovers (so a refill doesn't keep the old notification
        from firing again until it actually goes low a second time).

        A printer whose query failed (``None``) keeps its previous notified
        keys, so a transient failure doesn't cause a repeat notification."""
        current: set[tuple[str, str]] = set()
        for name, markers in supplies.items():
            if markers is None:
                current.update(k for k in self._low_supplies_notified if k[0] == name)
                continue
            for marker in markers:
                if not marker.low:
                    continue
                key = (name, marker.name)
                current.add(key)
                if key not in self._low_supplies_notified:
                    self.supplies_low.emit(f"{name}: {marker.name} is low ({marker.level}%).")
        self._low_supplies_notified = current


def start_watcher_thread(settings: config.Settings | None = None) -> tuple[QThread, Watcher]:
    """
    Create and start a watcher in a dedicated Qt thread.
    
    The caller must retain references to both returned objects for their lifetime.
    
    Parameters:
        settings (config.Settings | None): Optional application settings.
    
    Returns:
        tuple[QThread, Watcher]: The running thread and its watcher.
    """
    thread = QThread()
    watcher = Watcher(settings)
    watcher.moveToThread(thread)
    thread.started.connect(watcher.start)
    thread.start()
    return thread, watcher
