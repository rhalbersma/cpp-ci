#!/usr/bin/env python3
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

"""Render a caller's workflow stubs from its manifest, and check or write them.

A caller keeps one manifest, .github/cpp-ci.toml, and the stubs under .github/workflows are rendered from it and from
this checkout of cpp-ci. What every caller shares -- triggers, concurrency, the changes job, the gates, the pins, the
standard legs -- lives here once. What is the caller's own -- its CMake prefix, its schedule, its inputs and the legs
only it runs -- lives in the manifest, as verbatim YAML where it is a workflow's inputs. A workflow the caller writes
itself is listed under [own], so that every file in .github/workflows is either rendered or declared.

    stubs.py [--write] [ROOT]

ROOT is the caller's checkout, by default the working directory. Without --write the stubs are compared with what
renders, and every difference, missing stub and undeclared workflow fails the run with a diff. With --write they are
rewritten. Expects Python 3.11 or later, for tomllib.

The manifest's keys:

  prefix         the CMake option prefix, as XSTD_INTS in XSTD_INTS_BUILD_STD_TEST_SUITES
  copyright      the years on each stub's license header, as 2014-2026
  pin, release   the cpp-ci commit every stub calls, and the release it is, as v0.18.0
  [schedule]     a cron for canary, claims, codeql, coverage and scorecard
  [inputs]       an input and value given to every ladder, analysis, CodeQL and coverage job whose cpp-ci workflow
                 declares the input, as vcpkg_features
  [changes]      unbuilt: path regexes no ladder builds, beyond the shared ones; readme_examples: whether the README's
                 C++ examples are built
  [ladders.L]    legs: the standard legs of ladder L to run; with: verbatim YAML inputs for its ladder job;
                 [ladders.L.comments] the caller's own reason for a standard leg, by leg;
                 [ladders.L.extra.J] a leg of the caller's own, with comment and with
  [jobs.W]       with: verbatim YAML inputs for workflow W's one job, as clang-format or coverage
  [claims]       jobs: verbatim YAML jobs of the caller's own, run weekly beside the README matrix and reported with it
  [audit]        run: a shell command of the caller's own, checked before the shared ones; layering: its config,
                 or none to skip that check
  [local.L]      a local leg L of the caller's own for tools/ci-local.sh: run, the shell command; what, what it checks;
                 after, "format" to run among the checks or "stable" after the stable rung's suites
  [setup]        requirements: the caller's pip requirement files, hash-pinned, for tools/setup-toolchain.sh; boost:
                 the Boost libraries it builds, as hash2,test; apt: Ubuntu packages of the caller's own

  [own.W]        a workflow of the caller's own; canary = true has the canary dispatch it
  [readme]       repository: the caller's owner/name, for its badges; msvc_floor: the oldest MSVC 2022 it supports, as
                 17.11. With it, the README's CI tables render between two marker lines the caller places in README.md
  omit           the rendered workflows a caller has no use for, out of OMITTABLE: a repository of programs rather than of
                 a library has nothing for a browser or a phone to run, and nothing to install and consume
  repository     the caller's owner/name, where neither [readme] nor the prefix, lowered and hyphenated, gives it
  gitignore      patterns of the caller's own, appended to the shared .gitignore

Beside the stubs, the scripts every caller runs locally render from the manifest too: tools/cpp-ci.sh, which checks
out cpp-ci at the pin, tools/setup-toolchain.sh, which installs CI's toolchain through it, tools/ci-local.sh, which
runs CI's Linux legs through cpp-ci's tools/ci_local.py, and tools/enqueue.sh, which queues a branch those legs passed
for the CI steward through tools/enqueue.py. So do .claude/settings.json and .claude/hooks/session-start.sh, which
run setup-toolchain.sh when a Claude Code cloud session starts. So do the files every caller shares word for word but
for its name, its years and its coverage: SECURITY.md, .gitignore, .clang-format, .github/dependabot.yml,
.github/codecov.yml, whose statuses are informational until [jobs.coverage] holds both floors at 100, and
tools/mkdocs-requirements.txt, from the templates beside this script. CLAUDE.md keeps its own text, and each
section every repository shares renders from templates/claude/NAME.md between two lines the caller places:
<!-- cpp-ci: begin NAME --> and <!-- cpp-ci: end NAME -->.
"""

from __future__ import annotations

import argparse
import difflib
import json
import pathlib
import re
import sys
import textwrap
import tomllib
import urllib.parse

CPP_CI = pathlib.Path(__file__).resolve().parents[3]
REPOSITORY = "rhalbersma/cpp-ci"
MANIFEST = ".github/cpp-ci.toml"
WIDTH = 120


class ManifestError(Exception):
    pass


# The ladders: stub file, display name, gate prefix, cpp-ci workflow, and the inputs every caller passes alike.
LADDERS = {
    "gcc": ("GCC", "gcc", "gcc.yml", ""),
    "clang": ("Clang", "clang", "clang.yml", ""),
    "clang-libc++": ("Clang libc++", "clang_libcxx", "clang-libc++.yml", ""),
    "mingw": ("MinGW", "mingw", "mingw.yml", ""),
    "apple-clang": ("Apple Clang", "apple_clang", "apple-clang.yml", ""),
    "msvc": ("MSVC", "msvc", "visual-studio.yml", ""),
    "clang-cl": ("Clang-CL", "clang_cl", "visual-studio.yml", 'toolset: ClangCL,host=x64\npreview_toolset_prefix: "ClangCL,"\n'),
    "emscripten": ("Emscripten", "wasm32", "emscripten.yml", ""),
    "android": ("Android", "android", "android-ndk.yml", ""),
    "ios": ("iOS", "ios", "ios.yml", ""),
    "s390x": ("s390x", "s390x", "s390x.yml", ""),
}

# The ladders on GitHub's macOS arm64 runners, whose shared pool cancels queued jobs it cannot place: the weekly canary
# dispatches them on main, and no pull request waits on them.
CANARY_ONLY = ("apple-clang", "ios")

# The analyses gated like a ladder: they build the tree, so a change no ladder builds skips them too.
ANALYSES = {
    "sanitizers": ("Sanitizers", "sanitizers", "sanitizers.yml"),
    "clang-tidy": ("Clang-Tidy", "clang_tidy", "clang-tidy.yml"),
    "msvc-analyze": ("MSVC-Analyze", "msvc_analyze", "msvc-analyze.yml"),
}

STD_SUITES = "The standard libraries' own tests of the entities with a counterpart, at the trunk commits the development rung pins, those the caller's mappings name: trunk tests what the next standard adds. One rung in Debug, since what is under test is the mapping, not the compiler."

