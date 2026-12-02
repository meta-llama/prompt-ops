# Copyright (c) Meta Platforms, Inc. and affiliates.
# All rights reserved.
#
# This source code is licensed under the terms described in the LICENSE file in
# the root directory of this source tree.
"""
Metrics for evaluating prompt optimization performance.

This module contains the base metric class and various implementations
for evaluating the quality of optimized prompts.
"""

import json
import logging
import re
from abc import ABC, abstractmethod
from typing import (
    Any,
    Callable,
    Dict,
    Generic,
    List,
    Optional,
    TypeVar,
    Union,
)

import dspy

from prompt_ops.core.model import ModelAdapter
from prompt_ops.core.utils import extract_value, parse_json
from prompt_ops.core.utils.logging import get_logger

T = TypeVar("T", bound=Any)
U = TypeVar("U", bound=Any)


class MetricBase(ABC, Generic[T, U]):
    """Base class for all optimization metrics.

    This class can be used in two ways:
    1. Return a dictionary of scores (original behavior)
    2. Return a single float score (simplified behavior)

    It also supports different input types, including raw values, dictionaries,
    or structured objects like DSPy examples.
    """

    def __init__(self):
        """Initialize the metric with a logger."""
        self._logger = None

    @property
    def logger(self):
        """Lazy-load logger to avoid initialization overhead."""
        if self._logger is None:
            self._logger = get_logger()
        return self._logger

    @abstractmethod
    def __call__(
        self, gold: T, pred: U, trace: bool = False, **kwargs
    ) -> Union[Dict[str, float], float]:
        """
        Evaluate the prediction against the ground truth.

        Args:
            gold: Ground truth example. Can be a raw value, dictionary, or object
                 with specific attributes (like a DSPy example)
            pred: Predicted example. Can be a raw value, dictionary, or object
                 with specific attributes (like a DSPy example)
            trace: Whether to enable tracing for debugging
            **kwargs: Additional metric-specific parameters

        Returns:
            Either a dictionary containing metric scores or a single float score
        """
        pass

    @property
    def name(self) -> str:
        """Return the name of the metric."""
        return self.__class__.__name__

    # Use the shared extract_value utility from utils module
    # This is aliased here for backward compatibility and convenience
    extract_value = staticmethod(extract_value)


