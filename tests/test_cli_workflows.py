"""Exercise CLI commands with real storage and a synthetic offline document."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from forensics import api
from forensics.cli import app
from forensics.queue import reset_queue
from forensics.storage import get_storage


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Iterator[CliRunner]:
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setattr(api, "_storage", None)
    reset_queue()
    try:
        yield CliRunner()
    finally:
        reset_queue()


def test_run_saves_a_trace_and_diagnosis_for_analytics(runner: CliRunner, tmp_path: Path) -> None:
    document = tmp_path / "invoice_cli.txt"
    document.write_text("Invoice 100\nAmount due: $125.00", encoding="utf-8")
    result = runner.invoke(app, ["run", str(document)])
    assert result.exit_code == 0, result.output
    assert "Pipeline completed: invoice_cli" in result.stdout
    storage = get_storage()
    (trace,) = storage.list_traces()
    assert trace.document_id == "invoice_cli"
    assert storage.get_diagnosis_for_trace(trace.trace_id) is not None
    analytics = runner.invoke(app, ["analytics"])
    assert analytics.exit_code == 0, analytics.output
    assert "Total Traces: 1" in analytics.stdout


def test_run_missing_file_exits_without_saving_trace(runner: CliRunner, tmp_path: Path) -> None:
    result = runner.invoke(app, ["run", str(tmp_path / "missing.txt")])
    assert result.exit_code == 1
    assert "Document not found" in result.stderr
    assert get_storage().list_traces() == []


def test_validate_dataset_reports_missing_labels_and_documents(
    runner: CliRunner, tmp_path: Path
) -> None:
    args = ["validate-dataset", "--dir", str(tmp_path)]
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "labels.json not found" in result.stderr

    (tmp_path / "labels.json").write_text(
        json.dumps({"documents": [{"doc_id": "missing_invoice", "doc_type": "invoice"}]}),
        encoding="utf-8",
    )
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "Missing document file:" in result.stdout
    assert "missing_invoice.txt" in result.stdout


def test_dry_run_demo_saves_all_traces_without_provider_pacing(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unexpected_sleep(delay: float) -> None:
        pytest.fail(f"Dry-run batch slept for {delay}s")

    monkeypatch.setattr(asyncio, "sleep", unexpected_sleep)
    result = runner.invoke(app, ["demo"])
    assert result.exit_code == 0, result.output
    assert "Traces saved: 15" in result.stdout
    assert "root-cause step accuracy: 5/5, category accuracy: 5/5" in result.stdout
    assert len(get_storage().list_traces()) == 15


def test_queue_enqueue_and_status_use_configured_retry_count(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QUEUE_MAX_ATTEMPTS", "5")
    document = tmp_path / "invoice_cli.txt"
    document.write_text("Invoice 100", encoding="utf-8")
    enqueue = runner.invoke(app, ["queue", "enqueue", "--file", str(document), "--priority", "4"])
    assert enqueue.exit_code == 0, enqueue.output
    job_id = enqueue.stdout.strip()
    status = runner.invoke(app, ["queue", "status", "--job-id", job_id])
    assert status.exit_code == 0, status.output
    assert "Status: pending" in status.stdout
    assert "Priority: 4  Attempts: 0/5" in status.stdout


@pytest.mark.parametrize(
    ("options", "exit_code", "message"),
    [
        (["--expected", "unknown"], 1, "Unknown --expected"),
        (["--priority", str(2**31)], 2, "Invalid value"),
    ],
)
def test_queue_enqueue_rejects_invalid_options(
    runner: CliRunner, tmp_path: Path, options: list[str], exit_code: int, message: str
) -> None:
    document = tmp_path / "invoice_cli.txt"
    document.write_text("Invoice 100", encoding="utf-8")
    result = runner.invoke(app, ["queue", "enqueue", "--file", str(document), *options])
    assert result.exit_code == exit_code
    assert message in result.stderr