# The standard legs, by ladder: job, comment, and inputs, with {prefix} for the caller's CMake prefix.
LEGS = {
    "gcc": {
        "i686": ("i686", "32-bit x86: a 32-bit size_t, 4-byte alignment for 64-bit integers, and no __int128. One rung in Debug, since what is under test is the target.",
                 "arch: x86\ntiers: stable\nbuild_types: Debug\n"),
        "hardened": ("hardened", "A release against libstdc++ with _GLIBCXX_ASSERTIONS, as several distributions build: the standard library checks the preconditions of every call the library makes into it.",
                     "tiers: stable\nbuild_types: Release\ncxx_flags: -D_GLIBCXX_ASSERTIONS\n"),
        "bmi2": ("gcc_bmi2", "x86-64-v3 turns on BMI2, LZCNT, POPCNT and AVX2, which the baseline x86-64 of every leg above leaves out. One rung and one build type suffice, the instructions being the processor's rather than the compiler's.",
                 "tiers: stable\nbuild_types: Release\ncxx_flags: -march=x86-64-v3\n"),
        "std_test_suites": ("std_test_suites", STD_SUITES,
                            "tiers: development\nbuild_types: Debug\ncmake_args: -D{prefix}_BUILD_STD_TEST_SUITES=ON\n"),
    },
    "clang": {
        "bmi2": ("clang_bmi2", "x86-64-v3 turns on BMI2, LZCNT, POPCNT and AVX2, which the baseline x86-64 of every leg above leaves out. One rung and one build type suffice, the instructions being the processor's rather than the compiler's.",
                 "tiers: stable\nbuild_types: Release\ncxx_flags: -march=x86-64-v3\n"),
    },
    "clang-libc++": {
        "hardened": ("hardened", "A release against libc++ in its fast hardening mode, as several distributions build: the standard library checks the preconditions of every call the library makes into it.",
                     "tiers: stable\nbuild_types: Release\ncxx_flags: -D_LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_FAST\n"),
        "std_test_suites": ("std_test_suites", STD_SUITES,
                            "tiers: development\nbuild_types: Debug\ncmake_args: -D{prefix}_BUILD_STD_TEST_SUITES=ON\n"),
    },
    "msvc": {
        "x86": ("msvc_x86", "32-bit MSVC: 8-byte alignment for 64-bit members, and no 128-bit integer of the compiler's own. One rung; Release too, as the optimizer is under test.",
                "arch: x86\ntiers: qualification\nbuild_types: Release,Debug\n"),
        "std_test_suites": ("std_test_suites", STD_SUITES,
                            "tiers: development\nbuild_types: Debug\ncmake_args: -D{prefix}_BUILD_STD_TEST_SUITES=ON\n"),
    },
}

# Rendered whatever the manifest says, besides the ladders and the analyses.
CHECKS = ["actionlint", "audit", "canary", "changes", "claims", "clang-format", "codeql", "compile-budget", "consumption", "coverage", "pages", "scorecard"]

# What a manifest may omit. Every other workflow is a check that any repository passes.
OMITTABLE = ["emscripten", "android", "ios", "s390x", "compile-budget", "consumption", "pages"]

README = "README.md"
README_BEGIN = "<!-- cpp-ci: begin of what renders from .github/cpp-ci.toml -->"
README_END = "<!-- cpp-ci: end of what renders from .github/cpp-ci.toml -->"

# CLAUDE.md's sections every repository shares, each between a begin and an end marker naming its template.
CLAUDE_MD = "CLAUDE.md"
SECTION_MARKER = re.compile(r"^<!-- cpp-ci: (begin|end) ([a-z0-9-]+) -->$", re.M)
SECTIONS = pathlib.Path(__file__).resolve().parent / "templates/claude"

# The README's ladders, a row each: platform, compiler, standard library, toolchain family and stub.
TOOLCHAIN_ROWS = [
    ("Linux", "GCC", "libstdc++", "gcc", "gcc"),
    ("Windows", "MinGW", "libstdc++", "mingw", "mingw"),
    ("Linux", "Clang", "libstdc++", "clang", "clang"),
    ("Linux", "Clang", "libc++", "clang", "clang-libc++"),
    ("macOS", "Apple Clang", "libc++", "apple-clang", "apple-clang"),
    ("Windows", "Clang-CL", "MSVC", "msvc", "clang-cl"),
    ("Windows", "MSVC", "MSVC", "msvc", "msvc"),
]

RUNGS = ["stable", "qualification", "development"]

SHARED_UNBUILT = [r"\.md$", r"^LICENSE_1_0\.txt$", r"^doc/", r"^tools/", r"^mkdocs\.yml$", r"^\.clang-format$", r"^\.git-blame-ignore-revs$", r"^\.github/cpp-ci\.toml$", r"^\.claude/"]


def comment(text: str, indent: int) -> str:
    """A comment of whole lines, wrapped to the width at the given indent."""
    prefix = " " * indent + "# "
    return "".join(line + "\n" for line in textwrap.wrap(text, WIDTH, initial_indent=prefix, subsequent_indent=prefix, break_long_words=False, break_on_hyphens=False))


def indent(block: str, by: int) -> str:
    return "".join((" " * by + line if line.strip() else "") + "\n" for line in block.rstrip("\n").split("\n"))