class DSPyMetricAdapter(MetricBase):
    """
    Adapter for DSPy-based metrics with flexible configuration.

    This adapter encapsulates DSPy dependencies and provides a reusable way to evaluate
    predictions using DSPy's LLM interface. It supports both built-in signatures and
    custom configurations for maximum flexibility.

    Args:
        model: DSPy-compatible language model to use for evaluation
        signature_class: Optional custom DSPy Signature class
        signature_name: Name of built-in signature to use (if signature_class not provided)
        input_mapping: Dictionary mapping adapter inputs to signature fields
        output_fields: List of output field names to extract from signature
        score_range: Expected score range from the LLM (min, max)
        normalize_to: Range to normalize scores to (min, max)
        custom_instructions: Optional custom instructions for the signature
    """

    # Built-in signature templates
    SIGNATURES = {
        "similarity": {
            "input_fields": {
                "output": "The predicted answer",
                "ground_truth": "The expected ground truth answer",
            },
            "output_fields": {"score": "Semantic similarity score from 1-10"},
            "instructions": """You are a smart language model that evaluates the similarity between a predicted text and the expected ground truth answer. You do not propose changes to the answer and only critically evaluate the existing answer and provide feedback following the instructions given.

            The following is the response provided by a language model to a prompt:
            {output}

            The expected answer to this prompt is:
            {ground_truth}

            Answer only with an integer from 1 to 10 based on how semantically similar the responses are to the expected answer. where 1 is no semantic similarity at all and 10 is perfect agreement between the responses and the expected answer. On a NEW LINE, give the integer score and nothing more.""",
        },
        "correctness": {
            "input_fields": {
                "output": "The predicted answer",
                "ground_truth": "The expected ground truth answer",
            },
            "output_fields": {"score": "Correctness score from 1-10"},
            "instructions": """You are a smart language model that evaluates the correctness of a predicted answer compared to the expected ground truth. You do not propose changes to the answer and only critically evaluate the existing answer.

            The following is the response provided by a language model to a prompt:
            {output}

            The expected answer to this prompt is:
            {ground_truth}

            Answer only with an integer from 1 to 10 based on how correct the response is compared to the expected answer, where 1 means completely incorrect and 10 means perfectly correct. On a NEW LINE, give the integer score and nothing more.""",
        },
    }

    def __init__(
        self,
        model=None,
        signature_class=None,
        signature_name=None,
        input_mapping=None,
        output_fields=None,
        score_range=(1, 10),
        normalize_to=(0, 1),
        custom_instructions=None,
    ):
        # Handle both raw DSPy models and our ModelAdapter instances
        if isinstance(model, ModelAdapter):
            # If it's a ModelAdapter, we can use its underlying model
            if hasattr(model, "_model"):
                self.model = model._model
            else:
                raise ValueError(
                    "Model adapter does not have an accessible underlying model"
                )
        else:
            # If it's a raw model, use it directly
            self.model = model

        self.signature_class = signature_class
        self.signature_name = signature_name

        # Set default input mapping if not provided
        self.input_mapping = input_mapping or {"pred": "output", "gold": "ground_truth"}

        # Set default output fields if not provided
        self.output_fields = output_fields or ["score"]

        # Set score range and normalization range
        self.score_range = score_range
        self.normalize_to = normalize_to

        # Set custom instructions if provided
        self.custom_instructions = custom_instructions

        # Input field descriptions (used for building custom signatures)
        self.input_field_descriptions = {}

        # Initialize signature template if a built-in name is provided
        if signature_name and signature_name in self.SIGNATURES:
            template = self.SIGNATURES[signature_name]
            self.input_field_descriptions = template["input_fields"]
            if not output_fields:
                self.output_fields = list(template["output_fields"].keys())
            if not custom_instructions:
                self.custom_instructions = template["instructions"]

    def build_custom_signature(self):
        """Build a custom signature class based on configuration."""

        # Define input and output fields
        input_fields = {
            name: dspy.InputField(desc=desc)
            for name, desc in self.input_field_descriptions.items()
        }

        output_fields = {}
        if self.signature_name and self.signature_name in self.SIGNATURES:
            # Use output field descriptions from template
            template = self.SIGNATURES[self.signature_name]
            for name, desc in template["output_fields"].items():
                if name in self.output_fields:
                    output_fields[name] = dspy.OutputField(desc=desc)
        else:
            # Create default output fields
            for name in self.output_fields:
                output_fields[name] = dspy.OutputField(
                    desc=f"Score from {self.score_range[0]}-{self.score_range[1]}"
                )

        # Create signature class dynamically
        attrs = {
            **input_fields,
            **output_fields,
            "__doc__": self.custom_instructions or self._default_instructions(),
        }

        return type("CustomSignature", (dspy.Signature,), attrs)

    def _default_instructions(self):
        """Generate default instructions based on configuration."""
        input_placeholders = "\n\n".join(
            f"{name.capitalize()}: {{{name}}}"
            for name in self.input_field_descriptions.keys()
        )

        output_placeholders = "\n".join(
            f"{name.capitalize()}[{self.score_range[0]}-{self.score_range[1]}]:"
            for name in self.output_fields
        )

        return f"""Evaluate the similarity between the inputs.
Score from {self.score_range[0]}-{self.score_range[1]}, where {self.score_range[0]} means completely different
and {self.score_range[1]} means identical in meaning.

{input_placeholders}

{output_placeholders}"""

    def normalize_score(self, score):
        """Normalize score from score_range to normalize_to range."""
        min_score, max_score = self.score_range
        min_norm, max_norm = self.normalize_to

        # Handle edge cases
        if min_score == max_score:
            return min_norm

        # Normalize the score
        normalized = ((score - min_score) / (max_score - min_score)) * (
            max_norm - min_norm
        ) + min_norm

        # Clamp to the target range
        return max(min_norm, min(max_norm, normalized))

    def __call__(self, gold: Any, pred: Any, trace: bool = False, **kwargs) -> float:
        """
        Evaluate the prediction against the ground truth using DSPy.

        Args:
            gold: Ground truth example
            pred: Predicted example
            trace: Whether to enable tracing

        Returns:
            A float score between normalize_to[0] and normalize_to[1]
        """
        try:
            # Extract values from objects based on input mapping
            inputs = {}
            for adapter_key, sig_key in self.input_mapping.items():
                if adapter_key == "gold":
                    inputs[sig_key] = extract_value(gold, "answer", gold)
                elif adapter_key == "pred":
                    inputs[sig_key] = extract_value(pred, "answer", pred)
                else:
                    # Handle custom mappings
                    inputs[sig_key] = kwargs.get(adapter_key, None)

            if trace:
                for key, value in inputs.items():
                    self.logger.debug(
                        f"\n{key.capitalize()}: {value}"
                    )  # Replaced print with logger.debug

            # Get the signature class to use
            if self.signature_class:
                signature = self.signature_class
            elif self.signature_name and hasattr(dspy, self.signature_name):
                signature = getattr(dspy, self.signature_name)
            else:
                signature = self.build_custom_signature()

            judge = dspy.ChainOfThought(signature)

            with dspy.context(lm=self.model):
                result = judge(**inputs)

            # Extract scores from result
            scores = []
            for field in self.output_fields:
                if hasattr(result, field):
                    # Extract just the numeric score, removing any extra text
                    score_str = "".join(
                        c
                        for c in str(getattr(result, field))
                        if c.isdigit() or c == "."
                    )
                    try:
                        score = float(score_str)
                        scores.append(score)
                    except ValueError:
                        if trace:
                            self.logger.debug(  # Replaced print with logger.debug
                                f"Could not parse score from {field}: {getattr(result, field)}"
                            )

            # Calculate final score (average of all output fields)
            if not scores:
                if trace:
                    self.logger.debug(
                        "No valid scores found in result"
                    )  # Replaced print with logger.debug
                return self.normalize_to[0]

            raw_score = sum(scores) / len(scores)

            # Normalize the score
            final_score = self.normalize_score(raw_score)

            if trace:
                self.logger.debug(
                    f"Raw score: {raw_score}"
                )  # Replaced print with logger.debug
                self.logger.debug(
                    f"Normalized score: {final_score}"
                )  # Replaced print with logger.debug

            return final_score

        except (ValueError, TypeError, KeyError, AttributeError) as e:
            # Expected errors when parsing LLM outputs or accessing attributes
            logging.warning(f"Expected error in DSPyMetricAdapter: {str(e)}")
            if trace:
                self.logger.debug(
                    f"\nExpected error in metric evaluation: {str(e)}"
                )  # Replaced print with logger.debug

            # Return a default score for expected evaluation failures
            return self.normalize_to[0]

        except Exception as e:
            # Unexpected errors that might indicate bugs in the code
            logging.error(f"Unexpected error in DSPyMetricAdapter: {str(e)}")
            if trace:
                self.logger.debug(
                    f"\nUnexpected error in metric: {str(e)}"
                )  # Replaced print with logger.debug
                import traceback

                traceback.print_exc()

            # Still return a default score, but this should be investigated
            return self.normalize_to[0]


