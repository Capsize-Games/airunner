"""
Daemon mode entry point for AI Runner.

Runs AI Runner as a background service without GUI, providing:
- HTTP API server
- Model persistence and management
- Graceful shutdown handling
- Health monitoring
"""

import argparse
import importlib.util
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from airunner_common.startup_env import (
    configure_early_torch_allocator_environment,
)


def _configure_daemon_environment() -> None:
    """Set headless-safe environment defaults before imports."""
    os.environ.setdefault("AIRUNNER_HEADLESS", "1")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault(
        "QT_LOGGING_RULES",
        "*.debug=false;qt.qpa.*=false",
    )
    # nltk >= 3.10 installs an import-security finder that blocks any
    # nltk-initiated import resolving under the process CWD. When the venv
    # lives inside the project root (site-packages is under the CWD) this is
    # a false positive that aborts daemon startup. Use nltk's official
    # escape hatch; the finder is only installed when this is unset.
    os.environ.setdefault("NLTK_DISABLE_IMPORT_SECURITY", "1")
    configure_early_torch_allocator_environment()


_configure_daemon_environment()

from logging.handlers import RotatingFileHandler

from airunner_common.settings import AIRUNNER_BASE_PATH, AIRUNNER_LOG_LEVEL

# The installer and runtime share an application-owned resource location.
os.environ.setdefault("NLTK_DATA", str(Path(AIRUNNER_BASE_PATH) / "nltk_data"))

from airunner_services.runtimes.daemon_config import DaemonConfig
from airunner_services.api.server import APIServer
from airunner_services.utils.application import get_logger

if TYPE_CHECKING:  # pragma: no cover - typing only
    from airunner_services.app import ServiceApp

logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

# These are the optional ML runtime's direct modules. Other import failures
# must propagate as packaging defects rather than being reported as missing ML.
OPTIONAL_ML_MODULES = frozenset({"torch", "torchvision", "torchaudio"})


def ml_runtime_available() -> bool:
    """Return True when the optional torch runtime is importable.

    Presence is checked with find_spec so the probe never imports
    torch (or touches the GPU) on machines without it.
    """
    try:
        return importlib.util.find_spec("torch") is not None
    except ImportError:
        return False


