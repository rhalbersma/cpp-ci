#!/usr/bin/env python3
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

"""stubs.py on a caller's manifest: what renders, that every call it renders names a workflow or action of this
checkout with inputs that workflow declares, the manifest's errors, and the check's verdicts on a caller's tree."""

import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import stubs  # noqa: E402

try:
    import yaml
except ImportError:
    yaml = None

PIN = "0123456789abcdef0123456789abcdef01234567"

MANIFEST = f'''
prefix = "DEMO"
copyright = "2026"
pin = "{PIN}"
release = "v9.9.9"

[schedule]
canary = "11 2 * * 3"
claims = "22 3 * * 3"
codeql = "33 4 * * 3"
coverage = "44 5 * * 3"
scorecard = "55 6 * * 3"

[inputs]
vcpkg_features = "test"

[changes]
unbuilt = ["^bench/"]
readme_examples = true

[ladders.gcc]
legs = ["std_test_suites", "i686"]

[ladders.gcc.comments]
i686 = "The caller's own reason for the 32-bit leg."

[ladders.gcc.extra.gcc_cxx29]
comment = "A leg of the caller's own."
with = """
tiers: development
cxx_flags: -std=gnu++2d
"""

[jobs.clang-format]
with = """
# What the formatter reads.
paths: include test
"""

[own.fuzz]
canary = true
'''


def renderer(text=MANIFEST):
    import tomllib
    return stubs.Renderer(tomllib.loads(text))


