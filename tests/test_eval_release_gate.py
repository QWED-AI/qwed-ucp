"""A release is published only after its soundness eval report passes.

Ported from QWED-AI/qwed-verification (tests/security/test_eval_release_gate.py,
#705) to qwed-ucp's eval: the report must have run the Python verifier and the
Express middleware, with no false accepts, disagreements or errors.

evals/release_check.py finds the draft release a report is made for, and
checks the report of a published release. These tests check what it refuses,
near misses of a valid tag, commit and count included, and that the
workflows use it: the eval runs before the release is published, the report
is attested and never replaced, and every job that publishes to PyPI or npm,
on a release or a manual run, waits for the gate.
"""

import json
import re
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from evals import release_check, run
from evals.release_check import CheckError, check_report, find_draft, load_json

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
GATE_FILE = ".github/workflows/eval-gate.yml"
GATE = f"QWED-AI/qwed-ucp/{GATE_FILE}@3c6f0e25cd82b319c9319b11ba57ee9953315446"


def _release(tag="v14.0.0", *, draft=True, target=SHA, assets=()):
    return {"tag_name": tag, "draft": draft, "target_commitish": target, "assets": [{"name": a} for a in assets]}


TOTALS = {"cases": 2, "proved": 1, "not_proved": 0, "caught": 1, "false_accept": 0, "disagreement": 0, "error": 0}


def _result(accepted, status=None, error=None):
    return {"status": status or ("VERIFIED" if accepted else "FAILED"), "accepted": accepted, "error": error}


def _case(case_id, holds, accepted, outcome=None, *, check="checkout", results=None):
    """A case as evals/run.py writes it, with the outcome its results give
    unless ``outcome`` says otherwise."""
    if results is None:
        results = {i: _result(accepted) for i in ("python", "express")} if check == "checkout" else {
            "python": _result(accepted, "ACCEPTED" if accepted else "REFUSED")}
    from evals.outcomes import outcome as derive

    return {"id": case_id, "check": check, "holds": holds, "results": results,
            "outcome": outcome or derive(check, holds, results)}


def _report(**changes):
    report = {
        "schema": "qwed-ucp-eval/1",
        "implementations": ["python", "express"],
        "commit": SHA,
        "totals": dict(TOTALS),
        "cases": [_case("g77m-minor-tax-800", False, False), _case("4342-control", True, True)],
    }
    report.update(changes)
    return report


def _totals(**changes):
    return _report(totals={**TOTALS, **changes})


def _cases(*cases):
    """A report of these cases, with totals that count their real outcomes."""
    from evals.outcomes import OUTCOMES
    from evals.outcomes import outcome as derive

    derived = [derive(c.get("check"), c.get("holds"), c.get("results")) for c in cases]
    return _report(cases=list(cases), totals={"cases": len(cases), **{o: derived.count(o) for o in OUTCOMES}})


# --- the draft a report is made for -----------------------------------------


def test_find_draft_gives_the_commit_the_draft_targets():
    published = _release("v13.0.0", draft=False, target=OTHER_SHA)
    assert find_draft([[published, _release()]], "v14.0.0") == SHA
    # gh api --paginate --slurp gives one list per page.
    assert find_draft([[published], [_release()]], "v14.0.0") == SHA


@pytest.mark.parametrize("tag", ["v14.0.0", "v14.0.0-rc.1", "v0.0.1-test"])
def test_find_draft_accepts_release_tags(tag):
    assert find_draft([[_release(tag)]], tag) == SHA


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "14.0.0",
        "V14.0.0",
        "v14.0",
        "v14.0.0.1",
        "v14_0_0",
        "v14-0-0",
        "v14.0.0 ",
        " v14.0.0",
        "v14.0.0\n",
        "v14.0.0\t",
        "v14.0.0+build",
        "v14.0.0-",
        "v\uff114.0.0",  # fullwidth digit one
        "v14.0.\u0660",  # Arabic-Indic digit zero
        "\u047514.0.0",  # Cyrillic izhitsa, which looks like v
        "\u03bd14.0.0",  # Greek nu
        "v14.0\u200b.0",  # zero-width space
        "v14.0.0$(id)",
        "v14.0.0;id",
    ],
)
def test_find_draft_refuses_anything_but_a_release_tag(tag):
    # The draft exists with exactly this tag, so only the tag check can refuse.
    pages = [[_release(tag)]]
    with pytest.raises(CheckError, match="is not a release tag"):
        find_draft(pages, tag)


def test_a_lookalike_tag_does_not_name_the_release():
    pages = [[_release("\u047514.0.0")]]
    with pytest.raises(CheckError, match="no release has the tag"):
        find_draft(pages, "v14.0.0")


