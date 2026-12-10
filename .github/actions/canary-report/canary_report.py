#!/usr/bin/env python3

#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

"""Report how the nightly workflows a canary dispatches last ended, and keep one issue open while any fails.

Environment:

  GITHUB_REPOSITORY  owner/name whose workflows are read and whose issue is kept
  WORKFLOWS          whitespace-separated workflow files, as the canary dispatches them
  BRANCH             the branch whose runs are read; the canary's own
  LABEL              the label marking the one issue this report keeps, created if absent
  DRY_RUN            "true" prints the report and writes nothing to the repository
  GITHUB_TOKEN       token for the GitHub REST API: actions read, issues write
  GITHUB_API_URL     the REST API's root, https://api.github.com where unset
  GITHUB_SERVER_URL  the web root, https://github.com where unset

Each workflow's latest completed run on the branch is read, skipping a run that a later dispatch cancelled. Each of
its red jobs is one of two kinds. A job no runner ever picked up, cancelled with no runner and no step, is capacity:
the hosted pool, most often macOS, had no machine for it, and the code was never built. Every other red job is a
failure, reported with its first failing step and the first error line of its log, so that a package install that
failed reads differently from a compiler error. A gate job named "<job> / all" fails whenever a leg does and is
reported only when it is the sole red job. A failing workflow that has never succeeded on the branch is flagged:
a leg that has never been green is broken, not flaky, and its badge carries no signal.

One issue carrying the label is kept. A night with a failure opens it, or rewrites its body to the latest report and
comments when the set of failing workflows changed. A night with every workflow green closes it. A night whose only
red is capacity changes nothing, since the legs it cancelled proved nothing either way. The report also goes to
stdout and, on a runner, to GITHUB_STEP_SUMMARY. It exits zero whatever it finds; only a malformed invocation or an
unreachable API fails it, because the issue, not the canary's badge, is where a red leg is meant to be seen.
"""

import dataclasses
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

MARKER = re.compile(r"<!-- canary-report: (?P<failing>[^>]*) -->")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
ECHOED_SCRIPT = "\x1b[36;1m"
COMPILER_ERROR = re.compile(r"(^|\s)(fatal )?error( [A-Z]+\d+)?:")
RUNNER_ERROR = "##[error]"
SUPERSEDED_LOOKBACK = 5


@dataclasses.dataclass
class Leg:
    name: str
    url: str
    step: str = ""
    error: str = ""


@dataclasses.dataclass
class Result:
    workflow: str
    state: str  # success, failure, capacity, none
    url: str = ""
    failures: list[Leg] = dataclasses.field(default_factory=list)
    capacity: list[Leg] = dataclasses.field(default_factory=list)
    never_green: bool = False


class Api(Protocol):
    def get(self, path: str, query: dict[str, str] | None = None) -> object | None: ...
    def text(self, path: str) -> str: ...
    def write(self, method: str, path: str, body: dict[str, object]) -> object: ...


def is_gate(job: dict) -> bool:
    return job["name"].endswith("/ all") or job["name"] == "all"


def is_capacity(job: dict) -> bool:
    return job.get("conclusion") == "cancelled" and not job.get("runner_id") and not job.get("steps")


def is_red(job: dict) -> bool:
    return job.get("conclusion") in ("failure", "cancelled", "timed_out", "startup_failure")


def first_error(log: str) -> str:
    """The first compiler error, else the first runner error, in a job's log; echoed script lines are skipped."""
    runner = ""
    for raw in log.splitlines():
        if ECHOED_SCRIPT in raw:
            continue
        line = TIMESTAMP.sub("", raw).strip()
        if COMPILER_ERROR.search(line):
            return line
        if not runner and line.startswith(RUNNER_ERROR):
            runner = line.removeprefix(RUNNER_ERROR).strip()
    return runner


def shorten(line: str, repository: str) -> str:
    name = repository.split("/")[-1]
    line = line.replace(f"/home/runner/work/{name}/{name}/", "").replace(f"D:\\a\\{name}\\{name}\\", "")
    if len(line) > 200:
        line = line[:197] + "..."
    return line


