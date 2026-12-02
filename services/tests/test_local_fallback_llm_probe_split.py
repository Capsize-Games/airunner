"""Pin the LocalFallbackLLMProbeMixin split (issue #2483).

The loaded-model probe family moved from ``local_fallback`` to
``local_fallback_llm_probe``. These tests lock the contract the
split must preserve: class identity, the import surface, MRO
wiring, and the moved methods' observable behavior. CPU-only;
every dependency is stubbed.
"""

from types import SimpleNamespace

from airunner_services.runtimes import local_fallback as fallback_module
from airunner_services.runtimes.local_fallback import (
    LocalFallbackLLMClient,
    LocalFallbackLLMProbeMixin,
)
from airunner_services.runtimes.local_fallback_llm_probe import (
    LocalFallbackLLMProbeMixin as MixinFromNewModule,
)


def test_mixin_identity_and_reexport() -> None:
    """One class object, reachable from both the old and new module."""
    assert LocalFallbackLLMProbeMixin is MixinFromNewModule
    assert fallback_module.LocalFallbackLLMProbeMixin is MixinFromNewModule


def test_client_mro_still_includes_mixin() -> None:
    """LocalFallbackLLMClient composition is unchanged by the move."""
    assert LocalFallbackLLMProbeMixin in LocalFallbackLLMClient.__mro__
    assert LocalFallbackLLMClient.__mro__.index(
        LocalFallbackLLMProbeMixin
    ) == 1


def _probe_client(signal_source=None):
    """Bare client instance with a stubbed signal source."""
    client = LocalFallbackLLMClient.__new__(LocalFallbackLLMClient)
    client._signal_source = signal_source
    client._loaded_model = {}
    client._loaded_model_provider = None
    return client


def test_reachable_path_none_without_manager() -> None:
    """No reachable manager means no evidence (None), not unloaded."""
    assert _probe_client(None)._reachable_worker_model_path() is None


def test_reachable_path_empty_when_no_model() -> None:
    """An explicit None path proves no model is loaded."""
    manager = SimpleNamespace(_current_model_path=None)
    worker = SimpleNamespace(_model_manager=manager)
    source = SimpleNamespace(
        _worker_manager=SimpleNamespace(_llm_generate_worker=worker)
    )
    assert _probe_client(source)._reachable_worker_model_path() == ""


def test_reachable_path_strips_surrounding_whitespace() -> None:
    """A stored path is returned stripped."""
    manager = SimpleNamespace(_current_model_path="  /m.gguf\n")
    worker = SimpleNamespace(_model_manager=manager)
    source = SimpleNamespace(
        _worker_manager=SimpleNamespace(_llm_generate_worker=worker)
    )
    assert _probe_client(source)._reachable_worker_model_path() == (
        "/m.gguf"
    )


def test_snapshot_matches_loaded_path() -> None:
    """The snapshot check names the stored path."""
    client = _probe_client(None)
    client._loaded_model = {"model_path": "/m.gguf"}
    assert client._snapshot_matches("/m.gguf") is True
    assert client._snapshot_matches("/other.gguf") is False


def test_revalidate_no_snapshot_is_noop() -> None:
    """Nothing stored means nothing to revalidate."""
    client = _probe_client(None)
    client._loaded_model = {}
    client._revalidate_loaded_model()
    assert client._loaded_model == {}
