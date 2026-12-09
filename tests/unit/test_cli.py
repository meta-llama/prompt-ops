import pytest
from click.testing import CliRunner


def test_cli_help():
    """Test that the CLI help command works."""
    try:
        from prompt_ops.interfaces.cli import cli
    except ImportError:
        pytest.skip("CLI module not found, skipping test")

    runner = CliRunner()
    result = runner.invoke(cli, ["--help"])
    # Just check that it runs without crashing
    assert "Usage:" in result.output


def test_cli_commands_exist():
    """Test that the expected commands exist in the CLI."""
    try:
        from prompt_ops.interfaces.cli import cli
    except ImportError:
        pytest.skip("CLI module not found, skipping test")

    runner = CliRunner()
    result = runner.invoke(cli, ["--help"])

    # Check for common commands that should be in the help output
    help_text = result.output

    command_candidates = ["migrate", "create"]
    found_commands = [cmd for cmd in command_candidates if cmd in help_text]

    assert len(found_commands) == len(
        command_candidates
    ), f"Expected all commands {command_candidates} to be present, but only found {found_commands}"


def test_get_strategy_explicit_pdo_overrides_default_and_handles_whitespace():
    """Explicit PDO strategy in config must instantiate PDOStrategy regardless of model name."""
    from unittest.mock import MagicMock

    from prompt_ops.core.prompt_strategies import PDOStrategy
    from prompt_ops.interfaces.cli import get_strategy

    task_model = MagicMock()
    prompt_model = MagicMock()
    metric = MagicMock()

    strategy = get_strategy(
        {"strategy": " pdo ", "total_rounds": 10, "num_duels_per_round": 3},
        "meta/llama-4-scout-17b-16e-instruct",
        metric,
        task_model,
        prompt_model,
        task_model_name="meta/llama-4-scout-17b-16e-instruct",
        prompt_model_name="meta/llama-4-scout-17b-16e-instruct",
    )

    assert isinstance(strategy, PDOStrategy)
    assert strategy.pdo_config["total_rounds"] == 10
    assert strategy.pdo_config["num_duels_per_round"] == 3


def test_get_strategy_handles_none_or_legacy_type_config():
    """get_strategy should handle None config and legacy 'type' key safely."""
    from unittest.mock import MagicMock

    from prompt_ops.core.prompt_strategies import BasicOptimizationStrategy, PDOStrategy
    from prompt_ops.interfaces.cli import get_strategy

    task_model = MagicMock()
    prompt_model = MagicMock()
    metric = MagicMock()

    default_strategy = get_strategy(None, "gpt-4o", metric, task_model, prompt_model)
    assert isinstance(default_strategy, BasicOptimizationStrategy)

    legacy_pdo = get_strategy(
        {"type": "PDO"},
        "meta/llama-4-scout-17b-16e-instruct",
        metric,
        task_model,
        prompt_model,
    )
    assert isinstance(legacy_pdo, PDOStrategy)


def test_get_models_from_config_handles_null_optimization_and_pdo(monkeypatch):
    """get_models_from_config should select litellm for pdo and not crash when optimization/strategy is null."""
    from unittest.mock import MagicMock

    from prompt_ops.interfaces import cli as cli_module

    recorded = []

    def fake_setup_model(**kwargs):
        recorded.append(kwargs)
        return MagicMock()

    monkeypatch.setattr(cli_module, "setup_model", fake_setup_model)

    cli_module.get_models_from_config(
        {
            "optimization": {"strategy": "PDO"},
            "model": {"name": "meta/llama-4-scout-17b-16e-instruct"},
        }
    )
    assert recorded[-1]["adapter_type"] == "litellm"

    cli_module.get_models_from_config(
        {"optimization": None, "model": {"name": "meta/llama-4-scout-17b-16e-instruct"}}
    )
    assert recorded[-1]["adapter_type"] == "dspy"

    cli_module.get_models_from_config(
        {
            "optimization": {"strategy": None},
            "model": {"name": "meta/llama-4-scout-17b-16e-instruct"},
        }
    )
    assert recorded[-1]["adapter_type"] == "dspy"
