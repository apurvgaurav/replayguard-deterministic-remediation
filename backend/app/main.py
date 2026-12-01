import json
from pathlib import Path
from typing import List
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.models import Scenario, ScanRequest, ScanResponse, RuleMatch, ComparisonResult, LedgerRecord
from app.services.rule_engine import RuleEngine
from app.services.replay import ReplayController
from app.services.comparator import ByteComparator
from app.services.gate import MergeGate
from app.services.ledger import LedgerService, LedgerPersistenceError

app = FastAPI(title="ReplayGuard API", description="Deterministic Remediation and Replay Verification Engine")

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # For prototype, allow all origins
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize services
rule_engine = RuleEngine()
replay_controller = ReplayController()
comparator = ByteComparator()
ledger_service = LedgerService()

SCENARIOS_PATH = Path(__file__).parent / "demo_data" / "scenarios.json"

@app.get("/api/scenarios", response_model=List[Scenario])
def get_scenarios():
    try:
        with open(SCENARIOS_PATH, "r") as f:
            return json.load(f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load scenarios: {e}")

@app.post("/api/scan", response_model=ScanResponse)
def scan_code(req: ScanRequest):
    code_input = req.code
    
    # 1. Scan for vulnerability using rule engine
    supported = req.language.strip().lower() in {"python", "python3", "py"}
    matched_rule_dict = rule_engine.scan(code_input) if supported else None
    
    matched_rule = None
    applied_template_id = None
    patch_run_1 = None
    patch_run_2 = None
    is_match = False
    diff_text = None
    size_diff = 0
    run_1_hash = ""
    run_2_hash = ""

    template_version = None
    template_hash = None
    template_postconditions_passed = None

    if matched_rule_dict:
        matched_rule = RuleMatch(**matched_rule_dict)
        rule_id = matched_rule.id

        template_status = {}
        # 2. Run two deterministic remediation passes
        patch_run_1, patch_run_2 = replay_controller.run_replays(
            rule_id=rule_id,
            code=code_input,
            simulate_non_determinism=req.simulate_non_determinism,
            status=template_status
        )

        template_version = template_status.get("template_version")
        template_hash = template_status.get("template_hash")
        template_postconditions_passed = template_status.get("template_postconditions_passed")

        # Check if template was actually applied
        template = replay_controller.template_engine.get_template_for_rule(rule_id)
        if patch_run_1 is not None and template:
            applied_template_id = template.get("id")
        else:
            applied_template_id = None

        # 3. Perform byte-level comparison
        comp_res = comparator.compare(patch_run_1, patch_run_2)
        is_match = comp_res["is_match"]
        diff_text = comp_res["diff"]
        size_diff = comp_res["size_diff_bytes"]
        run_1_hash = comp_res["run_1_hash"]
        run_2_hash = comp_res["run_2_hash"]
    else:
        # If no vulnerability is detected, we don't apply templates or replay
        # But we still compute the original hash for audit
        run_1_hash = comparator.compute_sha256(code_input)
        run_2_hash = run_1_hash
        is_match = True
        diff_text = None
        size_diff = 0

    unresolved = []
    if patch_run_1 is not None:
        unresolved = [rule["id"] for rule in rule_engine.scan_all(patch_run_1)]

    candidate_decision = MergeGate.decide(
        rule_matched=matched_rule is not None,
        template_applied=applied_template_id is not None,
        is_replay_match=is_match,
        evidence_persisted=True,  # Evaluate the candidate; save_record owns finalization.
        template_postconditions_passed=template_postconditions_passed is True,
    )
    if not supported:
        reason_code = "UNSUPPORTED_LANGUAGE"
    elif matched_rule is None:
        reason_code = "NO_RULE_MATCH"
    elif applied_template_id is None:
        reason_code = "NO_TEMPLATE"
    elif template_postconditions_passed is not True:
        reason_code = "TEMPLATE_ATTESTATION_FAILED"
    elif not is_match:
        reason_code = "REPLAY_MISMATCH"
    else:
        # Equal bytes need only one compile. Submitted code is never executed.
        try:
            compile(patch_run_1, "<remediated>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError, OverflowError):
            candidate_decision, reason_code = "BLOCK", "OUTPUT_INVALID_PYTHON"
        else:
            if unresolved:
                candidate_decision, reason_code = "REVIEW", "UNRESOLVED_FINDINGS"
            else:
                reason_code = "EVIDENCE_VERIFIED"

    candidate = ledger_service.generate_record(
        original_code=code_input, rule_id=matched_rule.id if matched_rule else None,
        template_id=applied_template_id, patch_1=patch_run_1, patch_2=patch_run_2,
        gate_decision=candidate_decision, reason_code=reason_code,
        template_version=template_version, template_hash=template_hash,
        template_postconditions_passed=template_postconditions_passed, unresolved_rule_ids=unresolved,
    )
    try:
        ledger_rec_dict = ledger_service.save_record(candidate)
    except LedgerPersistenceError:
        ledger_rec_dict = ledger_service.failure_record(candidate)
    gate_decision = ledger_rec_dict["gate_decision"]
    reason_code = ledger_rec_dict["reason_code"]
    ledger_record = LedgerRecord(**ledger_rec_dict)

    comparison = ComparisonResult(
        is_match=is_match,
        diff=diff_text,
        size_diff_bytes=size_diff,
        run_1_hash=run_1_hash,
        run_2_hash=run_2_hash
    )

    # Generate contextual explanation
    remediated_code = patch_run_1
    explanation = None
    explanations = {
        "EVIDENCE_VERIFIED": "The Python output compiles, the two exact UTF-8 outputs match, all configured findings cleared, and the evidence was committed.",
        "OUTPUT_INVALID_PYTHON": "The generated output did not compile as Python. The gate blocked the change.",
        "UNRESOLVED_FINDINGS": "The patch still matches configured findings. Human review is required.",
        "UNSUPPORTED_LANGUAGE": "This reference implementation checks Python submissions.",
        "NO_RULE_MATCH": "No configured rule matched. The gate requests human review.",
        "NO_TEMPLATE": "Violation detected, but no deterministic remediation template is available. Human review required.",
        "REPLAY_MISMATCH": "Replay mismatch detected. Merge blocked because remediation output was not reproducible.",
        "TEMPLATE_ATTESTATION_FAILED": "The two runs did not satisfy the configured template checks.",
        "EVIDENCE_PERSISTENCE_FAILED": "Ledger persistence failed. Approval was withheld.",
    }
    explanation = explanations[reason_code]

    return ScanResponse(
        original_code=code_input,
        unresolved_rule_ids=unresolved,
        remediated_code=remediated_code,
        patch_run_1=patch_run_1,
        patch_run_2=patch_run_2,
        matched_rule=matched_rule,
        applied_template_id=applied_template_id,
        comparison=comparison,
        ledger_record=ledger_record,
        gate_decision=gate_decision,
        explanation=explanation,
        reason_code=reason_code,
        template_version=template_version,
        template_hash=template_hash,
        template_postconditions_passed=template_postconditions_passed
    )

@app.get("/api/ledger", response_model=List[LedgerRecord])
def get_ledger():
    try:
        history = ledger_service.get_history()
        return [LedgerRecord(**record) for record in history]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load ledger history: {e}")

@app.post("/api/ledger/clear")
def clear_ledger():
    try:
        ledger_service.clear()
        return {"status": "success", "message": "Ledger history cleared"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear ledger history: {e}")

@app.get("/")
def root():
    return {
        "service": "ReplayGuard backend",
        "status": "running",
        "message": "Use /docs for API documentation"
    }

@app.get("/health")
def health():
    return {"status": "ok", "service": "ReplayGuard backend"}

@app.get("/api/health")
def api_health():
    return {"status": "ok", "service": "ReplayGuard backend"}