class Render(unittest.TestCase):
    def setUp(self):
        self.rendered = renderer().render()

    def test_every_shared_workflow_renders(self):
        self.assertEqual(set(self.rendered), {f"{name}.yml" for name in list(stubs.LADDERS) + list(stubs.ANALYSES) + stubs.CHECKS})

    def test_the_std_test_suites_run_at_trunk(self):
        leg = re.search(r"\n  std_test_suites:\n.*?(?=\n  \w+:\n|\Z)", self.rendered["gcc.yml"], re.S).group(0)
        self.assertIn("tiers: development", leg)

    def test_a_trunk_suite_schedule_is_refused(self):
        with self.assertRaisesRegex(stubs.ManifestError, "std_test_suite_trunk is retired"):
            renderer(MANIFEST.replace('[schedule]\n', '[schedule]\nstd_test_suite_trunk = "1 1 * * 1"\n'))

    def test_every_call_names_this_checkout_and_inputs_its_workflow_declares(self):
        r = renderer()
        for name, text in self.rendered.items():
            for kind, target in re.findall(rf"uses: rhalbersma/cpp-ci/\.github/(workflows|actions)/([\w.+-]+)@{PIN} # v9\.9\.9", text):
                path = stubs.CPP_CI / ".github" / kind / target
                self.assertTrue(path.exists(), f"{name} calls {kind}/{target}, which this checkout lacks")
            for job in re.split(r"\n(?=  \w+:\n)", text):
                call = re.search(r"uses: rhalbersma/cpp-ci/\.github/workflows/([\w.+-]+)@", job)
                given = re.search(r"\n    with:\n((?:      .*\n|\n)*)", job + "\n")
                if call and given:
                    keys = set(re.findall(r"^      (\w+):", given.group(1), re.M))
                    self.assertLessEqual(keys, r.declared_inputs(call.group(1)), f"{name} passes an input {call.group(1)} does not declare")

    def test_third_party_actions_take_this_checkouts_own_pins(self):
        checkout = re.search(r"actions/checkout@([0-9a-f]{40} # \S+)", (stubs.CPP_CI / ".github/workflows/pages.yml").read_text())
        self.assertIn(f"actions/checkout@{checkout.group(1)}", self.rendered["changes.yml"])

    @unittest.skipIf(yaml is None, "PyYAML is not installed")
    def test_every_stub_is_yaml_and_every_gate_needs_every_leg(self):
        for name, text in self.rendered.items():
            document = yaml.safe_load(text)
            jobs = document["jobs"]
            if "all" in jobs:
                legs = [job for job in jobs if job != "all"]
                self.assertEqual(jobs["all"]["needs"], legs, name)

    def test_legs_run_in_the_standard_order_then_the_callers_own(self):
        gcc = self.rendered["gcc.yml"]
        self.assertIn("needs: [ changes, gcc_ladder, i686, std_test_suites, gcc_cxx29 ]", gcc)
        self.assertIn("# The caller's own reason for the 32-bit leg.", gcc)
        self.assertIn("-DDEMO_BUILD_STD_TEST_SUITES=ON", gcc)

    def test_the_macos_ladders_run_only_when_the_canary_dispatches_them(self):
        for name in stubs.CANARY_ONLY:
            text = self.rendered[f"{name}.yml"]
            self.assertNotIn("pull_request", text, name)
            self.assertNotIn("changes", text, name)
            self.assertNotIn(" / all", text, name)
            self.assertIn("  workflow_dispatch:\n", text, name)
            self.assertNotIn("reduce_on_pr", text, name)
        self.assertIn("pull_request", self.rendered["gcc.yml"])

    def test_shared_inputs_reach_the_ladders_but_not_the_checks_that_take_no_dependencies(self):
        self.assertIn("vcpkg_features: test", self.rendered["gcc.yml"])
        self.assertIn("vcpkg_features: test", self.rendered["codeql.yml"])
        self.assertNotIn("vcpkg_features", self.rendered["consumption.yml"])
        self.assertIn("      # What the formatter reads.\n      paths: include test\n", self.rendered["clang-format.yml"])

    def test_changes_lists_every_workflow_no_ladder_builds(self):
        changes = self.rendered["changes.yml"]
        self.assertIn("|^bench/'", changes)
        self.assertIn("(actionlint|audit|canary|claims|clang-format|codeql|compile-budget|consumption|coverage|fuzz|pages|scorecard)", changes)
        self.assertIn("examples()", changes)

    def test_coverage_is_skipped_inside_the_shared_workflow_so_its_check_is_reported(self):
        coverage = self.rendered["coverage.yml"]
        self.assertIn("    needs: changes\n    uses: rhalbersma/cpp-ci/.github/workflows/coverage.yml@", coverage)
        self.assertIn("      needed: ${{ needs.changes.outputs.coverage == 'true' }}\n", coverage)
        self.assertNotIn("    if:", coverage)

    def test_codeql_runs_on_every_pull_request(self):
        self.assertNotIn("changes", self.rendered["codeql.yml"])

    @unittest.skipIf(yaml is None, "PyYAML is not installed")
    def test_the_changes_job_classifies_a_pull_request(self):
        script = yaml.safe_load(self.rendered["changes.yml"])["jobs"]["changes"]["steps"][-1]["run"]
        with tempfile.TemporaryDirectory() as scratch:
            scratch = pathlib.Path(scratch)
            repo, output = scratch / "repo", scratch / "output"
            git = ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
            base = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

            def classify(path, event="pull_request", author="someone"):
                subprocess.run([*git, "reset", "-q", "--hard", base], check=True)
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text("changed\n")
                subprocess.run([*git, "add", "-A"], check=True)
                subprocess.run([*git, "commit", "-q", "-m", "change"], check=True)
                output.write_text("")
                subprocess.run(["bash", "-c", script], cwd=repo, check=True,
                               env={"PATH": os.environ["PATH"], "EVENT": event, "AUTHOR": author, "BASE": base,
                                    "RUNNER_TEMP": str(scratch), "GITHUB_OUTPUT": str(output)})
                return dict(line.split("=") for line in output.read_text().splitlines())

            self.assertEqual(classify("CONTRIBUTING.md"), {"build": "false", "coverage": "false"})
            self.assertEqual(classify("include/demo/a.hpp"), {"build": "true", "coverage": "true"})
            self.assertEqual(classify(".github/workflows/coverage.yml"), {"build": "false", "coverage": "true"})
            self.assertEqual(classify(".github/workflows/codeql.yml"), {"build": "false", "coverage": "false"})
            self.assertEqual(classify("include/demo/a.hpp", author="dependabot[bot]"), {"build": "false", "coverage": "false"})
            self.assertEqual(classify("CONTRIBUTING.md", event="schedule"), {"build": "true", "coverage": "true"})

    def test_the_canary_dispatches_the_ladders_and_the_callers_own_and_reads_back_six_hours_later(self):
        canary = self.rendered["canary.yml"]
        self.assertIn("- cron: '11 2 * * 3'\n    - cron: '11 8 * * 3'", canary)
        self.assertIn("fuzz.yml", canary)
        self.assertNotIn("codeql.yml c", canary)

    def test_a_canary_run_by_hand_dispatches_or_reports_never_both(self):
        canary = self.rendered["canary.yml"]
        self.assertIn("options: [ dispatch, report ]\n        default: dispatch", canary)
        self.assertIn("if: github.event.schedule == '11 2 * * 3' || inputs.phase == 'dispatch'", canary)
        self.assertIn("if: github.event.schedule == '11 8 * * 3' || inputs.phase == 'report'", canary)


    def test_an_omitted_workflow_neither_renders_nor_is_dispatched_nor_has_a_row(self):
        r = renderer('omit = ["ios", "consumption"]\n' + MANIFEST + '\n[readme]\nrepository = "rhalbersma/demo"\n')
        rendered = r.render()
        self.assertEqual(set(self.rendered) - set(rendered), {"ios.yml", "consumption.yml"})
        self.assertNotIn("ios.yml", rendered["canary.yml"])
        self.assertNotIn("consumption.yml", rendered["canary.yml"])
        self.assertEqual([row[0] for row in r.target_rows()], ["s390x", "WebAssembly", "Android"])

    def test_without_targets_the_readme_has_no_second_table(self):
        r = renderer('omit = ["s390x", "emscripten", "android", "ios"]\n' + MANIFEST + '\n[readme]\nrepository = "rhalbersma/demo"\n')
        self.assertNotIn("Beyond the three rungs", r.readme_tables())


