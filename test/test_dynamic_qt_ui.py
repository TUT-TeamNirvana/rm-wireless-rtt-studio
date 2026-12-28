from dataclasses import replace
from pathlib import Path

import pytest

from rm_rtt_workbench.app.qt_main import WorkbenchWindow
from rm_rtt_workbench.core.config import load_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def window(qtbot, tmp_path):
    preset = load_config(ROOT / "config/default_workbench.toml", transport="sim")
    ui = WorkbenchWindow(replace(preset, storage={"db_path": tmp_path / "qt.sqlite3"}))
    qtbot.addWidget(ui)
    ui.show()
    try:
        qtbot.waitUntil(lambda: ui.ready and ui.point.mcu_ms >= 40, timeout=30000)
        yield ui
    finally:
        ui.close()


def test_cards_raw_plot_boot_filters_and_reconnect(window, qtbot):
    monitor, timeline = window.monitor, window.timeline
    assert len(monitor.cards) == 8 and monitor.matrix.count() == 3
    assert "200/200" in monitor.referee.text() and "55.0 J" in monitor.referee.text()
    card = monitor.cards[5]
    assert card.title() == "Pitch" and "在线" in card.status.text()
    card.trace.setChecked(True)
    for index, field in [(2, "tau_desired_nm"), (3, "tau_actual_nm")]:
        monitor.channel.setCurrentIndex(index)
        monitor.draw()
        times, values = monitor.curves[5].getData()
        assert list(zip(times, values)) == [(t, d[field]) for t, d in monitor.history[5]]
        assert float(card.readings[field].text()) == pytest.approx(values[-1], abs=.000051)
    window.tabs.setCurrentWidget(timeline)
    timeline.search.setText("供电")
    qtbot.waitUntil(lambda: timeline.table.rowCount() == 1)
    timeline.table.selectRow(0)
    qtbot.waitUntil(lambda: "Pitch" in timeline.details.toPlainText())
    assert "裁判系统" in timeline.details.toPlainText() and monitor.marker.value() == 0
    timeline.level.setCurrentText("ERROR")
    qtbot.waitUntil(lambda: timeline.table.rowCount() == 0)
    session = window.session_uid
    window.profile.setCurrentIndex(1)
    qtbot.waitUntil(lambda: window.ready and len(monitor.cards) == 2, timeout=10000)
    assert window.session_uid != session and monitor.matrix.count() == 1
    assert monitor.referee.text() == "本车未注册裁判系统"
    qtbot.waitUntil(lambda: list(monitor.curves) == [0] and bool(monitor.history.get(0)))
    assert set(monitor.history) <= {0, 1} and not monitor.marker.isVisible()
    assert monitor.cards[0].title() == "Joint 1"
    assert len(window.reader.list_boot_sessions()) == 2


def test_compact_monitor_local_controls_and_settings(window, qtbot):
    window.resize(1024, 720)
    m = window.monitor
    qtbot.waitUntil(lambda: list(m.curves) == [5] and m.motor_area.verticalScrollBar().maximum() == 0)
    assert m.motor_area.horizontalScrollBar().maximum() == 0
    assert m.sub_panel.isHidden() and m.connection.isVisible()
    sent = []
    m.subscription_changed.connect(lambda streams, motors: sent.append((streams, motors)))
    m.cards[4].trace.click()
    qtbot.waitUntil(lambda: set(m.curves) == {4, 5})
    height = m.plot.height()
    m.focus_plot.click()
    qtbot.waitUntil(lambda: m.plot.height() > height)
    assert m.motor_area.isHidden()
    m.pause.click()
    assert m.frozen is not None and m.pause.text() == "恢复实时"
    m.pause.click()
    m.focus_plot.click()
    assert m.frozen is None and m.motor_area.isVisible()
    m.settings.click()
    assert m.sub_panel.isVisible() and m.cards[4].subscribe.isVisible()
    m.settings.click()
    assert not sent and m.sub_panel.isHidden()
    m.settings.click()
    m.cards[4].subscribe.click()
    assert len(sent) == 1 and not sent[0][1] & (1 << 4)
    assert m.cards[4].status.text() == "已停传"
    m.focus_plot.click()
    m.pause.click()
    window.profile.setCurrentIndex(1)
    qtbot.waitUntil(lambda: window.ready and len(m.cards) == 2)
    assert m.motor_area.isVisible() and m.sub_panel.isHidden()
    assert not m.pause.isChecked() and m.frozen is None
    assert m.motor_options.count() == 2


