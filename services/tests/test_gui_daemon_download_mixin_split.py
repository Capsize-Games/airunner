"""Pin the GuiDaemonDownloadMixin split (issue #2483).

The download-job mixin moved from ``gui_daemon_client`` to
``gui_daemon_download_mixin``. These tests lock the contract the split must
preserve: class identity, the import surface, MRO wiring, and the moved
methods' observable behavior.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

import airunner_services.daemon_client.gui_daemon_client as client_module
from airunner_services.daemon_client.gui_daemon_client import (
    GuiDaemonClient,
    GuiDaemonDownloadMixin,
)
from airunner_services.daemon_client.gui_daemon_download_mixin import (
    GuiDaemonDownloadMixin as MixinFromNewModule,
)


def test_mixin_identity_and_reexport() -> None:
    """One class object, reachable from both the old and new module."""
    assert GuiDaemonDownloadMixin is MixinFromNewModule
    assert client_module.GuiDaemonDownloadMixin is MixinFromNewModule


def test_client_mro_still_includes_mixin() -> None:
    """GuiDaemonClient composition is unchanged by the move."""
    assert GuiDaemonDownloadMixin in GuiDaemonClient.__mro__
    assert GuiDaemonClient.__mro__.index(GuiDaemonDownloadMixin) == 3


@pytest.fixture
def download_client() -> GuiDaemonClient:
    """Bare client instance with a stubbed transport for download calls."""
    client = GuiDaemonClient.__new__(GuiDaemonClient)
    response = Mock()
    response.json.return_value = {"job_id": "job-1"}
    client.forwarded = Mock(return_value=response)
    client._request = client.forwarded
    client.logger = Mock()
    client._time_fn = Mock(return_value=0.0)
    client._sleep = Mock()
    client._poll_interval_seconds = 0.25
    return client


def test_moved_methods_forward_routes(download_client) -> None:
    """Moved download methods still issue the same daemon requests."""
    download_client.start_huggingface_download("org/model")
    args, kwargs = download_client.forwarded.call_args
    assert args[0] == "POST"
    assert args[1] == "/api/v1/downloads/huggingface"
    assert kwargs["json_payload"]["repo_id"] == "org/model"

    download_client.forwarded.reset_mock()
    download_client.start_url_download(
        "https://example.invalid/f.bin", output_dir="/tmp/dl"
    )
    args, kwargs = download_client.forwarded.call_args
    assert args[0] == "POST"
    assert args[1] == "/api/v1/downloads/url"
    assert kwargs["json_payload"]["url"] == "https://example.invalid/f.bin"

    download_client.forwarded.reset_mock()
    assert download_client.download_job_status("job-1") == {"job_id": "job-1"}
    args, _ = download_client.forwarded.call_args
    assert args[0] == "GET"
    assert args[1] == "/api/v1/downloads/status/job-1"

    download_client.forwarded.reset_mock()
    assert download_client.cancel_download_job("job-1") == {"job_id": "job-1"}
    args, _ = download_client.forwarded.call_args
    assert args[0] == "DELETE"
    assert args[1] == "/api/v1/downloads/cancel/job-1"


def test_wait_download_job_returns_completed(download_client) -> None:
    """A completed poll result is returned with progress reported."""
    seen: list[dict] = []
    download_client.download_job_status = Mock(
        return_value={"status": "completed", "progress": 1.0}
    )
    result = download_client.wait_download_job(
        "job-1", progress_callback=seen.append
    )
    assert result["status"] == "completed"
    assert seen == [{"status": "completed", "progress": 1.0}]


def test_wait_download_job_failed_raises(download_client) -> None:
    """A failed poll result raises with the daemon error text."""
    download_client.download_job_status = Mock(
        return_value={"status": "failed", "error": "checksum mismatch"}
    )
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        download_client.wait_download_job("job-1")


def test_wait_download_job_cancelled_raises(download_client) -> None:
    """A cancelled poll result raises instead of returning."""
    download_client.download_job_status = Mock(
        return_value={"status": "cancelled"}
    )
    with pytest.raises(RuntimeError, match="cancelled"):
        download_client.wait_download_job("job-1")


def test_wait_download_job_timeout_cancels_and_raises(
    download_client,
) -> None:
    """An expired deadline best-effort cancels the job, then raises."""
    download_client._time_fn = Mock(side_effect=[0.0, 999.0])
    download_client.download_job_status = Mock(
        return_value={"status": "running", "progress": 0.5}
    )
    cancelled: list[str] = []
    download_client.cancel_download_job = Mock(
        side_effect=lambda job_id, **_: cancelled.append(job_id)
    )
    with pytest.raises(RuntimeError, match="Timed out waiting"):
        download_client.wait_download_job("job-1", timeout_seconds=10.0)
    assert cancelled == ["job-1"]
