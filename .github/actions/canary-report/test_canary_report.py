#!/usr/bin/env python3
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

"""canary_report.py's reading of runs, jobs and logs, and its keeping of the one issue, against a recorded API."""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import canary_report  # noqa: E402

REPO = "owner/lib"
RUNS = f"/repos/{REPO}/actions/workflows/%s/runs"

# A log as the runner writes it: timestamps, the job's script echoed in colour, then the compiler's error.
S390X_LOG = "\n".join([
    "2026-12-10T21:29:50.3243604Z \x1b[36;1mtrap 'echo \"::error::exit $status\"' ERR\x1b[0m",
    "2026-12-10T21:32:48.9389938Z FAILED: [code=1] test/CMakeFiles/hash.cpp.o ",
    "2026-12-10T21:32:48.9444893Z /home/runner/work/lib/lib/include/keys.hpp:141:41: error: static assertion failed",
    "2026-12-10T21:33:00.0835230Z ##[error]Process completed with exit code 1.",
])
APT_LOG = "\n".join([
    "2026-11-01T05:00:00.0000000Z \x1b[36;1m    echo \"::error::not installed\"\x1b[0m",
    "2026-11-01T05:00:01.0000000Z ##[error]exit 100 at line 14: version=$(candidate \"$package\")",
    "2026-11-01T05:00:01.1000000Z ##[error]Process completed with exit code 100.",
])


def job(job_id, name, conclusion, runner_id=1, steps=None):
    if steps is None:
        steps = [{"name": "Build", "conclusion": "failure" if conclusion == "failure" else "success"}]
    return {"id": job_id, "name": name, "conclusion": conclusion, "runner_id": runner_id, "steps": steps, "html_url": f"https://example/job/{job_id}"}


def run(run_id, conclusion, name="Leg"):
    return {"id": run_id, "name": name, "conclusion": conclusion, "html_url": f"https://example/run/{run_id}"}


class FakeApi:
    def __init__(self, responses=None, logs=None):
        self.responses = responses or {}
        self.logs = logs or {}
        self.writes = []

    def get(self, path, query=None):
        key = (path, (query or {}).get("status"))
        return self.responses.get(key, self.responses.get(path))

    def text(self, path):
        return self.logs.get(path, "")

    def write(self, method, path, body):
        self.writes.append((method, path, body))
        return {"number": 7}


def workflow(api, name, runs, green_total=1):
    api.responses[(RUNS % name, "completed")] = {"workflow_runs": runs}
    api.responses[(RUNS % name, "success")] = {"total_count": green_total}


class FirstError(unittest.TestCase):
    def test_a_compiler_error_wins_over_the_runner_error_after_it(self):
        self.assertEqual(canary_report.first_error(S390X_LOG), "/home/runner/work/lib/lib/include/keys.hpp:141:41: error: static assertion failed")

    def test_the_echoed_script_is_not_an_error(self):
        self.assertEqual(canary_report.first_error(APT_LOG), "exit 100 at line 14: version=$(candidate \"$package\")")

    def test_an_msvc_error_is_a_compiler_error(self):
        log = "2026-12-10T21:00:00.0Z D:\\a\\lib\\lib\\x.cpp(3): error C2065: 'y': undeclared identifier"
        self.assertIn("error C2065", canary_report.first_error(log))

    def test_the_checkout_path_is_dropped(self):
        self.assertEqual(canary_report.shorten("/home/runner/work/lib/lib/include/keys.hpp:1: error: x", REPO), "include/keys.hpp:1: error: x")


