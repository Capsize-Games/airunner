"""Canonical setup.py for the services package surface.

The build metadata below is vendored statically so ``services/`` can be
built without installing airunner_common first (issue #2038); that
package now lives in its own repository
(https://github.com/Capsize-Games/airunner-common, issue #2197). Its
own VERSION/FACEHUGGERSHIELD_REQUIREMENT/LICENSE_CLASSIFIERS are the
values worth keeping in sync here when they change; everything else
below (the requirement groups, extras, console scripts) is specific to
this package surface and independently authoritative.
"""

import os
from pathlib import Path

from setuptools import find_packages, setup

_RELEASE_VERSION = "6.1.27"
VERSION = os.environ.get("AIRUNNER_BUILD_VERSION", _RELEASE_VERSION)

# The project is Apache-2.0 (relicensed 2026-11-28, see RELICENSING.md):
# the repo-root LICENSE file, every ``license=`` metadata field and these
# PyPI classifiers must agree.
LICENSE_CLASSIFIERS = [
    "License :: OSI Approved :: Apache Software License",
]

# Optional compatibility pin for consumers that explicitly request the
# legacy-shield extra. Service runtime startup does not activate it.
FACEHUGGERSHIELD_REQUIREMENT = "facehuggershield==1.0.0"

# Per-package README used as long_description (mirrors native/). The
# repo-root README is not part of this package's sdist, so a wheel built from
# the sdist would fail to resolve it (issue #2061); each published package
# carries its own README.
README = (Path(__file__).resolve().parent / "README.md").read_text(
    encoding="utf-8"
)

DEVELOPMENT_REQUIREMENTS = [
    "pytest",
    "pytest-timeout",
    "responses>=0.25.0",
    # starlette/fastapi TestClient (services HTTP-surface tests) needs httpx;
    # it is otherwise only pulled in transitively by the llm-native extra.
    # starlette 1.x TestClient prefers httpx2; without it, it emits the
    # httpx deprecation warning.
    "httpx>=0.27",
    "httpx2>=2.0.0",
    "coverage==7.8.0",
    "black==26.10.1",
    "pyinstaller==6.12.0",
    "flake8==7.2.0",
    "mypy==1.16.0",
    "autoflake==2.3.1",
    "pandas>=2.0.0",
    "pyarrow>=14.0.0",
    "tqdm>=4.0.0",
]

CORE_REQUIREMENTS = [
    "numpy==2.2.5",
    "packaging>=24.0",
    "pillow==13.0.0",
    "pydantic>=2.7,<3.0",
    "nltk>=3.9.1",
    # Requests uses certifi's bundled roots; require the release that removes
    # the three Mozilla-retired emSign roots. The Linux profile hash-locks it.
    "certifi>=2026.10.23",
    "alembic==1.13.2",
    # Compatible-release bound (not ==): dh_python3 turns == into a
    # distro upper bound that rejects newer compatible dist-packages
    # (e.g. Debian trixie ships 2.0.40). The release-exact pin with
    # hashes stay in the P02 linux-release lock once generated.
    "sqlalchemy>=2.0.38,<2.1",
    "jinja2==3.1.6",
    "pyyaml==6.0.4",
    "python-dotenv==1.2.2",
    "fastapi==0.141.1",
    # Direct base-startup import (api/server.py imports HTTPConnection
    # from starlette.requests at module scope on the daemon path), not
    # just a transitive fastapi dependency (release issue P02). The pin
    # satisfies fastapi 0.141.1's own starlette>=0.46.0 requirement so
    # the two can never disagree.
    "starlette==1.6.0",
    # starlette 1.6.0 requires anyio<5,>=3.6.2; declare the proven
    # floor directly instead of relying on the transitive pin.
    "anyio>=4.14.2",
    "python-multipart>=0.0.27",
    "uvicorn[standard]==0.34.0",
    # Runtime deps declared in issue #2040 (previously undeclared).
    # psutil: model_management/hardware_profiler.py and
    #         llm/managers/tools/autonomous_control_insight_tools.py
    # pandas: api/routes/geolocation.py, eval/mixins/loader_mixin.py,
    #         utils/location/get_lat_lon.py (API route -> core)
    "psutil>=5.9.0",
    "pandas>=2.0.0",
    # These are imported at module scope on the services runtime path. The
    # GUI distribution also depends on requests and markdown, but a
    # services-only install must declare its own runtime requirements.
    "pygments>=2.17.0",
    "requests>=2.31.0",
    "markdown>=3.5.0",
]

