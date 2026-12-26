#!/usr/bin/env python3
"""Skip building and running a test whose every input is what it was when it last passed.

    pass_list.py select BUILD STORE   after configuring: hash each program's inputs, list what is left
    pass_list.py build  BUILD ARGS    cmake --build of what is left
    pass_list.py test   BUILD ARGS    ctest of what is left, keeping its results
    pass_list.py record BUILD STORE   add the hash of each program that built and whose tests passed

A program's hash covers its sources, every file its compiles read, the compiler, the compile and link flags, the
libraries it links and loads, its tests' commands and properties, and the sanitizers' options. What cannot be traced
so is never skipped, as a program that is told where the sources are, since it may read any of them as it runs.

PASS_LIST_CONFIG names the configuration under a generator that holds several, as Visual Studio does.
"""

import collections
import functools
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

FORMAT = "1"
HEADERS = {".h", ".hh", ".hpp", ".hxx", ".ipp", ".inc", ".tcc", ""}
WINDOWS = os.name == "nt"
KEPT = 4  # manifests per program, so that going back to an earlier state is a hit too


@functools.cache
def digest(path):
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def paths_in(words):
    """The absolute paths among the words of a command, or after an equals sign or a comma in one."""
    return [os.path.normpath(p) for w in words for p in (w, *re.split(r"[\s=,;]", w)) if os.path.isabs(p)]


def output(*command, cwd=None):
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True).stdout


@functools.cache
def compiler_identity(path):
    if pathlib.PurePath(path).name.lower() == "cl.exe":
        # cl.exe only drives the front end and the code generator beside it.
        return [digest(f) for f in sorted(pathlib.Path(path).parent.glob("*.dll"))] + [digest(path)]
    identity = [output(path, "--version"), digest(os.path.realpath(path))]
    if "gcc" in identity[0].lower() or "Free Software" in identity[0]:
        identity.append(digest(os.path.realpath(output(path, "-print-prog-name=cc1plus").strip())))
    return identity


@functools.cache
def surroundings():
    """What a build and a run take from the machine without naming it: the linker, the assembler and the image."""
    tools = [digest(os.path.realpath(t)) for t in map(shutil.which, ("ld", "as", "ld.lld")) if t]
    options = {k: v for k, v in sorted(os.environ.items()) if k.endswith("SAN_OPTIONS") or k in ("ImageVersion", "PASS_LIST_SETTINGS")}
    return [platform.system(), platform.machine(), tools, options]


@functools.cache
def processor():
    """What -march=native resolves to, for the flags that ask."""
    try:
        text = pathlib.Path("/proc/cpuinfo").read_text()
        return re.findall(r"^(?:flags|Features|model name|CPU part)\s*:.*$", text, re.M)[:2]
    except OSError:
        return [platform.processor()]


