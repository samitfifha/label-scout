from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from label_scout.cli import EXIT_CONFIG_ERROR, EXIT_OK, main

PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def test_help_exits_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "stats" in capsys.readouterr().out


def test_config_error_returns_exit_code_1(tmp_path: Path) -> None:
    assert main(["--config", str(tmp_path / "missing.yaml"), "stats"]) == EXIT_CONFIG_ERROR


def test_stats_on_empty_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG, config)
    assert main(["--config", str(config), "stats"]) == EXIT_OK
    output = capsys.readouterr().out
    assert "bandcamp_fans" in output
    assert (tmp_path / "data" / "label_scout.sqlite").is_file()


def test_score_on_empty_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG, config)
    assert main(["--config", str(config), "score"]) == EXIT_OK
    assert "0 labels ranked" in capsys.readouterr().out
    assert (tmp_path / "data" / "labels_ranked.csv").is_file()


def test_bookings_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG, config)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "events.csv").write_text(
        "date,city,country,venue,promoter,lineup\n"
        "2026-05-30,Bucharest,Romania,Club Guesthouse,Sunwaves,Raresh; Rhadoo\n",
        encoding="utf-8",
    )
    (tmp_path / "data" / "reference_artists.csv").write_text(
        "name,status\nRaresh,reference\n", encoding="utf-8"
    )
    assert main(["--config", str(config), "bookings"]) == EXIT_OK
    output = capsys.readouterr().out
    assert "1 events, 1 reference artists" in output and "Sunwaves" in output
    assert (tmp_path / "data" / "bookings_ranked.csv").is_file()


def test_bookings_command_reports_bad_files(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG, config)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "events.csv").write_text("date,lineup\nnot a date,X\n", encoding="utf-8")
    assert main(["--config", str(config), "bookings"]) == EXIT_CONFIG_ERROR


def test_digest_command(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG, config)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "tracking.csv").write_text(
        "key,label,status,sent_date\nwelter,Welter Records,sent,2020-01-01\n", encoding="utf-8"
    )
    assert main(["--config", str(config), "score"]) == EXIT_OK  # also records a snapshot
    output = tmp_path / "digest.md"
    assert main(["--config", str(config), "digest", "--output", str(output)]) == EXIT_OK
    text = output.read_text(encoding="utf-8")
    assert "## To follow up" in text and "**Welter Records**" in text
    assert "First update recorded" in text
    assert "Open the dashboard: http://localhost:8501" in text


def test_trello_is_skipped_without_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    config = tmp_path / "config.yaml"
    shutil.copy(PROJECT_CONFIG, config)
    monkeypatch.delenv("TRELLO_KEY", raising=False)
    caplog.set_level("INFO")
    assert main(["--config", str(config), "trello"]) == EXIT_OK
    assert "Trello sync skipped" in caplog.text
