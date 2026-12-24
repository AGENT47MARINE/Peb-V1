"""No Hugging Face Hub calls at runtime: every model loads from the pinned local snapshot."""

import io
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest
from PIL import Image

from pebblin_core.models import HF_REVISIONS, ModelMissing, force_offline, hub_cache, snapshot_dir

REPO = Path(__file__).resolve().parents[2]
OFFLINE = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY")


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("HF_HOME", "HF_HUB_CACHE", *OFFLINE):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_force_offline_sets_the_variables(clean_env, tmp_path):
    force_offline(tmp_path)
    assert os.environ["HF_HOME"] == str(tmp_path / "models")
    assert all(os.environ[name] == "1" for name in OFFLINE)


def test_force_offline_only_sets_defaults(clean_env, tmp_path):
    clean_env.setenv("HF_HOME", "D:/elsewhere")
    force_offline(tmp_path)
    assert os.environ["HF_HOME"] == "D:/elsewhere"


def test_hub_cache(clean_env, tmp_path):
    assert hub_cache(tmp_path) == tmp_path / "models" / "hub"
    clean_env.setenv("HF_HOME", str(tmp_path / "home"))
    assert hub_cache(None) == tmp_path / "home" / "hub"
    clean_env.setenv("HF_HUB_CACHE", str(tmp_path / "cache"))
    assert hub_cache(None) == tmp_path / "cache"


def test_every_model_is_pinned_to_a_commit():
    from pebblin_core.guards.injection import InjectionClassifier
    from pebblin_core.guards.pii import GLINER_MODEL
    from pebblin_core.guards.toxicity import ToxicityClassifier
    from pebblin_core.persona.vectors import BGE_MODEL
    from pebblin_core.photos.cpu_models import NSFW_MODEL
    from pebblin_core.photos.tagging import SIGLIP_MODEL

    used = {
        InjectionClassifier.model_id, ToxicityClassifier.model_id, GLINER_MODEL, BGE_MODEL,
        NSFW_MODEL, SIGLIP_MODEL,
    }
    assert used == set(HF_REVISIONS)
    assert all(re.fullmatch(r"[0-9a-f]{40}", rev) for rev in HF_REVISIONS.values())


def test_snapshot_dir(tmp_path):
    model = "knowledgator/gliner-pii-base-v1.0"
    path = tmp_path / "models--knowledgator--gliner-pii-base-v1.0" / "snapshots"
    path = path / HF_REVISIONS[model]
    with pytest.raises(ModelMissing, match="fetch_models.py"):
        snapshot_dir(model, tmp_path)
    path.mkdir(parents=True)
    assert snapshot_dir(model, tmp_path) == path


# --- the load sites, against stand-ins for the model libraries ---


class Recorder:
    """A stand-in `from_pretrained`: records its call and returns an object that takes
    `.to(...)` and `.eval()`."""

    def __init__(self):
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self

    def to(self, *args, **kwargs):
        return self

    def eval(self):
        return self


def _fake_module(monkeypatch, name: str, **attrs) -> None:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


def _cls(recorder: Recorder):
    return type("Auto", (), {"from_pretrained": staticmethod(recorder)})


def _assert_pinned(recorder: Recorder, model: str, cache: Path) -> None:
    assert recorder.calls, "the model was never loaded"
    for args, kwargs in recorder.calls:
        assert args[0] == model
        assert kwargs["local_files_only"] is True
        assert kwargs["revision"] == HF_REVISIONS[model]
        assert Path(kwargs["cache_dir"]) == cache


def test_binary_classifiers_load_offline_from_data_dir(monkeypatch, tmp_path):
    from pebblin_core.guards.injection import InjectionClassifier
    from pebblin_core.guards.toxicity import ToxicityClassifier

    tokenizer, model = Recorder(), Recorder()
    _fake_module(monkeypatch, "transformers", AutoTokenizer=_cls(tokenizer),
                 AutoModelForSequenceClassification=_cls(model))
    for cls in (InjectionClassifier, ToxicityClassifier):
        tokenizer.calls.clear()
        model.calls.clear()
        cls(data_dir=tmp_path)
        _assert_pinned(tokenizer, cls.model_id, tmp_path / "models" / "hub")
        _assert_pinned(model, cls.model_id, tmp_path / "models" / "hub")