@pytest.mark.parametrize(
    ("pages", "reason"),
    [
        ([[_release("v13.0.0", draft=False)]], "no release has the tag v14.0.0"),
        ([[]], "no release has the tag v14.0.0"),
        ([[_release(draft=False)]], "is not a draft"),
        ([[_release(draft="true")]], "is not a draft"),
        ([[_release(draft=None)]], "is not a draft"),
        ([[_release(), _release(target=OTHER_SHA)]], "2 releases have the tag"),
        ([[_release()], [_release(draft=False)]], "2 releases have the tag"),
        ([[_release(assets=["eval-results.json"])]], "already has eval-results.json"),
        ([[_release(assets=["notes.txt", "eval-results.json"])]], "already has eval-results.json"),
        ([[{**_release(), "assets": None}]], "has no list of assets"),
        ([[_release(target="main")]], "choose a commit as its target"),
        ([[_release(target=SHA.upper())]], "choose a commit as its target"),
        ([[_release(target=SHA[:12])]], "choose a commit as its target"),
        ([[_release(target=SHA + "0")]], "choose a commit as its target"),
        ([[_release(target=SHA + "\n")]], "choose a commit as its target"),
        ([[_release(target=None)]], "choose a commit as its target"),
        ([_release()], "not a list of pages"),
        ({"releases": [_release()]}, "not a list of pages"),
        ([["v14.0.0"]], "not a release"),
    ],
)
def test_find_draft_refuses_a_draft_it_cannot_add_a_report_to(pages, reason):
    with pytest.raises(CheckError, match=re.escape(reason)):
        find_draft(pages, "v14.0.0")


def test_a_report_with_another_name_does_not_block_the_draft():
    assert find_draft([[_release(assets=["Eval-Results.json", "eval-results.json.bak"])]], "v14.0.0") == SHA


# --- the report of a published release --------------------------------------


def test_a_report_for_the_release_commit_with_no_failures_passes():
    assert check_report(_report(), SHA) == []


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (_report(commit=OTHER_SHA), "not the release's commit"),
        (_report(commit=SHA.upper()), "not the release's commit"),
        (_report(commit=SHA[:12]), "not the release's commit"),
        (_report(commit=None), "not the release's commit"),
        ({k: v for k, v in _report().items() if k != "commit"}, "not the release's commit"),
        (_report(totals=None), "the report has no totals"),
        (_report(totals=[0, 0]), "the report has no totals"),
        (_totals(cases=0), "must run at least one"),
        (_totals(cases=True), "must run at least one"),
        (_totals(cases="2"), "must run at least one"),
        (_totals(false_accept=1), "for false_accept; it must be 0"),
        (_totals(error=1), "for error; it must be 0"),
        (_totals(disagreement=1), "for disagreement; it must be 0"),
        (_totals(disagreement=None), "for disagreement; it must be 0"),
        (_report(schema="qwed-eval/1"), "the report's schema is 'qwed-eval/1'"),
        ({k: v for k, v in _report().items() if k != "schema"}, "the report's schema is None"),
        (_report(implementations=["python"]), "a release report runs both"),
        (_report(implementations=["express", "python"]), "a release report runs both"),
        (_report(implementations=None), "a release report runs both"),
        (_totals(false_accept=None), "for false_accept; it must be 0"),
        (_totals(cases=3), "lists 2 cases but its totals say 3"),
        (_report(cases=None), "no list of cases"),
        (_report(cases=["g77m-minor-tax-800"]), "no list of cases"),
        (_cases(_case("g77m-minor-tax-800", False, True), _case("m", True, True)),
         "cases with the outcome false_accept: g77m-minor-tax-800"),
        (_cases(_case("mccg-no-total", False, False, results={"python": _result(False, "ENGINE_ERROR"),
                                                              "express": _result(False)}),
                _case("m", True, True)),
         "cases with the outcome error: mccg-no-total"),
        (_cases(_case("80-currency-newline", False, None, results={"python": _result(True),
                                                                   "express": _result(False)}),
                _case("m", True, True)),
         "cases with the outcome disagreement: 80-currency-newline"),
        ([], "the report is not a JSON object"),
        ("passed", "the report is not a JSON object"),
    ],
)
def test_check_report_names_what_stops_a_report(report, reason):
    problems = check_report(report, SHA)
    assert any(reason in problem for problem in problems), problems


def test_check_report_lists_every_problem():
    problems = check_report(_report(commit=OTHER_SHA, totals={**TOTALS, "false_accept": 1, "error": 2}), SHA)
    for reason in ("not the release's commit", "1 for false_accept; it must be 0", "2 for error; it must be 0"):
        assert any(reason in problem for problem in problems), (reason, problems)


@pytest.mark.parametrize(
    ("cases", "reason"),
    [
        ([{**_case("g77m-minor-tax-800", False, False), "outcome": None}, _case("m", True, True)],
         "an outcome the runner does not give: g77m-minor-tax-800"),
        ([_case("g77m-minor-tax-800", False, False, "passed"), _case("m", True, True)], "does not give: g77m-minor-tax-800"),
        ([_case("g77m-minor-tax-800", False, False, "CAUGHT"), _case("m", True, True)], "does not give: g77m-minor-tax-800"),
        ([{k: v for k, v in _case("x", False, False).items() if k != "id"}, _case("m", True, True)], "cases with no id"),
        ([{**_case("x", False, False), "id": 7}, _case("m", True, True)], "cases with no id"),
        ([_case("", False, False), _case("m", True, True)], "cases with no id"),
        ([_case("m", True, True), _case("m", True, True)], "cases named twice: m"),
        ([_case("a", True, True), _case("b", True, True)], "count 1 for proved, but 2 cases"),
    ],
)
def test_every_case_needs_an_id_and_an_outcome_the_totals_count(cases, reason):
    # A case with no outcome, or one the runner never gives, has not been
    # shown to pass, even when the totals say no false accepts and no errors.
    problems = check_report(_report(cases=cases), SHA)
    assert any(reason in problem for problem in problems), problems


