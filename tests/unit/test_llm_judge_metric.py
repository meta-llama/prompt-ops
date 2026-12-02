"""Unit tests for LLMJudgeMetric, using DSPy's DummyLM instead of a real model."""

import dspy
import pytest
from dspy.utils import DummyLM

from prompt_ops.core.metrics import DEFAULT_JUDGE_CRITERIA, LLMJudgeMetric
from prompt_ops.interfaces.cli import get_metric


def make_example(**fields):
    """Build a DSPy example whose input key is 'question', like load_dataset does."""
    return dspy.Example(**fields).with_inputs("question")


def last_prompt(lm):
    """Concatenate the messages of the last call made to the LM."""
    return "\n".join(m["content"] for m in lm.history[-1]["messages"])


def test_reference_free_score_is_normalized():
    lm = DummyLM([{"reasoning": "Accurate and concise.", "score": "8"}])
    metric = LLMJudgeMetric(model=lm, use_reference=False)

    gold = make_example(question="Summarize: the cat sat on the mat.")
    pred = dspy.Prediction(answer="A cat sat on a mat.")

    assert metric(gold, pred) == pytest.approx((8 - 1) / 9)
    prompt = last_prompt(lm)
    assert "Summarize: the cat sat on the mat." in prompt
    assert "A cat sat on a mat." in prompt
    assert "[[ ## reference ## ]]" not in prompt


def test_works_without_ground_truth_in_dataset():
    lm = DummyLM([{"reasoning": "Good.", "score": "10"}])
    metric = LLMJudgeMetric(model=lm)

    gold = make_example(question="Write a haiku about rain.")
    pred = dspy.Prediction(answer="Soft rain on the roof")

    assert metric(gold, pred) == pytest.approx(1.0)
    assert "[[ ## reference ## ]]" not in last_prompt(lm)


def test_reference_is_shown_when_available():
    lm = DummyLM([{"reasoning": "Matches.", "score": "6"}])
    metric = LLMJudgeMetric(model=lm, score_range=(1, 5))

    gold = make_example(question="Capital of France?", answer="Paris")
    pred = dspy.Prediction(answer="It is Paris.")

    # 6 is above the 1-5 scale, so it is clamped to 5
    assert metric(gold, pred) == pytest.approx(1.0)
    prompt = last_prompt(lm)
    assert "[[ ## reference ## ]]" in prompt
    assert "Paris" in prompt
    assert "1 (worst) to 5 (best)" in prompt


def test_custom_criteria_and_input_fields():
    lm = DummyLM([{"reasoning": "ok", "score": "3"}])
    metric = LLMJudgeMetric(
        model=lm,
        criteria="The answer must cite the context.",
        input_fields=["question", "context"],
        score_range=(1, 5),
        normalize_to=(0, 10),
    )

    gold = dspy.Example(
        question="Who wrote it?", context="Written by Ada."
    ).with_inputs("question", "context")
    pred = dspy.Prediction(answer="Ada, per the context.")

    assert metric(gold, pred) == pytest.approx(5.0)
    prompt = last_prompt(lm)
    assert "The answer must cite the context." in prompt
    assert DEFAULT_JUDGE_CRITERIA.splitlines()[0] not in prompt
    assert "question: Who wrote it?" in prompt
    assert "context: Written by Ada." in prompt


def test_unparseable_score_returns_minimum():
    lm = DummyLM([{"reasoning": "hmm", "score": "excellent"}])
    metric = LLMJudgeMetric(model=lm)

    gold = make_example(question="q")
    assert metric(gold, dspy.Prediction(answer="a")) == 0.0


def test_judge_errors_return_minimum():
    class FailingLM(DummyLM):
        def __call__(self, *args, **kwargs):
            raise RuntimeError("provider down")

    metric = LLMJudgeMetric(model=FailingLM([]), normalize_to=(0, 1))
    assert metric(make_example(question="q"), "a") == 0.0


def test_plain_string_prediction_and_global_lm():
    lm = DummyLM([{"score": "4"}])
    metric = LLMJudgeMetric(use_chain_of_thought=False, score_range=(0, 4))

    with dspy.context(lm=lm):
        assert metric(make_example(question="q"), "plain answer") == 1.0
    assert "plain answer" in last_prompt(lm)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("7", 7.0),
        ("Score: 7/10", 7.0),
        ("8.5", 8.5),
        (9, 9.0),
        ("-3", 1.0),
        ("42", 10.0),
        ("none", None),
    ],
)
def test_parse_score(raw, expected):
    metric = LLMJudgeMetric(model=DummyLM([]))
    assert metric.parse_score(raw) == expected


def test_invalid_score_range():
    with pytest.raises(ValueError):
        LLMJudgeMetric(model=DummyLM([]), score_range=(5, 5))


def test_get_metric_llm_judge_type():
    lm = DummyLM([])
    config = {
        "metric": {
            "type": "llm_judge",
            "criteria": "Be concise.",
            "use_reference": False,
        }
    }

    metric = get_metric(config, lm)

    assert isinstance(metric, LLMJudgeMetric)
    assert metric.model is lm
    assert metric.criteria == "Be concise."
    assert metric.use_reference is False