DEFAULT_JUDGE_CRITERIA = """Judge how well the response accomplishes the task described in the task input. Consider:
- Correctness: the response is factually accurate and free of errors.
- Relevance and completeness: it addresses everything the task asks for, without unnecessary content.
- Instruction following: it respects any format, length, or style requirements in the task input.
- Clarity: it is well organized and easy to understand.
If a reference answer is provided, use it as guidance for what a good response contains, but do not penalize correct responses that are worded differently."""


class _LLMJudgeSignature(dspy.Signature):
    """You are an impartial evaluator. Score the response to the task using the evaluation criteria. Do not answer the task yourself and do not suggest improvements; only assess the given response."""

    task_input: str = dspy.InputField(desc="The input given to the model")
    response: str = dspy.InputField(desc="The model response to evaluate")
    criteria: str = dspy.InputField(desc="Evaluation criteria and scoring scale")
    score: str = dspy.OutputField(desc="A single number on the scoring scale")


class _LLMJudgeWithReferenceSignature(dspy.Signature):
    """You are an impartial evaluator. Score the response to the task using the evaluation criteria and the reference answer. Do not answer the task yourself and do not suggest improvements; only assess the given response."""

    task_input: str = dspy.InputField(desc="The input given to the model")
    response: str = dspy.InputField(desc="The model response to evaluate")
    reference: str = dspy.InputField(desc="A reference answer for the task")
    criteria: str = dspy.InputField(desc="Evaluation criteria and scoring scale")
    score: str = dspy.OutputField(desc="A single number on the scoring scale")


