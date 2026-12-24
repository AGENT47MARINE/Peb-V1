"""Fetch the pinned models and the persona records: `uv run python scripts/fetch_models.py`.

The one path in the project that goes online, and only the owner runs it. Everything else
loads the snapshots it leaves in `<data_dir>/models/hub` with `local_files_only=True` (see
`pebblin_core/models.py`), so nothing downloads at runtime.

It asks the Hub what is missing at each pinned revision, prints the names and sizes, and
asks before downloading anything. ONNX files (1.2 GB for GLiNER alone) and the other
runtimes' weights are skipped: the app runs PyTorch.
"""

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from pebblin_core.config import Settings
from pebblin_core.models import (
    HF_REVISIONS,
    PERSONA_DATASET as DATASET,
    PERSONA_DATASET_DIR as DATASET_DIR,
    PERSONA_DATASET_FILE as DATASET_FILE,
    PERSONA_DATASET_REVISION as DATASET_REVISION,
    hub_cache,
)

_SKIP_SUFFIXES = (".onnx", ".onnx_data", ".h5", ".msgpack", ".ot", ".tflite", ".mlmodel")
_SKIP_FOLDERS = {"onnx", "openvino", "coreml"}


def skipped(name: str) -> bool:
    """ONNX and other runtimes' files, which the app never loads."""
    path = PurePosixPath(name)
    return path.suffix.lower() in _SKIP_SUFFIXES or bool(_SKIP_FOLDERS & set(path.parts[:-1]))


@dataclass
class Item:
    """What to fetch for one repo: its missing files, with their sizes in bytes."""

    repo: str
    revision: str
    files: list[tuple[str, int]]
    kind: str = "model"
    """"model" or "dataset"."""

    @property
    def size(self) -> int:
        return sum(size for _, size in self.files)


def _missing_model_files(api, repo: str, revision: str, hub: Path) -> list[tuple[str, int]]:
    info = api.model_info(repo, revision=revision, files_metadata=True)
    snapshot = hub / f"models--{repo.replace('/', '--')}" / "snapshots" / revision
    return [
        (f.rfilename, f.size or 0)
        for f in info.siblings
        if not skipped(f.rfilename) and not (snapshot / f.rfilename).exists()
    ]


def plan(api, data_dir: Path) -> list[Item]:
    """What is missing: model files at their pinned revisions, and the records file."""
    hub = hub_cache(data_dir)
    items = [
        Item(repo, revision, files)
        for repo, revision in HF_REVISIONS.items()
        if (files := _missing_model_files(api, repo, revision, hub))
    ]
    if not (data_dir / DATASET_DIR / DATASET_FILE).exists():
        info = api.dataset_info(DATASET, revision=DATASET_REVISION, files_metadata=True)
        size = next((f.size or 0 for f in info.siblings if f.rfilename == DATASET_FILE), 0)
        items.append(Item(DATASET, DATASET_REVISION, [(DATASET_FILE, size)], kind="dataset"))
    return items


def human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


def listing(items: list[Item]) -> str:
    lines = []
    for item in items:
        lines.append(f"{item.repo} ({item.kind}, {item.revision[:10]}): {human(item.size)}")
        lines += [f"    {name}  {human(size)}" for name, size in item.files]
    total = sum(item.size for item in items)
    lines.append(f"Total: {sum(len(i.files) for i in items)} files, {human(total)}")
    return "\n".join(lines)


def download(items: list[Item], data_dir: Path) -> None:
    from huggingface_hub import hf_hub_download, snapshot_download

    for item in items:
        print(f"fetching {item.repo} ...", flush=True)
        if item.kind == "dataset":
            hf_hub_download(
                item.repo, DATASET_FILE, repo_type="dataset", revision=item.revision,
                local_dir=data_dir / DATASET_DIR,
            )
        else:
            snapshot_download(
                item.repo, revision=item.revision, cache_dir=hub_cache(data_dir),
                allow_patterns=[name for name, _ in item.files],
            )


def main(
    argv: list[str] | None = None,
    *,
    api=None,
    ask: Callable[[str], str] = input,
    fetch: Callable[[list[Item], Path], None] = download,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, help="default: PEBBLIN_DATA_DIR")
    args = parser.parse_args(argv)
    data_dir = args.data_dir or Settings().data_dir
    if api is None:
        # This script is meant to go online, even from a shell that dev.ps1 set offline.
        for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
            os.environ.pop(name, None)
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        from huggingface_hub import HfApi

        api = HfApi()
    items = plan(api, data_dir)
    if not items:
        print(f"Everything is already in {data_dir}.")
        return 0
    print(f"Missing from {data_dir}:\n{listing(items)}")
    if ask("Download these? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing downloaded.")
        return 1
    fetch(items, data_dir)
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
