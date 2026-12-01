import json
import hashlib
import os
import tempfile
import threading
from contextlib import contextmanager
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional

class LedgerPersistenceError(Exception):
    pass

class LedgerService:
    def __init__(self, ledger_path: Optional[Path] = None):
        if ledger_path is not None:
            self.ledger_path = Path(ledger_path)
        else:
            self.ledger_path = Path(__file__).parent.parent / "demo_data" / "ledger_history.json"
        self.lock = threading.RLock()
        self._ensure_ledger_file()

    @contextmanager
    def _writer(self):
        # Lock a stable sibling: replacing the JSON file changes its inode.
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock, open(str(self.ledger_path) + ".lock", "a+b") as lock:
            if os.name == "nt":
                import msvcrt
                if not lock.tell():
                    lock.write(b"0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _write_history(self, rows):
        temp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.ledger_path.parent,
                                             delete=False, suffix=".tmp") as out:
                temp = Path(out.name)
                json.dump(rows, out, indent=2)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self.ledger_path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def _ensure_ledger_file(self):
        with self._writer():
            if not self.ledger_path.exists():
                self._write_history([])

    def clear(self):
        with self._writer():
            self._write_history([])

    def _get_history_strict(self) -> List[Dict[str, Any]]:
        """
        Strictly reads the history from the ledger file. Raises LedgerPersistenceError
        on missing, unreadable, or invalid JSON, or if the root is not a list.
        """
        if not self.ledger_path.exists():
            raise LedgerPersistenceError(f"Ledger file does not exist: {self.ledger_path}")
        try:
            with open(self.ledger_path, "r") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise LedgerPersistenceError(f"Failed to decode ledger JSON: {e}") from e
        except Exception as e:
            raise LedgerPersistenceError(f"Failed to read ledger file: {e}") from e

        if not isinstance(data, list):
            raise LedgerPersistenceError("Invalid ledger format: root must be a list")
        return data

    def get_history(self) -> List[Dict[str, Any]]:
        """
        Returns the history ledger records. Safe version for the UI (swallows exceptions).
        """
        try:
            return self._get_history_strict()
        except Exception:
            return []

    def _compute_record_hash(self, record: Dict[str, Any]) -> str:
        if record.get("comparison_policy") == "exact-utf8/v2":
            data = {key: value for key, value in record.items() if key != "ledger_hash"}
            encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
            return hashlib.sha256(encoded).hexdigest()
        # Retain the hash format used by older history entries.
        record_id = record.get("record_id")
        timestamp = record.get("timestamp")
        orig_hash = record.get("original_code_hash")
        rule_id = record.get("rule_id")
        template_id = record.get("template_id")
        p1_hash = record.get("patch_run_1_hash") or ""
        p2_hash = record.get("patch_run_2_hash") or ""
        gate_decision = record.get("gate_decision")
        reason_code = record.get("reason_code")
        template_version = record.get("template_version")
        template_hash = record.get("template_hash")
        template_postconditions_passed = record.get("template_postconditions_passed")

        postcond_str = ""
        if template_postconditions_passed is not None:
            postcond_str = str(template_postconditions_passed).lower()

        payload = f"{record_id}|{timestamp}|{orig_hash}|{rule_id or ''}|{template_id or ''}|{p1_hash}|{p2_hash}|{gate_decision}|{reason_code or ''}|{template_version or ''}|{template_hash or ''}|{postcond_str}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def generate_record(
        self,
        original_code: str,
        rule_id: Optional[str],
        template_id: Optional[str],
        patch_1: Optional[str],
        patch_2: Optional[str],
        gate_decision: str,
        reason_code: Optional[str] = None,
        template_version: Optional[str] = None,
        template_hash: Optional[str] = None,
        template_postconditions_passed: Optional[bool] = None,
        unresolved_rule_ids: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Generates a cryptographic ledger record of the pipeline run.
        """
        orig_hash = hashlib.sha256((original_code or "").encode("utf-8")).hexdigest()
        p1_hash = hashlib.sha256((patch_1 or "").encode("utf-8")).hexdigest() if patch_1 else ""
        p2_hash = hashlib.sha256((patch_2 or "").encode("utf-8")).hexdigest() if patch_2 else ""

        record_id = str(uuid.uuid4())
        timestamp = datetime.now(timezone.utc).isoformat()

        record = {
            "record_id": record_id,
            "record_state": "candidate",
            "comparison_policy": "exact-utf8/v2",
            "unresolved_rule_ids": list(unresolved_rule_ids or []),
            "timestamp": timestamp,
            "original_code_hash": orig_hash,
            "rule_id": rule_id,
            "template_id": template_id,
            "patch_run_1_hash": p1_hash if patch_1 else None,
            "patch_run_2_hash": p2_hash if patch_2 else None,
            "gate_decision": gate_decision,
            "evidence_persisted": False,
            "reason_code": reason_code,
            "template_version": template_version,
            "template_hash": template_hash,
            "template_postconditions_passed": template_postconditions_passed
        }
        record["ledger_hash"] = self._compute_record_hash(record)
        return record

    def with_state(self, record, **changes):
        changed = {**record, **changes}
        changed["ledger_hash"] = self._compute_record_hash(changed)
        return changed

    def failure_record(self, record):
        decision = "BLOCK" if record["gate_decision"] == "ALLOW" else record["gate_decision"]
        reason = "EVIDENCE_PERSISTENCE_FAILED" if record["gate_decision"] == "ALLOW" else record["reason_code"]
        return self.with_state(record, gate_decision=decision, reason_code=reason,
                               record_state="failed", evidence_persisted=False)

    def save_record(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Publish a final decision only after the pending evidence survives readback."""
        if record["ledger_hash"] != self._compute_record_hash(record):
            raise LedgerPersistenceError("Verification failed: candidate hash mismatch.")
        pending = self.with_state(record, record_state="pending", gate_decision="PENDING",
                                  reason_code="AWAITING_READBACK", evidence_persisted=False)
        final = self.with_state(record, record_state="final", evidence_persisted=True)
        try:
            with self._writer():
                previous = self._get_history_strict()[:49]
                self._write_history([pending, *previous])
                try:
                    saved = self._get_history_strict()
                    if not saved or self._compute_record_hash(saved[0]) != saved[0].get("ledger_hash"):
                        raise LedgerPersistenceError("Verification failed: recomputed ledger hash does not match stored ledger hash.")
                    if saved[0] != pending:
                        raise LedgerPersistenceError("Verification failed: readback differs from this run.")
                    self._write_history([final, *previous])
                except (OSError, ValueError, LedgerPersistenceError) as error:
                    # When storage stays unavailable, the only published row is PENDING.
                    try:
                        self._write_history([self.failure_record(record), *previous])
                    except OSError:
                        pass
                    raise LedgerPersistenceError(str(error)) from error
        except OSError as error:
            raise LedgerPersistenceError(f"Ledger write failed: {error}") from error
        return final

    def record_run(
        self,
        original_code: str,
        rule_id: Optional[str],
        template_id: Optional[str],
        patch_1: Optional[str],
        patch_2: Optional[str],
        gate_decision: str,
        reason_code: Optional[str] = None,
        template_version: Optional[str] = None,
        template_hash: Optional[str] = None,
        template_postconditions_passed: Optional[bool] = None
    ) -> Dict[str, Any]:
        """
        Generates and saves a cryptographic ledger record of the pipeline run.
        """
        record = self.generate_record(
            original_code=original_code,
            rule_id=rule_id,
            template_id=template_id,
            patch_1=patch_1,
            patch_2=patch_2,
            gate_decision=gate_decision,
            reason_code=reason_code,
            template_version=template_version,
            template_hash=template_hash,
            template_postconditions_passed=template_postconditions_passed
        )
        return self.save_record(record)
