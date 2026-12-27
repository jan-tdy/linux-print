from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from linuxprint import discovery
from linuxprint.gui.add_wizard import AddPrinterDialog


def test_add_printer_checks_current_queues_before_accepting(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    device = discovery.classify("usb://Epson/L3150?serial=B")
    monkeypatch.setattr(discovery, "discover_all", lambda: [device])
    installed = ["EPSON-L3150"]
    dialog = AddPrinterDialog(queue_names=lambda: installed)
    dialog._on_device_selected(device)
    assert dialog.queue_name() == "Epson-L3150-2"

    # The watcher may learn about a new queue while the dialog is open.
    installed.append("Office")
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
