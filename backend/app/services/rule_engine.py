import re
import json
from pathlib import Path
from typing import Optional, Dict, Any

class RuleEngine:
    def __init__(self):
        self.rules_path = Path(__file__).parent.parent / "demo_data" / "rules.json"
        self.rules = []
        self._load_rules()

    def _load_rules(self):
        try:
            with open(self.rules_path, "r") as f:
                self.rules = json.load(f)
        except Exception as e:
            print(f"Error loading rules.json: {e}")
            self.rules = []

    def scan(self, code: str) -> Optional[Dict[str, Any]]:
        """
        Scans code using regex patterns from the rules database.
        Returns the first matched rule, or None if safe.
        """
        return next(iter(self.scan_all(code)), None)

    def scan_all(self, code):
        """Return each configured rule that still matches, in policy order."""
        return [rule for rule in self.rules if rule.get("pattern")
                and re.search(rule["pattern"], code, re.MULTILINE | re.DOTALL)]