class Examine(unittest.TestCase):
    def test_a_green_run(self):
        api = FakeApi()
        workflow(api, "gcc.yml", [run(1, "success")])
        self.assertEqual(canary_report.examine(api, REPO, "gcc.yml", "main").state, "success")

    def test_a_failed_leg_names_its_step_and_error_and_drops_the_gate(self):
        api = FakeApi(logs={f"/repos/{REPO}/actions/jobs/11/logs": S390X_LOG})
        workflow(api, "s390x.yml", [run(1, "failure")], green_total=0)
        api.responses[f"/repos/{REPO}/actions/runs/1/jobs"] = {"jobs": [job(11, "s390x / 15 Debug", "failure"), job(12, "s390x / all", "failure")]}
        result = canary_report.examine(api, REPO, "s390x.yml", "main")
        self.assertEqual(result.state, "failure")
        self.assertTrue(result.never_green)
        self.assertEqual([(leg.name, leg.step, leg.error) for leg in result.failures], [("s390x / 15 Debug", "Build", "include/keys.hpp:141:41: error: static assertion failed")])

    def test_a_job_no_runner_picked_up_is_capacity_and_its_gate_is_not_a_failure(self):
        api = FakeApi()
        workflow(api, "apple-clang.yml", [run(1, "failure")])
        api.responses[f"/repos/{REPO}/actions/runs/1/jobs"] = {"jobs": [job(11, "ladder / Xcode 26.6 Release", "cancelled", runner_id=0, steps=[]), job(12, "ladder / all", "failure")]}
        result = canary_report.examine(api, REPO, "apple-clang.yml", "main")
        self.assertEqual(result.state, "capacity")
        self.assertEqual([leg.name for leg in result.capacity], ["ladder / Xcode 26.6 Release"])
        self.assertEqual(result.failures, [])

    def test_a_run_a_later_dispatch_cancelled_is_skipped_for_the_one_before(self):
        api = FakeApi()
        workflow(api, "gcc.yml", [run(2, "cancelled"), run(1, "success")])
        api.responses[f"/repos/{REPO}/actions/runs/2/jobs"] = {"jobs": [job(21, "gcc / 15 Debug", "cancelled")]}
        self.assertEqual(canary_report.examine(api, REPO, "gcc.yml", "main").state, "success")

    def test_a_gate_alone_red_is_reported(self):
        api = FakeApi()
        workflow(api, "gcc.yml", [run(1, "failure")])
        api.responses[f"/repos/{REPO}/actions/runs/1/jobs"] = {"jobs": [job(11, "gcc / all", "failure")]}
        self.assertEqual([leg.name for leg in canary_report.examine(api, REPO, "gcc.yml", "main").failures], ["gcc / all"])

    def test_a_workflow_that_never_ran(self):
        self.assertEqual(canary_report.examine(FakeApi(), REPO, "ios.yml", "main").state, "none")


def results(*states):
    return [canary_report.Result(f"w{index}.yml", state, failures=[canary_report.Leg("leg", "u")] if state == "failure" else []) for index, state in enumerate(states)]


class KeepIssue(unittest.TestCase):
    def issue(self, failing):
        return [{"number": 3, "body": f"<!-- canary-report: {failing} -->\nold"}]

    def test_a_first_failure_opens_the_issue_and_creates_the_label(self):
        api = FakeApi()
        found = results("success", "failure")
        outcome = canary_report.keep_issue(api, REPO, "canary", found, canary_report.render(found, REPO, "main", "https://github.com"))
        self.assertEqual(outcome, "opened #7")
        self.assertEqual([(method, path) for method, path, _ in api.writes], [("POST", f"/repos/{REPO}/labels"), ("POST", f"/repos/{REPO}/issues")])

    def test_the_same_failures_update_the_body_without_a_comment(self):
        api = FakeApi({f"/repos/{REPO}/issues": self.issue("w1.yml")})
        found = results("success", "failure")
        self.assertEqual(canary_report.keep_issue(api, REPO, "canary", found, canary_report.render(found, REPO, "main", "")), "updated #3")
        self.assertEqual([method for method, _, _ in api.writes], ["PATCH"])

    def test_changed_failures_comment(self):
        api = FakeApi({f"/repos/{REPO}/issues": self.issue("w0.yml")})
        found = results("success", "failure")
        canary_report.keep_issue(api, REPO, "canary", found, canary_report.render(found, REPO, "main", ""))
        self.assertEqual([method for method, _, _ in api.writes], ["PATCH", "POST"])

    def test_all_green_closes(self):
        api = FakeApi({f"/repos/{REPO}/issues": self.issue("w1.yml")})
        found = results("success", "success")
        self.assertEqual(canary_report.keep_issue(api, REPO, "canary", found, ""), "closed #3")
        self.assertEqual(api.writes[-1][2], {"state": "closed", "state_reason": "completed"})

    def test_capacity_alone_neither_opens_nor_closes(self):
        found = results("success", "capacity")
        open_issue = FakeApi({f"/repos/{REPO}/issues": self.issue("w1.yml")})
        self.assertEqual(canary_report.keep_issue(open_issue, REPO, "canary", found, ""), "left the issue as it was")
        no_issue = FakeApi()
        self.assertEqual(canary_report.keep_issue(no_issue, REPO, "canary", found, ""), "opened nothing")
        self.assertEqual(open_issue.writes + no_issue.writes, [])

    def test_a_pull_request_carrying_the_label_is_not_the_issue(self):
        api = FakeApi({f"/repos/{REPO}/issues": [{"number": 9, "body": "", "pull_request": {}}]})
        found = results("failure")
        self.assertEqual(canary_report.keep_issue(api, REPO, "canary", found, ""), "opened #7")


if __name__ == "__main__":
    unittest.main()