class Renderer:
    def __init__(self, manifest: dict, cpp_ci: pathlib.Path = CPP_CI):
        self.m = manifest
        self.cpp_ci = cpp_ci
        for key in ("prefix", "copyright", "pin", "release"):
            if not isinstance(manifest.get(key), str):
                raise ManifestError(f"{MANIFEST} needs {key} as a string")
        if not re.fullmatch(r"[0-9a-f]{40}", manifest["pin"]):
            raise ManifestError(f"{MANIFEST}: pin is a full commit hash, not {manifest['pin']!r}")
        self.schedule = manifest.get("schedule", {})
        if "std_test_suite_trunk" in self.schedule:
            raise ManifestError(f"{MANIFEST}: [schedule] std_test_suite_trunk is retired, as the std_test_suites legs run at trunk; delete it and its workflow")
        self.inputs = manifest.get("inputs", {})
        self.ladders = manifest.get("ladders", {})
        self.jobs = manifest.get("jobs", {})
        self.own = manifest.get("own", {})
        self.readme_spec = manifest.get("readme", {})
        if self.readme_spec and not re.fullmatch(r"[\w.-]+/[\w.-]+", str(self.readme_spec.get("repository", ""))):
            raise ManifestError(f"{MANIFEST}: [readme] needs repository as owner/name")
        self.repository = str(manifest.get("repository") or self.readme_spec.get("repository") or "rhalbersma/" + manifest["prefix"].lower().replace("_", "-"))
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", self.repository):
            raise ManifestError(f"{MANIFEST}: repository is owner/name, not {self.repository!r}")
        self.gitignore = manifest.get("gitignore", [])
        if not isinstance(self.gitignore, list) or not all(isinstance(line, str) for line in self.gitignore):
            raise ManifestError(f"{MANIFEST}: gitignore is a list of patterns")
        for name in self.ladders:
            if name not in LADDERS:
                raise ManifestError(f"{MANIFEST}: [ladders.{name}] names no ladder; the ladders are {', '.join(LADDERS)}")
        for name in self.jobs:
            if name not in CHECKS and name not in ANALYSES:
                raise ManifestError(f"{MANIFEST}: [jobs.{name}] names no rendered workflow with one job")
        for name in self.own:
            if name in self.rendered_names():
                raise ManifestError(f"{MANIFEST}: [own.{name}] is a workflow cpp-ci renders")
        self.omit = manifest.get("omit", [])
        if not isinstance(self.omit, list) or not set(self.omit) <= set(OMITTABLE):
            raise ManifestError(f"{MANIFEST}: omit is a list out of {', '.join(OMITTABLE)}")
        for name in self.omit:
            if name in self.ladders or name in self.jobs:
                raise ManifestError(f"{MANIFEST}: {name} is omitted, and has settings")
        self.pins = self.third_party_pins()

    # What cpp-ci itself pins, so that a stub's third-party action moves with cpp-ci's own Dependabot.
    def third_party_pins(self) -> dict[str, str]:
        pins: dict[str, set[str]] = {}
        for path in sorted(self.cpp_ci.glob(".github/**/*.yml")):
            for match in re.finditer(r"uses: ([\w.-]+/[\w.-]+)(/[\w./-]+)?@([0-9a-f]{40}) # (\S+)", path.read_text(encoding="utf-8")):
                pins.setdefault(match.group(1), set()).add(f"{match.group(3)} # {match.group(4)}")
        return {action: sorted(found)[-1] for action, found in pins.items()}

    def action(self, name: str) -> str:
        owner_repo = "/".join(name.split("/")[:2])
        if owner_repo not in self.pins:
            raise ManifestError(f"cpp-ci pins no {owner_repo} of its own for a stub to copy")
        return f"{name}@{self.pins[owner_repo]}"

    def cpp_ci_uses(self, kind: str, name: str) -> str:
        return f"{REPOSITORY}/.github/{kind}/{name}@{self.m['pin']} # {self.m['release']}"

    def declared_inputs(self, workflow: str) -> set[str]:
        text = (self.cpp_ci / ".github/workflows" / workflow).read_text(encoding="utf-8")
        block = re.search(r"^  workflow_call:\n    inputs:\n(.*?)(?=^  \S|^    \S|^\S|\Z)", text, re.S | re.M)
        return set(re.findall(r"^      (\w+):$", block.group(1), re.M)) if block else set()

    def cron(self, key: str) -> str:
        value = self.schedule.get(key)
        if not isinstance(value, str) or len(value.split()) != 5:
            raise ManifestError(f"{MANIFEST}: [schedule] needs {key} as a five-field cron")
        return value

    def header(self, name: str) -> str:
        return (f"#          Copyright Rein Halbersma {self.m['copyright']}.\n"
                "# Distributed under the Boost Software License, Version 1.0.\n"
                "#    (See accompanying file LICENSE_1_0.txt or copy at\n"
                "#          http://www.boost.org/LICENSE_1_0.txt)\n"
                "\n"
                f"# Rendered by cpp-ci from {MANIFEST}: edit that, and run cpp-ci's stubs.py --write, rather than this file.\n"
                "\n"
                f"name: {name}\n")

    def with_block(self, workflow: str, *blocks: str, extra: dict[str, str] | None = None, shared: bool = True) -> str:
        """The with: of a job calling a cpp-ci workflow: given blocks, then the [inputs] it declares where shared."""
        declared = self.declared_inputs(workflow)
        body = "".join(block.replace("{prefix}", self.m["prefix"]).rstrip("\n") + "\n" for block in blocks if block.strip())
        present = set(re.findall(r"^(\w+):", body, re.M))
        if unknown := sorted(present - declared):
            raise ManifestError(f"{MANIFEST}: {workflow} declares no input {', '.join(unknown)}")
        for key, value in {**(extra or {}), **(self.inputs if shared else {})}.items():
            if key in declared and key not in present:
                body += f"{key}: {value}\n"
        return "    with:\n" + indent(body, 6) if body else ""

    # ---------------------------------------------------------------- the gated workflows

    def gated(self, file: str, title: str, gate: str, workflow: str, concurrency: str, ladder_comment: str, ladder_with: list[str], legs: list[tuple[str, str, str]], reduce: bool) -> str:
        out = self.header(title)
        out += f"\npermissions:\n  contents: read\n\nconcurrency:\n  group: ${{{{ {concurrency} }}}}-${{{{ github.ref }}}}\n  cancel-in-progress: true\n\n"
        if file in CANARY_ONLY:
            return out + self.canary_only(gate, workflow, ladder_comment, ladder_with, legs)
        out += "on:\n  pull_request:\n    branches: [ main ]\n  # The canary dispatches this weekly on main, the run its README badge shows.\n  workflow_dispatch:\n\n"
        out += "jobs:\n"
        out += comment("Whether this pull request changes anything a ladder builds.", 2)
        out += "  changes:\n    uses: ./.github/workflows/changes.yml\n\n"
        jobs = [f"{gate}_ladder"]
        out += comment(ladder_comment, 2)
        out += f"  {gate}_ladder:\n    needs: changes\n    if: needs.changes.outputs.build == 'true'\n    uses: {self.cpp_ci_uses('workflows', workflow)}\n"
        out += self.with_block(workflow, *ladder_with, extra={"reduce_on_pr": "true"} if reduce else None)
        for job, text, inputs in legs:
            jobs.append(job)
            out += "\n" + comment(text, 2)
            out += f"  {job}:\n    needs: changes\n    if: needs.changes.outputs.build == 'true'\n    uses: {self.cpp_ci_uses('workflows', workflow)}\n"
            out += self.with_block(workflow, inputs)
        out += "\n" + comment("The check branch protection requires: green when every leg passed, or when no leg was needed.", 2)
        out += (f"  all:\n    name: {gate} / all\n    needs: [ changes, {', '.join(jobs)} ]\n    if: ${{{{ !cancelled() }}}}\n    runs-on: ubuntu-24.04\n"
                "    steps:\n      - name: Every leg succeeded, or none was needed\n        env:\n"
                "          BUILD: ${{ needs.changes.outputs.build }}\n          RESULTS: ${{ join(needs.*.result, ' ') }}\n"
                "        run: test \"${BUILD}\" = false || test -z \"$(printf '%s\\n' ${RESULTS} | grep -vx success)\"\n")
        return out

    def canary_only(self, gate: str, workflow: str, ladder_comment: str, ladder_with: list[str], legs: list[tuple[str, str, str]]) -> str:
        """The triggers and jobs of a ladder no pull request runs: no changes job to consult, and no gate to require."""
        out = "on:\n  # The weekly canary dispatches this on main; GitHub's macOS arm64 runners are too scarce for pull requests.\n  workflow_dispatch:\n\n"
        out += "jobs:\n" + comment(ladder_comment, 2)
        out += f"  {gate}_ladder:\n    uses: {self.cpp_ci_uses('workflows', workflow)}\n"
        out += self.with_block(workflow, *ladder_with)
        for job, text, inputs in legs:
            out += "\n" + comment(text, 2)
            out += f"  {job}:\n    uses: {self.cpp_ci_uses('workflows', workflow)}\n"
            out += self.with_block(workflow, inputs)
        return out

    def ladder(self, file: str) -> str:
        title, gate, workflow, fixed = LADDERS[file]
        spec = self.ladders.get(file, {})
        presets = LEGS.get(file, {})
        legs = []
        for name in spec.get("legs", []):
            if name not in presets:
                raise ManifestError(f"{MANIFEST}: [ladders.{file}] legs: {name!r} is no standard leg of {file}; those are {', '.join(presets) or 'none'}")
            legs.append(name)
        legs.sort(key=list(presets).index)
        comments = spec.get("comments", {})
        for name in comments:
            if name not in spec.get("legs", []):
                raise ManifestError(f"{MANIFEST}: [ladders.{file}.comments] {name!r} is no leg this ladder runs")
        legs = [(presets[name][0], comments.get(name, presets[name][1]), presets[name][2]) for name in legs]
        for job, extra in spec.get("extra", {}).items():
            if not isinstance(extra.get("comment"), str) or not isinstance(extra.get("with"), str):
                raise ManifestError(f"{MANIFEST}: [ladders.{file}.extra.{job}] needs comment and with")
            legs.append((job, extra["comment"], extra["with"]))
        reduce = "reduce_on_pr" in self.declared_inputs(workflow) and file not in ("emscripten", "android", "ios", "s390x", *CANARY_ONLY)
        text = "Every rung the shared workflow resolves." + (" A pull request builds only the floor and ceiling rungs, in Debug; the weekly canary builds every rung and build type on main." if reduce else "")
        return self.gated(file, title, gate, workflow, "github.workflow_ref", spec.get("comment", text), [fixed, spec.get("with", "")], legs, reduce)

    def analysis(self, file: str) -> str:
        title, gate, workflow = ANALYSES[file]
        spec = self.jobs.get(file, {})
        return self.gated(file, title, gate, workflow, "github.workflow", spec.get("comment", "Every rung the shared workflow resolves."), [spec.get("with", "")], [], False)

    # ---------------------------------------------------------------- one-job checks

    def simple(self, title: str, job: str, workflow: str, on: str, preamble: str = "", job_comment: str = "", job_head: str = "", permissions: str = "permissions:\n  contents: read\n", shared: bool = False, extra: dict[str, str] | None = None) -> str:
        spec = self.jobs.get(job.replace("_", "-"), {})
        out = self.header(title) + "\n" + preamble + permissions
        out += "\nconcurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n  cancel-in-progress: true\n\n" + on + "\njobs:\n"
        if "needs: changes" in job_head:
            out += comment("Whether this pull request changes anything this workflow reads.", 2)
            out += "  changes:\n    uses: ./.github/workflows/changes.yml\n\n"
        out += comment(spec.get("comment", job_comment), 2) if spec.get("comment", job_comment) else ""
        out += f"  {job}:\n{job_head}    uses: {self.cpp_ci_uses('workflows', workflow)}\n"
        out += self.with_block(workflow, spec.get("with", ""), shared=shared, extra=extra)
        return out

    def actionlint(self) -> str:
        return self.simple("Actionlint", "actionlint", "actionlint.yml", "on:\n  pull_request:\n    branches: [ main ]\n  workflow_dispatch:\n",
                           job_comment="Every workflow here is valid, and every shell step passes shellcheck.")

    def clang_format(self) -> str:
        return self.simple("Clang-Format", "clang_format", "clang-format.yml", "on:\n  pull_request:\n    branches: [ main ]\n  workflow_dispatch:\n",
                           job_comment="Its own tier, held at stable: a formatter release reformats the code base, which no compiler bump should decide.")

    def consumption(self) -> str:
        return self.simple("Consumption", "consumption", "consumption.yml", "on:\n  pull_request:\n    branches: [ main ]\n  workflow_dispatch:\n",
                           job_comment="The installed package, found and built against by a consumer of each of CMake's three kinds.")

    def compile_budget(self) -> str:
        on = "on:\n  pull_request:\n    branches: [ main ]\n    paths:\n      - include/**\n      - vcpkg.json\n      - .github/workflows/compile-budget.yml\n  workflow_dispatch:\n"
        return self.simple("Compile budget", "compile_budget", "compile-budget.yml", on,
                           job_comment="What each public header costs to include on its own, against the pull request's base: a count grown by more than 5% fails.")

    def codeql(self) -> str:
        on = f"on:\n  pull_request:\n    branches: [ main ]\n  schedule:\n    - cron: '{self.cron('codeql')}'\n  workflow_dispatch:\n"
        return self.simple("CodeQL", "codeql", "codeql.yml", on,
                           job_comment="security-events on the job rather than the workflow, which Scorecard's Token-Permissions check scores as least privilege.",
                           job_head="    permissions:\n      contents: read\n      security-events: write\n", shared=True)

    def coverage(self) -> str:
        on = (f"on:\n  pull_request:\n    branches: [ main ]\n  # The Codecov CLI only queues an upload, so the weekly re-upload self-heals a report dropped on their side.\n"
              f"  schedule:\n    - cron: '{self.cron('coverage')}'\n  workflow_dispatch:\n")
        return self.simple("Coverage", "coverage", "coverage.yml", on,
                           preamble="# id-token for Codecov's tokenless upload; the shared workflow cannot exceed what is granted here.\n",
                           permissions="permissions:\n  contents: read\n  id-token: write\n", shared=True,
                           job_comment="Called even where nothing needs measuring: a job skipped inside the shared workflow still reports the check branch protection requires, where one skipped here reports none.",
                           job_head="    needs: changes\n", extra={"needed": "${{ needs.changes.outputs.coverage == 'true' }}"})

    def scorecard(self) -> str:
        on = f"on:\n  push:\n    branches: [ main ]\n  branch_protection_rule:\n  schedule:\n    - cron: '{self.cron('scorecard')}'\n  workflow_dispatch:\n"
        return self.simple("Scorecard", "scorecard", "scorecard.yml", on,
                           preamble="# Read-only at workflow level: scorecard-action refuses to publish from a workflow whose top level grants write.\n",
                           job_head="    permissions:\n      contents: read\n      security-events: write\n      id-token: write\n      actions: read\n")

    def pages(self) -> str:
        on = "on:\n  push:\n    branches: [ main ]\n  pull_request:\n    branches: [ main ]\n  workflow_dispatch:\n"
        out = self.header("Pages") + "\npermissions:\n  contents: read\n\n"
        out += comment("A pull request's build is superseded by its next push; a deployment from main runs to the end, so the site never stops halfway between two versions.", 0)
        out += "concurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n\n" + on + "\njobs:\n"
        out += comment("MkDocs in --strict mode, which fails on a link to a page or an anchor that does not exist; only main deploys.", 2)
        out += f"  pages:\n    permissions:\n      contents: read\n      pages: write\n      id-token: write\n    uses: {self.cpp_ci_uses('workflows', 'pages.yml')}\n"
        out += self.with_block("pages.yml", self.jobs.get("pages", {}).get("with", ""))
        return out

    # ---------------------------------------------------------------- the repository's own wiring

    def own_unbuilt(self) -> list[str]:
        return sorted([name for name in CHECKS if name != "changes"] + list(self.own))

    def changes(self) -> str:
        spec = self.m.get("changes", {})
        unbuilt = SHARED_UNBUILT + list(spec.get("unbuilt", []))
        workflows = "|".join(name.replace(".", r"\.").replace("+", r"\+") for name in self.own_unbuilt())
        examples = bool(spec.get("readme_examples", False))
        out = self.header("Changes") + "\n"
        out += "on:\n  workflow_call:\n    outputs:\n      build:\n        description: >\n"
        out += "          'true' unless the event is a pull request Dependabot opened, or one whose every changed file is one no\n"
        out += "          compiler ladder builds" + (", the README counting as one unless its C++ examples changed" if examples else "") + "; 'false' only then.\n"
        out += "        value: ${{ jobs.changes.outputs.build }}\n"
        out += "      coverage:\n        description: The same, but 'true' also where the Coverage workflow itself changed.\n"
        out += "        value: ${{ jobs.changes.outputs.coverage }}\n\npermissions:\n  contents: read\n\njobs:\n  changes:\n    runs-on: ubuntu-24.04\n"
        out += "    outputs:\n      build: ${{ steps.changes.outputs.build }}\n      coverage: ${{ steps.changes.outputs.coverage }}\n    steps:\n"
        out += f"      - uses: {self.action('actions/checkout')}\n        if: github.event_name == 'pull_request'\n        with:\n          persist-credentials: false\n          fetch-depth: 0\n\n"
        out += "      - id: changes\n        env:\n          EVENT: ${{ github.event_name }}\n          AUTHOR: ${{ github.event.pull_request.user.login }}\n          BASE: ${{ github.event.pull_request.base.sha }}\n"
        out += "        run: |\n          set -euo pipefail\n"
        out += "          if [ \"${EVENT}\" != pull_request ]; then\n            printf '%s\\n' build=true coverage=true >> \"${GITHUB_OUTPUT}\"\n            exit 0\n          fi\n"
        out += comment("Dependabot bumps no pin a ladder reads: a rendered stub's pins move with cpp-ci, through the manifest.", 10)
        out += "          if [ \"${AUTHOR}\" = 'dependabot[bot]' ]; then\n            printf '%s\\n' build=false coverage=false >> \"${GITHUB_OUTPUT}\"\n            exit 0\n          fi\n"
        out += "          git diff --name-only \"${BASE}\" HEAD > \"${RUNNER_TEMP}/changed\"\n"
        out += f"          unbuilt='{'|'.join(unbuilt)}'\n"
        out += f"          unbuilt=\"${{unbuilt}}\"'|^\\.github/workflows/({workflows})\\.yml$'\n"
        if examples:
            out += "          examples() {\n            git show \"$1:README.md\" 2> /dev/null \\\n"
            out += "              | awk '{ sub(/\\r$/, \"\") } !in_example && /^```cpp$/ { in_example = 1; print; next } in_example && /^```$/ { in_example = 0 } in_example' \\\n"
            out += "              || true\n          }\n"
        out += "          build=false\n          if grep -qvE \"${unbuilt}\" \"${RUNNER_TEMP}/changed\"; then\n            build=true\n"
        if examples:
            out += "          elif grep -qx 'README\\.md' \"${RUNNER_TEMP}/changed\" && ! cmp -s <(examples \"${BASE}\") <(examples HEAD); then\n            build=true\n"
        out += "          fi\n          coverage=\"${build}\"\n"
        out += "          if grep -qx '\\.github/workflows/coverage\\.yml' \"${RUNNER_TEMP}/changed\"; then\n            coverage=true\n          fi\n"
        out += "          printf '%s\\n' build=\"${build}\" coverage=\"${coverage}\" >> \"${GITHUB_OUTPUT}\"\n"
        return out

    def canary_workflows(self) -> list[str]:
        dispatched = list(LADDERS) + ["sanitizers", "clang-tidy", "msvc-analyze", "consumption"]
        dispatched += [name for name, spec in self.own.items() if spec.get("canary")]
        return [f"{name}.yml" for name in dispatched if name not in self.omit]

    def canary(self) -> str:
        dispatch = self.cron("canary")
        fields = dispatch.split()
        report = " ".join([fields[0], str((int(fields[1]) + 6) % 24)] + fields[2:])
        if int(fields[1]) + 6 >= 24:
            raise ManifestError(f"{MANIFEST}: [schedule] canary runs before 18:00, so that its report six hours later falls on the same day")
        names = textwrap.wrap(" ".join(self.canary_workflows()), WIDTH - 4, break_long_words=False, break_on_hyphens=False)
        out = self.header("Toolchain Canary") + "\npermissions: {}\n\nconcurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n  cancel-in-progress: true\n\n"
        out += comment("Weekly: the first schedule dispatches, and the second reads back six hours later, by when the longest leg has finished.", 0)
        out += f"on:\n  schedule:\n    - cron: '{dispatch}'\n    - cron: '{report}'\n"
        out += comment("By hand, one phase at a time: a report run beside its dispatch would read the runs before it.", 2)
        out += "  workflow_dispatch:\n    inputs:\n      phase:\n        type: choice\n        options: [ dispatch, report ]\n        default: dispatch\n\n"
        out += comment("The workflows the dispatch job starts and the report job reads back; codeql.yml and coverage.yml run on schedules of their own.", 0)
        out += "env:\n  WORKFLOWS: >-\n" + "".join(f"    {line}\n" for line in names) + "\njobs:\n"
        out += comment("Dispatched rather than called: a dispatched run is the workflow's own run on main, which its README badge shows. Weekly, as the one run of every rung and build type: a pull request builds each ladder's floor and ceiling in Debug alone.", 2)
        out += f"  dispatch:\n    if: github.event.schedule == '{dispatch}' || inputs.phase == 'dispatch'\n    runs-on: ubuntu-24.04\n    permissions:\n      actions: write\n    steps:\n"
        out += "      - name: Dispatch every workflow the canary covers\n        env:\n          GH_TOKEN: ${{ github.token }}\n          REPO: ${{ github.repository }}\n          REF: ${{ github.ref_name }}\n"
        out += "        run: |\n          set -euo pipefail\n          for workflow in $WORKFLOWS; do\n            gh workflow run \"$workflow\" --repo \"$REPO\" --ref \"$REF\"\n          done\n\n"
        out += comment("How the dispatched runs last ended, kept in one issue labelled canary while any of them fails.", 2)
        out += f"  report:\n    if: github.event.schedule == '{report}' || inputs.phase == 'report'\n    runs-on: ubuntu-24.04\n    permissions:\n      actions: read\n      issues: write\n    steps:\n"
        out += f"      - uses: {self.cpp_ci_uses('actions', 'canary-report')}\n        with:\n          workflows: ${{{{ env.WORKFLOWS }}}}\n"
        return out

    def claims(self) -> str:
        out = self.header("Claims") + "\npermissions:\n  contents: read\n\nconcurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n  cancel-in-progress: true\n\n"
        out += comment("Weekly: what this repository claims can go false with nothing here changing, when cpp-ci's toolchain table moves" + (", or what the jobs of its own below watch" if self.m.get("claims", {}).get("jobs", "").strip() else "") + ". A failure opens an issue, or comments on the open one.", 0)
        out += f"on:\n  schedule:\n    - cron: '{self.cron('claims')}'\n  workflow_dispatch:\n\njobs:\n"
        extra = self.m.get("claims", {}).get("jobs", "")
        jobs = re.findall(r"^([A-Za-z_][\w-]*):$", extra, re.M) + ["matrix"]
        if extra.strip():
            out += indent(extra, 2) + "\n"
        out += comment("The README's CI matrix against the toolchain table cpp-ci's ladders resolve, at the commit every workflow here calls and at cpp-ci's main: the first is what CI runs, the second what a repin would run.", 2)
        out += f"  matrix:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: {self.action('actions/checkout')}\n        with:\n          persist-credentials: false\n\n"
        out += f"      - uses: {self.cpp_ci_uses('actions', 'readme-matrix')}\n\n"
        out += f"  report:\n    needs: [ {', '.join(jobs)} ]\n    if: failure() && github.event_name == 'schedule'\n    runs-on: ubuntu-24.04\n    permissions:\n      issues: write\n    steps:\n"
        out += "      - name: Open an issue, or comment on the open one\n        env:\n          GH_TOKEN: ${{ github.token }}\n          REPO: ${{ github.repository }}\n"
        out += "          RUN: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}\n"
        out += "          RESULTS: " + " ".join(f"{job}=${{{{ needs.{job}.result }}}}" for job in jobs) + "\n"
        out += "        run: |\n          set -euo pipefail\n          title=\"The weekly claims check failed\"\n"
        out += "          body=\"$(printf '[This run](%s) failed:\\n\\n' \"${RUN}\"; for result in ${RESULTS}; do printf -- '- %s: %s\\n' \"${result%%=*}\" \"${result#*=}\"; done)\"\n"
        out += "          open=\"$(gh issue list --repo \"${REPO}\" --state open --search \"in:title \\\"${title}\\\"\" --json number --jq '.[0].number // empty')\"\n"
        out += "          if [ -n \"${open}\" ]; then\n            gh issue comment \"${open}\" --repo \"${REPO}\" --body \"${body}\"\n"
        out += "          else\n            gh issue create --repo \"${REPO}\" --title \"${title}\" --body \"${body}\"\n          fi\n"
        return out

    def audit(self) -> str:
        spec = self.m.get("audit", {})
        out = self.header("Audit") + "\npermissions:\n  contents: read\n\nconcurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n  cancel-in-progress: true\n\n"
        out += "on:\n  pull_request:\n    branches: [ main ]\n  workflow_dispatch:\n\njobs:\n"
        out += comment("The stubs render from the manifest, every name an include comment lists is used, every ranges:: names its namespace, and the headers are layered.", 2)
        out += f"  audit:\n    uses: {self.cpp_ci_uses('workflows', 'audit.yml')}\n"
        given = "".join(f"{key}: {spec[key]}\n" for key in ("run", "layering") if key in spec)
        out += self.with_block("audit.yml", given, shared=False)
        return out

    # ---------------------------------------------------------------- the scripts run locally

    def script_header(self, what: str, root: bool = True) -> str:
        return ("#!/usr/bin/env bash\n"
                f"#          Copyright Rein Halbersma {self.m['copyright']}.\n"
                "# Distributed under the Boost Software License, Version 1.0.\n"
                "#    (See accompanying file LICENSE_1_0.txt or copy at\n"
                "#          http://www.boost.org/LICENSE_1_0.txt)\n"
                "\n"
                f"# Rendered by cpp-ci from {MANIFEST}: edit that, and run cpp-ci's stubs.py --write, rather than this file.\n"
                "#\n" + comment(what, 0) + "\nset -euo pipefail\n\n"
                + ('root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"\n' if root else ""))

    def cpp_ci_sh(self) -> str:
        out = self.script_header("Prints the path of a cpp-ci checkout at the commit the manifest pins, fetching it once into ${XDG_CACHE_HOME:-~/.cache}/cpp-ci/<commit>. setup-toolchain.sh and ci-local.sh run cpp-ci's own tools from it. CPP_CI_DIR names a checkout of your own instead, such as a cpp-ci branch under test.", root=False)
        out += f"readonly commit={self.m['pin']}\n"
        out += ('if [ -n "${CPP_CI_DIR:-}" ]; then\n        cd "${CPP_CI_DIR}" && pwd\n        exit 0\nfi\n'
                'checkout="${XDG_CACHE_HOME:-${HOME:-/root}/.cache}/cpp-ci/${commit}"\n'
                'if [ "$(git -C "${checkout}" rev-parse HEAD 2>/dev/null)" != "${commit}" ]; then\n'
                '        rm -rf "${checkout:?}"\n'
                '        mkdir -p "${checkout}"\n'
                '        git -C "${checkout}" init -q\n'
                '        git -C "${checkout}" fetch -q --depth 1 https://github.com/rhalbersma/cpp-ci "${commit}"\n'
                '        git -C "${checkout}" checkout -q FETCH_HEAD\n'
                'fi\n'

                'echo "${checkout}"\n')
        return out

    def setup_toolchain_sh(self) -> str:
        spec = self.m.get("setup", {})
        boost = spec.get("boost", "")
        out = self.script_header("Brings a fresh Ubuntu machine, such as a Claude Code cloud container, as close to the GitHub Actions runners as it gets, through cpp-ci's tools/setup-toolchain.sh at the pinned commit: every rung of the toolchain table with clang-tidy, libc++, GCC's 32-bit multilib, gcovr, actionlint and vcpkg, then this repository's hash-pinned requirements" + (f" and Boost's {boost.replace(',', ', ')} from the release tarball into /usr/local, which tools/ci-local.sh builds against" if boost else "") + ". --stable installs the stable rung alone" + (", without Boost" if boost else "") + ", for a CI job that builds there. It is idempotent.")
        out += ('case "${1:-}" in\n'
                f'        "") boost=({"--boost " + boost if boost else ""}) ;;\n'
                '        --stable) boost=() ;;\n'
                '        *) echo "usage: $0 [--stable]" >&2; exit 2 ;;\n'
                'esac\n'
                'cpp_ci="$("${root}/tools/cpp-ci.sh")"\n'
                'exec "${cpp_ci}/tools/setup-toolchain.sh" "$@" \\\n')
        out += "".join(f'        --requirements "${{root}}/{path}" \\\n' for path in spec.get("requirements", []))
        if spec.get("apt"):
            out += f'        --apt {",".join(spec["apt"])} \\\n'
        out += '        "${boost[@]}"\n'
        return out

    def ci_local_sh(self) -> str:
        out = self.script_header("Runs CI's Linux legs, in a container built as CI's is or on what setup-toolchain.sh installs, through cpp-ci's tools/ci_local.py at the pinned commit, which reads them from the stubs and the manifest: --quick before a commit, every leg before a push, --list for the legs in run order, --help for the rest. CI_LOCAL_DEPS=vcpkg builds the dependencies through vcpkg, as CI does; the default, system, takes the Boost setup-toolchain.sh installs. CI_LOCAL_TOOLCHAIN=host runs every leg on this machine's compilers, for one without Docker.")
        out += ('cpp_ci="$("${root}/tools/cpp-ci.sh")"\n'
                'exec python3 -I "${cpp_ci}/tools/ci_local.py" --caller "${root}" --deps "${CI_LOCAL_DEPS:-system}" "$@"\n')
        return out

    # ---------------------------------------------------------------- the README's CI tables

    def given(self, file: str, workflow: str, name: str) -> str:
        """An input of a ladder stub: the caller's value where its manifest sets one, else the workflow's default."""
        for line in self.ladders.get(file, {}).get("with", "").splitlines():
            key, _, value = line.partition(":")
            if key.strip() == name:
                return value.strip().strip('"')
        text = (self.cpp_ci / ".github/workflows" / workflow).read_text(encoding="utf-8")
        match = re.search(rf"^      {name}:\n(?:        .*\n)*?        default: (.*)$", text, re.M)
        if not match:
            raise ManifestError(f"{workflow} declares no default for {name}")
        return match.group(1).strip().strip('"')

    def badge(self, file: str) -> str:
        url = f"https://github.com/{self.readme_spec['repository']}/actions/workflows/{urllib.parse.quote(file + '.yml')}"
        return f"[![{LADDERS[file][0]}]({url}/badge.svg)]({url})"

    @staticmethod
    def table(head: list[str], rows: list[list[str]]) -> str:
        lines = [head, [":" + "-" * (len(cell) - 1) for cell in head]] + rows
        return "".join("| " + " | ".join(line) + " |\n" for line in lines)

    def toolchain_cell(self, file: str, entry: dict | None, rung: str) -> str:
        if entry is None:
            return "—"
        label = entry["label"]
        if file == "clang":
            return f"{label} (libstdc++ {entry['gcc_version']}{'-SVN' if entry['gcc_trunk'] == 'true' else ''})"
        if file == "apple-clang":
            return f"{entry['compiler']} ({label})"
        if file == "clang-cl":
            return f"{entry['clang_cl']} (VS {label})"
        if file == "msvc" and rung == "stable" and "msvc_floor" in self.readme_spec:
            return f"{label} ({self.readme_spec['msvc_floor']}+)"
        return label

    def target_rows(self) -> list[list[str]]:
        ndk = self.given("android", "android-ndk.yml", "ndk_version")
        apis = self.given("android", "android-ndk.yml", "api_levels").replace(",", ", ")
        releases = [release.strip() for release in self.given("ios", "ios.yml", "ios_versions").split(",")]
        legs = dict(re.findall(r'"(\d+)": \{"runner": "[^"]+", "xcode": "Xcode_([^"]+)"', (self.cpp_ci / ".github/workflows/ios.yml").read_text(encoding="utf-8")))
        if not set(releases) <= legs.keys():
            raise ManifestError(f"{MANIFEST}: [ladders.ios] names an iOS release ios.yml has no leg for")
        rows = [
            ["s390x", "GCC", "libstdc++", self.given("s390x", "s390x.yml", "gcc_version"), "`qemu-s390x`", self.badge("s390x")],
            ["WebAssembly", "Emscripten", "libc++", self.given("emscripten", "emscripten.yml", "emsdk_version"), "node", self.badge("emscripten")],
            ["Android", "Clang", "libc++", f"NDK {ndk}", f"API {apis}, under `qemu-aarch64`", self.badge("android")],
            ["iOS", "Apple Clang", "libc++", "Xcode " + ", ".join(legs[release] for release in releases), f"iOS {', '.join(releases)}, in the Simulator", self.badge("ios")],
        ]
        return [row for name, row in zip(("s390x", "emscripten", "android", "ios"), rows) if name not in self.omit]

    def readme_tables(self) -> str:
        toolchains = json.loads((self.cpp_ci / ".github/actions/toolchain/toolchains.json").read_text(encoding="utf-8"))
        rows = [[platform, compiler, library] + [self.toolchain_cell(file, toolchains[family].get(rung), rung) for rung in RUNGS] + [self.badge(file)]
                for platform, compiler, library, family, file in TOOLCHAIN_ROWS]
        out = self.table(["Platform", "Compiler", "Standard Library", "Stable", "Qualification", "Development", "Status"], rows)
        if not self.target_rows():
            return out
        out += "\nBeyond the three rungs, each of these targets builds with one toolchain release and runs the tests where the target runs:\n\n"
        out += self.table(["Target", "Compiler", "Standard Library", "Release", "Tests run under", "Status"], self.target_rows())
        return out

    def readme(self, current: str) -> str:
        """The README with its CI tables rendered between the two markers, which the caller places."""
        if current.count(README_BEGIN) != 1 or current.count(README_END) != 1 or current.index(README_BEGIN) > current.index(README_END):
            raise ManifestError(f"{README} needs one line {README_BEGIN} and, after it, one line {README_END}, for {MANIFEST}'s [readme]")
        before, rest = current.split(README_BEGIN, 1)
        after = rest.split(README_END, 1)[1]
        return f"{before}{README_BEGIN}\n\n{self.readme_tables()}\n{README_END}{after}"

    def enqueue_sh(self) -> str:
        out = self.script_header("Queues this branch for CI with the CI steward, through cpp-ci's tools/enqueue.py at the pinned commit, once tools/ci-local.sh has passed every leg on HEAD: it pushes the branch and comments on the CI queue issue, and prints the steward's session to wake. --depends names what the entry waits on, --dry-run checks without pushing.")
        out += ('cpp_ci="$("${root}/tools/cpp-ci.sh")"\n'
                'exec python3 -I "${cpp_ci}/tools/enqueue.py" --caller "${root}" "$@"\n')
        return out

    def session_start_sh(self) -> str:
        out = self.script_header("A Claude Code cloud session's SessionStart hook: installs what CI builds with, through tools/setup-toolchain.sh, so the session starts on the stable rung rather than on the image's own compilers. The script is idempotent, and its output goes to a log, not into the session.", root=False)
        out += ('if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then\n'
                '        exit 0\n'
                'fi\n\n'
                'log=/tmp/cpp-ci-setup-toolchain.log\n'
                'if ! "${CLAUDE_PROJECT_DIR}/tools/setup-toolchain.sh" > "${log}" 2>&1; then\n'
                '        echo "tools/setup-toolchain.sh failed; the last lines of ${log}:"\n'
                '        tail -n 20 "${log}"\n'
                '        exit 1\n'
                'fi\n\n'
                '# CMake, gcovr and the unversioned clang-format come from PyPI into ~/.local/bin.\n'
                'if [ -n "${CLAUDE_ENV_FILE:-}" ]; then\n'
                '        echo "export PATH=\\"${HOME:-/root}/.local/bin:\\${PATH}\\"" >> "${CLAUDE_ENV_FILE}"\n'
                'fi\n'
                'echo "The toolchain is installed (log: ${log}). tools/ci-local.sh runs CI\'s Linux legs on it, and tools/enqueue.sh queues a branch it passed for CI."\n')
        return out

    @staticmethod
    def claude_settings() -> str:
        hook = {"type": "command", "command": "$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"}
        return json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}, indent=2) + "\n"

    def scripts(self) -> dict[str, str]:
        return {"tools/cpp-ci.sh": self.cpp_ci_sh(), "tools/setup-toolchain.sh": self.setup_toolchain_sh(),
                "tools/ci-local.sh": self.ci_local_sh(), "tools/enqueue.sh": self.enqueue_sh(),
                ".claude/hooks/session-start.sh": self.session_start_sh(), ".claude/settings.json": self.claude_settings()}

    # ---------------------------------------------------------------- the files every caller shares

    def license_header(self) -> str:
        return (f"#          Copyright Rein Halbersma {self.m['copyright']}.\n"
                "# Distributed under the Boost Software License, Version 1.0.\n"
                "#    (See accompanying file LICENSE_1_0.txt or copy at\n"
                "#          http://www.boost.org/LICENSE_1_0.txt)\n\n")

    def template(self, name: str) -> str:
        return (self.cpp_ci / ".github/actions/audit/templates" / name).read_text(encoding="utf-8")

    def security_md(self) -> str:
        return ("# Security Policy\n\n## Reporting a Vulnerability\n\n"
                "If you discover a security vulnerability in this project, please report it privately\n"
                f"using [GitHub Security Advisories](https://github.com/{self.repository}/security/advisories/new)\n"
                "rather than opening a public issue.\n\n"
                "This project is maintained by a single volunteer on a reasonable-effort basis.\n"
                "As such, please allow at least 90 days to work on a fix before public disclosure.\n")

    def dependabot_yml(self) -> str:
        return self.license_header() + ("version: 2\nupdates:\n  - package-ecosystem: github-actions\n    directory: /\n    schedule:\n      interval: monthly\n"
                                        "    # One PR per cycle. Not just for quiet: github/codeql-action's init and\n"
                                        "    # analyze are separate dependencies that must move together, and a PR\n"
                                        "    # bumping either alone fails with a configuration-version mismatch.\n"
                                        "    groups:\n      actions:\n        patterns:\n          - \"*\"\n")

    def codecov_yml(self) -> str:
        spec = self.jobs.get("coverage", {}).get("with", "")
        floors = [int(value) for value in re.findall(r"^fail_under_(?:line|branch): *(\d+)", spec, re.M)]
        complete = len(floors) == 2 and min(floors) == 100
        if complete:
            why = ("Mirrors the Coverage workflow's gate of 100% line and 100% branch coverage: the whole project and every patch "
                   "stay at 100%, with zero tolerance, so Codecov's statuses are a second gate that branch protection can require.")
        else:
            why = ("Holds the 100% bar as the destination while the Coverage workflow's fail_under_line and fail_under_branch ratchet "
                   "toward it: the statuses stay informational until both thresholds reach 100, as a blocking 100% would fail every pull request.")
        flag = "" if complete else "        informational: true\n"
        return (self.license_header() + comment(why, 0) + "coverage:\n  status:\n"
                "    project:\n      default:\n        target: 100%\n        threshold: 0%\n" + flag +
                "    patch:\n      default:\n        target: 100%\n        threshold: 0%\n" + flag + "\ncomment: false\n")

    def gitignore_text(self) -> str:
        out = self.license_header() + "/build/\n/.vscode/\n\n"
        out += "# Written into the source tree by the Coverage workflow and by a local gcovr run.\n/coverage.txt\n/coverage.xml\n\n"
        out += "# Written by Python beside a script it imports or compiles.\n__pycache__/\n"
        if self.gitignore:
            out += f"\n# This repository's own, from {MANIFEST}.\n" + "".join(line + "\n" for line in self.gitignore)
        return out

    def shared(self) -> dict[str, str]:
        return {"SECURITY.md": self.security_md(), ".gitignore": self.gitignore_text(),
                ".github/dependabot.yml": self.dependabot_yml(), ".github/codecov.yml": self.codecov_yml(),
                ".clang-format": self.license_header() + self.template("clang-format"),
                "tools/mkdocs-requirements.txt": self.license_header() + self.template("mkdocs-requirements.txt")}

    # ---------------------------------------------------------------- everything

    def rendered_names(self) -> list[str]:
        return list(LADDERS) + list(ANALYSES) + CHECKS

    def render(self) -> dict[str, str]:
        out = {f"{name}.yml": self.ladder(name) for name in LADDERS}
        out |= {f"{name}.yml": self.analysis(name) for name in ANALYSES}
        out |= {f"{name}.yml": getattr(self, name.replace("-", "_"))() for name in CHECKS}
        out = {name: text for name, text in out.items() if name.removesuffix(".yml") not in self.omit}
        for name, text in out.items():
            for line in text.splitlines():
                if line.lstrip().startswith("#") and len(line) > WIDTH:
                    raise ManifestError(f"{MANIFEST}: a comment in {name} runs past {WIDTH} columns: {line.strip()}")
        return out