def failed_step(job: dict) -> str:
    for step in job.get("steps") or []:
        if step.get("conclusion") in ("failure", "timed_out"):
            return step["name"]
    return ""


def classify_jobs(api: Api, repository: str, jobs: list[dict]) -> tuple[list[Leg], list[Leg]]:
    red = [job for job in jobs if is_red(job)]
    capacity = [job for job in red if is_capacity(job)]
    failed = [job for job in red if not is_capacity(job) and job.get("conclusion") != "cancelled"]
    blamed = [job for job in failed if not is_gate(job)]
    if blamed or capacity:
        failed = blamed
    failures = []
    for job in failed:
        log = api.text(f"/repos/{repository}/actions/jobs/{job['id']}/logs")
        failures.append(Leg(job["name"], job["html_url"], failed_step(job), shorten(first_error(log), repository)))
    return failures, [Leg(job["name"], job["html_url"]) for job in capacity]


def examine(api: Api, repository: str, workflow: str, branch: str) -> Result:
    quoted = urllib.parse.quote(workflow)
    runs = api.get(f"/repos/{repository}/actions/workflows/{quoted}/runs", {"branch": branch, "status": "completed", "per_page": str(SUPERSEDED_LOOKBACK)})
    for run in (runs or {}).get("workflow_runs", []):
        if run["conclusion"] in ("success", "skipped", "neutral"):
            return Result(workflow, "success", run["html_url"])
        jobs = api.get(f"/repos/{repository}/actions/runs/{run['id']}/jobs", {"filter": "latest", "per_page": "100"})
        failures, capacity = classify_jobs(api, repository, (jobs or {}).get("jobs", []))
        if not failures and not capacity and run["conclusion"] == "cancelled":
            continue
        if not failures and not capacity:
            failures = [Leg(run["name"], run["html_url"], "", run["conclusion"])]
        result = Result(workflow, "failure" if failures else "capacity", run["html_url"], failures, capacity)
        if failures:
            green = api.get(f"/repos/{repository}/actions/workflows/{quoted}/runs", {"branch": branch, "status": "success", "per_page": "1"})
            result.never_green = (green or {}).get("total_count", 0) == 0
        return result
    return Result(workflow, "none")


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("`", "'")


def render(results: list[Result], repository: str, branch: str, server: str) -> str:
    failing = [result for result in results if result.state == "failure"]
    marker = "<!-- canary-report: " + " ".join(result.workflow for result in failing) + " -->"
    lines = [marker, f"The latest completed run of each nightly workflow on `{branch}` of {repository}.", ""]
    if failing:
        lines += ["### Failing", "", "| Workflow | Leg | First failing step | First error |", "| :-- | :-- | :-- | :-- |"]
        for result in failing:
            name = f"[{result.workflow}]({result.url})" + (" **never green**" if result.never_green else "")
            for leg in result.failures:
                error = f"`{cell(leg.error)}`" if leg.error else ""
                lines.append(f"| {name} | [{cell(leg.name)}]({leg.url}) | {cell(leg.step)} | {error} |")
                name = ""
        lines.append("")
        if any(result.never_green for result in failing):
            lines += ["A workflow marked **never green** has not once succeeded on this branch: it is broken, not flaky.", ""]
    capacity = [result for result in results if result.capacity]
    if capacity:
        lines += ["### No runner", "", "Cancelled before any step ran, as the hosted pool had no machine; the code was not built.", ""]
        for result in capacity:
            lines.append(f"- [{result.workflow}]({result.url}): " + ", ".join(f"[{cell(leg.name)}]({leg.url})" for leg in result.capacity))
        lines.append("")
    none = [result for result in results if result.state == "none"]
    if none:
        lines += ["### No completed run", ""] + [f"- {result.workflow}" for result in none] + [""]
    green = [result for result in results if result.state == "success"]
    if green:
        lines += ["### Green", "", ", ".join(f"[{result.workflow}]({result.url})" for result in green), ""]
    lines.append(f"Reported by the [canary]({server}/{repository}/actions).")
    return "\n".join(lines) + "\n"