# PyTorch is pinned to the exact stable cu129 wheel line so it aligns with
# the Docker base image nvidia/cuda:12.9.1-devel-ubuntu24.04 (issues #2036
# and #2041). Install with:
#     --index-url https://download.pytorch.org/whl/cu129
# There is intentionally no CPU fallback documented here: CPU support is
# not a Linux v1 release target (release issue P02). The fully resolved,
# hash-pinned wheel set for the release profile lives in
# package/constraints-linux-nvidia-cu129-linux-release.txt once generated.
ML_RUNTIME_REQUIREMENTS = [
    "torch==2.13.0+cu129",
    "torchvision==0.28.0+cu129",
    "torchaudio==2.11.0+cu129",
    "accelerate==1.16.0",
    "huggingface-hub>=1.5.0,<2.0",
    "tokenizers==0.23.1",
    "optimum==1.25.1",
]

# Concrete CUDA runtime wheel pin (issue #2036). The bare
# "nvidia-cuda-runtime" name is a moving meta-package; the cu12 wheel is
# the concrete variant matching the Dockerfile's CUDA 12.9 base image.
NVIDIA_REQUIREMENTS = ["nvidia-cuda-runtime-cu12==12.9.79"]

HUGGINGFACE_REQUIREMENTS = [
    "diffusers==0.38.0",
    "safetensors==0.8.0",
    "kornia",
    "timm",
    "compel==2.5.1",
    "transformers==5.22.0",
    "datasets==5.0.1",
]

ART_REQUIREMENTS = [
    "DeepCache==0.1.1",
    "tomesd==0.1.3",
    "gguf==0.17.1",
]

# RAG-only document/embedding dependencies (extracted from
# LLM_NATIVE_REQUIREMENTS so the RAG dependency footprint is isolatable;
# prerequisite for any future airunner-rag extraction). These are still
# pulled into the `llm-native` aggregate below, so existing installs are
# unchanged.
#
# Deliberately NOT listed here, because non-RAG code imports them too and
# moving them would break unrelated features:
#   - beautifulsoup4: llm/.../document_loader.py, rag_lifecycle_mixin.py,
#     but also tools/web_content_extractor.py (search).
#   - rank-bm25: llm/core/tool_search.py (tool search).
#   - sumy: database/models/conversation.py and tools/web_content_extractor.py.
#   - langchain-core: shared by the whole langgraph tool-calling stack.
RAG_REQUIREMENTS = [
    "sentence_transformers==5.6.1",
    "libzim==3.7.0",
    "langchain-huggingface==1.2.2",
    "langchain-text-splitters==1.1.2",
    "EbookLib==0.20",
    "mobi==0.4.1",
    "pypdf>=6.21.4",
]

LLM_NATIVE_REQUIREMENTS = [
    "llama-cpp-python==0.3.21+capsize.3",
    "bitsandbytes==0.46.1",
    "cryptography==50.0.2",
    "sumy==0.11.0",
    "sentencepiece==0.2.1",
    "lingua-language-detector==2.1.0",
    "markdown==3.11.4",
    "mistral_common>=1.8.5",
    "rank-bm25>=0.2.2",
    "llama-cloud==0.1.23",
    "langchain-core==1.4.7",
    # Keep graph core, prebuilt, checkpoint, and SDK coordinated by the
    # reviewed Linux release lock; mixed generations fail tool dispatch.
    "langgraph==1.2.14",
    "langgraph-prebuilt==1.1.0",
    "langsmith>=0.8.0",
    "langchain-ollama==1.0.0",
    # Runtime dep declared in issue #2040 (previously undeclared):
    # bs4 is used by llm/managers/agent/document_loader.py and
    # llm/managers/agent/mixins/rag_lifecycle_mixin.py.
    "beautifulsoup4>=4.12.0",
]

LLM_WEATHER_REQUIREMENTS = [
    "requests-cache==1.2.1",
    "retry-requests==2.0.0",
    "openmeteo_requests==1.4.0",
    # Runtime dep declared in issue #2040 (previously undeclared):
    # openmeteo_sdk is imported by
    # llm/managers/agent/weather_mixin.py.
    "openmeteo_sdk>=1.22.0",
]

