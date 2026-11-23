from sherlog.redact import REDACTED, Redactor


def test_fixture_secrets_are_removed(logs):
    out = Redactor().redact(logs("leaky_secrets.log"))
    for leaked in ("AKIAIOSFODNN7EXAMPLE", "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "s3cr3tP4ss",
                   "hunter2hunter2", "MIIEowIBAAKCAQEA"):
        assert leaked not in out
    assert REDACTED in out


def test_keeps_structure_around_secret():
    out = Redactor().redact("DATABASE_URL=postgres://admin:s3cr3tP4ss@db:5432/app")
    assert "postgres://admin:" in out and "@db:5432/app" in out


def test_git_sha_and_plain_text_not_redacted(logs):
    out = Redactor().redact(logs("leaky_secrets.log"))
    assert "4f3c2b1a9e8d7c6b5a4f3c2b1a9e8d7c6b5a4f3c" in out
    assert Redactor().redact("tests/test_cart.py::test_total FAILED") == "tests/test_cart.py::test_total FAILED"


def test_known_secret_values_and_extra_patterns():
    r = Redactor(extra_patterns=[r"internal-[a-z0-9]{12}"], known_secrets=["zzTopSecretValue"])
    out = r.redact("x zzTopSecretValue y internal-abcdef123456")
    assert "zzTopSecretValue" not in out and "internal-abcdef123456" not in out


def test_high_entropy_blob():
    blob = "aB3xK9mQ2zL7pW4rT8vY1nC6hJ5dF0gS"
    assert blob not in Redactor().redact(f"value {blob} end")


def test_openai_and_anthropic_keys():
    out = Redactor().redact("sk-ant-api03-abcdefghijklmnopqrstuvwx and sk-proj-abcdefghijklmnopqrstuvwxyz123456")
    assert "abcdefghijklmnop" not in out