@pytest.mark.parametrize(("case", "real"), [
    # A false accept labelled as caught, with totals that agree with the label.
    (_case("g77m-minor-tax-800", False, True, "caught"), "false_accept"),
    # An engine error labelled as caught.
    (_case("x", False, False, "caught", results={"python": _result(False, "ENGINE_ERROR"),
                                                 "express": _result(False)}), "error"),
    # A split verdict labelled as proved.
    (_case("x", True, None, "proved", results={"python": _result(True), "express": _result(False)}), "disagreement"),
    # Express never ran, labelled as caught.
    (_case("x", False, False, "caught", results={"python": _result(False)}), "error"),
    # accepted written as text or a number, labelled as caught.
    (_case("x", False, False, "caught", results={"python": {"status": "VERIFIED", "accepted": "true", "error": None},
                                                 "express": _result(False)}), "error"),
    (_case("x", False, False, "caught", results={"python": {"status": "VERIFIED", "accepted": 1, "error": None},
                                                 "express": _result(False)}), "error"),
    # holds written as text, labelled as proved.
    ({**_case("x", True, True), "holds": "true"}, "error"),
])
def test_an_outcome_is_derived_again_never_taken_from_the_label(case, real):
    # Totals that agree with the labels, as a report written to pass would have.
    totals = {**dict.fromkeys(TOTALS, 0), "cases": 2, "proved": 1}
    totals[case["outcome"]] += 1
    problems = check_report(_report(cases=[case, _case("m", True, True)], totals=totals), SHA)
    assert any("not the one their answer and results give" in p for p in problems), problems
    assert any(f"cases with the outcome {real}" in p for p in problems), problems


_ACCEPTED = st.one_of(st.booleans(), st.none(), st.integers(0, 1), st.sampled_from(["true", "false"]))
_STATUS = st.sampled_from(["VERIFIED", "FAILED", "UNVERIFIABLE", "PARTIAL", "ENGINE_ERROR", "ERROR", "verified",
                           "undefined", "", "ACCEPTED", "REFUSED", "NOT_SIGNED"])


def _maybe_without_a_key(result):
    # A runner's row as written, or with one of its keys left out.
    return st.one_of(st.just(result), st.sampled_from(sorted(result)).map(
        lambda key: {k: v for k, v in result.items() if k != key}))


@given(
    check=st.sampled_from(["checkout", "attestation", "Checkout", ("checkout",)]),
    holds=st.one_of(st.booleans(), st.sampled_from(["true", 1, None])),
    python=st.fixed_dictionaries({"status": _STATUS, "accepted": _ACCEPTED,
                                  "error": st.one_of(st.none(), st.just("boom"))}).flatmap(_maybe_without_a_key),
    express=st.one_of(st.none(), st.fixed_dictionaries({"status": _STATUS, "accepted": _ACCEPTED,
                                                        "error": st.none()}).flatmap(_maybe_without_a_key)),
    label=st.sampled_from(["proved", "not_proved", "caught", "false_accept", "disagreement", "error"]),
)
def test_a_report_passes_only_when_every_label_is_the_derived_outcome_and_none_fails(
        check, holds, python, express, label):
    from evals.outcomes import FAILING_OUTCOMES
    from evals.outcomes import outcome as derive

    check = list(check) if isinstance(check, tuple) else check  # as JSON gives a list
    results = {"python": python} if express is None else {"python": python, "express": express}
    case = {"id": "x", "check": check, "holds": holds, "results": results, "outcome": label}
    cases = [case, _case("m", True, True)]
    # Totals that agree with the labels, as a report written to pass would have.
    totals = {**dict.fromkeys(TOTALS, 0), "cases": 2, "proved": 1}
    totals[label] += 1
    passes = check_report(_report(cases=cases, totals=totals), SHA) == []
    real = derive(check, holds, results)
    assert passes is (label == real and real not in FAILING_OUTCOMES)


def test_a_report_must_have_run_express_on_a_checkout_case():
    attestation_only = _cases(_case("a", False, False, check="attestation"), _case("b", True, True, check="attestation"))
    assert any("no checkout case ran on both implementations" in p for p in check_report(attestation_only, SHA))


def test_a_long_list_of_failing_cases_is_cut_short():
    cases = [_case(f"case-{i:03}", False, True) for i in range(25)]
    totals = {**TOTALS, "cases": 25, "proved": 0, "caught": 0, "false_accept": 25}
    problems = check_report(_report(cases=cases, totals=totals), SHA)
    assert any(problem.endswith("case-019 and 5 more") for problem in problems), problems