def sections(current: str, where: str = CLAUDE_MD) -> str:
    """The text with each shared section rendered from its template between its two markers, which the file places."""
    out, at, open_name = [], 0, None
    for marker in SECTION_MARKER.finditer(current):
        kind, name = marker.groups()
        if kind == "begin":
            if open_name is not None:
                raise ManifestError(f"{where}: section {name} begins inside section {open_name}")
            if not (SECTIONS / f"{name}.md").is_file():
                raise ManifestError(f"{where}: no shared section {name}; cpp-ci has {', '.join(sorted(path.stem for path in SECTIONS.glob('*.md')))}")
            out.append(current[at:marker.end()])
            open_name = name
        else:
            if open_name != name:
                raise ManifestError(f"{where}: section {name} ends where {open_name or 'no section'} is open")
            out.append("\n" + (SECTIONS / f"{name}.md").read_text(encoding="utf-8") + marker.group(0))
            open_name = None
        at = marker.end()
    if open_name is not None:
        raise ManifestError(f"{where}: section {open_name} has no end marker")
    return "".join(out) + current[at:]


def load(root: pathlib.Path) -> dict:
    path = root / MANIFEST
    if not path.is_file():
        raise ManifestError(f"no {MANIFEST} in {root}")
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except tomllib.TOMLDecodeError as error:
        raise ManifestError(f"{MANIFEST}: {error}") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="rewrite the stubs rather than check them")
    parser.add_argument("root", nargs="?", default=".", type=pathlib.Path)
    args = parser.parse_args(argv)
    try:
        renderer = Renderer(load(args.root))
        rendered = renderer.render()
    except ManifestError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    files = {f".github/workflows/{name}": text for name, text in rendered.items()} | renderer.scripts() | renderer.shared()
    if renderer.readme_spec:
        readme = args.root / README
        try:
            files[README] = renderer.readme(readme.read_text(encoding="utf-8") if readme.is_file() else "")
        except ManifestError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
    claude_md = args.root / CLAUDE_MD
    if claude_md.is_file():
        try:
            files[CLAUDE_MD] = sections(claude_md.read_text(encoding="utf-8"))
        except ManifestError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
    if args.write:
        for name, text in files.items():
            path = args.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            if name.endswith(".sh"):
                path.chmod(0o755)
        print(f"{len(files)} files written")
        return 0
    errors = 0
    for name, text in files.items():
        path = args.root / name
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
        if current != text:
            errors += 1
            print(f"error: {name} differs from what {MANIFEST} renders", file=sys.stderr)
            sys.stdout.writelines(difflib.unified_diff(current.splitlines(True), text.splitlines(True), f"a/{name}", f"b/{name}"))
        elif name.endswith(".sh") and not path.stat().st_mode & 0o111:
            errors += 1
            print(f"error: {name} is not executable", file=sys.stderr)
    for path in sorted((args.root / ".github/workflows").glob("*.y*ml")):
        if path.name not in rendered and path.stem not in renderer.own:
            errors += 1
            print(f"error: .github/workflows/{path.name} is neither rendered nor declared under [own] in {MANIFEST}", file=sys.stderr)
    print(f"{len(files)} files rendered, {errors} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