def test_manual_record_then_replay_without_stopping_live_capture(window, qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QFileDialog
    window.note.setText("模拟俯仰")
    window.record.click()
    rid = window.recording_id
    assert rid and window.note.isReadOnly() and not window.profile.isEnabled()
    qtbot.waitUntil(lambda: len(window.reader.query_telemetry(recording_id=rid, motor_id=5)) >= 4)
    window.record.click()
    assert window.recording_id is None and window.profile.isEnabled()
    last = window.reader.get_recording(rid)["last_seq"]
    r = window.replay
    window.tabs.setCurrentWidget(r)
    assert r.rid == rid and r.source.currentText() == "Pitch"
    assert not window.profile.isEnabled() and not window.record.isEnabled()
    assert r.points and r.slider.maximum() > 0
    r.play.click()
    qtbot.waitUntil(lambda: r.slider.value() > 0)
    qtbot.waitUntil(lambda: window.point.seq > last)
    assert window.reader.get_recording(rid)["last_seq"] == last
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("备注改名", True))
    r.rename.click()
    assert "备注改名" in r.archive.currentText()
    path = tmp_path / "gui.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), "CSV"))
    r.export.click()
    assert "MOTOR_BATCH" in path.read_text(encoding="utf-8-sig")
    window.tabs.setCurrentWidget(window.timeline)
    qtbot.waitUntil(lambda: window.timeline.table.rowCount() > 0)
    window.timeline.table.selectRow(0)
    window.timeline.review.click()
    assert window.tabs.currentWidget() == r and r.rid is None
    assert r.faults.currentData() == 0 and r.window[0] == 0
    assert not hasattr(window, "pending")


def test_pid_snapshot_per_recording_and_readonly_replay(window, qtbot):
    from rm_rtt_workbench.core.protocol import Msg
    panel = window.timeline.snapshot
    qtbot.waitUntil(lambda: "连接快照" in panel.summary.text())
    assert "Demo_Kp  25" in panel.values.toPlainText()
    assert panel.values.isReadOnly()
    window.tabs.setCurrentWidget(window.timeline)
    panel.expand.click()
    assert panel.values.isVisible()
    recordings = []
    for value in (32.5, 11.25):
        # The controller changes its own gain between runs, never via a downlink write.
        window.transport._params["Demo_Kp"] = value
        window.record.click()
        rid = window.recording_id
        recordings.append(rid)
        qtbot.waitUntil(lambda: "录制开始" in panel.summary.text())
        assert f"Demo_Kp  {value}" in panel.values.toPlainText()
        window.record.click()
        history = window.reader.get_parameter_history(recording_id=rid)
        assert len(history) == 1 and history[0]["source"] == Msg.RECORDING_SNAPSHOT.name
        rec = window.reader.get_recording(rid)
        assert rec["recording_snapshot"]["params"]["1"] == value
        assert rec["initial_parameters"]["params"]["1"] != value
    window.tabs.setCurrentWidget(window.replay)
    r = window.replay
    r.reload(recordings[0])
    assert r.snapshot.values.isReadOnly()
    assert "Demo_Kp  32.5" in r.snapshot.values.toPlainText()
    assert "录制开始" in r.snapshot.summary.text()
    r.reload(session_uid=window.session_uid)
    assert "Demo_Kp  11.25" in r.snapshot.values.toPlainText()


def test_legacy_board_recording_keeps_previous_snapshot_separate(window, qtbot, monkeypatch):
    panel = window.timeline.snapshot
    qtbot.waitUntil(lambda: "连接快照" in panel.summary.text())
    # A legacy board ignores the new read request.
    original = window.transport._command
    from rm_rtt_workbench.core.protocol import Msg
    monkeypatch.setattr(window.transport, "_command",
                        lambda f: None if f.msg_type == Msg.GET_PARAMS else original(f))
    window.record.click()
    rid = window.recording_id
    window.snapshot_deadline = 0
    window._refresh()
    assert "尚未收到" in panel.summary.text()
    qtbot.waitUntil(lambda: bool(window.reader.query_telemetry(recording_id=rid)))
    window.record.click()
    assert window.reader.get_recording(rid)["recording_snapshot"] is None
    window.tabs.setCurrentWidget(window.replay)
    assert "录制前参考" in window.replay.snapshot.summary.text()