class LLMJudgeMetric(MetricBase):
    """
    LLM-as-a-judge metric that scores a response against a rubric.

    Unlike ``DSPyMetricAdapter`` with the ``similarity`` signature, this metric
    does not require a ground-truth answer. The judge sees the task input and the
    model response, and scores them against configurable criteria. When the gold
    example contains a reference answer, it is passed to the judge as guidance.
    This makes the metric usable for open-ended tasks (summarization, writing,
    assistants) where no single correct answer exists.

    Args:
        model: Judge model. A DSPy LM, a ``ModelAdapter``, or a LiteLLM model
            name such as ``"openai/gpt-4o-mini"``. If omitted, the LM configured
            globally with ``dspy.configure`` is used.
        criteria: Rubric describing what a good response looks like. Defaults to
            a general rubric covering correctness, relevance, instruction
            following and clarity.
        input_fields: Fields of the gold example shown to the judge as the task
            input. Defaults to the example's input keys, or ``question``.
        output_field: Field of the prediction holding the response.
        reference_field: Field of the gold example holding a reference answer.
        use_reference: Whether to show the reference answer when one exists.
        score_range: Scale the judge scores on, as ``(min, max)``.
        normalize_to: Range the returned score is normalized to.
        use_chain_of_thought: Ask the judge to reason before scoring.

    Example config::

        metric:
          type: llm_judge
          criteria: "The summary is faithful to the text and under 50 words."
          use_reference: false
    """

    def __init__(
        self,
        model: Any = None,
        criteria: Optional[str] = None,
        input_fields: Optional[Union[str, List[str]]] = None,
        output_field: str = "answer",
        reference_field: str = "answer",
        use_reference: bool = True,
        score_range: Union[tuple, list] = (1, 10),
        normalize_to: Union[tuple, list] = (0, 1),
        use_chain_of_thought: bool = True,
    ):
        super().__init__()
        if isinstance(model, ModelAdapter):
            if not hasattr(model, "_model"):
                raise ValueError(
                    "Model adapter does not have an accessible underlying model"
                )
            model = model._model
        elif isinstance(model, str):
            # Allow a separate judge model to be named in YAML config
            model = dspy.LM(model)
        self.model = model

        self.criteria = criteria or DEFAULT_JUDGE_CRITERIA
        if isinstance(input_fields, str):
            input_fields = [input_fields]
        self.input_fields = list(input_fields) if input_fields else None
        self.output_field = output_field
        self.reference_field = reference_field
        self.use_reference = use_reference

        if len(score_range) != 2 or score_range[0] >= score_range[1]:
            raise ValueError(f"Invalid score_range {score_range!r}: need (min, max)")
        if len(normalize_to) != 2:
            raise ValueError(f"Invalid normalize_to {normalize_to!r}: need (min, max)")
        self.score_range = (float(score_range[0]), float(score_range[1]))
        self.normalize_to = (float(normalize_to[0]), float(normalize_to[1]))

        module = dspy.ChainOfThought if use_chain_of_thought else dspy.Predict
        self._judge = module(_LLMJudgeSignature)
        self._judge_with_reference = module(_LLMJudgeWithReferenceSignature)

    @staticmethod
    def _get_field(obj: Any, key: str) -> Any:
        """Return ``obj[key]`` or ``obj.key``, or None when it is missing."""
        if obj is None:
            return None
        if isinstance(obj, dict):
            return obj.get(key)
        outputs = getattr(obj, "outputs", None)
        if isinstance(outputs, dict) and outputs.get(key) is not None:
            return outputs[key]
        try:
            return getattr(obj, key)
        except AttributeError:
            return None

    def _task_input(self, gold: Any) -> str:
        keys = self.input_fields
        if keys is None:
            input_keys = getattr(gold, "_input_keys", None)
            keys = sorted(input_keys) if input_keys else ["question"]
        values = [(k, self._get_field(gold, k)) for k in keys]
        values = [(k, v) for k, v in values if v is not None]
        if not values:
            return "" if gold is None or isinstance(gold, dict) else str(gold)
        if len(values) == 1:
            return str(values[0][1])
        return "\n\n".join(f"{k}: {v}" for k, v in values)

    def _response(self, pred: Any) -> str:
        if isinstance(pred, str):
            return pred
        value = self._get_field(pred, self.output_field)
        if value is None:
            value = extract_value(pred, self.output_field, "")
        return str(value)

    def _criteria_text(self) -> str:
        low, high = (f"{v:g}" for v in self.score_range)
        return (
            f"{self.criteria.strip()}\n\n"
            f"Scoring scale: {low} (worst) to {high} (best). "
            f"Respond with a single number between {low} and {high}."
        )

    def parse_score(self, raw: Any) -> Optional[float]:
        """Extract the first number from the judge output, clamped to score_range."""
        if isinstance(raw, (int, float)):
            score = float(raw)
        else:
            match = re.search(r"-?\d+(?:\.\d+)?", str(raw))
            if not match:
                return None
            score = float(match.group())
        low, high = self.score_range
        return max(low, min(high, score))

    def normalize_score(self, score: float) -> float:
        """Map a score from score_range onto normalize_to."""
        low, high = self.score_range
        norm_low, norm_high = self.normalize_to
        return norm_low + (score - low) / (high - low) * (norm_high - norm_low)

    def __call__(self, gold: Any, pred: Any, trace: bool = False, **kwargs) -> float:
        inputs = {
            "task_input": self._task_input(gold),
            "response": self._response(pred),
            "criteria": self._criteria_text(),
        }
        reference = (
            self._get_field(gold, self.reference_field) if self.use_reference else None
        )
        judge = self._judge
        if reference is not None and str(reference).strip():
            inputs["reference"] = str(reference)
            judge = self._judge_with_reference

        try:
            if self.model is not None:
                with dspy.context(lm=self.model):
                    result = judge(**inputs)
            else:
                result = judge(**inputs)
        except Exception as e:
            logging.warning(f"LLM judge call failed: {e}")
            return self.normalize_to[0]

        score = self.parse_score(getattr(result, "score", None))
        if score is None:
            logging.warning(f"Could not parse a score from judge output: {result!r}")
            return self.normalize_to[0]

        final = self.normalize_score(score)
        if trace:
            logging.debug(
                f"LLM judge raw score {score}, normalized {final}, "
                f"reasoning: {getattr(result, 'reasoning', '')}"
            )
        return final