def failing_set(body: str) -> set[str]:
    match = MARKER.search(body or "")
    return set(match["failing"].split()) if match else set()


def keep_issue(api: Api, repository: str, label: str, results: list[Result], report: str) -> str:
    """Open, update or close the one labelled issue; return what was done."""
    issues = api.get(f"/repos/{repository}/issues", {"labels": label, "state": "open", "per_page": "100"}) or []
    issue = next((item for item in issues if "pull_request" not in item), None)
    failing = {result.workflow for result in results if result.state == "failure"}
    all_green = all(result.state == "success" for result in results)
    if failing:
        if issue is None:
            if api.get(f"/repos/{repository}/labels/{urllib.parse.quote(label)}") is None:
                api.write("POST", f"/repos/{repository}/labels", {"name": label, "color": "b60205", "description": "A nightly workflow is failing on the default branch"})
            created = api.write("POST", f"/repos/{repository}/issues", {"title": "Canary: nightly workflows failing", "body": report, "labels": [label]})
            return f"opened #{created['number']}"
        previous = failing_set(issue.get("body", ""))
        api.write("PATCH", f"/repos/{repository}/issues/{issue['number']}", {"body": report})
        if previous != failing:
            now = ", ".join(f"`{name}`" for name in sorted(failing))
            api.write("POST", f"/repos/{repository}/issues/{issue['number']}/comments", {"body": f"The failing workflows changed: now {now}.\n\n{report}"})
            return f"updated #{issue['number']} and commented"
        return f"updated #{issue['number']}"
    if issue is not None and all_green:
        api.write("POST", f"/repos/{repository}/issues/{issue['number']}/comments", {"body": f"Every nightly workflow is green.\n\n{report}"})
        api.write("PATCH", f"/repos/{repository}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
        return f"closed #{issue['number']}"
    return "left the issue as it was" if issue is not None else "opened nothing"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


class RestApi:
    def __init__(self, api: str, token: str) -> None:
        self.api = api.rstrip("/")
        self.token = token
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _request(self, method: str, path: str, query: dict[str, str] | None, body: dict[str, object] | None) -> urllib.request.Request:
        url = self.api + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cpp-ci-canary-report"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        return urllib.request.Request(url, data=data, headers=headers, method=method)

    def get(self, path: str, query: dict[str, str] | None = None) -> object | None:
        try:
            with urllib.request.urlopen(self._request("GET", path, query, None), timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise

    def text(self, path: str) -> str:
        """A job's log: the API answers with a redirect to storage that must be followed without the token."""
        try:
            with self.opener.open(self._request("GET", path, None, None), timeout=30) as response:
                return response.read().decode(errors="replace")
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308) and error.headers.get("Location"):
                with urllib.request.urlopen(error.headers["Location"], timeout=60) as response:
                    return response.read().decode(errors="replace")
            if error.code in (404, 410):
                return ""
            raise

    def write(self, method: str, path: str, body: dict[str, object]) -> object:
        with urllib.request.urlopen(self._request(method, path, None, body), timeout=30) as response:
            return json.load(response)


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    workflows = os.environ.get("WORKFLOWS", "").split()
    branch = os.environ.get("BRANCH", "") or "main"
    label = os.environ.get("LABEL", "") or "canary"
    if not repository or not workflows:
        print("error: GITHUB_REPOSITORY and WORKFLOWS are required", file=sys.stderr)
        return 2
    api = RestApi(os.environ.get("GITHUB_API_URL", "https://api.github.com"), os.environ.get("GITHUB_TOKEN", ""))
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    results = [examine(api, repository, workflow, branch) for workflow in workflows]
    report = render(results, repository, branch, server)
    print(report)
    if os.environ.get("DRY_RUN", "") == "true":
        print("dry run: the issue was not touched")
    else:
        print(keep_issue(api, repository, label, results, report))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
