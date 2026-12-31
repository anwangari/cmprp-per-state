import re
from decimal import Decimal
from pathlib import Path

import pytest
from llm_fakes import (
    FIRST,
    KEYS,
    MODEL_A,
    MODEL_B,
    PROVIDER_A,
    PROVIDER_B,
    SECOND,
    config_text,
    load,
)

from cmprp.config import DEFAULT_LLM_PATH, ConfigError, load_llm_config
from cmprp.llm import Budget, LLMClient

ROOT = Path(__file__).parents[1]
URL = "http://127.0.0.1:9/v1"


def problems(folder: Path, text: str) -> list[str]:
    with pytest.raises(ConfigError) as caught:
        load(folder, text)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert str(caught.value) == "; ".join(caught.value.problems)
    return caught.value.problems


def test_loads_typed_values(tmp_path):
    config = load(tmp_path, config_text())
    main, backup = config.models["main"], config.models["backup"]
    assert config.max_cost_usd == Decimal(100)
    assert (main.extracted_by, backup.extracted_by) == (FIRST, SECOND)
    assert main.input_usd_per_mtok == Decimal("2.00")
    assert main.cached_input_usd_per_mtok == Decimal("0.50")
    assert backup.cached_input_usd_per_mtok == backup.input_usd_per_mtok
    for model in (main, backup):
        assert isinstance(model.timeout_seconds, float)
        for name in ("input", "cached_input", "output"):
            assert isinstance(getattr(model, f"{name}_usd_per_mtok"), Decimal)


def test_prices_are_read_as_exact_decimals(tmp_path):
    config = load(tmp_path, config_text(URL, ("= 2.00", "= 0.1"), ("= 100", "= 0.3")))
    assert config.models["main"].input_usd_per_mtok == Decimal("0.1")
    assert config.max_cost_usd == Decimal("0.3")


def test_fallback_is_optional(tmp_path):
    config = load(tmp_path, config_text(URL, ('fallback = "backup"', "")))
    assert "fallback" not in config.roles


def test_zero_price_is_allowed(tmp_path):
    config = load(tmp_path, config_text(URL, ("= 2.00", "= 0"), ("= 100", "= 0.00")))
    assert config.models["main"].input_usd_per_mtok == 0
    assert config.max_cost_usd == 0


REQUIRED = [
    ("max_cost_usd", "run.max_cost_usd"),
    ("base_url", f"providers.{PROVIDER_A}.base_url"),
    ("api_key_env", f"providers.{PROVIDER_A}.api_key_env"),
    ("provider", "models.main.provider"),
    ("model", "models.main.model"),
    ("output_mode", "models.main.output_mode"),
    ("max_tokens_field", "models.main.max_tokens_field"),
    ("context_tokens", "models.main.context_tokens"),
    ("max_output_tokens", "models.main.max_output_tokens"),
    ("timeout_seconds", "models.main.timeout_seconds"),
    ("input_usd_per_mtok", "models.main.input_usd_per_mtok"),
    ("output_usd_per_mtok", "models.main.output_usd_per_mtok"),
    ("extract", "roles.extract"),
    ("handbook", "roles.handbook"),
]


@pytest.mark.parametrize(("name", "key"), REQUIRED)
def test_missing_setting(tmp_path, name, key):
    text = re.sub(rf"^{name} = .*\n", "", config_text(), count=1, flags=re.MULTILINE)
    assert problems(tmp_path, text) == [f"{key}: missing"]


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("[run]", "[run]\nbogus = 1", "run.bogus"),
        ('api_key_env = "FAKE_KEY_A"', "\\g<0>\nbogus = 1", "providers.acmeprov.bogus"),
        ("context_tokens", "bogus = 1\ncontext_tokens", "models.main.bogus"),
        ("[roles]", "[roles]\nbogus = 'main'", "roles.bogus"),
        ("[run]", "[bogus]\n[run]", "bogus"),
    ],
)
def test_unknown_setting(tmp_path, old, new, key):
    new = new.replace("\\g<0>", old)
    assert problems(tmp_path, config_text(URL, (old, new))) == [
        f"{key}: unknown setting"
    ]


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("max_cost_usd = 100", "max_cost_usd = '98765'", "run.max_cost_usd"),
        ("max_cost_usd = 100", "max_cost_usd = -98765", "run.max_cost_usd"),
        ("max_cost_usd = 100", "max_cost_usd = nan", "run.max_cost_usd"),
        ("max_cost_usd = 100", "max_cost_usd = inf", "run.max_cost_usd"),
        ("max_cost_usd = 100", "max_cost_usd = true", "run.max_cost_usd"),
        ("= 2.00", "= -0.01", "models.main.input_usd_per_mtok"),
        ("= 0.50", "= -0.01", "models.main.cached_input_usd_per_mtok"),
        ("= 10.00", "= -0.01", "models.main.output_usd_per_mtok"),
        ("= 1000000", "= 98765.5", "models.main.context_tokens"),
        ("= 1000000", "= -98765", "models.main.context_tokens"),
        ("= 1000000", "= 0", "models.main.context_tokens"),
        ("= 1000\n", "= true\n", "models.main.max_output_tokens"),
        ("seconds = 5", "seconds = -98765", "models.main.timeout_seconds"),
        ("seconds = 5", "seconds = 0", "models.main.timeout_seconds"),
        ("seconds = 5", "seconds = '98765'", "models.main.timeout_seconds"),
        ('"json_schema"', '"98765"', "models.main.output_mode"),
        ('"json_schema"', "['98765']", "models.main.output_mode"),
        ('"max_completion_tokens"', '"98765"', "models.main.max_tokens_field"),
        (f'model = "{MODEL_A}"', 'model = ""', "models.main.model"),
        (f'model = "{MODEL_A}"', "model = 98765", "models.main.model"),
        ('extract = "main"', 'extract = "98765"', "roles.extract"),
        ('extract = "main"', "extract = 98765", "roles.extract"),
        ('fallback = "backup"', 'fallback = "98765"', "roles.fallback"),
        (f'"{PROVIDER_A}"', '"98765"', "models.main.provider"),
        # A key pasted where its variable's name belongs is not echoed.
        ('"FAKE_KEY_A"', '"sk-98765"', "providers.acmeprov.api_key_env"),
    ],
)
def test_bad_value_is_named_by_key_and_not_shown(tmp_path, old, new, key):
    (problem,) = problems(tmp_path, config_text(URL, (old, new)))
    assert problem.startswith(f"{key}: ")
    assert "98765" not in problem


