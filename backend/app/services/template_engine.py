import ast
import io
import tokenize
import re
import json
import hashlib
from pathlib import Path
from typing import Optional, Dict, Any

def replace_code(pattern, replacement, source, expected):
    """Edit a configured code span only. Preserve unrelated source bytes."""
    matches = list(re.finditer(pattern, source, re.MULTILINE))
    if len(matches) != expected:
        return None
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    protected = [
        (offsets[t.start[0]-1]+t.start[1], offsets[t.end[0]-1]+t.end[1])
        for t in tokenize.generate_tokens(io.StringIO(source).readline)
        if t.type in (tokenize.STRING, tokenize.COMMENT)
    ]
    for match in matches:
        start = match.start() + len(match.group()) - len(match.group().lstrip())
        if any(left <= start < right for left, right in protected):
            return None
    for match in reversed(matches):
        text = match.expand(replacement)
        if "\r\n" in source:
            text = text.replace("\n", "\r\n")
        source = source[:match.start()] + text + source[match.end():]
    return source


def add_module_import(source, statement):
    """Insert after leading directives, the module docstring and future imports."""
    tree = ast.parse(source)
    body = list(tree.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body.pop(0)
    while body and isinstance(body[0], ast.ImportFrom) and body[0].module == "__future__":
        body.pop(0)
    if not body:
        raise ValueError("No statement to remediate")
    module = ast.parse(statement).body[0].names[0].name
    for node in body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            break
        if isinstance(node, ast.Import) and any(n.name == module and n.asname is None for n in node.names):
            return source
    lines = source.splitlines(keepends=True)
    first = body[0]
    line = min([first.lineno] + [d.lineno for d in getattr(first, "decorator_list", [])])
    # A future import or docstring can share a physical line with the first statement.
    if first.col_offset and line == first.lineno:
        raise ValueError("Ambiguous module preamble")
    newline = "\r\n" if "\r\n" in source else "\n"
    lines.insert(line - 1, statement + newline)
    return "".join(lines)


class TemplateEngine:
    def __init__(self):
        self.templates_path = Path(__file__).parent.parent / "demo_data" / "templates.json"
        self.templates = []
        self._load_templates()

    def _load_templates(self):
        try:
            with open(self.templates_path, "r") as f:
                self.templates = json.load(f)
        except Exception as e:
            print(f"Error loading templates.json: {e}")
            self.templates = []
    def get_template_for_rule(self, rule_id: str) -> Optional[Dict[str, Any]]:
        for t in self.templates:
            if t.get("rule_id") == rule_id:
                return t
        return None

    def compute_template_hash(self, template: Dict[str, Any]) -> str:
        canonical_json = json.dumps(template, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    def apply_remediation(self, rule_id: str, code: str, status: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """
        Applies a deterministic template replacement to patch the code.
        Prepend imports if they are not already in the file.
        """
        template = self.get_template_for_rule(rule_id)
        if not template:
            return None

        if status is not None:
            status["template_id"] = template.get("id")
            status["template_version"] = template.get("version")
            status["template_hash"] = self.compute_template_hash(template)
            status["template_postconditions_passed"] = False  # Default to False if we fail early

        try:
            search_pattern = template.get("search_pattern", "")
            replace_pattern = template.get("replace_pattern", "")
            expected_primary_count = template.get("expected_match_count", 1)
            additional_imports = template.get("additional_imports", [])

            # 1. Primary replacement using re.subn
            patched_code = replace_code(search_pattern, replace_pattern, code, expected_primary_count)
            if patched_code is None:
                return None

            # 2. Process follow-up replacements if specified
            follow_ups = template.get("follow_up_replacements", [])
            for f in follow_ups:
                f_search = f.get("search_pattern", "")
                f_replace = f.get("replace_pattern", "")
                f_expected = f.get("expected_match_count", 1)
                patched_code = replace_code(f_search, f_replace, patched_code, f_expected)
                if patched_code is None:
                    return None

            # If replacement output is unchanged, fail closed
            if patched_code == code:
                return None

            # 3. Add imports if necessary
            for imp in additional_imports:
                patched_code = add_module_import(patched_code, imp)

            # 4. Postcondition validation
            required_post = template.get("required_postconditions", [])
            for req in required_post:
                if not re.search(req, patched_code, flags=re.MULTILINE):
                    return None

            forbidden_post = template.get("forbidden_postconditions", [])
            for forb in forbidden_post:
                if re.search(forb, patched_code, flags=re.MULTILINE):
                    return None

            if status is not None:
                status["template_postconditions_passed"] = True

            return patched_code
        except Exception:
            # Catch malformed template regex/configuration errors and fail closed
            if status is not None:
                status["template_postconditions_passed"] = False
            return None
