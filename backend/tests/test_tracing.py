from finagent import tracing


def test_bare_experiment_name_becomes_a_workspace_path_only_on_databricks():
    assert tracing.experiment_name("finagent-poc", "databricks") == "/Shared/finagent-poc"
    assert tracing.experiment_name("/Users/a/x", "databricks") == "/Users/a/x"
    assert tracing.experiment_name("finagent-poc", "sqlite:///mlflow.db") == "finagent-poc"


def test_a_tracing_failure_is_reported_not_hidden(monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(tracing, "SETTINGS", replace(tracing.SETTINGS, tracing=True))
    monkeypatch.setattr(tracing, "_ready", True)
    monkeypatch.setattr(tracing, "_mlflow", None)
    monkeypatch.setattr(tracing, "_error", "ConnectionError: blocked host")
    assert tracing.status() == {"enabled": False, "reason": "ConnectionError: blocked host"}
    with tracing.span("x") as s:
        s.set_outputs({})  # the request path still works