def __getattr__(name: str):
    """Keep historical daemon.App and daemon.ServiceApp imports available."""
    if name in ("App", "ServiceApp"):
        from airunner_services.app import ServiceApp as _ServiceApp

        return _ServiceApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class AIRunnerDaemon:
    """AI Runner daemon process."""

    def __init__(self, config: DaemonConfig):
        """
        Initialize daemon.

        Args:
            config: Daemon configuration
        """
        self.config = config
        self.app = None
        self.api_server = None
        self.shutdown_requested = False
        self._shutting_down = False
        self._signal_received = None
        self._reload_requested = False
        self._lock_file = None
        self._setup_logging()
        self.lifecycle_service = None

    def _lock_file_path(self) -> Path:
        """Return the daemon lockfile under the runtime layout dir.

        The filename carries the configured API port so two daemons
        with different configs cannot take different locks and then
        collide on the same port (issue #2422).
        """
        from airunner_services.config.runtime_layout import (
            build_runtime_directory_layout,
        )

        port = self.config.config.get("server", {}).get("port", 8188)
        name = f"daemon-{port}.lock"
        configured = self.config.config.get("runtime", {}).get("root")
        if configured:
            return Path(configured) / name
        return build_runtime_directory_layout().runtime_root / name

    def _acquire_lock(self) -> bool:
        """Return True when this process holds the daemon lockfile.

        Takes an exclusive non-blocking ``flock`` on a lockfile under
        the runtime layout dir and holds it for the process lifetime
        via ``self._lock_file``.  The kernel releases the lock when
        the process dies, so no stale-lock cleanup is needed.  A TCP
        probe cannot do this: another program may answer the port, or
        the port may be free while a second daemon is still starting.
        """
        try:
            import fcntl
        except ImportError:  # pragma: no cover - non-POSIX fallback
            fcntl = None  # type: ignore[assignment]

        path = self._lock_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is not None:
            # Open without O_TRUNC: truncating before the
            # non-blocking flock would destroy the holder's PID
            # text even when the lock is already held (#2422).
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            handle = os.fdopen(fd, "w")
            try:
                fcntl.flock(
                    handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except OSError:
                handle.close()
                return False
        else:  # pragma: no cover - non-POSIX fallback
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except OSError:
                return False
            handle = os.fdopen(fd, "w")
        self._lock_file = handle
        try:
            # Truncate only after the lock is held, so a failed
            # acquisition never wipes the holder's PID text (#2422).
            handle.seek(0)
            handle.truncate(0)
            handle.write(str(os.getpid()))
            handle.flush()
        except OSError:
            pass
        return True

    def _release_lock(self) -> None:
        """Release the daemon lockfile held for the process lifetime."""
        handle, self._lock_file = self._lock_file, None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _setup_logging(self):
        """Configure logging for daemon mode."""
        log_config = self.config.config.get("logging", {})
        log_file = Path(
            log_config.get("file", "~/.airunner/logs/daemon.log")
        ).expanduser()
        log_level = getattr(logging, log_config.get("level", "INFO"))
        log_to_file = (
            os.environ.get("AIRUNNER_SAVE_LOG_TO_FILE", "0") == "1"
            or bool(log_config.get("to_file", False))
        )

        root_logger = logging.getLogger()
        root_logger.handlers.clear()
        root_logger.setLevel(log_level)

        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

        if log_to_file:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                log_file,
                maxBytes=log_config.get("max_bytes", 50 * 1024 * 1024),
                backupCount=log_config.get("backup_count", 5),
            )
            handler.setFormatter(formatter)
            root_logger.addHandler(handler)

        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

        if log_to_file:
            logger.info("Daemon logging initialized with file output")
        else:
            logger.info("Daemon logging initialized without file output")

    def _setup_signal_handlers(self):
        """Set up signal handlers for graceful shutdown."""
        signal.signal(signal.SIGTERM, self._handle_shutdown_signal)
        signal.signal(signal.SIGINT, self._handle_shutdown_signal)

        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, self._handle_reload_signal)

    def _maybe_setup_signal_handlers(self) -> None:
        """Install signal handlers when running on the main thread.

        Constructing the daemon must stay side-effect free so import
        or construction on another thread never raises ValueError
        from signal.signal (issue #2420); start() performs the setup
        where it is legal, skipping with a warning otherwise.
        """
        if threading.current_thread() is not threading.main_thread():
            logger.warning(
                "Skipping signal handler setup: "
                "start() is not running on the main thread"
            )
            return
        self._setup_signal_handlers()

    def _handle_shutdown_signal(self, signum, frame):
        """Record a shutdown request from SIGTERM/SIGINT.

        Flag-only: blocking teardown (server stop, thread joins,
        app cleanup, exit) runs in _run_loop, where such calls are
        legal, instead of inside the async-signal handler (#2418).
        """
        del frame
        logger.info(
            f"Received signal {signum}, scheduling graceful shutdown..."
        )
        self._signal_received = signum
        self.shutdown_requested = True

    def _handle_reload_signal(self, signum, frame):
        """Schedule a configuration reload from SIGHUP.

        Flag-only: the running API and heartbeat threads keep
        reading the current object while the handler just records
        the request; _run_loop swaps the config atomically (#2421).
        """
        del signum, frame
        logger.info("Received SIGHUP, scheduling configuration reload...")
        self._reload_requested = True

    def _apply_model_persistence_config(
        self, update_workers: bool = False
    ) -> None:
        """Export the daemon idle timeout so workers honor daemon.yaml.

        Workers read their timeouts once at construction from
        ``AIRUNNER_*_INACTIVITY_TIMEOUT_SECONDS``. The daemon file's
        ``models.timeout_minutes`` is the source of truth when no
        explicit environment override exists, so export it via
        ``setdefault`` before workers are created. Explicit environment
        values always win. On SIGHUP reload, refresh live workers that
        are still on the config-derived value.
        """
        try:
            timeout_seconds = self.config.model_idle_timeout_seconds()
        except Exception:
            timeout_seconds = 300
        self._export_idle_timeout_env(timeout_seconds)
        if not update_workers:
            return
        explicit = getattr(self, "_explicit_idle_env", {})
        lifecycle = getattr(self, "lifecycle_service", None)
        worker = None
        if lifecycle is not None:
            try:
                worker = lifecycle.llm_generate_worker
            except Exception:
                worker = None
        self._refresh_llm_inactivity(worker, explicit, timeout_seconds)
        manager = None
        if lifecycle is not None:
            try:
                manager = getattr(
                    getattr(lifecycle, "worker_manager", None),
                    "_sd_worker",
                    None,
                )
            except Exception:
                manager = None
        self._refresh_art_inactivity(manager, explicit, timeout_seconds)

    def _export_idle_timeout_env(self, timeout_seconds: int) -> None:
        """Record explicit env state and export config-derived timeouts."""
        if not hasattr(self, "_explicit_idle_env"):
            self._explicit_idle_env = {
                "AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS": (
                    "AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS" in os.environ
                ),
                "AIRUNNER_ART_INACTIVITY_TIMEOUT_SECONDS": (
                    "AIRUNNER_ART_INACTIVITY_TIMEOUT_SECONDS" in os.environ
                ),
            }
        os.environ.setdefault(
            "AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS", str(timeout_seconds)
        )
        os.environ.setdefault(
            "AIRUNNER_ART_INACTIVITY_TIMEOUT_SECONDS", str(timeout_seconds)
        )

    @staticmethod
    def _refresh_llm_inactivity(worker, explicit, timeout_seconds: int) -> None:
        """Push the config timeout into the live LLM worker unless explicit."""
        if worker is None or explicit.get(
            "AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS", False
        ):
            return
        try:
            worker._inactivity_timeout = timeout_seconds
        except Exception:
            pass
        try:
            os.environ["AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS"] = str(
                timeout_seconds
            )
        except Exception:
            pass

    @staticmethod
    def _refresh_art_inactivity(manager, explicit, timeout_seconds: int) -> None:
        """Push the config timeout into the live art manager unless explicit."""
        if manager is None or explicit.get(
            "AIRUNNER_ART_INACTIVITY_TIMEOUT_SECONDS", False
        ):
            return
        try:
            manager._art_inactivity_timeout = timeout_seconds
        except Exception:
            pass
        try:
            os.environ["AIRUNNER_ART_INACTIVITY_TIMEOUT_SECONDS"] = str(
                timeout_seconds
            )
        except Exception:
            pass

    def _perform_reload(self) -> None:
        """Re-read the config file and swap it in atomically."""
        try:
            reloaded = DaemonConfig(self.config.config_path)
        except Exception as exc:
            logger.error(
                "Configuration reload failed, "
                f"keeping active config: {exc}"
            )
            return
        self.config = reloaded
        self._apply_model_persistence_config(update_workers=True)
        logger.info("Configuration reloaded")

    def start(self):
        """Start the daemon."""
        logger.info("Starting AI Runner daemon...")
        self._maybe_setup_signal_handlers()

        if not self._acquire_lock():
            logger.error(
                "Daemon is already running on port %s. "
                "Stop the existing instance first.",
                self.config.config.get("server", {}).get("port", 8188),
            )
            sys.exit(1)

        try:
            self._apply_model_persistence_config()
            self._init_app_or_degraded()
            # ServiceApp construction installs its own SIGINT/SIGTERM
            # handlers; reinstall so the daemon stays the single
            # owner. shutdown() still runs app cleanup from the
            # main loop, so no cleanup is lost.
            self._maybe_setup_signal_handlers()
            self._start_health_monitor()
            self._start_api_server()

            logger.info("AI Runner daemon started successfully")
            self._run_loop()

        except Exception as e:
            logger.error(f"Fatal error in daemon: {e}", exc_info=True)
            sys.exit(1)

    def _init_app_or_degraded(self) -> None:
        """Build the headless app, or degrade to API-only without torch.

        Without the optional ML runtime the daemon still serves: the
        health endpoint stays reachable and sidecar-backed modalities
        (Ollama/llama.cpp) keep working. Local generation endpoints
        report missing-runtime diagnostics instead (issue #2243).
        """
        if ml_runtime_available():
            self.app = self._create_headless_app()
            self._configure_database_mappers()
            self._initialize_lifecycle_service()
            logger.info("AI Runner app initialized in headless mode")
            return
        self._enter_degraded_mode()

    def _enter_degraded_mode(self) -> None:
        """Park the app empty and log the degraded-mode diagnostic."""
        self.app = None
        self.lifecycle_service = None
        logger.warning(
            "Optional ML runtime ('torch') is not installed: starting "
            "in degraded mode without local models. /health stays "
            "reachable; local generation endpoints report "
            "missing-runtime diagnostics. Install the Linux NVIDIA "
            "runtime profile for your installation method to enable "
            "local generation."
        )

    def _create_headless_app(self) -> "ServiceApp":
        """Create the daemon-owned app without embedded server ownership."""
        try:
            from airunner_services.app import ServiceApp
        except ModuleNotFoundError as exc:
            if exc.name not in OPTIONAL_ML_MODULES:
                raise
            raise ModuleNotFoundError(
                "Running the AI Runner daemon with local models requires "
                "its optional ML runtime, "
                f"but {exc.name!r} is missing. The base installation serves "
                "/health and sidecar-backed modalities without that "
                "runtime (--help and --generate-config always work). See "
                "the project installation documentation for "
                "platform-specific setup."
            ) from exc

        return ServiceApp(
            headless=True,
            no_splash=True,
            start_headless_api_server=False,
            initialize_headless_lifecycle=False,
        )

    def _configure_database_mappers(self) -> None:
        """Configure ORM mappers eagerly before threads start.

        Worker threads construct settings rows on first request. If
        mapper configuration runs lazily from a worker thread while
        model modules are still importing, relationship names can
        fail to resolve and kill the request thread (issue #2416).
        """
        from sqlalchemy.orm import configure_mappers

        from airunner_services.database import models as database_models

        logger.debug(
            "Configuring %d database models",
            len(database_models.__all__),
        )
        configure_mappers()

    def _initialize_lifecycle_service(self) -> None:
        """Initialize runtime lifecycle through the reusable service."""
        if not self.app:
            raise RuntimeError("Daemon App must exist before lifecycle init")
        self.lifecycle_service = self.app.ensure_lifecycle_service()
        self.lifecycle_service.initialize()
        self.lifecycle_service.preload_llm_model()

    def _start_health_monitor(self):
        """Start health monitoring heartbeat."""
        health_config = self.config.config.get("health", {})
        heartbeat_file = Path(
            health_config.get("heartbeat_file", "~/.airunner/daemon_heartbeat")
        ).expanduser()

        heartbeat_file.parent.mkdir(parents=True, exist_ok=True)
        self._write_heartbeat(heartbeat_file)

        interval = health_config.get("heartbeat_interval", 30)

        def heartbeat_loop():
            """Write the heartbeat timestamp until shutdown is requested."""
            while not self.shutdown_requested:
                self._write_heartbeat(heartbeat_file)
                time.sleep(interval)

        self.heartbeat_thread = threading.Thread(
            target=heartbeat_loop, daemon=True
        )
        self.heartbeat_thread.start()

        logger.info(
            f"Health monitoring started, heartbeat file: {heartbeat_file}, "
            f"interval: {interval}s"
        )

    def _write_heartbeat(self, heartbeat_file: Path):
        """Write heartbeat timestamp to file."""
        try:
            heartbeat_file.write_text(str(time.time()))
        except Exception as e:
            logger.error(f"Failed to write heartbeat: {e}")

    @staticmethod
    def _resolve_server_allowed_origins(
        server_config: dict,
    ) -> Optional[list[str]]:
        """Return configured CORS origins, or None to keep engine defaults."""
        raw = server_config.get("allowed_origins")
        if not raw:
            return None
        if isinstance(raw, str):
            items = [item.strip() for item in raw.split(",") if item.strip()]
            return items or None
        items = [str(item).strip() for item in raw if str(item).strip()]
        return items or None

    def _start_api_server(self):
        """Start FastAPI server."""
        server_config = self.config.config.get("server", {})
        host = server_config.get("host", "127.0.0.1")
        port = server_config.get("port", 8188)
        allowed_origins = self._resolve_server_allowed_origins(server_config)

        try:
            self.api_server = APIServer(
                host=host,
                port=port,
                app_instance=self.app,
                allowed_origins=allowed_origins,
            )

            self.server_thread = threading.Thread(
                target=self.api_server.start, daemon=True
            )
            self.api_server.server_thread = self.server_thread
            self.server_thread.start()

            timeout = float(
                server_config.get("startup_timeout_seconds", 15)
            )
            if not self.api_server.wait_until_started(
                timeout=timeout
            ):
                raise RuntimeError(
                    f"API server failed to bind "
                    f"{host}:{port} within {timeout}s"
                )

            logger.info(f"FastAPI server started on {host}:{port}")
            logger.info(f"API docs available at http://{host}:{port}/docs")

        except Exception as e:
            logger.error(f"Failed to start API server: {e}", exc_info=True)
            raise

    def _run_loop(self):
        """Run the main daemon loop, then shut down.

        Blocking teardown lives here — not in the signal handler —
        so server stop, thread joins, and cleanup run where blocking
        calls are legal (issue #2418). SIGHUP reloads requested via
        the flag are applied here between sleeps (issue #2421).
        """
        logger.info("Entering daemon main loop")

        try:
            while not self.shutdown_requested:
                if self._reload_requested:
                    self._reload_requested = False
                    self._perform_reload()
                time.sleep(1)

        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received")
            self.shutdown_requested = True

        self.shutdown()
        sys.exit(0)

    def shutdown(self) -> None:
        """Gracefully shutdown the daemon.

        Idempotent and safe to call from any thread; performs no
        process exit itself — _run_loop exits after shutdown
        returns (issue #2418).
        """
        if self._shutting_down:
            return

        self._shutting_down = True
        self.shutdown_requested = True
        logger.info("Shutting down AI Runner daemon...")

        try:
            if self.api_server:
                logger.info("Stopping API server...")
                try:
                    self.api_server.stop()
                except Exception as e:
                    logger.error(f"Error stopping API server: {e}")
                self.api_server = None

            if hasattr(self, "heartbeat_thread") and self.heartbeat_thread:
                logger.info("Stopping heartbeat monitor...")
                self.heartbeat_thread.join(timeout=2)

            if self.app:
                logger.info("Cleaning up application...")
                try:
                    self._shutdown_runtime_clients()
                    if hasattr(self.app, "cleanup"):
                        self.app.cleanup()
                except Exception as e:
                    logger.error(f"Error during app cleanup: {e}")
                self.app = None

            logger.info("Daemon shutdown complete")

        except Exception as e:
            logger.error(f"Error during shutdown: {e}", exc_info=True)

        finally:
            self._release_lock()

    def _shutdown_runtime_clients(self) -> None:
        """Close runtime clients owned by the daemon-backed app instance."""
        runtime_registry = getattr(self.app, "runtime_registry", None)
        if runtime_registry is None:
            return

        seen_clients = set()
        for route in runtime_registry.list_routes():
            client = runtime_registry.resolve(
                route.runtime,
                route.provider,
                route.deployment_mode,
            )
            client_id = id(client)
            if client_id in seen_clients:
                continue
            seen_clients.add(client_id)
            client.close()