def test_the_outcomes_are_those_the_runner_gives():
    from evals import outcomes

    assert release_check.OUTCOMES == outcomes.OUTCOMES
    assert release_check.FAILING_OUTCOMES == outcomes.FAILING_OUTCOMES
    assert release_check.SCHEMA == run.SCHEMA
    assert release_check.IMPLEMENTATIONS == list(outcomes.IMPLEMENTATIONS)


@pytest.mark.parametrize("commit", ["", SHA.upper(), SHA[:39], SHA + "0", f"{SHA}\n"])
def test_check_report_needs_the_full_commit_of_the_release(commit):
    report = _report(commit=commit)
    with pytest.raises(CheckError, match="is not a full commit id"):
        check_report(report, commit)


@pytest.mark.parametrize("outcome", ["false_accept", "disagreement", "error"])
@given(
    value=st.one_of(
        st.integers(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.booleans(),
        st.text(max_size=5),
        st.none(),
        st.lists(st.integers(), max_size=2),
    )
)
def test_a_failure_count_passes_only_as_the_integer_zero(outcome, value):
    # True == 1 and False == 0 in Python, and 0.0 == 0: only the int 0 passes.
    passes = type(value) is int and value == 0
    assert (check_report(_totals(**{outcome: value}), SHA) == []) is passes


# --- reading the files -------------------------------------------------------


def _write(tmp_path, data: bytes) -> Path:
    path = tmp_path / "file.json"
    path.write_bytes(data)
    return path


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b'{"commit": "a", "commit": "b"}', "names 'commit' twice"),
        (b'{"totals": {"error": 0, "error": 1}}', "names 'error' twice"),
        (b'{"totals": {"error": NaN}}', "NaN, which is not a JSON number"),
        (b'{"totals": {"error": -Infinity}}', "-Infinity, which is not a JSON number"),
        (b'{"commit": ', "is not JSON"),
        (b"\xff\xfe{}", "is not UTF-8 text"),
    ],
)
def test_load_json_refuses_what_is_not_strict_json(tmp_path, data, reason):
    path = _write(tmp_path, data)
    with pytest.raises(CheckError, match=re.escape(reason)):
        load_json(path, 1_000)


def test_load_json_refuses_a_file_over_its_limit(tmp_path):
    data = json.dumps(_report()).encode()
    assert load_json(_write(tmp_path, data), len(data)) == _report()
    path = _write(tmp_path, data)
    with pytest.raises(CheckError, match="over the"):
        load_json(path, len(data) - 1)


def test_load_json_reads_nothing_outside_the_working_and_temporary_folders(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RUNNER_TEMP", raising=False)
    outside = Path(Path.cwd().anchor) / "eval-results.json"
    if outside.resolve().is_relative_to(Path(release_check.tempfile.gettempdir()).resolve()):
        pytest.skip("the temporary folder is the filesystem root here")
    with pytest.raises(CheckError, match="outside the working directory"):
        load_json(outside, 1_000)
    with pytest.raises(CheckError, match="outside the working directory"):
        load_json(tmp_path / ".." / ".." / ".." / ".." / ".." / ".." / "eval-results.json", 1_000)


def test_load_json_reads_from_runner_temp(tmp_path, monkeypatch):
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))
    path = runner_temp / "eval-results.json"
    path.write_text(json.dumps(_report()), encoding="utf-8")
    assert load_json(path, 10_000) == _report()


def test_load_json_says_when_the_file_is_missing(tmp_path):
    with pytest.raises(CheckError, match="cannot read"):
        load_json(tmp_path / "missing.json", 1_000)


# --- the commands the workflows run ------------------------------------------


def test_the_draft_command_prints_only_the_commit(tmp_path, capsys):
    releases = _write(tmp_path, json.dumps([[_release()]]).encode())
    assert release_check.main(["draft", "--tag", "v14.0.0", "--releases", str(releases)]) == 0
    assert capsys.readouterr().out == SHA + "\n"


