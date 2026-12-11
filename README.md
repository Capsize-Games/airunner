# AI Runner

[![Hybrid Runtime CI](https://github.com/Capsize-Games/airunner/actions/workflows/eval-tests.yml/badge.svg)](https://github.com/Capsize-Games/airunner/actions/workflows/eval-tests.yml)
[![Native Runtime Sidecars](https://github.com/Capsize-Games/airunner-native/actions/workflows/native-runtime-sidecars.yml/badge.svg)](https://github.com/Capsize-Games/airunner-native/actions/workflows/native-runtime-sidecars.yml)
[![Docker Release](https://github.com/Capsize-Games/airunner/actions/workflows/docker-release.yml/badge.svg)](https://github.com/Capsize-Games/airunner/actions/workflows/docker-release.yml)
[![PyPI](https://github.com/Capsize-Games/airunner/actions/workflows/pypi-dispatch.yml/badge.svg)](https://github.com/Capsize-Games/airunner/actions/workflows/pypi-dispatch.yml)
[![Python 3.13](https://img.shields.io/badge/Python-3.13-blue.svg)](https://www.python.org/downloads/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://www.apache.org/licenses/LICENSE-2.0)
[![GitHub last commit](https://img.shields.io/github/last-commit/Capsize-Games/airunner)](https://github.com/Capsize-Games/airunner/commits/master)
[![Discord](https://img.shields.io/badge/Discord-Join%20the%20community-5865F2?logo=discord&logoColor=white)](https://discord.gg/7254Hkzc4T)

AI Runner provides model workers, runtime orchestration, persistence, and HTTP/WebSocket APIs for other applications. This repository contains the headless service; the Qt desktop application and paid desktop storefront are retired.

AI Runner is Apache-2.0 licensed software. It is maintained by [Capsize LLC](https://capsize.online) and includes contributions from other contributors. [Sponsorship](https://github.com/sponsors/w4ffl35) supports project maintenance.

[Report a bug](https://github.com/Capsize-Games/airunner/issues/new?template=bug_report.md) · [Request a feature](https://github.com/Capsize-Games/airunner/issues/new?template=feature_request.md) · [Report a vulnerability](https://github.com/Capsize-Games/airunner/security/advisories/new)

## Repository packages

| Path or project | Role |
|---|---|
| [`services/`](services/README.md) | Daemon, FastAPI routes, runtime orchestration, downloads, and persistence |
| [`native/`](native/README.md) | Python launcher, crash handlers, and repository path helpers |
| [`airunner-common`](https://github.com/Capsize-Games/airunner-common) | Shared contracts and settings required by the service packages |
| [`airunner-native`](https://github.com/Capsize-Games/airunner-native) | Builds and publishes the llama.cpp and whisper.cpp sidecars |

## Install and dependency status

The package metadata requires Python 3.13.3 or newer. The Linux CUDA profile pins a CUDA 12.9 PyTorch stack. The repository does not define a validated general-purpose hardware or language support matrix; model and runtime requirements vary by workload.

The package metadata currently declares these service extras:

- `core`, `llm-native`, `stt-native`, `art-python`, `tts-python`, and `tts-python-core`
- `headless`, which aggregates LLM, STT, art, and TTS runtime extras
- `desktop`, a legacy extra name for a broader service profile; it does not install a GUI
- `linux-release`, the current Linux candidate aggregate, which excludes the TTS vendor
- `development`, for contributor and packaging tools

For the published distribution name, `airunner-services[development]` denotes the development extra. The local editable-install command below uses the checkout path instead.

Package availability and release-profile boundaries:

- `airunner-common~=6.1.8` is published on PyPI, so the base and development installs resolve it directly from PyPI with no token or wheel workaround (the former GitHub-release wheel path is retired).
- `facehuggershield==1.0.0` is optional via the `legacy-shield` extra and excluded from `linux-release`.
- OpenVoice and Melo support (`airunner-tts-vendor`) are deferred from `linux-release`. The `linux-release` aggregate selects `tts-python-core` instead, while legacy extras (`tts-python`, `headless`, `desktop`, `all`, `all_dev`, `all_native`, `all_dev_native`, and `windows`) still reference `airunner-tts-vendor` and are not Linux release roots.
- ML extras pin CUDA 12.9 PyTorch wheels from `https://download.pytorch.org/whl/cu129` (configured in `services/pyproject.toml`) and `llama-cpp-python==0.3.21+capsize.3` in `services/setup.py` (a staged CUDA wheel; PyPI carries `0.3.21`, which `services/pyproject.toml` uses as a `uv` override).
- The `linux-release` V6 hash lock covers 244 reviewed inputs; see the [V6 input validation record](release-planning/services/input-reviews/linux-release-v6-input-validation.md). Offline input validation is separate from frozen-artifact and model acceptance.

Create an isolated contributor environment with `uv`:

```bash
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -e "./services[development]" -e ./native
```

## Docker Compose

The repository has separate compose files for checkout development and the published image:

```bash
# Build from the checkout and mount services/native source read-only.
inputs="$(mktemp -d /tmp/airunner-docker-inputs.XXXXXX)"
python scripts/stage_docker_release_inputs.py --output-dir "$inputs"
AIRUNNER_DOCKER_REVIEWED_INPUTS="$inputs" \
  docker compose -f docker-compose.dev.yml run --rm --service-ports airunner

# Use the image reference in the release compose file.
docker compose -f docker-compose.release.yml run --rm --service-ports airunner
```

The development build stages hash-pinned runtime, builder, and pip bootstrap wheels outside the checkout. The Dockerfile uses the reviewed pip wheel to bootstrap the system Python because these inputs do not include a reviewed `uv` executable; dependency installation then uses the staged hash locks without an index. Set `GH_TOKEN` in the environment with read access to this repository's Actions artifacts before staging; the command does not print or persist the token. The staging command copies only the reviewed release source files and notices into the prepared context. Compose fails with a message pointing here when `AIRUNNER_DOCKER_REVIEWED_INPUTS` is unset.

Both compose files bind host port `127.0.0.1:8080` and mount the local AI Runner data and Hugging Face cache directories. `--service-ports` publishes the configured port for `docker compose run`. The release compose file runs the `ghcr.io/capsize-games/airunner/airunner:linux-headless` image without source bind mounts.

The headless CLI defaults to loopback. Binding it to a non-loopback address requires `AIRUNNER_API_KEY`; the `--insecure-no-auth` option bypasses that check and should not be used for a network-facing service. The health endpoint is `/health`.

## Development checks

Run focused service tests from the repository root:

```bash
.venv/bin/python -m pytest services/tests/test_service_bootstrap.py -q
```

Runtime smoke and functional checks require sidecars, model files, or GPU capacity and skip when those resources are absent. See [CONTRIBUTING.md](CONTRIBUTING.md) for contributor setup and review guidance.

## Project information

- [Services package guide](services/README.md)
- [Native package guide](native/README.md)
- [Systemd deployment guide](deployment/systemd/README.md)
- [Agent evaluation tests](docs/agent-eval-tests.md)
- [Layered product architecture](docs/architecture/layered_product_architecture.md)
- [License](LICENSE)
- [Security policy](SECURITY.md)
