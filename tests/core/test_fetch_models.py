"""The owner-run fetch script, against a stand-in for the Hub. Nothing here goes online."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def fetch_models():
    sys.path.insert(0, str(SCRIPTS))
    try:
        import fetch_models
    finally:
        sys.path.remove(str(SCRIPTS))
    return fetch_models


def _file(name: str, size: int):
    return SimpleNamespace(rfilename=name, size=size)


class FakeHub:
    def __init__(self):
        self.asked: list[tuple[str, str]] = []

    def model_info(self, repo, *, revision, files_metadata):
        self.asked.append((repo, revision))
        return SimpleNamespace(siblings=[
            _file("config.json", 1_000), _file("model.safetensors", 300_000_000),
            _file("model.onnx", 900_000_000), _file("onnx/model.onnx", 900_000_000),
            _file("onnx/tokenizer.json", 2_000), _file("tf_model.h5", 300_000_000),
        ])

    def dataset_info(self, repo, *, revision, files_metadata):
        return SimpleNamespace(siblings=[_file("data/en_IN-00000-of-00011.parquet", 222_806_072)])


@pytest.mark.parametrize(
    ("name", "skip"),
    [("model.onnx", True), ("onnx/tokenizer.json", True), ("model_O4.onnx_data", True),
     ("tf_model.h5", True), ("openvino/model.xml", True), ("pytorch_model.bin", False),
     ("model.safetensors", False), ("1_Pooling/config.json", False)],
)
def test_onnx_and_other_runtimes_are_skipped(fetch_models, name, skip):
    assert fetch_models.skipped(name) is skip


def test_plan_lists_missing_files_at_the_pinned_revisions(fetch_models, tmp_path):
    from pebblin_core.models import HF_REVISIONS

    hub = FakeHub()
    items = fetch_models.plan(hub, tmp_path)
    assert hub.asked == list(HF_REVISIONS.items())
    models = [i for i in items if i.kind == "model"]
    assert len(models) == len(HF_REVISIONS)
    assert all(i.files == [("config.json", 1_000), ("model.safetensors", 300_000_000)]
               for i in models)
    (dataset,) = [i for i in items if i.kind == "dataset"]
    assert dataset.files == [("data/en_IN-00000-of-00011.parquet", 222_806_072)]


def test_plan_leaves_out_what_is_on_disk(fetch_models, tmp_path):
    from pebblin_core.models import HF_REVISIONS, PERSONA_DATASET_DIR, PERSONA_DATASET_FILE

    for repo, revision in HF_REVISIONS.items():
        snapshot = tmp_path / "models" / "hub" / f"models--{repo.replace('/', '--')}"
        snapshot = snapshot / "snapshots" / revision
        snapshot.mkdir(parents=True)
        for name in ("config.json", "model.safetensors"):
            (snapshot / name).write_text("x")
    records = tmp_path / PERSONA_DATASET_DIR / PERSONA_DATASET_FILE
    records.parent.mkdir(parents=True)
    records.write_text("x")
    assert fetch_models.plan(FakeHub(), tmp_path) == []


def test_it_lists_sizes_and_downloads_nothing_without_a_yes(fetch_models, tmp_path, capsys):
    fetched = []
    code = fetch_models.main(
        ["--data-dir", str(tmp_path)], api=FakeHub(), ask=lambda prompt: "",
        fetch=lambda items, data_dir: fetched.append(items),
    )
    out = capsys.readouterr().out
    assert code == 1 and fetched == []
    assert "BAAI/bge-m3" in out and "286.1 MB" in out and "Nothing downloaded." in out
    assert "onnx" not in out


def test_it_downloads_after_a_yes(fetch_models, tmp_path):
    fetched = []
    code = fetch_models.main(
        ["--data-dir", str(tmp_path)], api=FakeHub(), ask=lambda prompt: "y",
        fetch=lambda items, data_dir: fetched.append((items, data_dir)),
    )
    assert code == 0 and fetched[0][1] == tmp_path
