"""Check the public ReplayGuard demo through its controls and exported reports."""

import json
from hashlib import sha256
from time import sleep
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

URL = "https://www.apurvgaurav.ai/replayguard#evaluation"

# Scenario, decision, reason, equal outputs, same template, validation, workspace
CASES = [
    ("Credential remediation", "ALLOW", "EVIDENCE_VERIFIED", True, True, "passed", "patched"),
    ("SQL parameterization", "ALLOW", "EVIDENCE_VERIFIED", True, True, "passed", "patched"),
    ("Replay byte mismatch", "BLOCK", "BYTE_MISMATCH", False, True, "passed", "restored"),
    ("Template identity drift", "BLOCK", "TEMPLATE_ATTESTATION_MISMATCH", True, False, "passed", "original"),
    ("No approved template", "REVIEW", "NO_APPROVED_TEMPLATE", None, None, "not-run", "original"),
    ("Configured validation failure", "REVIEW", "POSTCONDITION_REVIEW", True, True, "failed", "original"),
]


def check_report(report, case):
    label, outcome, reason, equal, same_template, validation, workspace = case

    def check(field, actual, expected):
        if actual != expected:
            raise AssertionError(f"{label}: {field} expected {expected!r}, got {actual!r}")

    decision = report["decision"]
    record = report["localDisposition"]
    check("scenario", report["scenario"]["label"], label)
    check("outcome", decision["outcome"], outcome)
    check("reason", decision["code"], reason)
    check("byte comparison", report["comparison"]["byteEqual"], equal)
    check("template identity", report["template"]["identityMatch"], same_template)
    check("validation", report["postcondition"]["status"], validation)
    check("workspace state", record["workspaceState"], workspace)
    check("approval present", bool(record["approval"]), outcome == "ALLOW")

    runs = [report["runs"][name] for name in ("runOne", "runTwo")]
    expected_text = report["scenario"]["input"]
    if equal is None:
        check("skipped runs", runs, [None, None])
    else:
        outputs = [run["output"].encode("utf-8") for run in runs]
        check("exported bytes match", outputs[0] == outputs[1], equal)
        for run, data in zip(runs, outputs):
            check("output fingerprint", run["sha256"], sha256(data).hexdigest())
        if outcome == "ALLOW":
            expected_text = runs[0]["output"]
    check("local fixture", record["workspace"], expected_text)


def main():
    blocked = []

    def block_counts(route):
        if urlsplit(route.request.url).path.rstrip("/") == "/api/demo-use":
            blocked.append(route.request.method)
            route.abort()
        else:
            route.continue_()

    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(service_workers="block")
        page.route("**/*", block_counts)
        page.goto(URL, wait_until="domcontentloaded")
        panel = page.locator("#evaluation")
        panel.get_by_role("button", name="Technical diligence").click()
        for case in CASES:
            label, outcome, reason = case[:3]
            panel.get_by_role("button", name=label).click()
            expect(panel.get_by_role("checkbox")).not_to_be_checked()
            panel.get_by_role("button", name="Run two-run verification").click()
            expect(panel.get_by_text(reason, exact=True)).to_be_visible()
            with page.expect_download() as download:
                panel.get_by_role("button", name="Download synthetic report").click()
            check_report(json.loads(download.value.path().read_bytes()), case)
            print(f"PASS  {label}  {outcome}  {reason}")
            sleep(1)  # Space runs to respect the evaluator's minimum interval.
        browser.close()
    if blocked:
        raise AssertionError("A completion report was attempted and blocked.")
    print(f"{len(CASES)} checks passed. No completion reports attempted.")


if __name__ == "__main__":
    main()