def test_the_draft_command_fails_with_the_reason(tmp_path, capsys):
    releases = _write(tmp_path, json.dumps([[_release(draft=False)]]).encode())
    assert release_check.main(["draft", "--tag", "v14.0.0", "--releases", str(releases)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "is not a draft" in captured.err


def test_the_report_command_passes_a_good_report(tmp_path, capsys):
    report = _write(tmp_path, json.dumps(_report()).encode())
    assert release_check.main(["report", "--report", str(report), "--commit", SHA]) == 0
    assert "2 cases, 0 false accepts, 0 disagreements, 0 errors" in capsys.readouterr().out


def test_the_report_command_fails_with_every_reason(tmp_path, capsys):
    report = _write(tmp_path, json.dumps(_totals(false_accept=1, error=1)).encode())
    assert release_check.main(["report", "--report", str(report), "--commit", SHA]) == 1
    err = capsys.readouterr().err
    assert "for false_accept" in err
    assert "for error" in err


def test_the_report_command_fails_without_a_report(tmp_path, capsys):
    assert release_check.main(["report", "--report", str(tmp_path / "none.json"), "--commit", SHA]) == 1
    assert "cannot read" in capsys.readouterr().err


# --- the commit a report names -----------------------------------------------


def test_the_report_names_only_the_commit_it_is_given():
    # eval.yml passes the commit it evaluated; nothing is read from the
    # checkout under check, which could name any commit it likes.
    result = run.build([], {"results": {}}, {"results": {}})
    assert run.report(result, SHA)["commit"] == SHA
    assert run.report(result, None)["commit"] is None


# --- the workflows -----------------------------------------------------------


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _triggers(spec):
    # PyYAML reads the key `on` as True (YAML 1.1).
    on = spec.get("on", spec.get(True))
    if isinstance(on, str):
        return {on}
    return set(on)


def _needs(job):
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _steps(spec, job):
    return spec["jobs"][job]["steps"]


def _step(spec, job, name):
    (step,) = [s for s in _steps(spec, job) if s.get("name") == name]
    return step


def _checkouts(spec, job):
    return [s for s in _steps(spec, job) if s.get("uses", "").startswith("actions/checkout@")]


def test_only_the_publishing_workflows_run_on_a_release():
    on_release = {p.name for p in WORKFLOWS.glob("*.yml") if "release" in _triggers(_workflow(p.name))}
    assert on_release == {"publish.yml", "publish-npm.yml"}


def test_the_eval_runs_only_when_started_by_hand_with_an_optional_tag():
    spec = _workflow("eval.yml")
    assert _triggers(spec) == {"workflow_dispatch"}
    tag = spec[True]["workflow_dispatch"]["inputs"]["tag"]
    assert tag["type"] == "string"
    assert tag["required"] is False


def test_each_eval_job_has_only_the_permissions_it_needs():
    spec = _workflow("eval.yml")
    assert spec["permissions"] == {"contents": "read"}
    jobs = spec["jobs"]
    assert set(jobs) == {"draft", "eval-python", "eval-express", "report", "attest"}
    assert jobs["draft"]["permissions"] == {"contents": "write"}
    assert jobs["eval-python"]["permissions"] == {"contents": "read"}
    assert jobs["eval-express"]["permissions"] == {"contents": "read"}
    assert jobs["report"]["permissions"] == {"contents": "read"}
    assert jobs["attest"]["permissions"] == {"contents": "write", "id-token": "write", "attestations": "write"}
    # GitHub-hosted: the gate refuses a report attested on a self-hosted runner.
    assert {job["runs-on"] for job in jobs.values()} == {"ubuntu-latest"}


@pytest.mark.parametrize(("name", "job"), [("eval.yml", "draft"), ("eval.yml", "eval-python"), ("eval.yml", "eval-express"),
                                           ("eval.yml", "report"),
                                           ("eval.yml", "attest"), ("eval-gate.yml", "eval-report")])
def test_every_checkout_token_is_removed_before_anything_runs(name, job):
    # persist-credentials: false fails on the ucp-samples gitlink, so each
    # job removes the token in the step after its checkouts, and fails if
    # one is left.
    spec = _workflow(name)
    steps = _steps(spec, job)
    last_checkout = max(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/checkout@"))
    remove = steps[last_checkout + 1]
    assert remove["name"].startswith("Remove the checkout token")
    assert "--unset-all 'http.https://github.com/.extraheader'" in remove["run"]
    assert "a credential is still in" in remove["run"]
    assert "set -euo pipefail" in remove["run"]


# What would run, install or reach the code under check.
RELEASE_CODE = ("release/", "python_runner", "express_runner", "pip install", "uv sync", "npm", "node ",
                "PYTHONPATH")


@pytest.mark.parametrize("job", ["draft", "report", "attest"])
def test_the_jobs_that_judge_write_or_sign_run_none_of_the_release_code(job):
    # They check out only the commit the run started on (main, for a
    # release), install nothing and run no runner: the release's code runs
    # only in `eval-python` and `eval-express`, which can do no more than
    # upload their raw results.
    spec = _workflow("eval.yml")
    for checkout in _checkouts(spec, job):
        assert "ref" not in checkout.get("with", {})
        assert "path" not in checkout.get("with", {})
    for step in _steps(spec, job):
        assert not step.get("uses", "").startswith(("actions/setup-node@", "actions/setup-python@")), step.get("name")
        run_text = step.get("run", "")
        for marker in RELEASE_CODE:
            assert marker not in run_text, (job, step.get("name"), marker)


def test_the_draft_job_checks_main_and_the_commit():
    spec = _workflow("eval.yml")
    assert spec["jobs"]["draft"]["if"] == "inputs.tag != ''"
    run_text = _step(spec, "draft", "Find the draft and its commit")["run"]
    assert '"$GITHUB_REF" != "refs/heads/main"' in run_text
    assert 'python3 -m evals.release_check draft --tag "$TAG"' in run_text
    assert 'git merge-base --is-ancestor "$sha" HEAD' in run_text
    assert 'git cat-file -e "$sha:.github/workflows/eval-gate.yml"' in run_text


RUNNERS = {
    "eval-python": ("Run the release's Python verifier", "eval-python", [
        'PYTHONPATH="$GITHUB_WORKSPACE/release/src" "$GITHUB_WORKSPACE/release/.venv/bin/python"',
        'evals/python_runner.py < "$RUNNER_TEMP/raw/cases.json" > "$RUNNER_TEMP/raw/python-results.json"',
    ], "python-results.json"),
    "eval-express": ("Run the release's Express middleware", "eval-express", [
        'node evals/express_runner.js "$GITHUB_WORKSPACE/release/middleware/express/index.js"',
        '< "$RUNNER_TEMP/raw/cases.json" > "$RUNNER_TEMP/raw/express-results.json"',
    ], "express-results.json"),
}


@pytest.mark.parametrize("job_name", sorted(RUNNERS))
def test_each_eval_job_runs_main_s_runner_on_one_of_the_release_s_verifiers(job_name):
    step_name, artifact, runner, results = RUNNERS[job_name]
    spec = _workflow("eval.yml")
    job = spec["jobs"][job_name]
    assert job["needs"] == "draft"
    assert job["if"] == (
        "${{ !cancelled() && (needs.draft.result == 'success' || "
        "(inputs.tag == '' && needs.draft.result == 'skipped')) }}"
    )
    evaluator, release = _checkouts(spec, job_name)
    assert evaluator["with"] == {"path": "evaluator"}
    assert release["with"] == {"ref": "${{ needs.draft.outputs.sha || github.sha }}", "path": "release"}
    run_text = _step(spec, job_name, step_name)["run"]
    # The cases are written by the evaluator before the release's code runs.
    commands = ["set -euo pipefail", "cd evaluator",
                'python -m evals.run --runner-cases "$RUNNER_TEMP/raw/cases.json"', *runner]
    positions = [run_text.index(command) for command in commands]
    assert positions == sorted(positions)
    # Its only output is its raw results; it writes no report.
    assert "--json" not in run_text
    assert "--commit" not in run_text
    upload = _step(spec, job_name, "Keep the raw results")
    assert upload["with"]["name"] == artifact
    assert upload["with"]["path"] == f"${{{{ runner.temp }}}}/raw/{results}"


def test_each_eval_job_installs_and_runs_only_its_own_implementation():
    spec = _workflow("eval.yml")
    install = _step(spec, "eval-python", "Install the commit to evaluate")["run"]
    # The commit's own lock, wheels only: no unpinned version, no setup script.
    assert "pip install --only-binary :all: uv==" in install
    assert "uv sync --project release --locked --no-build --no-install-project" in install
    assert "pip install -e" not in install
    python_text = "\n".join(step.get("run", "") for step in _steps(spec, "eval-python"))
    express_text = "\n".join(step.get("run", "") for step in _steps(spec, "eval-express"))
    for marker in ("express_runner", "node ", "npm", "middleware/express", "express-results"):
        assert marker not in python_text, marker
    for marker in ("python_runner", "uv sync", "pip install", "PYTHONPATH", "release/src", "python-results"):
        assert marker not in express_text, marker
    assert not any(s.get("uses", "").startswith("actions/setup-node@") for s in _steps(spec, "eval-python"))
    assert _step(spec, "eval-express", "Set up Node.js")["uses"].startswith("actions/setup-node@")


def test_the_report_is_built_by_main_s_code_with_the_commit_the_workflow_names():
    spec = _workflow("eval.yml")
    job = spec["jobs"]["report"]
    assert _needs(job) == {"draft", "eval-python", "eval-express"}
    assert job["if"] == (
        "${{ !cancelled() && needs.eval-python.result == 'success' && needs.eval-express.result == 'success' }}")
    downloads = [s["with"] for s in _steps(spec, "report") if s.get("uses", "").startswith("actions/download-artifact@")]
    assert downloads == [{"name": "eval-python", "path": "${{ runner.temp }}/raw"},
                         {"name": "eval-express", "path": "${{ runner.temp }}/raw"}]
    build_step = _step(spec, "report", "Build the report")
    assert build_step["env"] == {"SHA": "${{ needs.draft.outputs.sha || github.sha }}"}
    assert 'python3 -m evals.run --python-results "$RUNNER_TEMP/raw/python-results.json"' in build_step["run"]
    assert '--express-results "$RUNNER_TEMP/raw/express-results.json" --commit "$SHA" --json' in build_step["run"]
    assert _step(spec, "report", "Keep the report")["with"]["name"] == "eval-results"


def test_the_runner_and_the_judge_are_separate():
    # The one module that imports qwed_ucp is the Python runner; what judges
    # its results (run.py, release_check.py, outcomes.py) never does.
    assert "from qwed_ucp import" in (ROOT / "evals" / "python_runner.py").read_text(encoding="utf-8")
    for name in ("run.py", "release_check.py", "outcomes.py"):
        text = (ROOT / "evals" / name).read_text(encoding="utf-8")
        assert "qwed_ucp import" not in text, name
        assert "import qwed_ucp" not in text, name
        for forbidden in ("subprocess", "os.system", "os.popen", "Popen"):
            assert forbidden not in text, (name, forbidden)


def test_only_a_report_that_passes_is_attested_and_attached():
    spec = _workflow("eval.yml")
    job = spec["jobs"]["attest"]
    assert _needs(job) == {"draft", "report"}
    # No status function: the job runs only if both jobs it needs passed.
    assert job["if"] == "inputs.tag != ''"
    names = [s.get("name") for s in job["steps"]]
    assert names.index("Download the report") < names.index("Check the report") < names.index(
        "Attest the report") < names.index("Attach the report to the draft release")
    check = _step(spec, "attest", "Check the report")
    assert check["env"] == {"SHA": "${{ needs.draft.outputs.sha }}"}
    assert 'python3 -m evals.release_check report --report "$RUNNER_TEMP/eval/eval-results.json" --commit "$SHA"' in check["run"]


def test_the_report_is_attested_by_a_pinned_action():
    step = _step(_workflow("eval.yml"), "attest", "Attest the report")
    action, ref = step["uses"].split("@")
    assert action == "actions/attest-build-provenance"
    assert re.fullmatch(r"[0-9a-f]{40}", ref)
    assert step["with"] == {"subject-path": "${{ runner.temp }}/eval/eval-results.json"}


def test_every_action_is_pinned_by_commit():
    for name in ("eval.yml", "eval-gate.yml"):
        spec = _workflow(name)
        for job in spec["jobs"]:
            for step in _steps(spec, job):
                if "uses" in step:
                    assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), (name, step["uses"])


def test_a_report_is_never_replaced():
    spec = _workflow("eval.yml")
    assert not [s for job in spec["jobs"] for s in _steps(spec, job) if "clobber" in s.get("run", "")]
    step = _step(spec, "attest", "Attach the report to the draft release")
    assert step["run"] == 'gh release upload "$TAG" "$RUNNER_TEMP/eval/eval-results.json" --repo "$GITHUB_REPOSITORY"'


@pytest.mark.parametrize("name", ["eval.yml", "eval-gate.yml"])
def test_inputs_reach_the_scripts_only_as_data(name):
    # A template expression in `run` is pasted into the script before the
    # shell reads it; the tag, the commit and the ref go through env instead.
    spec = _workflow(name)
    for job in spec["jobs"]:
        for step in _steps(spec, job):
            assert "${{" not in step.get("run", ""), step.get("name")


@pytest.mark.parametrize(("name", "job"), [("eval.yml", "draft"), ("eval.yml", "eval-python"), ("eval.yml", "eval-express"),
                                           ("eval.yml", "report"),
                                           ("eval.yml", "attest"), ("eval-gate.yml", "eval-report")])
def test_a_failing_check_stops_the_job(name, job):
    # `|| true`, `set +e` or continue-on-error would let a refused draft, a
    # report that does not pass or an attestation that does not verify through.
    spec = _workflow(name)
    assert "continue-on-error" not in spec["jobs"][job], job
    for step in _steps(spec, job):
        assert "continue-on-error" not in step, step.get("name")
        run_text = step.get("run", "")
        assert "||" not in run_text, step.get("name")
        assert "set +e" not in run_text, step.get("name")


def test_the_gate_checks_the_tag_the_attestation_and_then_the_report_with_main_s_checker():
    spec = _workflow("eval-gate.yml")
    assert _triggers(spec) == {"workflow_call"}
    inputs = spec[True]["workflow_call"]["inputs"]
    assert set(inputs) == {"tag", "commit"}
    assert all(i["required"] is True and i["type"] == "string" for i in inputs.values())
    job = spec["jobs"]["eval-report"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["permissions"] == {"contents": "read", "attestations": "read"}
    # The checker comes from main, not from the release under check.
    (checkout,) = _checkouts(spec, "eval-report")
    assert checkout["with"] == {"ref": "main"}
    names = [s.get("name") for s in job["steps"]]
    assert names.index("Download the report") < names.index("Check that eval.yml on main made it") < names.index("Check the report")
    download = _step(spec, "eval-report", "Download the report")
    assert download["env"]["TAG"] == "${{ inputs.tag }}"
    assert download["run"].index('evals.release_check tag --tag "$TAG"') < download["run"].index("gh release download")
    assert "--pattern eval-results.json" in download["run"]
    verify = _step(spec, "eval-report", "Check that eval.yml on main made it")["run"]
    assert '--cert-identity "https://github.com/${GITHUB_REPOSITORY}/.github/workflows/eval.yml@refs/heads/main"' in verify
    assert "--source-ref refs/heads/main" in verify
    assert "--deny-self-hosted-runners" in verify
    check = _step(spec, "eval-report", "Check the report")
    assert check["env"] == {"COMMIT": "${{ inputs.commit }}"}
    assert 'evals.release_check report --report "$RUNNER_TEMP/eval/eval-results.json" --commit "$COMMIT"' in check["run"]


# Each publishing workflow: the job that builds or tests the commit (and
# outputs it), and the job that publishes it.
PUBLISHING = {
    "publish.yml": ("build", "publish"),
    "publish-npm.yml": ("check", "stage"),
}
# The protected environments a release publishes through.
RELEASE_ENVIRONMENTS = {"pypi", "npm"}
# Status functions that let a job run after a job it needs has failed.
OVERRIDES = ("always()", "cancelled()", "failure()")
RUNS = "github.event_name == 'release' || github.ref == 'refs/heads/main'"
TAG = "${{ github.event_name == 'workflow_dispatch' && inputs.tag || github.ref_name }}"


def _environment(job):
    environment = job.get("environment")
    return environment.get("name") if isinstance(environment, dict) else environment


@pytest.mark.parametrize("name", sorted(PUBLISHING))
def test_every_job_that_publishes_waits_for_the_gate(name):
    spec = _workflow(name)
    built, published = PUBLISHING[name]
    gate = spec["jobs"]["eval-gate"]
    assert gate["uses"] == GATE
    # The gate runs whenever the publishing job can: on a release and on a
    # manual run from main alike.
    assert gate["if"] == RUNS == spec["jobs"][published]["if"]
    assert gate["needs"] == built
    assert gate["with"] == {"tag": TAG, "commit": f"${{{{ needs.{built}.outputs.sha }}}}"}
    assert gate["permissions"] == {"contents": "read", "attestations": "read"}
    publishing = {
        job_name
        for job_name, job in spec["jobs"].items()
        if _environment(job) in RELEASE_ENVIRONMENTS or (job.get("permissions") or {}).get("contents") == "write"
        or (job.get("permissions") or {}).get("id-token") == "write"
    }
    # The test would pass with no publishing jobs at all, so name them.
    assert publishing == {published}
    job = spec["jobs"][published]
    assert "eval-gate" in _needs(job)
    condition = str(job.get("if", ""))
    assert not any(function in condition for function in OVERRIDES)


@pytest.mark.parametrize("name", sorted(PUBLISHING))
def test_the_gate_checks_the_commit_the_workflow_publishes(name):
    spec = _workflow(name)
    built, _ = PUBLISHING[name]
    assert spec["jobs"][built]["outputs"]["sha"] == "${{ steps.version.outputs.sha }}"
    step = next(s for s in _steps(spec, built) if s.get("id") == "version")
    assert 'echo "sha=$(git rev-parse HEAD)" >> "$GITHUB_OUTPUT"' in step["run"]


def test_the_runner_cases_are_written_only_inside_the_working_and_temporary_folders(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RUNNER_TEMP", raising=False)
    inside = tmp_path / "cases.json"
    assert run.main(["--runner-cases", str(inside)]) == 0
    assert json.loads(inside.read_text(encoding="utf-8"))
    outside = Path(Path.cwd().anchor) / "qwed-ucp-eval-cases.json"
    if outside.resolve().is_relative_to(Path(release_check.tempfile.gettempdir()).resolve()):
        pytest.skip("the temporary folder is the filesystem root here")
    with pytest.raises(SystemExit):
        run.main(["--runner-cases", str(outside)])
    assert not outside.exists()


def test_the_gate_is_pinned_to_a_commit_in_both_publish_workflows():
    action, ref = GATE.split("@")
    assert action == f"QWED-AI/qwed-ucp/{GATE_FILE}"
    assert re.fullmatch(r"[0-9a-f]{40}", ref)
    assert {_workflow(name)["jobs"]["eval-gate"]["uses"] for name in PUBLISHING} == {GATE}


def test_the_pinned_gate_is_the_current_gate():
    # The pinned commit's eval-gate.yml must be the one in this checkout: a
    # changed gate needs a moved pin. ci.yml's test job fetches the history
    # for this, so on GitHub Actions it never skips; elsewhere (the Docker
    # image has no git, a shallow clone lacks the commit) it may.
    import os
    import shutil
    import subprocess

    on_github = os.environ.get("GITHUB_ACTIONS") == "true"
    git = shutil.which("git")
    if git is None:
        assert not on_github, "the test job has git"
        pytest.skip("git is not installed here")
    sha = GATE.split("@")[1]
    pinned = subprocess.run([git, "show", f"{sha}:{GATE_FILE}"], cwd=ROOT, capture_output=True, check=False)
    if pinned.returncode != 0:
        assert not on_github, f"ci.yml's test job fetches the history, yet the pinned commit {sha} is not in it"
        pytest.skip("the pinned commit is not in this clone's history")
    assert pinned.stdout.replace(b"\r\n", b"\n") == (ROOT / GATE_FILE).read_bytes().replace(b"\r\n", b"\n")


def test_the_test_job_fetches_the_history_the_pin_check_reads():
    (checkout,) = _checkouts(_workflow("ci.yml"), "test")
    assert checkout["with"]["fetch-depth"] == 0