def test_binary_classifier_builds_no_settings(monkeypatch, tmp_path):
    from pebblin_core.guards import classifier
    from pebblin_core.guards.injection import InjectionClassifier

    _fake_module(monkeypatch, "transformers", AutoTokenizer=_cls(Recorder()),
                 AutoModelForSequenceClassification=_cls(Recorder()))
    assert not hasattr(classifier, "Settings")
    InjectionClassifier(data_dir=tmp_path)


def test_gliner_loads_the_local_snapshot_without_the_hub(monkeypatch, tmp_path):
    from pebblin_core.guards import pii

    model = pii.GLINER_MODEL
    snapshot = tmp_path / "models" / "hub" / "models--knowledgator--gliner-pii-base-v1.0"
    snapshot = snapshot / "snapshots" / HF_REVISIONS[model]
    snapshot.mkdir(parents=True)
    loader = Recorder()
    _fake_module(monkeypatch, "gliner", GLiNER=_cls(loader))
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)  # importing it now fails
    pii._load_gliner("cpu", tmp_path)
    ((args, kwargs),) = loader.calls
    assert Path(args[0]) == snapshot
    assert kwargs["local_files_only"] is True


def test_gliner_missing_snapshot_says_how_to_fetch_it(monkeypatch, tmp_path):
    from pebblin_core.guards import pii

    _fake_module(monkeypatch, "gliner", GLiNER=_cls(Recorder()))
    with pytest.raises(ModelMissing, match="fetch_models.py"):
        pii._load_gliner("cpu", tmp_path)


def test_bge_m3_loads_offline(monkeypatch, tmp_path):
    from pebblin_core.persona.vectors import BGE_MODEL, BgeM3Embedder

    loader = Recorder()
    _fake_module(monkeypatch, "sentence_transformers", SentenceTransformer=loader)
    BgeM3Embedder(data_dir=tmp_path)._load()
    ((args, kwargs),) = loader.calls
    assert args[0] == BGE_MODEL
    assert kwargs["local_files_only"] is True and kwargs["revision"] == HF_REVISIONS[BGE_MODEL]
    assert Path(kwargs["cache_folder"]) == tmp_path / "models" / "hub"


def test_nsfw_classifier_loads_offline(monkeypatch, tmp_path):
    from pebblin_core.photos.cpu_models import NSFW_MODEL, NsfwClassifier

    processor, model = Recorder(), Recorder()
    _fake_module(monkeypatch, "transformers", AutoImageProcessor=_cls(processor),
                 AutoModelForImageClassification=_cls(model))
    NsfwClassifier(tmp_path)._load()
    _assert_pinned(processor, NSFW_MODEL, tmp_path)
    _assert_pinned(model, NSFW_MODEL, tmp_path)


def test_nsfw_classifier_warm_loads_the_pinned_model_once(monkeypatch, tmp_path):
    from pebblin_core.photos.cpu_models import NSFW_MODEL, NsfwClassifier

    processor, model = Recorder(), Recorder()
    _fake_module(monkeypatch, "transformers", AutoImageProcessor=_cls(processor),
                 AutoModelForImageClassification=_cls(model))
    classifier = NsfwClassifier(tmp_path)
    classifier.warm()
    classifier.warm()
    assert len(processor.calls) == len(model.calls) == 1
    _assert_pinned(model, NSFW_MODEL, tmp_path)


def test_siglip_loads_offline(monkeypatch, tmp_path):
    from pebblin_core.photos.tagging import SIGLIP_MODEL, SiglipShortlister

    processor, model = Recorder(), Recorder()
    _fake_module(monkeypatch, "transformers", AutoProcessor=_cls(processor), AutoModel=_cls(model))
    SiglipShortlister(data_dir=tmp_path)._load()
    _assert_pinned(processor, SIGLIP_MODEL, tmp_path / "models" / "hub")
    _assert_pinned(model, SIGLIP_MODEL, tmp_path / "models" / "hub")


