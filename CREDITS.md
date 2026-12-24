# Credits

## Interest taxonomy (`data/taxonomy/interests.yaml`)

A list written for PEBBLIN. Its categories and many of its entries are seeded from:

- **IAB Content Taxonomy** by the IAB Technology Laboratory (IAB Tech Lab),
  <https://github.com/InteractiveAdvertisingBureau/Taxonomies>, licensed under
  [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). PEBBLIN selects, renames and
  adds to its leaf categories; IAB Tech Lab does not endorse PEBBLIN.
- **Tag names** in the style of the **RAM++** (Recognize Anything Plus) tag list,
  <https://github.com/xinyu1205/recognize-anything>, Apache-2.0.

## AI personas (`scripts/seed_synthetic.py`)

Each persona's profile is generated from one record of:

- **Nemotron-Personas-India** by NVIDIA (Kiran Praveen, Utkarsh Vaidya, Evan Acharya, Lipika
  Ramaswamy, Dhruv Nathawani, Dane Corneil and Yev Meyer), 2025,
  <https://huggingface.co/datasets/nvidia/Nemotron-Personas-India>, licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). PEBBLIN uses some of the English
  records and writes new profile text from them with a language model; NVIDIA does not endorse
  PEBBLIN. The people described are not real.

## Avatars (mobile app)

- **Lorelei** avatar style by Lisa Wischofsky,
  <https://www.dicebear.com/styles/lorelei/>,
  [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/), drawn on the phone with the
  [DiceBear](https://github.com/dicebear/dicebear) library (MIT).

## Tag-safety test images (`tests/fixtures/sensitive/`)

31 photos used only by the tag-safety eval (`scripts/eval_tags.py`), never shipped in the app.
Each is CC0 or CC BY (2.0, 3.0 or 4.0), from Wikimedia Commons or from Flickr through
Openverse, re-encoded as a JPEG of at most 1024 px with metadata removed. The title, author,
licence and source page of every file are listed in
[`tests/fixtures/sensitive/SOURCES.md`](tests/fixtures/sensitive/SOURCES.md). The authors do
not endorse PEBBLIN.

## Common English words (`data/common_words.txt`)

The top 20,000 word-initial pieces of the SentencePiece vocabulary in the tokenizer of
**protectai/deberta-v3-base-prompt-injection-v2** by Protect AI,
<https://huggingface.co/protectai/deberta-v3-base-prompt-injection-v2>, licensed under
[Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0), ranked by the vocabulary's own
scores (`scripts/build_common_words.py`), plus a short hand-written list of everyday
Indian-English words.