STT_NATIVE_REQUIREMENTS = ["sounddevice==0.5.1"]

TTS_REQUIREMENTS = [
    "inflect==7.5.0",
    "pycountry==24.6.1",
    "librosa==0.11.0",
    # Imported directly by the TTS generation worker; librosa currently
    # supplies it transitively, but service metadata must declare the import.
    "soundfile==0.14.0",
    # TorchCodec 0.12-0.17 documents torch >=2.11 compatibility. The
    # Linux release lock selects the exact reviewed CUDA build.
    "torchcodec>=0.12.0,<0.18",
]

# The MeloTTS/OpenVoice fork moved to its own published package,
# airunner-tts-vendor (issue #2195, part of #2185):
# github.com/Capsize-Games/airunner-tts-vendor. Its own
# pyproject.toml is the source of truth for the underlying
# third-party pins now; these extras just select the matching slice
# of that package (zh/jp/kr/tw/gruut), mirroring the extras split it
# publishes itself
# (docs/architecture/versioning-and-compatibility-policy.md, #2191).
# torch/torchaudio/transformers stay out of this pin -- ML_RUNTIME_
# REQUIREMENTS below already supplies those for tts-python.
OPENVOICE_REQUIREMENTS = ["airunner-tts-vendor~=0.1"]

MELOTTS_REQUIREMENTS = ["airunner-tts-vendor~=0.1"]

OPENVOICE_CN_REQUIREMENTS = ["airunner-tts-vendor[zh]~=0.1"]

OPENVOICE_JP_REQUIREMENTS = ["airunner-tts-vendor[jp]~=0.1"]

OPENVOICE_KR_REQUIREMENTS = ["airunner-tts-vendor[kr]~=0.1"]

OPENVOICE_TW_REQUIREMENTS = ["airunner-tts-vendor[tw]~=0.1"]

GRUUT_SUPPORT_REQUIREMENTS = ["airunner-tts-vendor[gruut]~=0.1"]

SEARCH_REQUIREMENTS = [
    "ddgs>=9.0.0",
    "aiohttp>=3.13.4",
    "google-api-python-client>=2.170.0",
    "scrapy==2.17.0",
    # The web content extractor imports Twisted directly; Scrapy's
    # dependency is not a substitute for this package's direct declaration.
    "Twisted==26.10.0",
    "trafilatura==2.0.0",
]

# Optional keyless web search backend for search_web (opt-in: the
# search/web_provider setting plus the privacy/allow_webrouter switch).
WEBROUTER_REQUIREMENTS = ["webrouter>=0.19,<0.20"]

# No module under services/src or native/src imports these (verified
# by test: grep for pyautogui/pygetwindow/pyscreeze finds nothing), so
# they stay Linux-gated AND out of the desktop release aggregate until
# a feature actually needs them (release issue #2439).
COMPUTER_USE_REQUIREMENTS = [
    "pyautogui>=0.9.54;platform_system=='Linux'",
    "pyscreeze>=1.0.1;platform_system=='Linux'",
    "python-xlib>=0.33;platform_system=='Linux'",
    "pygetwindow>=0.0.9;platform_system=='Linux'",
]

# Stdio MCP server for image generation (mcp/ package). Stays out of the
# daemon release aggregates: it is a thin HTTP client over the public art
# API, installed only where an MCP host needs it.
MCP_REQUIREMENTS = [
    "httpx>=0.27",
    "mcp>=2.0",
    # mcp/server.py imports mcp_types at module scope; mcp only pulls it
    # in transitively (mcp 2.0.0 pins mcp-types==2.0.0), so the direct
    # import needs its own declaration or the artifact gate fails.
    "mcp-types>=2.0",
]

SYSTEM_DEP_EXTRAS = {"openvoice_jp", "openvoice_kr"}

# The Linux release bundle keeps the verified local runtime/TTS base
# dependencies without activating the paused OpenVoice/Melo vendor package.
# The historical tts-python, headless, desktop, and explicit OpenVoice/Melo
# extras below remain available as package metadata but are not release roots.
LINUX_RELEASE_EXTRAS = (
    "llm-native",
    "stt-native",
    "art-python",
    "tts-python-core",
    "llm_weather",
    "search",
    "nvidia",
    "linux",
    "postgresql",
)