class Errors(unittest.TestCase):
    def test_only_a_workflow_that_can_be_omitted_without_settings_is(self):
        with self.assertRaisesRegex(stubs.ManifestError, "omit is a list out of"):
            renderer('omit = ["gcc"]\n' + MANIFEST)
        with self.assertRaisesRegex(stubs.ManifestError, "pages is omitted, and has settings"):
            renderer('omit = ["pages"]\n' + MANIFEST + "\n[jobs.pages]\nwith = 'module_dir: doc'\n")

    def fails(self, text, message):
        with self.assertRaisesRegex(stubs.ManifestError, message):
            renderer(text).render()

    def test_a_manifest_names_only_what_cpp_ci_renders(self):
        self.fails(MANIFEST + "\n[ladders.icc]\n", "names no ladder")
        self.fails(MANIFEST.replace('"std_test_suites", "i686"', '"i686", "bmi3"'), "no standard leg")
        self.fails(MANIFEST + "\n[own.gcc]\n", "a workflow cpp-ci renders")
        self.fails(MANIFEST + "\n[jobs.lint]\n", "names no rendered workflow")

    def test_a_manifest_pins_a_commit_and_schedules_every_weekly_run(self):
        self.fails(MANIFEST.replace(PIN, "v0.18.0"), "full commit hash")
        self.fails(MANIFEST.replace('codeql = "33 4 * * 3"\n', ""), "codeql as a five-field cron")
        self.fails(MANIFEST.replace('canary = "11 2 * * 3"', 'canary = "11 20 * * 3"'), "before 18:00")

    def test_a_comment_the_manifest_brings_stays_within_the_width(self):
        self.fails(MANIFEST.replace("# What the formatter reads.", "# " + "x" * 120), "past 120 columns")


