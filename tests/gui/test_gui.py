"""GUI flows against the fake sidecar, offscreen.

Guards: Start being possible before every participant has a decision, the window
claiming safety it does not have, closing the window losing a recording, and the
setup wizard storing a token Discord rejected.
"""

import re
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from historia.gui.main_window import MainWindow
from historia.storage.chronicle import Chronicle

SUPPORT = Path(__file__).resolve().parents[1] / "support"
T = 15_000


def _window(qtbot, services) -> MainWindow:
    w = MainWindow(services)
    qtbot.addWidget(w)
    w.show()
    return w


def _ready_to_join(qtbot, w: MainWindow, tmp_path: Path) -> None:
    w.chronicle_page.create(tmp_path / "Thousands", "Strength of Thousands")
    rp = w.record_page
    qtbot.waitUntil(lambda: rp.channel_combo.currentData() == "c1", timeout=T)
    rp.title_edit.setText("Night 1")


def _button(w: MainWindow, name: str) -> QPushButton:
    button = w.record_page.table.findChild(QPushButton, name)
    assert button is not None, name
    return button


def _join_and_consent(qtbot, w: MainWindow) -> None:
    rp = w.record_page
    qtbot.mouseClick(rp.join_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: rp.table.rowCount() == 2, timeout=T)
    assert "CONNECTED" in rp.banner.text() and "NOT RECORDING" in rp.banner.text()
    assert not rp.start_button.isEnabled()
    qtbot.mouseClick(_button(w, "consent-1"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: w.record_page.table.findChild(QPushButton, "exclude-2") is not None)
    assert not rp.start_button.isEnabled()  # Bob still undecided
    qtbot.mouseClick(_button(w, "exclude-2"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(rp.start_button.isEnabled, timeout=T)
    assert "READY" in rp.banner.text()


def test_server_and_channel_lists_fill_from_discord(qtbot, services, tmp_path) -> None:
    w = _window(qtbot, services)
    _ready_to_join(qtbot, w, tmp_path)
    rp = w.record_page
    assert rp.guild_combo.currentText() == "Table"
    assert rp.channel_combo.count() == 2
    assert not rp.channel_combo.model().item(1).isEnabled()  # no permission
    assert "connected as FakeBot" in rp.discord_label.text()
    assert rp.join_button.isEnabled()


def test_record_session_end_to_end(qtbot, services, tmp_path, dialogs) -> None:
    w = _window(qtbot, services)
    _ready_to_join(qtbot, w, tmp_path)
    rp = w.record_page
    _join_and_consent(qtbot, w)
    qtbot.mouseClick(rp.start_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "● RECORDING" in rp.banner.text(), timeout=T)
    assert rp.stop_button.isEnabled() and not rp.start_button.isEnabled()
    assert not rp.title_edit.isEnabled()
    qtbot.wait(1500)
    qtbot.mouseClick(rp.stop_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "CAPTURED" in rp.banner.text(), timeout=T)
    assert not rp.active
    sessions = Chronicle.open(tmp_path / "Thousands").list_sessions()
    assert [(s.title, s.state) for s in sessions] == [("Night 1", "captured")]
    w.sessions_page.refresh()
    assert w.sessions_page.table.item(0, 2).text() == "captured"


def test_declining_stop_keeps_recording(qtbot, services, tmp_path, dialogs) -> None:
    w = _window(qtbot, services)
    _ready_to_join(qtbot, w, tmp_path)
    rp = w.record_page
    _join_and_consent(qtbot, w)
    qtbot.mouseClick(rp.start_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "● RECORDING" in rp.banner.text(), timeout=T)
    dialogs["confirm"] = False
    qtbot.mouseClick(rp.stop_button, Qt.MouseButton.LeftButton)
    qtbot.wait(300)
    assert rp.active and "● RECORDING" in rp.banner.text()
    dialogs["confirm"] = True
    qtbot.mouseClick(rp.stop_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not rp.active, timeout=T)


def test_closing_window_while_recording_saves_first(qtbot, services, tmp_path) -> None:
    w = _window(qtbot, services)
    _ready_to_join(qtbot, w, tmp_path)
    _join_and_consent(qtbot, w)
    qtbot.mouseClick(w.record_page.start_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "● RECORDING" in w.record_page.banner.text(), timeout=T)
    qtbot.wait(800)
    w.close()
    qtbot.waitUntil(lambda: not w.isVisible(), timeout=T)
    state = Chronicle.open(tmp_path / "Thousands").list_sessions()[0].state
    assert state == "captured"


def test_session_name_is_required(qtbot, services, tmp_path, dialogs) -> None:
    w = _window(qtbot, services)
    _ready_to_join(qtbot, w, tmp_path)
    w.record_page.title_edit.setText("  ")
    qtbot.mouseClick(w.record_page.join_button, Qt.MouseButton.LeftButton)
    assert dialogs["notes"] and dialogs["notes"][-1][0] == "Session name needed"
    assert not w.record_page.active


def test_setup_wizard_checks_token_and_lists_servers(qtbot, services, tokens) -> None:
    tokens.token = None
    w = _window(qtbot, services)
    wizard = w.run_setup()
    page = wizard.token_page
    wizard.next()
    page.token.setText("not-a-real-token")
    qtbot.mouseClick(page.check, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "✘" in page.status.text(), timeout=T)
    assert tokens.token is None and not page.isComplete()
    page.token.setText("test-token")
    qtbot.mouseClick(page.check, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(page.isComplete, timeout=T)
    assert tokens.token == "test-token"
    assert "FakeBot" in page.status.text()
    wizard.next()
    invite = wizard.invite_page
    assert invite.link.text().startswith("https://discord.com/oauth2/authorize")
    qtbot.waitUntil(lambda: invite.servers.count() == 1, timeout=T)
    assert invite.isComplete()


def test_unfinished_session_is_offered_recovery(qtbot, services, tmp_path, dialogs) -> None:
    chronicle = Chronicle.create(tmp_path / "C", "C", services.clock)
    proc = subprocess.Popen(
        [sys.executable, str(SUPPORT / "crash_child.py"), str(chronicle.root)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    proc.stdout.readline()
    assert proc.stdout.readline().strip() == "ready"
    proc.kill()
    proc.wait(timeout=10)
    w = _window(qtbot, services)
    w.chronicle_page.open_path(chronicle.root)
    qtbot.waitUntil(lambda: any(t == "Recovery" for t, _ in dialogs["notes"]), timeout=T)
    assert chronicle.list_sessions()[0].state == "interrupted"
    note = next(text for title, text in dialogs["notes"] if title == "Recovery")
    assert "recording → interrupted" in note


def test_transcribe_from_sessions_tab(qtbot, services, tmp_path) -> None:
    from tests.transcription.test_run import _captured_session

    chronicle, s, _ = _captured_session(tmp_path)
    w = _window(qtbot, services)
    w.chronicle_page.open_path(chronicle.root)
    page = w.sessions_page
    page.model_combo.setCurrentText("small")
    assert page.transcribe_command(s.id)[-4:] == ["--model", "small", "--device", "auto"]
    page.table.selectRow(0)
    qtbot.mouseClick(page.transcribe_button, Qt.MouseButton.LeftButton)
    assert not page.progress.isHidden()  # shown (the Sessions tab itself is not on screen)
    qtbot.waitUntil(lambda: not page.busy, timeout=60_000)
    log = page.log.toPlainText()
    assert "session: 1/1" in log and "stage: transcribing" in log
    assert "progress:" not in log  # progress lines drive the bar, not the log
    assert page.progress.value() == 1000
    assert re.fullmatch(r"Transcription finished in 0:00:\d\d \(1 session\)\.", page.status.text())
    assert re.search(r"done: \d+ segment\(s\) in 0:00:\d\d", log)
    assert "— finished after 0:00:" in page.log.toPlainText()
    assert page.table.item(0, 2).text() == "transcribed"
    assert page.table.item(0, 3).text() == "yes"
    assert services.settings.load().stt_model == "small"


def test_progress_lines_drive_the_bar_across_sessions(qtbot, services) -> None:
    w = _window(qtbot, services)
    page = w.sessions_page
    page._line("session: 2/4 Night 2")
    assert page.progress.value() == 250
    page._line("progress: 50.0% | track 1/3 | 0:01:00 elapsed | ~0:01:00 left | 12.0x real time")
    assert page.progress.value() == 375  # (1 + 0.5) / 4
    assert "Session 2/4: 50%" in page.status.text() and "12.0x real time" in page.status.text()


def test_gpu_error_is_shown_to_the_operator(qtbot, services, dialogs) -> None:
    w = _window(qtbot, services)
    page = w.sessions_page
    page._line("ERROR: No usable NVIDIA GPU was found for transcription. Fix: run install")
    page._finished(3)
    assert dialogs["notes"][-1][0] == "Transcription could not run"
    assert "NVIDIA GPU" in dialogs["notes"][-1][1]


def test_cpu_device_needs_confirmation(qtbot, services, tmp_path, dialogs) -> None:
    w = _window(qtbot, services)
    w.chronicle_page.create(tmp_path / "Thousands", "Strength of Thousands")
    page = w.sessions_page
    dialogs["confirm"] = False
    page.device_combo.setCurrentIndex(page.device_combo.findData("cpu"))
    assert page.device == "auto"  # declined: back to the GPU
    dialogs["confirm"] = True
    page.device_combo.setCurrentIndex(page.device_combo.findData("cpu"))
    assert page.device == "cpu"
    assert services.settings.load().stt_device == "cpu"
    assert page.transcribe_command("x")[-2:] == ["--device", "cpu"]


def test_new_chronicle_asks_only_for_a_name_and_creates_its_folder(
    qtbot, services, tmp_path, dialogs
) -> None:
    w = _window(qtbot, services)
    library = tmp_path / "library"
    assert str(library) in w.chronicle_page.root_label.text()
    dialogs["text"] = "Strength of Thousands"
    first = w.chronicle_page.new_chronicle()
    assert "Strength of Thousands" in dialogs["prompts"][-1]  # the example shown
    assert first is not None and first.root == library / "Strength of Thousands"
    assert Chronicle.open(first.root).name == "Strength of Thousands"
    second = w.chronicle_page.new_chronicle()  # same name again: never reuse a folder
    assert second is not None and second.root == library / "Strength of Thousands (2)"


def test_changing_the_library_folder(qtbot, services, tmp_path, dialogs) -> None:
    w = _window(qtbot, services)
    dialogs["folder"] = str(tmp_path / "elsewhere")
    w.chronicle_page.change_root()
    assert services.settings.load().chronicles_root == str(tmp_path / "elsewhere")
    dialogs["text"] = "Abomination: Vaults?"  # characters Windows forbids are dropped
    c = w.chronicle_page.new_chronicle()
    assert c is not None and c.root == tmp_path / "elsewhere" / "Abomination Vaults"


def test_session_name_defaults_to_todays_date(qtbot, services, tmp_path) -> None:
    from historia.gui.record_page import default_session_title

    w = _window(qtbot, services)
    w.chronicle_page.create(tmp_path / "Thousands", "Strength of Thousands")
    rp = w.record_page
    assert rp.title_edit.text() == default_session_title()
    rp.title_edit.setText("The Magaambya entrance exam")
    rp.prefill_title()  # a name the operator typed is kept
    assert rp.title_edit.text() == "The Magaambya entrance exam"
    qtbot.waitUntil(lambda: rp.channel_combo.currentData() == "c1", timeout=T)
    _join_and_consent(qtbot, w)
    qtbot.mouseClick(rp.start_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "● RECORDING" in rp.banner.text(), timeout=T)
    qtbot.mouseClick(rp.stop_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: "CAPTURED" in rp.banner.text(), timeout=T)
    assert rp.title_edit.text() == default_session_title()  # fresh default for the next one
    titles = [s.title for s in Chronicle.open(tmp_path / "Thousands").list_sessions()]
    assert titles == ["The Magaambya entrance exam"]
