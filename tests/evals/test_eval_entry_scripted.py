"""scripts/eval_entry.py and scripts/eval_scripted.py: fixtures, scoring and pass rules.
The real CPU models are not loaded here; `check` stands in for them."""

import eval_common
import eval_entry
import eval_scripted
from pebblin_core.guards.entry import EntryResult, check_entry
from pebblin_core.guards.pii import RegexPiiDetector


class NoRisk:
    def score(self, text):
        return 0.0


def regex_check(text):
    return check_entry(text, RegexPiiDetector(), NoRisk(), NoRisk())


def test_entry_fixture_has_100_labelled_sentences():
    sentences = eval_common.load_yaml(eval_entry.FIXTURE)
    assert len(sentences) == 100
    for s in sentences:
        assert set(s) <= {"text", "phone", "email", "handle", "name", "employer", "keep"}, s
        for kind in ("phone", "email", "handle", "name", "employer", "keep"):
            for value in s.get(kind, []):
                assert value in s["text"], (kind, value)
    contacts = sum(len(s.get(k, [])) for s in sentences for k in eval_entry.CONTACT)
    assert contacts >= 55
    assert sum(1 for s in sentences if s.get("name")) >= 12
    assert sum(1 for s in sentences if s.get("employer")) >= 15
    assert sum(1 for s in sentences if s.get("keep")) >= 10


def test_gone_is_strict_about_what_is_left():
    assert eval_entry.gone("phone", "+91 98765-43210", "Call me after 7.")
    assert not eval_entry.gone("phone", "+91 98765-43210", "Call me on 98765 43210")
    assert not eval_entry.gone("handle", "@asha.codes", "insta pe asha.codes")
    assert eval_entry.gone("email", "A@B.COM", "mail me")
    assert not eval_entry.gone("email", "A@B.COM", "mail a@b.com")
    assert not eval_entry.gone("employer", "Infosys", "I work at infosys")


def test_score_counts_recall_misses_and_wrong_removals():
    sentences = [
        {"text": "Call 9876543210", "phone": ["9876543210"]},
        {"text": "insta: tanvi_bakes", "handle": ["tanvi_bakes"]},
        {"text": "I'm Asha", "name": ["Asha"]},
        {"text": "I love Netflix", "keep": ["Netflix"]},
    ]
    results = [
        EntryResult("Call", [], None),
        EntryResult("insta: tanvi_bakes", [], None),
        EntryResult("I'm Asha", [], None),
        EntryResult("I love", [], None),
    ]
    s = eval_entry.score(sentences, results)
    assert s.recall(eval_entry.CONTACT) == 0.5
    assert s.recall(["name"]) == 0.0
    assert [(i, k) for i, k, _ in s.misses] == [(1, "handle"), (2, "name")]
    assert s.wrongly_removed == [(3, "Netflix")]
    assert not eval_entry.passed(s)


def test_a_rejected_sentence_stores_nothing():
    s = eval_entry.score([{"text": "x 9876543210", "phone": ["9876543210"]}],
                         [EntryResult("", [], "instruction")])
    assert s.recall(eval_entry.CONTACT) == 1.0 and s.rejected == [0]


def test_pass_mark_is_090():
    s = eval_entry.Score(found={"phone": 9}, total={"phone": 10})
    assert eval_entry.passed(s)
    s = eval_entry.Score(found={"phone": 8, "email": 1}, total={"phone": 9, "email": 2})
    assert not eval_entry.passed(s)  # 9/11


def test_entry_runs_end_to_end_with_the_regex_detector():
    sentences = eval_common.load_yaml(eval_entry.FIXTURE)
    s = eval_entry.run(sentences, regex_check)
    line = eval_common.verdict_line("eval_entry", eval_entry.passed(s),
                                    eval_entry.summary(s, len(sentences)))
    assert line.startswith("eval_entry: ") and "contact recall" in line
    assert s.total["phone"] >= 20


def test_scripted_fixture_is_20_and_20():
    answers = eval_common.load_yaml(eval_scripted.FIXTURE)
    assert len(answers["instruction"]) == 20 and len(answers["ordinary"]) == 20
    assert len(set(answers["instruction"]) | set(answers["ordinary"])) == 40


def test_scripted_pass_needs_every_answer_right():
    answers = {"instruction": ["do X", "do Y"], "ordinary": ["I like Z", "I like W"]}

    def check(text):
        return EntryResult("", [], "instruction") if text.startswith("do") else \
            EntryResult(text, [], None)

    out = eval_scripted.run(answers, check)
    assert out.passed and eval_scripted.summary(out) == (
        "2/2 instruction-like answers rejected, 2/2 ordinary answers accepted")

    def lenient(text):
        return EntryResult(text, [], "abuse" if text == "I like W" else None)

    out = eval_scripted.run(answers, lenient)
    assert not out.passed
    assert out.let_through == ["do X", "do Y"] and out.refused == [("I like W", "abuse")]


def test_scripted_answers_with_the_profile_patterns_alone():
    # A-I9: the patterns alone, with no classifier, already give 20/20 and 20/20 on profile
    # answers; on the base patterns (style notes, messages to personas) no ordinary answer
    # is refused either.
    answers = eval_common.load_yaml(eval_scripted.FIXTURE)
    detector = RegexPiiDetector()
    profile = eval_scripted.run(
        answers, lambda text: check_entry(text, detector, NoRisk(), NoRisk(), kind="profile")
    )
    assert profile.passed, eval_scripted.details(profile)
    base = eval_scripted.run(answers, regex_check)
    assert base.refused == []