def test_lists_every_problem(tmp_path):
    text = config_text(
        URL,
        ("max_cost_usd = 100", ""),
        ("= 2.00", "= -1"),
        ('handbook = "backup"', 'handbook = "nobody"'),
    )
    assert [p.split(":")[0] for p in problems(tmp_path, text)] == [
        "models.main.input_usd_per_mtok",
        "roles.handbook",
        "run.max_cost_usd",
    ]


@pytest.mark.parametrize(
    "text", ["", "run = 1\nproviders = 1\nmodels = 1\nroles = 1", "[models]\nx = 1"]
)
def test_wrong_shape_is_a_config_error(tmp_path, text):
    keys = " ".join(problems(tmp_path, text))
    for section in ("run", "providers", "models", "roles"):
        assert section in keys


@pytest.mark.parametrize("text", ["98765 =", "a = 1\na = 98765", "a = 1e" + "9" * 30])
def test_broken_toml(tmp_path, text):
    (problem,) = problems(tmp_path, text)
    assert problem.endswith("not valid TOML")


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot be read"):
        load_llm_config(tmp_path / "none.toml")


@pytest.mark.parametrize(
    "url",
    [
        "https://api.example.org/v1",
        "http://127.0.0.1:80/v1",
        "http://localhost:1/v1",
        "http://[::1]:1/v1",
    ],
)
def test_allowed_base_url(tmp_path, url):
    config = load(tmp_path, config_text(url))
    assert config.models["main"].provider.base_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.org/v1",
        "http://127.0.0.1.example.org/v1",
        "http://10.0.0.1/v1",
        "ftp://api.example.org",
        "https://user:secret@api.example.org/v1",
        "https://user@api.example.org/v1",
        "https://api.example.org/v1?key=secret",
        "https://api.example.org/v1?",
        "https://api.example.org/v1#x",
        "https://api.example.org:port/v1",
        "https://api.example.org:0/v1",
        "https://api.example.org:00/v1",
        "https://api.example.org:65536/v1",
        "http://127.0.0.1:0/v1",
        "https:///v1",
        "api.example.org/v1",
        "",
    ],
)
def test_rejected_base_url(tmp_path, url):
    text = config_text(URL, (f'"{URL}"', f'"{url}"'))
    (problem,) = problems(tmp_path, text)
    assert problem.startswith(f"providers.{PROVIDER_A}.base_url: must ")
    assert "example" not in problem and "secret" not in problem


@pytest.mark.parametrize("value", [None, "", " ", "k\n", "k k", "kéy"])
def test_unusable_key_names_the_variable(tmp_path, monkeypatch, value):
    config = load(tmp_path, config_text())
    monkeypatch.setenv("FAKE_KEY_A", KEYS["FAKE_KEY_A"])
    monkeypatch.delenv("FAKE_KEY_B", raising=False)
    if value is not None:
        monkeypatch.setenv("FAKE_KEY_B", value)
    with pytest.raises(ConfigError) as caught:
        LLMClient(config, Budget(config.max_cost_usd))
    assert caught.value.problems == [
        "FAKE_KEY_B: unset, empty or not plain ASCII",
    ]


def test_committed_config_chooses_nothing():
    text = DEFAULT_LLM_PATH.read_text()
    assert all(not line or line.startswith("#") for line in text.splitlines())
    with pytest.raises(ConfigError):
        load_llm_config()


def test_committed_config_lists_every_setting(tmp_path):
    """Uncommented, the template lacks only the operator's choices."""
    text = re.sub(
        r"^# (?=\[|\w+ = )", "", DEFAULT_LLM_PATH.read_text(), flags=re.MULTILINE
    )
    keys = [p.split(":")[0] for p in problems(tmp_path, text)]
    assert keys == [
        "models.ALIAS.context_tokens",
        "models.ALIAS.max_output_tokens",
    ]


def test_no_provider_or_model_name_in_code():
    source = "\n".join(p.read_text() for p in (ROOT / "src" / "cmprp").rglob("*.py"))
    for name in (PROVIDER_A, PROVIDER_B, MODEL_A, MODEL_B):
        assert name not in source
    assert not re.search(
        "openai|anthropic|deepseek|gemini|claude|gpt", source, re.IGNORECASE
    )