def main(argv: list[str] | None = None) -> None:
    """Main entry point for daemon and explicit offline/operator actions."""
    parser = argparse.ArgumentParser(description="AI Runner Daemon")
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to daemon configuration file (daemon.yaml)",
    )
    parser.add_argument(
        "--generate-config",
        action="store_true",
        help="Generate default configuration file and exit",
    )
    parser.add_argument("--install-nltk-data", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--install-triton-toolchain",
        action="store_true",
        help="Download and stage reviewed NVIDIA developer inputs in a private user cache",
    )
    parser.add_argument("--triton-toolchain-dir", type=Path)

    args = parser.parse_args(argv)

    if args.install_nltk_data is not None:
        from airunner_services.setup_nltk_worker import download_nltk_data

        download_nltk_data(args.install_nltk_data)
        return

    if args.install_triton_toolchain:
        try:
            from airunner_services.art.triton_toolchain_installer import (
                install_private_toolchain,
            )

            receipt = install_private_toolchain(args.triton_toolchain_dir)
        except (ImportError, OSError, ValueError) as exc:
            parser.exit(1, f"Triton toolchain installation failed: {exc}\n")
        print(  # intentional CLI output
            "Private Triton toolchain staged: "
            f"{receipt['environment']['TRITON_PTXAS_PATH']}"
        )
        return
    if args.triton_toolchain_dir is not None:
        parser.error("--triton-toolchain-dir requires --install-triton-toolchain")

    if args.generate_config:
        config = DaemonConfig(args.config)
        config.save()
        print(  # intentional CLI output
            f"Generated default configuration: {config.config_path}"
        )
        sys.exit(0)

    config = DaemonConfig(args.config)
    daemon = AIRunnerDaemon(config)
    daemon.start()


if __name__ == "__main__":
    main()
