"""Offline diagnostics against disposable owner data."""

import pytest
from test_home_usage import model

from assistant import home_usage, maintenance
from assistant.home_reader import home_catalog
from assistant.local_settings import Options
from assistant.store import Store


def test_doctor_checks_jobs_for_the_current_settings(tmp_path, monkeypatch, capsys):
    db = tmp_path / "assistant.sqlite3"
    home_catalog(Store(db), 42, first_owner=True)
    options = Options(step="ready", app="a" * 32, model=model())
    monkeypatch.setattr(
        home_usage, "status", lambda _: {"status": "ready", "review_status": "ready"}
    )
    home_usage.pulse(tmp_path / "review.live", "b" * 32)
    maintenance.diagnostic(db, options=options)
    report = capsys.readouterr().out
    assert "jobs" in report and "Фоновый разбор — готов" not in report
    assert options.model.url not in report and options.model.secret not in report
    for name in ("review.live", "scheduler.live"):
        home_usage.pulse(tmp_path / name, options.revision)
    maintenance.diagnostic(db, options=options)
    report = capsys.readouterr().out
    assert "Фоновый разбор — готов" in report and "jobs" not in report


def test_doctor_handles_empty_wizard(tmp_path, capsys):
    maintenance.diagnostic(tmp_path / "empty", options=Options())
    report = capsys.readouterr().out
    assert "Архив ещё не создан" in report and "jobs" not in report


def test_empty_backup_distinguishes_unfinished_wizard_from_bad_key(monkeypatch):
    monkeypatch.setattr(maintenance, "preflight", lambda: False)
    with pytest.raises(SystemExit, match="ещё не создан"):
        maintenance.run("backup")
    maintenance.run("before-update")


def test_stopped_services_override_recent_pulses(tmp_path, monkeypatch, capsys):
    db = tmp_path / "assistant.sqlite3"
    catalog = home_catalog(Store(db), 42, first_owner=True)
    options = Options(step="ready", app="a" * 32, model=model())
    with catalog.store._db(True) as conn:
        conn.execute("UPDATE account_state SET status='loading'")
    monkeypatch.setattr(
        home_usage, "status", lambda _: {"status": "ready", "review_status": "ready"}
    )
    for name in ("review.live", "scheduler.live"):
        home_usage.pulse(tmp_path / name, options.revision)
    monkeypatch.setenv("SOVA_HEALTHY_SERVICES", "")
    maintenance.diagnostic(db, options=options)
    report = capsys.readouterr().out
    assert "проверьте службу jobs" in report
    assert "проверьте службу writer" in report
    assert "службу reader" in report
