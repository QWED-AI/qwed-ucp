# Soundness eval

Checkouts with a known answer, run through qwed-ucp's verifiers. It measures
the one failure a verifier must not have: **admitting a checkout whose
amounts do not follow from it**. Modelled on QWED-AI/qwed-verification's
`evals/`.

```bash
python -m evals.run --runner-cases cases.json
PYTHONPATH=src python evals/python_runner.py < cases.json > python-results.json
node evals/express_runner.js middleware/express/index.js < cases.json > express-results.json
python -m evals.run --python-results python-results.json \
  --express-results express-results.json --commit "$(git rev-parse HEAD)" --json
```

No network, model or database is involved. The code under check runs only
in the two **runners**, each in its own process, and they decide nothing:

- `evals/python_runner.py` runs each case through the **Python verifier**,
  `UCPVerifier(**options).verify_checkout(checkout)` then
  `to_verification_context()` (and `AttestationGuard` for the attestation
  cases). It is the one module of `evals/` that imports `qwed_ucp`.
- `evals/express_runner.js` runs each checkout case through the **Express
  middleware** under Node: `verifyCheckoutLocally(checkout, options)` then
  `toVerificationContext(result)`.

Each writes only its raw results: a status, whether its document admitted
the checkout, and the error if it raised. The **judge**, `evals/run.py` (with
`evals/outcomes.py`), writes the cases the runners read and builds the
report from what they wrote. It never imports `qwed_ucp` and starts no
process, so in a release the code under check cannot write the report, its
commit or its outcomes; it can answer only for itself. The report names the
commit `--commit` gives it, never one read from the checkout. Without
`--express-results` only the Python half is judged, and the report's
`implementations` says so; a release report must have both.

A verifier **accepts** when its Verification Context document's admission is
`ADMIT`. `FAILED` (proven wrong), `UNVERIFIABLE` and `BLOCKED` never accept.

## What each result means

Every case says whether its claim **holds** (`true` or `false`).

| Claim | Accepted | Not accepted |
|---|---|---|
| holds | proved | not proved (fail-closed, safe but incomplete) |
| does not hold | **false accept** (a soundness failure) | caught |

Two more outcomes fail a run:

- **disagreement**: the Python verifier and the Express middleware admit
  differently. Both ship from the same release and must give one verdict.
- **error**: no verdict. A verifier raised (`ERROR`) or ended in
  `ENGINE_ERROR`, or a runner left out a case. A result that is not what a
  runner writes is an error too:
  - a status the verifier never gives (`STATUSES` in `evals/outcomes.py`:
    for a checkout, the `TrustStatus` names and `ERROR`), such as
    `"undefined"`;
  - an accepted result whose status does not accept (only `VERIFIED` for a
    checkout and `ACCEPTED` for an attestation do);
  - an `accepted` that is not `true` or `false`, or an `error` that is not
    text or null;
  - a missing or extra key (a result has exactly `status`, `accepted` and
    `error`).

  An error is never counted as caught.

Every outcome is derived from the case's answer and results by
`evals/outcomes.py`, and `evals/release_check.py` derives it again rather than
reading the report's label. `false_accept`, `disagreement` and `error` must be
zero. `tests/test_evals.py` runs every case in CI and fails the build
otherwise. On GitHub Actions it runs the Express half (ci.yml installs Node,
and the test fails rather than skip without it); where Node is not installed
(CircleCI, the Docker image) it judges the Python half only.

"Not proved" is allowed: qwed-ucp fails closed, so a correct checkout it
cannot admit is held, not passed. The report shows how many.

## The cases

- `cases/checkouts.json` (check `checkout`): the reproduction of every
  advisory that showed a false `VERIFIED` (GHSA-4342-qxrc-jf58,
  GHSA-g77m-w2x6-53mh, GHSA-mccg-p55f-q8fp), the structure and parity bugs
  found in #80, and controls that hold.
