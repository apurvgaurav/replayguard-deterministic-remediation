import ast
import hashlib
import json

from fastapi.testclient import TestClient

from app.main import app, ledger_service
from app.services.ledger import LedgerPersistenceError

client = TestClient(app)
example = 'API_KEY = "samplevalue"'


def scan(code, language="python"):
    result = client.post("/api/scan", json={"code": code, "language": language})
    assert result.status_code == 200
    return result.json()


def test_directives_docstring_and_multiline_future_stay_first():
    source = '#!/usr/bin/env python\n# coding: utf-8\n"""Example module."""\nfrom __future__ import (\n annotations,\n)\n' + example
    data = scan(source)
    assert data["gate_decision"] == "ALLOW"
    compiled = compile(data["remediated_code"], "<fixture>", "exec")
    assert compiled.co_consts[0] == "Example module."
    assert data["remediated_code"].startswith(source[:source.index(example)] + "import os\n")


def test_retains_literal_data_and_exact_line_endings():
    source = '\r\nmessage = """hello  \r\nthere   """\r\n' + example + '\r\n\r\n'
    data = scan(source)
    output = data["remediated_code"]
    assert data["gate_decision"] == "ALLOW"
    assert '"""hello  \r\nthere   """' in output and output.endswith("\r\n\r\n")
    assert "\n" not in output.replace("\r\n", "")
    assert data["comparison"]["run_1_hash"] == hashlib.sha256(output.encode()).hexdigest()
    assert data["ledger_record"]["original_code_hash"] == hashlib.sha256(source.encode()).hexdigest()


def test_text_mention_is_not_a_module_import():
    data = scan('"""import os appears in prose."""\n' + example)
    assert data["gate_decision"] == "ALLOW"
    assert isinstance(ast.parse(data["remediated_code"]).body[1], ast.Import)


def test_template_cannot_modify_assignment_text_inside_a_string():
    data = scan('msg = \'\'\'example:\n'+example+"\n'''")
    assert data["gate_decision"] == "REVIEW"
    assert data["remediated_code"] is None


def test_invalid_python_output_cannot_advance(monkeypatch):
    from app.main import replay_controller
    original = replay_controller.template_engine.apply_remediation
    def incomplete(*args, **kwargs):
        return original(*args, **kwargs) + "\nreturn 1"
    monkeypatch.setattr(replay_controller.template_engine,"apply_remediation",incomplete)
    data = scan(example)
    assert data["gate_decision"] == "BLOCK"
    assert data["reason_code"] == "OUTPUT_INVALID_PYTHON"
    assert data["ledger_record"]["gate_decision"] == "BLOCK"


def test_reports_remaining_rule_after_selected_patch():
    data = scan(example + '\nexample_result = eval("1")')
    assert (data["gate_decision"], data["reason_code"]) == ("REVIEW", "UNRESOLVED_FINDINGS")
    assert data["unresolved_rule_ids"] == data["ledger_record"]["unresolved_rule_ids"] == ["rule_unsafe_eval"]


def test_readback_failure_never_leaves_an_approval(monkeypatch):
    get_rows = ledger_service._get_history_strict
    observed = []
    def fail_on_pending():
        rows = get_rows()
        if rows and rows[0].get("record_state") == "pending":
            observed.append(rows[0])
            raise LedgerPersistenceError("readback unavailable")
        return rows
    monkeypatch.setattr(ledger_service,"_get_history_strict",fail_on_pending)
    response = scan(example)
    stored = get_rows()[0]
    assert observed[0]["gate_decision"] == "PENDING"
    assert observed[0]["record_id"] == stored["record_id"] == response["ledger_record"]["record_id"]
    assert stored == response["ledger_record"]
    assert (stored["gate_decision"],stored["record_state"]) == ("BLOCK","failed")


def test_final_write_failure_leaves_safe_state_with_same_id(monkeypatch):
    original = ledger_service._write_history
    def fail_final(rows):
        if rows[0]["record_state"] != "pending":
            raise OSError("storage unavailable")
        original(rows)
    monkeypatch.setattr(ledger_service,"_write_history",fail_final)
    response = scan(example)
    stored = json.loads(ledger_service.ledger_path.read_text())[0]
    assert stored["record_id"] == response["ledger_record"]["record_id"]
    assert stored["gate_decision"] == "PENDING" and not stored["evidence_persisted"]
    assert response["gate_decision"] == "BLOCK"


def test_unsupported_language_is_explicit():
    data = scan(example,"javascript")
    assert (data["gate_decision"],data["reason_code"]) == ("REVIEW","UNSUPPORTED_LANGUAGE")


def test_legacy_history_remains_readable(use_temp_ledger):
    legacy = {"timestamp":"2026-10-01", "original_code_hash":"abc", "gate_decision":"REVIEW",
              "ledger_hash":"legacy-hash", "reason_code":"NO_RULE_MATCH"}
    use_temp_ledger.write_text(json.dumps([legacy]))
    assert scan(example)["gate_decision"] == "ALLOW"
    history = client.get("/api/ledger").json()
    assert history[1]["ledger_hash"] == "legacy-hash" and history[1]["comparison_policy"] is None