SERVICE_CONSOLE_SCRIPTS = [
    "airunner-daemon=airunner_services.daemon:main",
    "airunner-headless=airunner_services.bin.airunner_headless:main",
    "airunner-service=airunner_services.bin.airunner_service:main",
    "airunner-generate-migration="
    "airunner_services.bin.generate_migration:main",
    "airunner-hf-download=airunner_services.bin.airunner_hf_download:main",
    "airunner-civitai-download="
    "airunner_services.bin.airunner_civitai_download:main",
    "airunner-cleanup-llm-models=airunner_services.bin.cleanup_llm_models:main",
    "airunner-docker-build=airunner_services.bin.docker_build:main",
    "airunner-docker-wrapper=airunner_services.bin.docker_wrapper:main",
    "airunner-generate-cert=airunner_services.bin.generate_cert:main",
    "airunner-mcp=airunner_services.mcp.server:main",
]


def unique_requirements(*groups: list[str]) -> list[str]:
    """Return one stable dependency list with duplicates removed."""
    dependencies: list[str] = []
    for group in groups:
        dependencies.extend(group)
    return list(dict.fromkeys(dependencies))


def _base_extras_require() -> dict[str, list[str]]:
    """Return the non-aggregate service extras."""
    return {
        "core": [],
        "legacy-shield": [FACEHUGGERSHIELD_REQUIREMENT],
        "nvidia": NVIDIA_REQUIREMENTS,
        # PostgreSQL is supported only by the full Linux release profile;
        # CORE Debian remains SQLite-only.
        "linux": [],
        "postgresql": ["psycopg==3.3.7"],
        "development": DEVELOPMENT_REQUIREMENTS,
        "dev": DEVELOPMENT_REQUIREMENTS,
        "art": ART_REQUIREMENTS,
        "huggingface": HUGGINGFACE_REQUIREMENTS,
        "llm-native": unique_requirements(
            ML_RUNTIME_REQUIREMENTS,
            RAG_REQUIREMENTS,
            LLM_NATIVE_REQUIREMENTS,
        ),
        "rag": RAG_REQUIREMENTS,
        "stt-native": STT_NATIVE_REQUIREMENTS,
        "art-python": unique_requirements(
            ML_RUNTIME_REQUIREMENTS,
            HUGGINGFACE_REQUIREMENTS,
            ART_REQUIREMENTS,
        ),
        "llm": unique_requirements(
            ML_RUNTIME_REQUIREMENTS,
            RAG_REQUIREMENTS,
            LLM_NATIVE_REQUIREMENTS,
            STT_NATIVE_REQUIREMENTS,
            ["pyttsx3==2.91"],
        ),
        "llm_weather": LLM_WEATHER_REQUIREMENTS,
        "llm-weather": LLM_WEATHER_REQUIREMENTS,
        "mcp": MCP_REQUIREMENTS,
        "tts": TTS_REQUIREMENTS,
        "tts-python": unique_requirements(
            ML_RUNTIME_REQUIREMENTS,
            TTS_REQUIREMENTS,
            ["pyttsx3==2.91"],
            OPENVOICE_REQUIREMENTS,
            MELOTTS_REQUIREMENTS,
            OPENVOICE_CN_REQUIREMENTS,
            OPENVOICE_TW_REQUIREMENTS,
            GRUUT_SUPPORT_REQUIREMENTS,
        ),
        "tts-python-core": unique_requirements(
            ML_RUNTIME_REQUIREMENTS,
            TTS_REQUIREMENTS,
        ),
        "openvoice": OPENVOICE_REQUIREMENTS,
        "melotts": MELOTTS_REQUIREMENTS,
        "openvoice_cn": OPENVOICE_CN_REQUIREMENTS,
        "openvoice_jp": OPENVOICE_JP_REQUIREMENTS,
        "openvoice_kr": OPENVOICE_KR_REQUIREMENTS,
        "openvoice_tw": OPENVOICE_TW_REQUIREMENTS,
        "gruut_support": GRUUT_SUPPORT_REQUIREMENTS,
        "search": SEARCH_REQUIREMENTS,
        "webrouter": WEBROUTER_REQUIREMENTS,
        "computer_use": COMPUTER_USE_REQUIREMENTS,
        "computer-use": COMPUTER_USE_REQUIREMENTS,
    }