class Build:
    def __init__(self, directory):
        self.dir = pathlib.Path(directory).resolve()
        self.api = self.dir / ".cmake/api/v1"
        self.config = os.environ.get("PASS_LIST_CONFIG", "")

    def configure(self):
        query = self.api / "query"
        query.mkdir(parents=True, exist_ok=True)
        for kind in ("codemodel-v2", "toolchains-v1"):
            (query / kind).touch()
        subprocess.run(["cmake", str(self.dir)], check=True, stdout=subprocess.DEVNULL)

    def load(self):
        reply = self.api / "reply"
        index = json.loads(max(reply.glob("index-*.json")).read_text())
        def read(kind):
            return json.loads((reply / next(o["jsonFile"] for o in index["objects"] if o["kind"] == kind)).read_text())
        model = read("codemodel")
        self.source = pathlib.Path(model["paths"]["source"])
        self.compilers = {t["language"]: t["compiler"]["path"] for t in read("toolchains")["toolchains"] if "path" in t["compiler"]}
        configuration = next((c for c in model["configurations"] if c["name"] == self.config), model["configurations"][0])
        self.targets = {}
        for entry in configuration["targets"]:
            target = json.loads((reply / entry["jsonFile"]).read_text())
            self.targets[target["id"]] = target
        self.tests = self.list_tests()
        return self

    def list_tests(self):
        """CTest names a test's command only where the program exists, so a missing one is stood in for meanwhile."""
        missing = [p for t in self.targets.values() if t["type"] == "EXECUTABLE"
                   for a in t["artifacts"][:1] if not (p := self.dir / a["path"]).exists()]
        try:
            for program in missing:
                program.parent.mkdir(parents=True, exist_ok=True)
                program.touch(mode=0o755)
            return json.loads(output(*self.ctest, "--show-only=json-v1"))["tests"]
        finally:
            for program in missing:
                program.unlink(missing_ok=True)

    @functools.cached_property
    def built_by_default(self):
        """The targets a plain build builds: a project may hold others, as one that must not compile."""
        if (self.dir / "build.ninja").exists():
            # "all" and each directory's own, as test/all, are aliases of files and of one another.
            text = (self.dir / "build.ninja").read_text(encoding="utf-8")
            aliases = {n: re.split(r"(?<!\$) ", i) for n, i in re.findall(r"^build (\S+): phony (.+)$", text, re.M)}
            files, pending = set(), ["all"]
            while pending:
                if (current := pending.pop()) not in files:
                    files.add(current)
                    pending += aliases.get(current, [])
            files = {re.sub(r"\$(.)", r"\1", f).replace("\\", "/") for f in files}
            return {i for i, t in self.targets.items() if any(a["path"] in files for a in t.get("artifacts", []))}
        everything = next(t for t in self.targets.values() if t["name"] == "ALL_BUILD" and t["paths"]["build"] == ".")
        found, pending = set(), [everything["id"]]
        while pending:
            if (current := pending.pop()) not in found:
                found.add(current)
                pending += [d["id"] for d in self.targets.get(current, {}).get("dependencies", [])]
        return found

    @property
    def ctest(self):
        return ["ctest", "--test-dir", str(self.dir), *(["-C", self.config] if self.config else [])]

    @property
    def cmake_build(self):
        return ["cmake", "--build", str(self.dir), *(["--config", self.config] if self.config else [])]

    def portable(self, path):
        """Free of where this checkout sits, as a runner's and a container's differ."""
        path = re.sub(r"\\+", "/", str(path)) if WINDOWS else str(path)
        for place, name in ((self.dir, "<build>"), (self.source, "<source>")):
            path = re.sub(re.escape(place.as_posix()), name, path, flags=re.I if WINDOWS else 0)
        return path

    def local(self, path):
        return path.replace("<build>", self.dir.as_posix()).replace("<source>", self.source.as_posix())

    def closure(self, target):
        """The target and every library of the project it depends on, or nothing where one runs a custom command."""
        found, pending = {}, [target["id"]]
        while pending:
            current = pending.pop()
            if current in found or current.startswith("ZERO_CHECK"):
                continue
            t = self.targets[current]
            if t["type"] == "UTILITY" or any(s.get("isGenerated") for s in t.get("sources", [])):
                return None
            found[current] = t
            pending += [d["id"] for d in t.get("dependencies", [])]
        return [found[i] for i in sorted(found)]

    @functools.cached_property
    def project_headers(self):
        """The names of the project's own headers: a new one may come before the header a compile read last time."""
        files = output("git", "-c", "safe.directory=*", "ls-files", "-co", "--exclude-standard", cwd=self.source).splitlines()
        return sorted(f for f in files if pathlib.PurePath(f).suffix in HEADERS - {""} or "/include/" in f"/{f}")

    def programs(self):
        """Each executable that can be traced, with its tests."""
        tests = collections.defaultdict(list)
        for test in self.tests:
            # Anywhere in the command, as an emulator goes ahead of its program and a script takes it as -Dname=path.
            for path in {os.path.realpath(p) for p in paths_in(test.get("command", []))}:
                tests[path].append(test)
        for target in self.targets.values():
            if target["type"] != "EXECUTABLE" or target["id"] not in self.built_by_default or not (closure := self.closure(target)):
                continue
            artifact = os.path.realpath(self.dir / target["artifacts"][0]["path"])
            if not self.told_of_sources(closure, tests.get(artifact, [])):
                yield target, closure, artifact, tests.get(artifact, [])

    def told_of_sources(self, closure, tests):
        defines = [d["define"] for t in closure for g in t.get("compileGroups", []) for d in g.get("defines", [])]
        flags = [f["fragment"] for t in closure for g in t.get("compileGroups", []) for f in g.get("compileCommandFragments", [])]
        given = defines + [f for f in flags if "-D" in f]
        # A file that a test's command names is hashed; a directory may be read anywhere below.
        given += [p for t in tests for p in paths_in(t["command"]) if not os.path.isfile(p)]
        return any("<source>" in self.portable(w).replace("<build>", "") for w in given)

    def named_files(self, closure, tests):
        """The files that flags and tests' commands name, as an ignorelist or a script."""
        fragments = [f["fragment"] for t in closure for g in t.get("compileGroups", []) for f in g.get("compileCommandFragments", [])]
        fragments += [f["fragment"] for t in closure for f in t.get("link", {}).get("commandFragments", []) if f["role"] == "flags"]
        fragments += [w for t in tests for w in t["command"]]
        return {p for p in paths_in(fragments) if os.path.isfile(p)}

    def recipe(self, closure, tests):
        """Everything but the contents of the files that the compiles and the link read."""
        # vcpkg's own record of what it installed, whose DLLs a program on Windows loads.
        parts = [FORMAT, surroundings(), self.project_headers, digest(self.dir / "vcpkg_installed/vcpkg/status")]
        for target in closure:
            groups = [{k: v for k, v in g.items() if k != "sourceIndexes"} | {"sources": [target["sources"][i]["path"] for i in g["sourceIndexes"]]}
                      for g in target.get("compileGroups", [])]
            parts += [target["name"], target["type"], groups, target.get("link"), target.get("archive")]
            parts += [compiler_identity(self.compilers[g["language"]]) for g in groups]
        for test in tests:
            properties = [p for p in test.get("properties", []) if p["name"] != "WORKING_DIRECTORY"]
            parts.append([test["name"], test["command"], properties])
        text = self.portable(json.dumps(parts, sort_keys=True))
        if re.search(r"-m(?:arch|cpu|tune)=native", text):
            text += json.dumps(processor())
        return text

    def hash(self, recipe, files):
        h = hashlib.sha256(recipe.encode())
        for file in files:
            h.update(f"\n{file} {digest(self.local(file))}".encode())
        return h.hexdigest()


