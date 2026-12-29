from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from linuxprint import cups_cli, discovery
from linuxprint.gui.add_wizard import AddPrinterDialog


def test_add_printer_checks_current_queues_before_accepting(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    device = discovery.classify("usb://Epson/L3150?serial=B")
    monkeypatch.setattr(discovery, "discover_all", lambda: [device])
    installed = ["EPSON-L3150"]
    dialog = AddPrinterDialog(queue_names=installed)
    dialog._on_device_selected(device)
    assert dialog.queue_name() == "Epson-L3150-2"

    # CUPS already has Office, but the watcher hasn't polled again yet.
    def fresh_queues(args):
        assert args == ["lpstat", "-p"]
        return cups_cli.ToolResult(True, 0, "printer Office is holding new jobs.\n", "")

    monkeypatch.setattr(cups_cli, "run", fresh_queues)
    dialog.name_edit.setText(" office ")
    dialog._on_device_selected(device)
    assert dialog.queue_name() == "office"

    buttons = QMessageBox.StandardButton
    questions = []

    def decline(parent, title, text, choices, default):
        questions.append(text)
        assert default == buttons.No
        return buttons.No

    monkeypatch.setattr(QMessageBox, "question", decline)
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert len(questions) == 1 and "Office" in questions[0]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: buttons.Yes)
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.queue_name() == "Office"
    dialog.close()
    app.processEvents()


def test_add_printer_retries_failed_lookup_before_adding_first_queue(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    device = discovery.classify("usb://Epson/L3150?serial=B")
    monkeypatch.setattr(discovery, "discover_all", lambda: [device])
    dialog = AddPrinterDialog()
    dialog._on_device_selected(device)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    results = iter(
        [
            cups_cli.ToolResult(False, -1, "", "timeout"),
            cups_cli.ToolResult(False, 1, "", "lpstat: Scheduler is not running."),
            cups_cli.ToolResult(False, 1, "", "lpstat: No destinations added.\n"),
        ]
    )
    monkeypatch.setattr(cups_cli, "run", lambda args: next(results))
    for _ in range(2):
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
    assert len(warnings) == 2
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    dialog.close()
    app.processEvents()
