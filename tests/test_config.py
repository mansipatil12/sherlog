from sherlog.config import load_config


def test_defaults(tmp_path):
    c = load_config(tmp_path / "missing.yaml", environ={})
    assert c.fix.min_confidence == 0.8 and c.llm.provider == "anthropic"


def test_yaml_then_env_overrides(tmp_path):
    p = tmp_path / "sherlog.yaml"
    p.write_text("llm: {provider: openai, model: gpt-4o}\nfix: {min_confidence: 0.9}\n")
    c = load_config(p, environ={"SHERLOG_LLM__MODEL": "gpt-4.1", "SHERLOG_FIX__MIN_CONFIDENCE": "0.95",
                                "SHERLOG_SANDBOX__ENABLED": "false", "UNRELATED": "x"})
    assert c.llm.provider == "openai" and c.llm.model == "gpt-4.1"
    assert c.fix.min_confidence == 0.95 and c.sandbox.enabled is False


def test_config_path_from_env(tmp_path):
    p = tmp_path / "other.yaml"
    p.write_text("history_runs: 3\n")
    assert load_config(environ={"SHERLOG_CONFIG": str(p)}).history_runs == 3