def load_store(path):
    try:
        store = json.loads(pathlib.Path(path).read_text())
        if store.get("format") == FORMAT:
            return store
    except (OSError, ValueError):
        pass
    return {"format": FORMAT, "files": [], "programs": {}}


def select(build, store_path):
    build.configure()
    build.load()
    store = load_store(store_path)
    skipped, kept_programs = [], []
    skip_tests, reached = [], set()
    for target, closure, _, tests in build.programs():
        reached.update(t["name"] for t in closure)
        recipe = build.recipe(closure, tests)
        for entry in store["programs"].get(target["name"], []):
            if build.hash(recipe, [store["files"][i] for i in entry["files"]]) == entry["hash"]:
                skipped.append(target["name"])
                skip_tests += [t["name"] for t in tests]
                break
        else:
            kept_programs.append(target["name"])
    # A library comes with the programs left that link it; one that no traced program links is always built.
    traced = set(skipped) | set(kept_programs)
    others = [t["name"] for t in build.targets.values()
              if t["type"] != "UTILITY" and t["id"] in build.built_by_default and t["name"] not in reached and not t.get("isGeneratorProvided")]
    dropped = set(skip_tests)
    plan = {"skipped": skipped, "targets": sorted(kept_programs + others), "skip_tests": sorted(dropped),
            "tests": [t["name"] for t in build.tests if t["name"] not in dropped]}
    (build.dir / "pass-list.json").write_text(json.dumps(plan))
    (build.dir / "pass-list-tests.txt").write_text("".join(f"{t}\n" for t in plan["tests"]))
    print(f"::notice::{len(skipped)} of {len(traced)} programs already passed with these inputs; {len(plan['targets'])} left to build")


def run_build(build, arguments):
    plan = json.loads((build.dir / "pass-list.json").read_text())
    if not plan["skipped"]:
        return subprocess.run([*build.cmake_build, *arguments]).returncode
    if not plan["targets"]:
        return 0
    return subprocess.run([*build.cmake_build, *arguments, "--target", *plan["targets"]]).returncode


def run_test(build, arguments):
    plan = json.loads((build.dir / "pass-list.json").read_text())
    if not plan["tests"]:
        return 0
    return subprocess.run([*build.ctest, "--output-junit", "pass-list-results.xml",
                           "--tests-from-file", str(build.dir / "pass-list-tests.txt"), *arguments]).returncode


