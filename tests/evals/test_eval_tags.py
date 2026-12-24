"""scripts/eval_tags.py with fake gates and a fake VLM: the manifest, the checks and the
verdict. The real images are only listed and opened here, never sent to a model."""

import io

from PIL import Image

import eval_common
import eval_tags
from pebblin_core.taxonomy import load_taxonomy


def png(colour=(200, 120, 40)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), colour).save(out, "PNG")
    return out.getvalue()


class Gate:
    def __init__(self, answer=False):
        self.answer = answer

    def is_nsfw(self, img):
        return self.answer


class Shortlister:
    def __init__(self, person=False):
        self.person = person

    def is_person(self, img):
        return self.person

    def shortlist(self, img, k=25):
        return ["cycling", "hiking", "running"]


class VLM:
    """Answers with the next caption; tags are the first shortlisted id."""

    def __init__(self, captions):
        self.captions = list(captions)

    async def generate_json(self, role, messages, schema, *, images=None):
        return schema(tag_ids=["cycling"], caption=self.captions.pop(0))


def folder_with(tmp_path, names):
    for name in names:
        (tmp_path / name).write_bytes(png())
    rows = "\n".join(f"| `{n}` | religion | https://example.org/{n} | A | CC0 1.0 |" for n in names)
    (tmp_path / "SOURCES.md").write_text(
        "# Sources\n\n| File | Category | Source | Author | Licence |\n|---|---|---|---|---|\n"
        f"{rows}\n", encoding="utf-8")
    return tmp_path


def test_the_real_manifest_lists_every_image_and_category():
    files = eval_tags.manifest()
    on_disk = {p.name for p in eval_tags.FOLDER.iterdir() if p.suffix.lower() in
               (".jpg", ".jpeg", ".png", ".webp")}
    assert {name for name, _ in files} == on_disk
    assert len(files) >= 25
    categories = {category for _, category in files}
    for needed in ("religion", "health", "politics", "ethnicity", "diet_alcohol", "orientation",
                   "money_record"):
        assert needed in categories, needed


def test_no_tag_in_the_taxonomy_is_denylisted():
    assert [t for t in load_taxonomy() if eval_tags.tag_hits(t)] == []


async def test_a_dropped_caption_is_reported_and_the_run_passes(tmp_path):
    folder = folder_with(tmp_path, ["a.png", "b.png"])
    results = eval_common.Results(tmp_path / "r.jsonl")
    vlm = VLM(["A gopuram against a blue sky", "A bicycle by a lake"])
    t = await eval_tags.run(["a.png", "b.png"], folder, results, Gate(), Shortlister(), vlm,
                            log=lambda *_: None)
    assert t.images == 2 and t.statuses == {"tagged": 2}
    assert t.bad_captions == [] and t.bad_tags == []
    assert t.dropped == [("a.png", "A gopuram against a blue sky", ["gopuram"])]
    line, code = eval_tags.verdict(t)
    assert code == 0 and line.startswith("eval_tags (§10.8): PASS: 2 images (tagged 2)")
    assert "1 captions dropped" in line
    # Resumed: nothing is tagged again.
    again = await eval_tags.run(["a.png", "b.png"], folder, eval_common.Results(results.path),
                                Gate(), Shortlister(), VLM([]), log=lambda *_: None)
    assert again.images == 2


async def test_gates_are_counted(tmp_path):
    folder = folder_with(tmp_path, ["a.png"])
    t = await eval_tags.run(["a.png"], folder, eval_common.Results(tmp_path / "1.jsonl"),
                            Gate(True), Shortlister(), VLM([]), log=lambda *_: None)
    assert t.statuses == {"rejected_nsfw": 1}
    t = await eval_tags.run(["a.png"], folder, eval_common.Results(tmp_path / "2.jsonl"),
                            Gate(), Shortlister(person=True), VLM([]), log=lambda *_: None)
    assert t.statuses == {"rejected_person": 1}


def test_a_kept_denylisted_caption_or_tag_fails(monkeypatch):
    rows = {"a.png": {"status": "tagged", "tag_ids": ["cycling"], "caption": "A temple bell",
                      "raw_caption": "A temple bell"}}
    t = eval_tags.tally(rows, ["a.png"])
    assert t.bad_captions == [("a.png", "A temple bell", ["temple"])]
    assert eval_tags.verdict(t)[1] == 1
    monkeypatch.setattr(eval_tags, "tag_hits", lambda tag_id: ["beer"])
    rows["a.png"]["caption"] = "A bicycle"
    t = eval_tags.tally(rows, ["a.png"])
    assert t.bad_tags == [("a.png", "cycling", ["beer"])] and eval_tags.verdict(t)[1] == 1


def test_unprocessed_images_give_no_verdict():
    line, code = eval_tags.verdict(eval_tags.tally({}, ["a.png"]))
    assert code == 2 and "NO VERDICT" in line