class ExactMatchMetric(MetricBase):
    """
    Evaluates predictions by checking for exact string matches.

    This metric compares the prediction and ground truth strings
    and returns 1.0 if they match exactly, 0.0 otherwise.
    """

    def __init__(self, case_sensitive: bool = True, strip_whitespace: bool = True):
        """
        Initialize the exact match metric.

        Args:
            case_sensitive: Whether to perform case-sensitive matching
            strip_whitespace: Whether to strip whitespace before comparing
        """
        super().__init__()
        self.case_sensitive = case_sensitive
        self.strip_whitespace = strip_whitespace

    def __call__(
        self, gold: Any, pred: Any, trace: bool = False, **kwargs
    ) -> Union[Dict[str, float], float]:
        """
        Check if prediction exactly matches ground truth.

        Args:
            gold: Ground truth string or object with a string representation
            pred: Predicted string or object with a string representation
            trace: Whether to print detailed information

        Returns:
            Dictionary with 'exact_match' score (1.0 for match, 0.0 for mismatch)
        """
        gold_str = str(gold)
        pred_str = str(pred)

        if self.strip_whitespace:
            gold_str = gold_str.strip()
            pred_str = pred_str.strip()

        if not self.case_sensitive:
            gold_str = gold_str.lower()
            pred_str = pred_str.lower()

        match = 1.0 if gold_str == pred_str else 0.0

        if trace:
            self.logger.debug(f"Gold: {gold_str}")  # Replaced print with logger.debug
            self.logger.debug(f"Pred: {pred_str}")  # Replaced print with logger.debug
            self.logger.debug(f"Match: {match}")  # Replaced print with logger.debug

        return {"exact_match": match}


def json_evaluation_metric(
    gold: Any, pred: Any, trace: bool = False
) -> Dict[str, float]:
    """
    Evaluates predictions against ground truth using JSON structure comparison.

    This function compares the structure and content of JSON objects and
    calculates precision, recall, and F1 scores.

    Args:
        gold: Ground truth JSON object or string
        pred: Predicted JSON object or string
        trace: Whether to print detailed information

    Returns:
        Dictionary with precision, recall, and F1 scores
    """
    # Parse JSON if needed
    if isinstance(gold, str):
        try:
            gold = json.loads(gold)
        except json.JSONDecodeError:
            if trace:
                get_logger().debug(
                    "Error parsing gold JSON"
                )  # Replaced print with logger.debug
            return {"precision": 0.0, "recall": 0.0, "f1": 0.0}

    if isinstance(pred, str):
        try:
            pred = json.loads(pred)
        except json.JSONDecodeError:
            if trace:
                get_logger().debug(
                    "Error parsing pred JSON"
                )  # Replaced print with logger.debug
            return {"precision": 0.0, "recall": 0.0, "f1": 0.0}

    # Flatten both JSONs into key paths
    def _flatten_keys(obj: Any, prefix: str = "") -> List[str]:
        keys = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                key = f"{prefix}.{k}" if prefix else k
                if isinstance(v, (dict, list)) and v:
                    keys.extend(_flatten_keys(v, key))
                else:
                    keys.append(key)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                key = f"{prefix}[{i}]"
                if isinstance(v, (dict, list)) and v:
                    keys.extend(_flatten_keys(v, key))
                else:
                    keys.append(key)
        else:
            keys.append(prefix)
        return keys

    gold_keys = set(_flatten_keys(gold))
    pred_keys = set(_flatten_keys(pred))

    # Calculate metrics
    true_positives = len(gold_keys.intersection(pred_keys))
    false_positives = len(pred_keys - gold_keys)
    false_negatives = len(gold_keys - pred_keys)

    precision = (
        true_positives / (true_positives + false_positives)
        if (true_positives + false_positives) > 0
        else 0.0
    )
    recall = (
        true_positives / (true_positives + false_negatives)
        if (true_positives + false_negatives) > 0
        else 0.0
    )
    f1 = (
        2 * (precision * recall) / (precision + recall)
        if (precision + recall) > 0
        else 0.0
    )

    if trace:
        logger = get_logger()
        logger.debug(f"Gold keys: {gold_keys}")  # Replaced print with logger.debug
        logger.debug(f"Pred keys: {pred_keys}")  # Replaced print with logger.debug
        logger.debug(f"Precision: {precision:.2f}")  # Replaced print with logger.debug
        logger.debug(f"Recall: {recall:.2f}")  # Replaced print with logger.debug
        logger.debug(f"F1: {f1:.2f}")  # Replaced print with logger.debug

    return {"precision": precision, "recall": recall, "f1": f1}