def _aggregate_extra(
    extras_require: dict[str, list[str]],
    *extra_names: str,
) -> list[str]:
    """Return one flattened aggregate extra dependency list."""
    dependencies: list[str] = []
    for extra_name in extra_names:
        dependencies.extend(extras_require[extra_name])
    return list(dict.fromkeys(dependencies))


def _aggregate_extras_require(
    extras_require: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Return the aggregate service extras."""
    # ``desktop`` and ``headless`` preserve historical aggregate behavior,
    # including the optional OpenVoice/Melo vendor dependencies. The
    # ``linux-release`` aggregate below is the current P02 profile: it uses
    # ``tts-python-core`` and excludes the quarantined vendor distribution.
    # Its active hash lock is being generated; it intentionally has no Qt
    # payload because this package is the headless service distribution.
    headless = _aggregate_extra(
        extras_require,
        "llm-native",
        "stt-native",
        "art-python",
        "tts-python",
    )
    aggregate_require = {**extras_require, "headless": headless}
    desktop = _aggregate_extra(
        aggregate_require,
        "headless",
        "llm_weather",
        "search",
        "nvidia",
        "linux",
    )
    aggregate_require["desktop"] = desktop
    all_native = _aggregate_extra(
        aggregate_require,
        "desktop",
        *sorted(SYSTEM_DEP_EXTRAS),
    )
    return {
        "headless": headless,
        "desktop": desktop,
        "linux-release": _aggregate_extra(
            aggregate_require, *LINUX_RELEASE_EXTRAS
        ),
        "all": desktop,
        "all_dev": _aggregate_extra(
            {**aggregate_require, "all": desktop},
            "all",
            "development",
        ),
        "all_native": all_native,
        "all_dev_native": _aggregate_extra(
            {**aggregate_require, "all_native": all_native},
            "all_native",
            "development",
        ),
        "windows": _aggregate_extra(
            aggregate_require,
            "headless",
            "llm_weather",
            "search",
            "computer_use",
            "nvidia",
        ),
    }


def build_services_extras_require() -> dict[str, list[str]]:
    """Return the extras map for the service package surface."""
    extras_require = _base_extras_require()
    extras_require.update(_aggregate_extras_require(extras_require))
    return extras_require


def build_services_setup_kwargs(*, package_source_dir: str) -> dict[str, object]:
    """Return the setuptools metadata for the service package surface."""
    install_requires = [
        # airunner-common is independently versioned in its own repository
        # now (issue #2197, https://github.com/Capsize-Games/airunner-common),
        # so a compatible-release pin per the versioning policy (#2191)
        # instead of an exact lockstep VERSION pin. Floor is 6.1.8, which
        # removes the unused FacehuggerShield base dependency while retaining
        # an explicit compatibility extra; it includes the shared contracts
        # required by this package.
        "airunner-common~=6.1.8",
        *CORE_REQUIREMENTS,
    ]
    return {
        "name": "airunner-services",
        "version": VERSION,
        "author": "Capsize LLC",
        "description": "AIRunner headless service package",
        "long_description": README,
        "long_description_content_type": "text/markdown",
        "license": "Apache-2.0",
        "classifiers": LICENSE_CLASSIFIERS,
        "author_email": "contact@capsizegames.com",
        "url": "https://github.com/Capsize-Games/airunner",
        "package_dir": {"": package_source_dir},
        "packages": find_packages(package_source_dir),
        "python_requires": ">=3.13.3",
        "install_requires": install_requires,
        "extras_require": build_services_extras_require(),
        "package_data": {
            "airunner_services": [
                "assets/reference_speakers/*.wav",
            ],
            "airunner_services.art": [
                "data/triton_external_toolchain_runtime.json",
                "data/triton_external_toolchain_sources.json",
                "data/triton_external_toolchain_notices/*",
            ],
            "airunner_services.bin": ["*.sh"],
            "airunner_services.database": [
                "alembic.ini",
                "alembic/*.py",
                "alembic/*.mako",
                "alembic/versions/*.py",
            ],
        },
        "exclude_package_data": {
            "airunner_services.content_safety": [
                "data/*.dat",
                "data/*.dat.sig",
                "data/policy_trust_store.json",
            ],
        },
        "include_package_data": True,
        "entry_points": {"console_scripts": SERVICE_CONSOLE_SCRIPTS},
    }


setup(**build_services_setup_kwargs(package_source_dir="src"))