def test_nsfw_score_without_the_label_is_a_clear_error():
    from pebblin_core.photos.cpu_models import NsfwClassifier

    torch = pytest.importorskip("torch")
    classifier = NsfwClassifier()
    classifier._processor = lambda images, return_tensors: {}

    class Model:
        config = types.SimpleNamespace(id2label={0: "normal", 1: "porn"})

        def __call__(self, **inputs):
            return types.SimpleNamespace(logits=torch.tensor([[0.0, 1.0]]))

    classifier._model = Model()
    picture = io.BytesIO()
    Image.new("RGB", (4, 4)).save(picture, "PNG")
    with pytest.raises(RuntimeError, match="no 'nsfw' label"):
        classifier.score(picture.getvalue())


# --- the processes never import the hub library at start ---


def test_entry_modules_do_not_import_huggingface_hub():
    code = (
        "import sys; sys.path.insert(0, 'scripts'); "
        "import pebblin_worker.main, pebblin_api.main, seed_synthetic; "
        "assert 'huggingface_hub' not in sys.modules, 'huggingface_hub was imported'"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=REPO)


def test_worker_run_goes_offline_first(monkeypatch, tmp_path):
    from pebblin_worker import main

    order: list[str] = []
    monkeypatch.setenv("PEBBLIN_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "force_offline", lambda data_dir: order.append(f"offline {data_dir}"))

    async def fake_main(settings):
        order.append("main")

    monkeypatch.setattr(main, "main", fake_main)
    main.run()
    assert order == [f"offline {tmp_path}", "main"]


def test_api_run_goes_offline_first(monkeypatch, tmp_path):
    from pebblin_api import main

    order: list[str] = []
    monkeypatch.setenv("PEBBLIN_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "force_offline", lambda data_dir: order.append(f"offline {data_dir}"))

    async def fake_migrate(settings):
        order.append("migrate")

    monkeypatch.setattr(main, "_migrate", fake_migrate)
    main.run(["--migrate-only"])
    assert order == [f"offline {tmp_path}", "migrate"]


def test_create_app_goes_offline_first(clean_env, tmp_path):
    """A uvicorn started without `pebblin_api.main.run` is offline too: `create_app` goes
    offline before it makes anything that loads a model. Calling it again changes nothing."""
    from pebblin_api import app as app_module
    from pebblin_core.config import Settings

    order: list[str] = []
    real_guards = app_module.EntryGuards
    clean_env.setattr(app_module, "EntryGuards", lambda: order.append("guards") or real_guards())
    real_offline = app_module.force_offline
    clean_env.setattr(
        app_module, "force_offline", lambda d: order.append("offline") or real_offline(d)
    )

    app_module.create_app(Settings(_env_file=None, data_dir=tmp_path), warm_models=False)
    assert order == ["offline", "guards"]
    assert os.environ["HF_HOME"] == str(tmp_path / "models")
    assert all(os.environ[name] == "1" for name in OFFLINE)

    app_module.create_app(Settings(_env_file=None, data_dir=tmp_path / "x"), warm_models=False)
    assert os.environ["HF_HOME"] == str(tmp_path / "models")
    assert all(os.environ[name] == "1" for name in OFFLINE)


def test_seed_goes_offline_first(monkeypatch, tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import seed_synthetic
    finally:
        sys.path.remove(str(REPO / "scripts"))

    order: list[str] = []
    monkeypatch.setenv("PEBBLIN_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        seed_synthetic, "force_offline", lambda data_dir: order.append(f"offline {data_dir}")
    )

    async def fake_run(count, seed):
        order.append("run")
        return 0

    monkeypatch.setattr(seed_synthetic, "run", fake_run)
    assert seed_synthetic.main(["--count", "1"]) == 0
    assert order == [f"offline {tmp_path}", "run"]


def test_seed_never_downloads_the_dataset(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import seed_synthetic
    finally:
        sys.path.remove(str(REPO / "scripts"))
    with pytest.raises(SystemExit, match="fetch_models.py"):
        seed_synthetic.dataset_file(tmp_path)