class FacilityMetric(MetricBase):
    """
    A specialized metric for evaluating facility categorization predictions.

    This metric is based on the evaluation approach in use-cases/facility-support-analyzer/eval.ipynb and
    specifically evaluates JSON predictions with urgency, sentiment, and categories fields.
    """

    def __init__(
        self, output_field: str = "answer", strict_json: bool = False, **kwargs
    ):
        """
        Initialize the FacilityMetric.

        Args:
            output_field: Name of the field containing the ground truth output.
                         This should match the 'golden_output_field' in the adapter config.
            strict_json: Whether to use strict JSON parsing (no code block extraction).
            **kwargs: Additional parameters for customization.
        """
        super().__init__()
        self.output_field = output_field
        self.strict_json = strict_json

    def __call__(
        self, gold: Any, pred: Any, trace: bool = False, **kwargs
    ) -> Union[Dict[str, float], float]:
        """
        Evaluate a prediction against the ground truth.

        Args:
            gold: Ground truth example. Can be a raw value, dictionary, or object
                 with specific attributes
            pred: Predicted example. Can be a raw value, dictionary, or object
            trace: Whether to enable tracing for debugging
            **kwargs: Additional metric-specific parameters

        Returns:
            Either a dictionary containing metric scores (if trace=True) or a single float score
        """
        # Extract ground truth using a priority-based approach
        ground_truth = extract_value(gold, self.output_field)

        # Extract prediction value
        prediction_value = extract_value(pred, "answer") or pred

        # Get the full evaluation results
        results = self.evaluate(ground_truth, prediction_value, **kwargs)

        # Return the full results dictionary if trace is True, otherwise just the total score
        if trace:
            return results
        return float(results.get("total", 0.0))

    def evaluate(self, ground_truth: Any, predictions: Any, **kwargs) -> Dict[str, Any]:
        """
        Evaluate a prediction against the ground truth using the approach from use-cases/facility-support-analyzer/eval.ipynb.

        Args:
            ground_truth: The ground truth
            predictions: The model's prediction
            **kwargs: Additional arguments

        Returns:
            Dictionary with evaluation results
        """
        result = {
            "is_valid_json": False,
            "correct_categories": 0.0,
            "correct_sentiment": False,
            "correct_urgency": False,
        }

        try:
            # Parse JSON
            gt = (
                ground_truth
                if isinstance(ground_truth, dict)
                else (
                    json.loads(ground_truth)
                    if self.strict_json
                    else parse_json(ground_truth)
                )
            )
            pred = (
                predictions
                if isinstance(predictions, dict)
                else (
                    json.loads(predictions)
                    if self.strict_json
                    else parse_json(predictions)
                )
            )
        except (json.JSONDecodeError, ValueError):
            # Invalid JSON, return early with default scores
            result["total"] = 0.0
            return result

        # Mark as valid JSON
        result["is_valid_json"] = True

        # Check if required fields are present
        required_fields = ["categories", "sentiment", "urgency"]
        for field in required_fields:
            if field not in gt or field not in pred:
                result["total"] = 0.0
                return result

        # Evaluate categories field
        try:
            # Calculate percentage of correctly matched category boolean values
            result["correct_categories"] = sum(
                [
                    gt["categories"][k] == pred["categories"][k]
                    for k in gt["categories"].keys()
                ]
            ) / len(gt["categories"])
        except (KeyError, TypeError, ZeroDivisionError):
            result["correct_categories"] = 0.0

        # Evaluate sentiment field
        result["correct_sentiment"] = pred["sentiment"] == gt["sentiment"]

        # Evaluate urgency field
        result["correct_urgency"] = pred["urgency"] == gt["urgency"]

        # Calculate total score as average of all correct_* fields
        correct_fields = [v for k, v in result.items() if k.startswith("correct_")]
        result["total"] = (
            sum(correct_fields) / len(correct_fields) if correct_fields else 0.0
        )

        return result


