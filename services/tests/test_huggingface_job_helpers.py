"""Unit tests for the HuggingFace file-job extraction helpers.

The progress-reporter factory and completion helper were extracted to
keep _run_huggingface_file_job within the long-function threshold. The
tests pin the throttle behavior and the completion payload.
"""

from unittest.mock import AsyncMock, MagicMock

from airunner_services.downloads.job_service import DownloadJobService


def _make_service():
    service = DownloadJobService.__new__(DownloadJobService)
    service._tracker = MagicMock()
    service._tracker.update_progress = AsyncMock()
    service._record_file_progress = MagicMock()
    service._complete_job = MagicMock()
    service._update_job = MagicMock()
    service._fail_job = AsyncMock()
    return service


def test_progress_reporter_reports_first_call():
    service = _make_service()
    progress = service._make_huggingface_progress_reporter("j1", "f.bin")
    progress(50, 100)
    service._record_file_progress.assert_called_once_with("j1", "f.bin", 50, 100)


def test_progress_reporter_throttles_small_increments():
    service = _make_service()
    progress = service._make_huggingface_progress_reporter("j1", "f.bin")
    progress(50, 100)  # 50%
    progress(55, 100)  # 55% — within 1.0 of last reported? no: 55-50=5 → reports
    assert service._record_file_progress.call_count == 2
    progress(56, 100)  # 56-55=1 → not < 1.0 → reports
    assert service._record_file_progress.call_count == 3
    progress(565, 1000)  # 56.5 - 56 = 0.5 < 1.0 and < 100 → throttled
    assert service._record_file_progress.call_count == 3


def test_progress_reporter_throttles_repeated_capped_value():
    service = _make_service()
    progress = service._make_huggingface_progress_reporter("j1", "f.bin")
    progress(100, 100)  # coerced to 99.0 cap → reports
    progress(100, 100)  # 99.0 - 99.0 = 0 < 1.0 → throttled
    assert service._record_file_progress.call_count == 1


def test_progress_reporter_updates_tracker():
    service = _make_service()
    progress = service._make_huggingface_progress_reporter("j1", "f.bin")
    progress(25, 100)
    service._tracker.update_progress.assert_called_once()


def test_complete_job_payload():
    service = _make_service()
    service._complete_huggingface_job("j1", "org/repo", "f.bin", "/tmp/f.bin")
    service._complete_job.assert_called_once_with(
        "j1",
        {
            "provider": "huggingface",
            "repo_id": "org/repo",
            "filename": "f.bin",
            "paths": ["/tmp/f.bin"],
        },
    )


def test_signal_handler_folds_completion():
    from airunner_services.downloads.job_service import WorkerSignalCode

    service = _make_service()
    handler, outcome = service._make_huggingface_signal_handler("j1")
    handler(
        WorkerSignalCode.HUGGINGFACE_DOWNLOAD_COMPLETE,
        {"model_path": "/m"},
    )
    assert outcome["completion"] == {"model_path": "/m"}
    assert outcome["failure"] is None


def test_signal_handler_folds_failure():
    from airunner_services.downloads.job_service import WorkerSignalCode

    service = _make_service()
    handler, outcome = service._make_huggingface_signal_handler("j1")
    handler(WorkerSignalCode.HUGGINGFACE_DOWNLOAD_FAILED, {"error": "boom"})
    assert outcome["failure"] == "boom"


def test_signal_handler_progress_updates_job():
    from airunner_services.downloads.job_service import WorkerSignalCode

    service = _make_service()
    handler, _ = service._make_huggingface_signal_handler("j1")
    handler(WorkerSignalCode.UPDATE_DOWNLOAD_PROGRESS, {"progress": 0.5})
    service._update_job.assert_called()


def test_complete_result_without_completion_fails():
    service = _make_service()
    request = MagicMock()
    request.output_dir = "/out"
    request.repo_id = "r"
    request.model_type = "m"
    service._complete_huggingface_result("j", request, None)
    service._fail_job.assert_called_once()
