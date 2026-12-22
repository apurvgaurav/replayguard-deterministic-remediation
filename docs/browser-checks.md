# ReplayGuard · Six browser checks

[Open the evaluation](https://www.apurvgaurav.ai/replayguard#evaluation) · [Run the optional Python check](#run-all-six-with-playwright) · [Explore the reference API](../README.md)

**Can two runs produce identical code and still be blocked?** Try **Template identity drift**. Both outputs match, but the second run uses a different template version. ReplayGuard blocks the request. Compare that with **Credential remediation**, where both the outputs and the template match.

## Try it in your browser

1. Open the evaluation and select **Technical**. Leave optional completion counting unchecked for testing.
2. Pick a scenario below. Keep the default action and template version. Select **Run two-run verification**.
3. Compare **Byte comparison**, **Template attestation** and **Configured postcondition** with the gate decision. Select **Download synthetic report** to inspect the local JSON receipt.
4. Choose the next scenario. Allow a second between runs.

| Scenario | Output bytes | Decision | What to check |
| --- | --- | --- | --- |
| Credential remediation | Match | **ALLOW** | The first output replaces the local example. |
| SQL parameterization | Match | **ALLOW** | A second template passes validation and records an approval. |
| Replay byte mismatch | Differ | **BLOCK** | The staged change is rolled back and the original input is restored. |
| Template identity drift | Match | **BLOCK** | The template versions differ. The input remains unchanged. |
| No approved template | No outputs | **REVIEW** | Both runs are skipped. The comparison is unavailable. |
| Configured validation failure | Match | **REVIEW** | A required condition fails even though the outputs agree. |

For **Template identity drift**, look for these three values in the downloaded report.

| JSON field | Expected value |
| --- | --- |
| `comparison.byteEqual` | `true` |
| `template.identityMatch` | `false` |
| `decision.code` | `"TEMPLATE_ATTESTATION_MISMATCH"` |

Only the two **ALLOW** cases should create a local approval. The other four should leave `localDisposition.approval` empty. A receipt records the result of a check, including a refusal.

## Run all six with Playwright

The [standalone Python script](../tools/check_browser.py) uses a fresh Chromium session to open the public evaluator. It checks each displayed reason and downloaded report, compares the exported bytes, recomputes output fingerprints and verifies the local approval state. It leaves completion counting off and blocks any attempted completion report. Loading the site still makes normal web requests.

From the repository root, with Python 3.12 and an internet connection, run these commands on macOS or Linux.

```sh
python3 -m venv .venv-browser
source .venv-browser/bin/activate
python -m pip install playwright
python -m playwright install chromium
python tools/check_browser.py
```

On Windows, use `py -3.12 -m venv .venv-browser` and `.\.venv-browser\Scripts\Activate.ps1` in PowerShell for the first two steps.

A passing run ends with `6 checks passed. No completion reports attempted.` Chromium discards the temporary downloads when the script closes the browser. Use the manual steps to keep a report.

## Scope

These checks cover six fixed, synthetic inputs on the hosted browser evaluator. Approvals affect only the browser's local examples. The [Python reference API](../README.md) has its own tests and reason codes. The separate [500-example research benchmark](https://doi.org/10.1109/GAISS66401.2026.11779663) measures a different experiment. A passing run here cannot establish production safety or independent adoption.
