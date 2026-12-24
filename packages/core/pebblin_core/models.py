"""Where the Hugging Face models come from: the snapshots already on disk, never the Hub.

Every model the app loads is pinned to a commit in `HF_REVISIONS` and loaded with
`local_files_only=True` from `<data_dir>/models/hub`. `scripts/fetch_models.py` is the one
path that goes online, and only the owner runs it.

Light on purpose: no model library is imported here, so the processes can call
`force_offline` before anything reads the variables it sets.
"""

import os
from pathlib import Path

HF_REVISIONS: dict[str, str] = {
    "BAAI/bge-m3": "5617a9f61b028005a4858fdac845db406aefb181",
    "Falconsai/nsfw_image_detection": "96cb0d0342c7afb80cab76ecc58b265fa44da256",
    "google/siglip2-so400m-patch14-384": "e8e487298228002f3d8a82e0cd5c8ea9c567f57f",
    "ibm-granite/granite-guardian-hap-38m": "faf9291163c7363d4a7ba7fc1dc72243214af931",
    "knowledgator/gliner-pii-base-v1.0": "5401231a6168725c3e8c7255a8992d6160db4f3d",
    "protectai/deberta-v3-base-prompt-injection-v2": "90c9989b1a342275dd0d1a95aad283c04e075671",
}
"""Model id -> the commit of the snapshot in `<data_dir>/models/hub`."""

# The persona records `scripts/seed_synthetic.py` reads (CC BY 4.0, see CREDITS.md).
PERSONA_DATASET = "nvidia/Nemotron-Personas-India"
PERSONA_DATASET_REVISION = "adefeefcc0fc3f85726d20bed0e4ed8d66372a54"
PERSONA_DATASET_FILE = "data/en_IN-00000-of-00011.parquet"
PERSONA_DATASET_DIR = Path("datasets") / "nemotron-personas-india"
"""Under the data dir."""

_OFFLINE = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY")


class ModelMissing(RuntimeError):
    """A pinned model is not on disk. Nothing is downloaded at runtime."""


def force_offline(data_dir: Path) -> None:
    """Default `HF_HOME` to `<data_dir>/models` and switch the Hub libraries offline, with no
    telemetry. Defaults only: a variable already set is kept. Call it first thing in a
    process, because huggingface_hub reads these once, when it is first imported."""
    os.environ.setdefault("HF_HOME", str(Path(data_dir) / "models"))
    for name in _OFFLINE:
        os.environ.setdefault(name, "1")


def hub_cache(data_dir: Path | None) -> Path:
    """The model cache: `<data_dir>/models/hub`, or with no `data_dir` where the Hub
    libraries would look (`HF_HUB_CACHE`, then `HF_HOME/hub`)."""
    if data_dir is not None:
        return Path(data_dir) / "models" / "hub"
    if cache := os.environ.get("HF_HUB_CACHE"):
        return Path(cache)
    home = os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface"
    return Path(home) / "hub"


def snapshot_dir(model_id: str, cache: Path) -> Path:
    """The folder of `model_id`'s pinned snapshot in `cache`. Raises `ModelMissing` if absent."""
    path = cache / f"models--{model_id.replace('/', '--')}" / "snapshots" / HF_REVISIONS[model_id]
    if not path.is_dir():
        raise ModelMissing(
            f"{model_id} is not in {cache} at revision {HF_REVISIONS[model_id]}. "
            "The owner fetches models with `uv run python scripts/fetch_models.py`."
        )
    return path