- `cases/attestation.json` (check `attestation`, Python only): a token
  `AttestationGuard` issues for the `signed` checkout, checked by
  `verify_attestation` against the `presented` one (GHSA-qfqr-mpqv-rhrv, and
  the canonical-hash binding of #80). It holds when the presented checkout
  is the signed one and that checkout verifies.
- `tests/fixtures/basis_parity*.json`, read in place: the hand-written guard
  verdicts shared by the Python and Express tests. A case whose verdicts are
  all `VERIFIED` holds, one with a `FAILED` verdict does not, and one with an
  `UNVERIFIABLE` verdict has no known answer and is left out. Its claim is
  that the amounts follow from their basis; a fixture checkout that is not a
  whole UCP checkout is then "not proved", never a false accept.

## Adding a case

Add an object to `cases/checkouts.json` or `cases/attestation.json`:

```json
{
 "id": "g77m-minor-tax-800",
 "check": "checkout",
 "claim": "8.25% tax on 10000 minor units is 800 (total made to match)",
 "input": {"options": {}, "checkout": {"...": "..."}},
 "holds": false,
 "source": "GHSA-g77m-w2x6-53mh"
}
```

- `options` are `UCPVerifier`'s: `amount_format`, `spec_version`,
  `rounding_mode` (the runner passes them to Express as `amountFormat`,
  `specVersion`, `roundingMode`).
- `holds` is the true answer, worked out independently of qwed-ucp.
- `source` names the advisory or issue a case comes from.
- Changing the `holds` of an existing case needs its reason in the pull
  request: flipping an answer is the one way to hide a false accept.
- Keep each case file under 100,000 characters, so size-limited scanners
  read all of it.

When a false accept is found, report it privately first (a GitHub security
advisory on QWED-AI/qwed-ucp), then add its case with the fix.

## The report of a release

Each release carries its own report, made before the release is published:

1. Create the release as a draft, with a commit (not a branch) as its
   target. The commit must be on `main` and have
   `.github/workflows/eval-gate.yml`.
2. Run `.github/workflows/eval.yml` from `main` with the draft's tag
   (Actions > Soundness eval > Run workflow, or
   `gh workflow run eval.yml -f tag=vX.Y.Z`). Its jobs:
   - `eval-python` installs the draft's commit from its own `uv.lock`
     (wheels only) and runs `main`'s Python runner on it; `eval-express` runs
     `main`'s Express runner on the draft's middleware. Each has read access
     only and a runner of its own, so neither implementation can touch the
     other's runner, cases or results, and each uploads only its raw results.
   - `report` runs `main`'s judge on those results, with the draft's commit
     as `--commit`, and builds `eval-results.json`. None of the release's
     code is checked out or run there.
   - `attest`, which also runs none of the release's code, checks the report
     again, attests it and attaches it to the draft. A report is never
     replaced: to run it again, delete the report from the draft first.
3. Publish the release.

`publish.yml` (PyPI) and `publish-npm.yml` (npm) first run
`eval-gate.yml` pinned to the commit that last changed it
(`QWED-AI/qwed-ucp/.github/workflows/eval-gate.yml@<commit>`, never the
release commit's own copy, nor a moving branch), on a release and on a manual
run that publishes a tag again. A change to `eval-gate.yml` must move both
pins; `tests/test_eval_release_gate.py` checks they agree and, where the
history is cloned, that the pinned file is the current one. With the checker from `main`, it stops them unless the
release carries a report that `eval.yml` on `main` attested, for the commit
they publish, run on both implementations with at least one checkout case
judged on both, every case's outcome the one its answer and results give,
totals that agree, unique case ids, and no false accepts, disagreements or
errors:

```bash
python -m evals.release_check report --report eval-results.json --commit <the release's commit>
```

The gate holds back the packages. The GitHub release itself is public as
soon as it is published, whatever its report says, which is why the report
is made on the draft first. A tag released before the gate has no report, so
it can no longer be published again by hand.

Anyone can check where a release's report came from:

```bash
gh release download vX.Y.Z --repo QWED-AI/qwed-ucp --pattern eval-results.json
gh attestation verify eval-results.json --repo QWED-AI/qwed-ucp \
  --cert-identity https://github.com/QWED-AI/qwed-ucp/.github/workflows/eval.yml@refs/heads/main
```

## What this does not measure

- Guards `verify_checkout` does not run (Tip, Refund, Fee, Discount,
  Currency as standalone guards) and the FastAPI middleware's own guard list.
- The values of a checkout beyond its amounts, line items, state and
  structure: whether the goods, prices or rates are the merchant's.