class Check(unittest.TestCase):
    def run_main(self, root, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            return stubs.main([*args, str(root)]), err.getvalue()

    def test_the_check_passes_what_it_wrote_and_fails_any_difference_or_undeclared_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / ".github/workflows").mkdir(parents=True)
            (root / stubs.MANIFEST).write_text(MANIFEST, encoding="utf-8")
            self.assertEqual(self.run_main(root, "--write")[0], 0)
            (root / ".github/workflows/fuzz.yml").write_text("name: Fuzz\n", encoding="utf-8")
            self.assertEqual(self.run_main(root), (0, ""))
            gcc = root / ".github/workflows/gcc.yml"
            gcc.write_text(gcc.read_text(encoding="utf-8").replace("tiers: stable", "tiers: development"), encoding="utf-8")
            status, err = self.run_main(root)
            self.assertEqual(status, 1)
            self.assertIn("gcc.yml differs", err)
            self.run_main(root, "--write")
            (root / ".github/workflows/lint.yml").write_text("name: Lint\n", encoding="utf-8")
            status, err = self.run_main(root)
            self.assertEqual(status, 1)
            self.assertIn("lint.yml is neither rendered nor declared", err)

    def test_the_local_scripts_render_executable_and_pinned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / ".github/workflows").mkdir(parents=True)
            (root / stubs.MANIFEST).write_text(MANIFEST + '\n[setup]\nrequirements = ["tools/mkdocs-requirements.txt"]\nboost = "hash2,test"\n', encoding="utf-8")
            self.assertEqual(self.run_main(root, "--write")[0], 0)
            self.assertIn(f"readonly commit={PIN}\n", (root / "tools/cpp-ci.sh").read_text(encoding="utf-8"))
            setup = (root / "tools/setup-toolchain.sh").read_text(encoding="utf-8")
            self.assertIn('"") boost=(--boost hash2,test) ;;', setup)
            self.assertIn('--requirements "${root}/tools/mkdocs-requirements.txt"', setup)
            self.assertIn("tools/ci_local.py", (root / "tools/ci-local.sh").read_text(encoding="utf-8"))
            self.assertIn("tools/enqueue.py", (root / "tools/enqueue.sh").read_text(encoding="utf-8"))
            self.assertTrue((root / ".claude/hooks/session-start.sh").stat().st_mode & 0o111)
            settings = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["hooks"]["SessionStart"][0]["hooks"][0]["command"], "$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh")
            (root / "tools/ci-local.sh").chmod(0o644)
            status, err = self.run_main(root)
            self.assertEqual(status, 1)
            self.assertIn("tools/ci-local.sh is not executable", err)

    def test_the_files_every_caller_shares_render_from_the_manifest(self):
        shared = renderer().shared()
        self.assertEqual(sorted(shared), [".clang-format", ".github/codecov.yml", ".github/dependabot.yml", ".gitignore", "SECURITY.md", "tools/mkdocs-requirements.txt"])
        self.assertIn("https://github.com/rhalbersma/demo/security/advisories/new", shared["SECURITY.md"])
        self.assertIn("informational: true", shared[".github/codecov.yml"])
        complete = renderer(MANIFEST + '\n[jobs.coverage]\nwith = """\nfail_under_line: 100\nfail_under_branch: 100\n"""\n').shared()
        self.assertNotIn("informational", complete[".github/codecov.yml"])
        own = renderer(MANIFEST.replace('release = "v9.9.9"', 'release = "v9.9.9"\nrepository = "someone/other"\ngitignore = ["/data/"]')).shared()
        self.assertIn("https://github.com/someone/other/security", own["SECURITY.md"])
        self.assertTrue(own[".gitignore"].endswith("/data/\n"))
        self.assertIn("IndentWidth: 8", shared[".clang-format"])
        self.assertIn("AlignOperands: AlignAfterOperator", shared[".clang-format"])

    def test_the_readme_tables_render_between_the_markers_and_a_drifted_cell_fails(self):
        readme = f"# Demo\n\nWe test:\n\n{stubs.README_BEGIN}\nan old table\n{stubs.README_END}\n\nMore prose.\n"
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / ".github/workflows").mkdir(parents=True)
            (root / stubs.MANIFEST).write_text(MANIFEST + '\n[readme]\nrepository = "someone/demo"\nmsvc_floor = "17.11"\n', encoding="utf-8")
            (root / stubs.README).write_text(readme, encoding="utf-8")
            self.assertEqual(self.run_main(root, "--write")[0], 0)
            text = (root / stubs.README).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# Demo\n\nWe test:\n\n"))
            self.assertTrue(text.endswith(f"{stubs.README_END}\n\nMore prose.\n"))
            self.assertNotIn("an old table", text)
            compilers = re.findall(r"^\| (?:Linux|Windows|macOS) \| ([^|]+) \| ([^|]+) \|", text, re.M)
            self.assertEqual(compilers, [("GCC", "libstdc++"), ("MinGW", "libstdc++"), ("Clang", "libstdc++"), ("Clang", "libc++"), ("Apple Clang", "libc++"), ("Clang-CL", "MSVC"), ("MSVC", "MSVC")])
            self.assertEqual(re.findall(r"^\| (s390x|WebAssembly|Android|iOS) \|", text, re.M), ["s390x", "WebAssembly", "Android", "iOS"])
            self.assertRegex(text, r"\| Windows \| MSVC \| MSVC \| \S+ \(17\.11\+\) \|")
            self.assertIn("(https://github.com/someone/demo/actions/workflows/clang-libc%2B%2B.yml)", text)
            self.assertEqual(self.run_main(root), (0, ""))
            (root / stubs.README).write_text(text.replace("| Linux | GCC | libstdc++ | ", "| Linux | GCC | libstdc++ | 14 or "), encoding="utf-8")
            status, err = self.run_main(root)
            self.assertEqual(status, 1)
            self.assertIn("README.md differs", err)
            (root / stubs.README).write_text("# Demo\n", encoding="utf-8")
            status, err = self.run_main(root)
            self.assertEqual(status, 1)
            self.assertIn("README.md needs one line", err)

    def test_a_readme_row_follows_the_callers_own_inputs(self):
        manifest = MANIFEST + '\n[ladders.ios]\nwith = """\nios_versions: "26,27"\n"""\n\n[readme]\nrepository = "someone/demo"\n'
        tables = renderer(manifest).readme_tables()
        self.assertRegex(tables, r"\| iOS \| Apple Clang \| libc\+\+ \| Xcode [^,|]+, [^,|]+ \| iOS 26, 27, in the Simulator \|")

    def test_the_shared_claude_md_sections_render_between_their_markers(self):
        own = "# CLAUDE.md\n\n## Our own\n\nKept.\n\n"
        placed = own + "<!-- cpp-ci: begin ci-queue -->\nDRIFTED TEXT\n<!-- cpp-ci: end ci-queue -->\n\n## Also ours\n"
        rendered = stubs.sections(placed)
        self.assertTrue(rendered.startswith(own + "<!-- cpp-ci: begin ci-queue -->\n## CI queue\n"))
        self.assertTrue(rendered.endswith(".\n<!-- cpp-ci: end ci-queue -->\n\n## Also ours\n"))
        self.assertNotIn("DRIFTED TEXT", rendered)
        self.assertEqual(stubs.sections(rendered), rendered)
        self.assertEqual(stubs.sections(own), own)
        for broken, message in [("<!-- cpp-ci: begin nonesuch -->\n<!-- cpp-ci: end nonesuch -->\n", "no shared section nonesuch"),
                                ("<!-- cpp-ci: begin comments -->\n", "comments has no end marker"),
                                ("<!-- cpp-ci: end comments -->\n", "ends where no section is open"),
                                ("<!-- cpp-ci: begin comments -->\n<!-- cpp-ci: begin nodiscard -->\n", "nodiscard begins inside section comments")]:
            with self.assertRaisesRegex(stubs.ManifestError, message):
                stubs.sections(broken)

    def test_every_shared_section_is_one_heading_and_cpp_cis_own_claude_md_is_current(self):
        for template in stubs.SECTIONS.glob("*.md"):
            text = template.read_text(encoding="utf-8")
            self.assertRegex(text, r"\A## [^\n]+\n\n", template.name)
            self.assertNotIn("\n## ", text[3:], template.name)
            self.assertTrue(text.endswith(".\n") or text.endswith("```\n"), template.name)
        own = stubs.CPP_CI / stubs.CLAUDE_MD
        current = own.read_text(encoding="utf-8")
        self.assertIn("<!-- cpp-ci: begin ci-queue -->", current)
        self.assertEqual(stubs.sections(current), current)

    def test_a_missing_manifest_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self.run_main(pathlib.Path(directory))[0], 1)


if __name__ == "__main__":
    unittest.main()