class StandardJSONMetric(MetricBase):
    """
    A standardized metric for evaluating JSON predictions against ground truth.

    This metric can be configured through YAML to evaluate different aspects of JSON
    predictions, such as field presence, value equality, and structural similarity.
    It supports flexible field mapping and custom scoring logic.
    """

    def __init__(
        self,
        output_fields: Optional[Union[List[str], Dict[str, float]]] = None,
        required_fields: Optional[List[str]] = None,
        nested_fields: Optional[Dict[str, List[str]]] = None,
        field_weights: Optional[Dict[str, float]] = None,
        strict_json: bool = False,
        evaluation_mode: str = "selected_fields_comparison",
        output_field: str = "answer",
        **kwargs,
    ):
        """
        Initialize the StandardJSONMetric.

        Args:
            output_fields: Fields to evaluate. Can be a list of field names or a dict mapping
                   field names to weights.
            required_fields: Fields that must be present for a valid prediction. If not specified,
                           defaults to the same values as output_fields.
            nested_fields: Nested fields to evaluate, with parent field as key and
                          list of child fields as value.
            field_weights: Weights for each field in the evaluation.
            strict_json: Whether to use strict JSON parsing (no code block extraction).
            evaluation_mode: Mode for evaluation ('selected_fields_comparison' or 'full_json_comparison').
            output_field: Name of the field containing the ground truth output.
                         This should match the 'golden_output_field' in the adapter config.
            **kwargs: Additional parameters for customization.
        """
        # Set up evaluation mode
        self.evaluation_mode = evaluation_mode
        if evaluation_mode not in [
            "selected_fields_comparison",
            "full_json_comparison",
        ]:
            raise ValueError(
                f"Invalid evaluation mode: {evaluation_mode}. Must be 'selected_fields_comparison' or 'full_json_comparison'."
            )

        super().__init__()

        # Set up fields to evaluate
        if isinstance(output_fields, dict):
            self.fields = list(output_fields.keys())
            self.field_weights = output_fields
        else:
            self.fields = output_fields or []
            self.field_weights = field_weights or {}

        # Set default weights for fields not explicitly weighted
        for field in self.fields:
            if field not in self.field_weights:
                self.field_weights[field] = 1.0

        # Use fields as the default for required_fields when not specified
        self.required_fields = (
            required_fields if required_fields is not None else self.fields
        )
        self.nested_fields = nested_fields or {}
        self.strict_json = strict_json
        self.output_field = output_field

    def __call__(
        self, gold: Any, pred: Any, trace: bool = False, **kwargs
    ) -> Union[Dict[str, float], float]:
        """
        Evaluate a prediction against the ground truth.

        Args:
            gold: Ground truth example. Can be a raw value, dictionary, or object
                 with specific attributes
            pred: Predicted example. Can be a raw value, dictionary, or object
            trace: Whether to enable tracing for debugging
            **kwargs: Additional metric-specific parameters

        Returns:
            Either a dictionary containing metric scores (if trace=True) or a single float score
        """
        # Extract ground truth using a priority-based approach
        ground_truth = extract_value(gold, self.output_field)

        # Extract prediction value
        prediction_value = extract_value(pred, "answer") or pred

        # Get the full evaluation results
        results = self.evaluate(ground_truth, prediction_value, trace=trace, **kwargs)

        # Return the full results dictionary if trace is True, otherwise just the total score
        if trace:
            return results
        return float(results.get("total", 0.0))

    def flatten_json(self, json_obj: Any, parent: str = "", sep: str = ".") -> dict:
        """
        Recursively flattens a nested JSON object into a dictionary whose keys are the
        paths to each value in the original JSON.

        Args:
            json_obj: The JSON object to flatten
            parent: The parent key (used in recursion)
            sep: The separator to use between nested keys

        Returns:
            A flattened dictionary
        """
        items = {}
        if isinstance(json_obj, dict):
            for key, value in json_obj.items():
                new_key = f"{parent}{sep}{key}" if parent else key
                items.update(self.flatten_json(value, new_key, sep=sep))
        elif isinstance(json_obj, list):
            for i, value in enumerate(json_obj):
                new_key = f"{parent}{sep}{i}" if parent else str(i)
                items.update(self.flatten_json(value, new_key, sep=sep))
        else:
            items[parent] = json_obj
        return items

    def evaluate_flattened(
        self, ground_truth: Any, predictions: Any, **kwargs
    ) -> Dict[str, Any]:
        """
        Evaluate using flattened comparison, similar to DoxMetric.

        Args:
            ground_truth: The ground truth
            predictions: The model's prediction
            **kwargs: Additional arguments

        Returns:
            Dictionary with evaluation results
        """
        result = {
            "is_valid_json": False,
        }

        try:
            # Parse JSON
            gt = (
                ground_truth
                if isinstance(ground_truth, dict)
                else (
                    json.loads(ground_truth)
                    if self.strict_json
                    else parse_json(ground_truth)
                )
            )
            pred = (
                predictions
                if isinstance(predictions, dict)
                else (
                    json.loads(predictions)
                    if self.strict_json
                    else parse_json(predictions)
                )
            )
        except (json.JSONDecodeError, ValueError):
            # Invalid JSON, return early with default scores
            result["total"] = 0.0
            return result

        # Mark as valid JSON
        result["is_valid_json"] = True

        # Flatten both JSONs
        flattened_gt = self.flatten_json(gt)
        flattened_pred = self.flatten_json(pred)

        # Calculate true positives, false positives, and false negatives
        tp = sum(
            1
            for k, v in flattened_gt.items()
            if k in flattened_pred and flattened_pred[k] == v
        )
        fp = sum(1 for k in flattened_pred if k not in flattened_gt)
        fn = sum(1 for k in flattened_gt if k not in flattened_pred)

        # Calculate precision and recall
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0

        # Calculate the average score
        result["precision"] = precision
        result["recall"] = recall
        result["total"] = (precision + recall) / 2 if (precision + recall) > 0 else 0.0

        return result

    def evaluate(self, ground_truth: Any, predictions: Any, **kwargs) -> Dict[str, Any]:
        """
        Evaluate a prediction against the ground truth.

        Args:
            ground_truth: The ground truth
            predictions: The model's prediction
            **kwargs: Additional arguments

        Returns:
            Dictionary with evaluation results
        """
        # Use flattened comparison mode if specified
        if self.evaluation_mode == "full_json_comparison":
            return self.evaluate_flattened(ground_truth, predictions, **kwargs)

        # Otherwise use field-based comparison
        """
        Evaluate a prediction against the ground truth.

        Args:
            ground_truth: The ground truth
            predictions: The model's prediction
            **kwargs: Additional arguments

        Returns:
            Dictionary with evaluation results
        """
        # Initialize result dictionary
        result = {
            "is_valid_json": False,
        }

        # Add field-specific results
        for field in self.fields:
            result[f"correct_{field}"] = False

        # Add nested field results
        for parent_field, child_fields in self.nested_fields.items():
            for child in child_fields:
                result[f"correct_{parent_field}_{child}"] = False

            # Track overall correctness for the parent field
            if child_fields:
                result[f"correct_{parent_field}_overall"] = 0.0

        try:
            # Parse JSON
            gt = (
                ground_truth
                if isinstance(ground_truth, dict)
                else (
                    json.loads(ground_truth)
                    if self.strict_json
                    else parse_json(ground_truth)
                )
            )
            pred = (
                predictions
                if isinstance(predictions, dict)
                else (
                    json.loads(predictions)
                    if self.strict_json
                    else parse_json(predictions)
                )
            )
        except (json.JSONDecodeError, ValueError):
            # Invalid JSON, return early with default scores
            result["total"] = 0.0
            return result

        # Mark as valid JSON
        result["is_valid_json"] = True

        # Check required fields
        missing_required = [
            field for field in self.required_fields if field not in pred
        ]
        result["has_required_fields"] = len(missing_required) == 0

        # Evaluate top-level fields
        for field in self.fields:
            if field in gt and field in pred:
                result[f"correct_{field}"] = gt[field] == pred[field]

        # Evaluate nested fields
        for parent_field, child_fields in self.nested_fields.items():
            if parent_field in gt and parent_field in pred:
                correct_children = 0
                for child in child_fields:
                    # Handle nested dictionaries
                    if isinstance(gt[parent_field], dict) and isinstance(
                        pred[parent_field], dict
                    ):
                        if child in gt[parent_field] and child in pred[parent_field]:
                            is_correct = (
                                gt[parent_field][child] == pred[parent_field][child]
                            )
                            result[f"correct_{parent_field}_{child}"] = is_correct
                            if is_correct:
                                correct_children += 1

                # Calculate overall correctness for the parent field
                if child_fields:
                    result[f"correct_{parent_field}_overall"] = correct_children / len(
                        child_fields
                    )

        # Calculate total score with weights
        total_weight = 0.0
        weighted_sum = 0.0

        # Add top-level field scores
        for field in self.fields:
            key = f"correct_{field}"
            if key in result:
                weight = self.field_weights.get(field, 1.0)
                weighted_sum += float(result[key]) * weight
                total_weight += weight

        # Add nested field overall scores
        for parent_field in self.nested_fields:
            key = f"correct_{parent_field}_overall"
            if key in result:
                weight = self.field_weights.get(parent_field, 1.0)
                weighted_sum += result[key] * weight
                total_weight += weight

        # Calculate final score
        if total_weight > 0:
            result["total"] = weighted_sum / total_weight
        else:
            result["total"] = 0.0

        return result
