import pytest

from sql_agent import check_setup
from sql_agent.config import load_settings

FAKE_KEY = "sk-ant-test-not-a-real-key"


def test_api_key_value_is_never_printed(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    assert check_setup.check_api_key() is True
    assert FAKE_KEY not in capsys.readouterr().out


def test_missing_api_key_fails(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert check_setup.check_api_key() is False


def test_missing_database_fails(tmp_path):
    settings = load_settings({"SQL_AGENT_DB_PATH": str(tmp_path / "missing.db")})
    assert check_setup.check_database(settings) is False
    assert not (tmp_path / "missing.db").exists(), "read-only open must not create the file"


def test_real_database_opens_read_only():
    settings = load_settings({})
    if not settings.db_path.exists():
        pytest.skip("synthea.db not built; run load_csv_to_sqlite.py")
    assert check_setup.check_database(settings) is True


def test_table_count_ignores_sqlite_internal_tables(capsys):
    """ANALYZE writes sqlite_stat1, which should not be counted as one of the data tables."""
    settings = load_settings({})
    if not settings.db_path.exists():
        pytest.skip("synthea.db not built; run python -m sql_agent.load_data")
    assert check_setup.check_database(settings) is True
    assert "18 tables" in capsys.readouterr().out


def _listed(model_id, efforts=("low", "medium", "high", "xhigh", "max"), adaptive=True):
    return {
        "id": model_id,
        "capabilities": {
            "thinking": {"types": {"adaptive": {"supported": adaptive}}},
            "effort": {level: {"supported": level in efforts} for level in ("low", "medium", "high", "xhigh", "max")},
        },
    }


def test_the_catalog_agrees_with_a_model_list_that_offers_everything():
    from sql_agent.models import CATALOG

    assert check_setup.catalog_problems([_listed(option.id) for option in CATALOG]) == []


def test_a_missing_model_or_effort_or_thinking_mode_is_reported():
    from sql_agent.models import CATALOG

    listed = [_listed(option.id) for option in CATALOG if option.id != "claude-sonnet-5-5"]
    listed = [
        _listed(item["id"], efforts=("low", "medium", "high")) if item["id"] == "claude-haiku-5-5" else item
        for item in listed
    ]
    listed = [_listed(item["id"], adaptive=False) if item["id"] == "claude-sonnet-5" else item for item in listed]
    problems = check_setup.catalog_problems(listed)
    assert "claude-sonnet-5-5 is not offered to this API key" in problems
    assert "claude-haiku-5-5 does not accept effort xhigh, max" in problems
    assert "claude-sonnet-5 does not accept adaptive thinking" in problems


MAIL = {
    "SQL_AGENT_SMTP_HOST": "smtp.example.org",
    "SQL_AGENT_SMTP_USERNAME": "sender@example.org",
    "SQL_AGENT_SMTP_PASSWORD": "app password",
    "SQL_AGENT_MAIL_FROM": "sender@example.org",
}


def test_email_off_is_skipped_not_failed(capsys):
    assert check_setup.check_email(offline=False) is True
    assert "[SKIP] Email: off" in capsys.readouterr().out


def test_the_mail_server_is_signed_in_to_and_the_password_never_printed(monkeypatch, capsys):
    for key, value in MAIL.items():
        monkeypatch.setenv(key, value)
    checked = []
    monkeypatch.setattr(check_setup.load_mailer().__class__, "check", lambda self: checked.append(self.host))
    assert check_setup.check_email(offline=False) is True
    out = capsys.readouterr().out
    assert checked == ["smtp.example.org"] and "[PASS] Email: signed in to smtp.example.org:587" in out
    assert "app password" not in out
    assert check_setup.check_email(offline=True) is True and checked == ["smtp.example.org"]


def test_a_refused_mail_sign_in_fails(monkeypatch, capsys):
    for key, value in MAIL.items():
        monkeypatch.setenv(key, value)

    def refuse(self):
        raise check_setup.MailError("SMTPAuthenticationError: (535, 'not accepted')")

    monkeypatch.setattr(check_setup.load_mailer().__class__, "check", refuse)
    assert check_setup.check_email(offline=False) is False
    assert "[FAIL] Email" in capsys.readouterr().out


def test_a_missing_database_warns_when_its_dataset_is_not_the_one_in_use(tmp_path, capsys):
    from sql_agent.datasets.um import UM

    settings = load_settings({"SQL_AGENT_UM_DB_PATH": str(tmp_path / "um.db")})
    assert check_setup.check_database(settings, UM, required=False) is True
    assert check_setup.check_database(settings, UM) is False
    out = capsys.readouterr().out
    assert "[WARN] Database, um" in out and "load_data --dataset um" in out


def test_self_hosted_models_are_left_out_of_the_anthropic_model_list_check():
    from sql_agent.models import CATALOG

    listed = [_listed(option.id) for option in CATALOG if not option.self_hosted]
    assert check_setup.catalog_problems(listed) == []


def test_self_hosted_models_off_are_skipped_not_failed(capsys):
    assert check_setup.check_local_models(load_settings({}), offline=False, ping=True)
    assert "[SKIP] Self-hosted models: off" in capsys.readouterr().out


def test_self_hosted_models_are_checked_on_their_server_without_an_anthropic_key(monkeypatch, capsys):
    from sql_agent import localserver

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    asked = []

    def server(url, model_id):
        asked.append((url, model_id))
        if model_id == "glm-4.7-flash-local":
            raise localserver.LocalServerError("no model called glm-4.7-flash-local")
        return {"server_version": "0.15.2", "parent_model": "qwen3.8:27b-q8_0", "parameter_size": "27.8B", "quantization": "Q8_0"}

    monkeypatch.setattr(check_setup.localserver, "check", server)
    settings = load_settings({"SQL_AGENT_LOCAL_MODEL_URL": "http://127.0.0.1:11435"})
    assert not check_setup.check_local_models(settings, offline=False, ping=False)
    out = capsys.readouterr().out
    assert asked == [("http://127.0.0.1:11435", "qwen3.8-27b-local"), ("http://127.0.0.1:11435", "glm-4.7-flash-local")]
    assert "[PASS] Self-hosted qwen3.8-27b-local: Ollama 0.15.2, qwen3.8:27b-q8_0, 27.8B Q8_0" in out
    assert "[FAIL] Self-hosted glm-4.7-flash-local: no model called glm-4.7-flash-local" in out
    assert check_setup.check_local_models(settings, offline=True, ping=True), "--offline contacts nothing"