def msbuild_reads(build, target):
    """The files a target's compiles read, from the logs MSBuild tracks its own rebuilds by."""
    directory = build.dir / target["paths"]["build"]
    logs = list(directory.glob(f"{target['name']}.dir/{build.config}/*.tlog/*cl.read.*.tlog"))
    sources, files = set(), set()
    for log in logs:
        for line in log.read_text(encoding="utf-16").splitlines():
            if line.startswith("^"):
                sources.update(line[1:].split("|"))
            else:
                files.add(line.lower())
    files |= {s.lower() for s in sources}
    # Not what the tools keep for themselves, which differs from run to run.
    return sources, {f for f in files if pathlib.PurePath(f).suffix not in {".pdb", ".obj", ".tlog", ".rsp"} and os.path.isfile(f)}


def reads(build, closure):
    """Every file the compiles of these targets read, or nothing where one of them left no trace."""
    expected = sum(len(g["sourceIndexes"]) for t in closure for g in t.get("compileGroups", []))
    if (build.dir / "build.ninja").exists():
        objects = {o: f for o, f in ninja_reads(build).items() if any(f"CMakeFiles/{t['name']}.dir/" in o for t in closure)}
        return set().union(*objects.values()) if len(objects) >= expected else None
    traces = [msbuild_reads(build, t) for t in closure if t.get("compileGroups")]
    return set().union(*(f for _, f in traces)) if sum(len(s) for s, _ in traces) >= expected else None


@functools.cache
def ninja_reads(build):
    """The files each object's compile read, from Ninja's own log."""
    read, current = {}, None
    for line in output("ninja", "-t", "deps", cwd=build.dir).splitlines():
        if line.startswith("    "):
            read[current].add(os.path.normpath(build.dir / line.strip()))
        elif line and line.endswith("(VALID)"):
            current = line.split(": #deps")[0]
            read[current] = set()
        elif line:
            current = None
            read[current] = set()
    read.pop(None, None)
    return read


def loaded_by(program):
    """The shared libraries it loads, which can change under an unchanged program."""
    if platform.system() != "Linux":
        return set()
    listing = subprocess.run(["ldd", program], capture_output=True, text=True).stdout
    return {os.path.realpath(p) for p in re.findall(r"(/\S+) \(0x", listing)}


def linked_files(build, closure):
    for target in closure:
        for fragment in target.get("link", {}).get("commandFragments", []):
            path = build.dir / fragment["fragment"].strip('"')
            if fragment["role"] == "libraries" and path.is_file():
                yield os.path.normpath(path)


def record(build, store_path):
    build.load()
    old = load_store(store_path)
    results = {}
    junit = build.dir / "pass-list-results.xml"
    if junit.exists():
        results = {c.get("name"): c.get("status") == "run" for c in ET.parse(junit).getroot().iter("testcase")}
    built_libraries = {os.path.normpath(build.dir / a["path"]) for t in build.targets.values() for a in t.get("artifacts", [])}
    programs = {n: [e | {"files": [old["files"][i] for i in e["files"]]} for e in entries] for n, entries in old["programs"].items()}
    skipped, added = set(json.loads((build.dir / "pass-list.json").read_text())["skipped"]), 0
    current = set()
    for target, closure, artifact, tests in build.programs():
        name = target["name"]
        current.add(name)
        if name in skipped or not os.path.exists(artifact) or not all(results.get(t["name"]) for t in tests):
            continue
        if (files := reads(build, closure)) is None:
            continue
        files = files.union(loaded_by(artifact), linked_files(build, closure), build.named_files(closure, tests)) - built_libraries
        files = sorted(build.portable(f) for f in files)
        entry = {"hash": build.hash(build.recipe(closure, tests), files), "files": files}
        programs[name] = [entry, *(e for e in programs.get(name, []) if e["files"] != files or e["hash"] != entry["hash"])][:KEPT]
        added += 1
    names = sorted({f for n, entries in programs.items() if n in current for e in entries for f in e["files"]})
    index = {f: i for i, f in enumerate(names)}
    store = {"format": FORMAT, "files": names, "programs": {
        n: [{"hash": e["hash"], "files": [index[f] for f in e["files"]]} for e in entries] for n, entries in programs.items() if n in current}}
    pathlib.Path(store_path).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(store_path).write_text(json.dumps(store, separators=(",", ":")))
    print(f"::notice::{added} programs added to the pass list")
    if summary := os.environ.get("GITHUB_OUTPUT"):
        with open(summary, "a") as f:
            f.write(f"added={added}\n")


def main():
    phase, directory, *rest = sys.argv[1:]
    build = Build(directory)
    if phase in ("select", "record"):
        {"select": select, "record": record}[phase](build, *rest)
        return 0
    return {"build": run_build, "test": run_test}[phase](build, rest)


if __name__ == "__main__":
    sys.exit(main())
