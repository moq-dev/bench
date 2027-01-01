"""Check the file inputs of quest tasks without importing or executing the suites."""

import ast
import re
import shlex
import subprocess
import tomllib
import unittest
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = tomllib.loads((ROOT / "quest.toml").read_text())
FILES = {Path(name) for name in subprocess.check_output(
    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT, text=True
).split("\0") if name}


def covers(task, path):
    # Quest matches root-relative segments and descendants of matched directories.
    def matches(pattern):
        return any(p.full_match(pattern.rstrip("/")) for p in (path, *path.parents))

    return (any(map(matches, task["paths"] + task.get("inputs", [])))
            and not any(map(matches, task.get("exclude", []))))


def python_imports(path, source):
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
            level = 0
        elif isinstance(node, ast.ImportFrom):
            # 'from . import matrix' and 'from .matrix import Cell' both load matrix.
            base = node.module or ""
            names = [base, *(f"{base}.{alias.name}".strip(".") for alias in node.names)]
            level = node.level
        else:
            continue
        roots = [path.parents[level - 1]] if level else [Path(), path.parent]
        if not level and path.parts[0] == "adapters":
            roots.append(Path("adapters"))
            if path.parent.name == "moq-js-direct":
                roots.extend([Path("adapters/moq-native"), Path("adapters/moq-js-relay")])
        for root in roots:
            for name in names:
                module = root
                for part in name.split("."):
                    if part:
                        module /= part
                        for file in (module / "__init__.py", module.with_suffix(".py")):
                            if file in FILES:
                                yield file


def cargo_inputs(manifest):
    # Include automatic bins, examples, benches, tests, build.rs and explicitly named targets.
    crate = manifest.parent
    yield crate / "Cargo.lock"
    yield from (p for p in FILES if p.is_relative_to(crate) and p.suffix == ".rs")
    package = tomllib.loads((ROOT / manifest).read_text())
    for target in ("lib", "bin", "example", "test", "bench"):
        targets = package.get(target, [])
        for item in [targets] if isinstance(targets, dict) else targets:
            if "path" in item:
                yield local(crate / item["path"])
    build = package["package"].get("build")
    if isinstance(build, str):
        yield local(crate / build)


def local(path):
    return (ROOT / path).resolve().relative_to(ROOT)


@cache
def dependencies(path):
    if path.name == "Cargo.toml":
        return set(cargo_inputs(path))
    if path.suffix == ".rs":
        return {local(path.parent / name) for name in re.findall(
            r'include(?:_str|_bytes)?!\s*\(\s*"([^"]+)"', (ROOT / path).read_text())}
    if path.suffix in (".mjs", ".js", ".ts"):
        files = set()
        for name in re.findall(r"""\b(?:from|import|require)\s*\(?\s*['"]((?:\.|@/)[^'"]+)['"]""", (ROOT / path).read_text()):
            name = name.split("?")[0]
            module = Path("site/src") / name[2:] if name.startswith("@/") else local(path.parent / name)
            candidates = [module]
            for ext in (".js", ".mjs", ".ts"):
                candidates.extend([Path(str(module) + ext), module / ("index" + ext)])
            # The Chromium driver serves shared modules at the page's own origin.
            if path.parts[0] == "adapters" and name.startswith("./"):
                candidates.append(Path("adapters/chromium") / module.name)
            files.add(next(p for p in candidates if p in FILES))
        return files
    if path.suffix in ("", ".py"):
        source = (ROOT / path).read_text()
        if path.suffix == ".py" or source.startswith("#!/usr/bin/env python"):
            return set(python_imports(path, source))
        return {Path(name.replace(".", "/") + ("/__main__.py" if (ROOT / name).is_dir() else ".py"))
                for name in re.findall(r"python3 .*?-m ([\w.]+)", source)}
    return set()


def entries(command):
    for step in command.split(" && "):
        args = shlex.split(step)
        # A step may name the staged Voice epoch it rehearses.
        while re.match(r"[A-Z_]+=", args[0]):
            args.pop(0)
        if args[:3] == ["python3", "-m", "unittest"]:
            if "discover" in args:
                folder = Path(args[args.index("-s") + 1])
                yield from (p for p in FILES if p.is_relative_to(folder) and p.match("test*.py"))
            else:
                for name in args[3:]:
                    if not name.startswith("-"):
                        yield Path(name if name.endswith(".py") else name.replace(".", "/") + ".py")
        elif args[:2] == ["node", "--test"]:
            yield from map(Path, args[2:])
        elif args[0] == "cargo":
            yield Path(args[args.index("--manifest-path") + 1])
        elif args[0] == "go":
            crate = Path(args[args.index("-C") + 1])
            yield from (p for p in FILES if p.is_relative_to(crate) and p.suffix in (".go", ".mod", ".sum"))
        elif args[0] != "quest":
            yield Path(args[0])


INSTALL = ("package.json", "package-lock.json", "bun.lock", ".npmrc")


# These files enter through scripts, CLI arguments and browser routes, outside language imports.
def runtime_inputs(name):
    if name == "quest-check":
        yield from map(Path, ("quest.toml", "AGENTS.md", "CLAUDE.md", "flake.nix", "flake.lock"))
        for path in FILES:
            if path.parts[0] in (".agents", ".claude") and path.name == "SKILL.md":
                yield path
            if path.parts[:2] == (".github", "workflows"):
                yield path
            if path.parts[0] == "quest" and path.suffix == ".md":
                yield path
                for link in re.findall(r"\]\(/([^#)]+)", (ROOT / path).read_text()):
                    yield Path(link)
    if name == "runner":
        yield from (p for p in FILES if p.parent == Path("runner/fixtures"))
    if name in ("voice-runner", "voice-netem"):
        yield Path("runner/fixtures/voice")
    if name == "voice-corpus-live":
        yield Path("grader/voice/grade")
    if name == "site":
        yield from (p for p in FILES if p.parts[0] == "site" and p.suffix in (".ts", ".js", ".mjs"))
    if name == "moq-native":
        yield Path("adapters/moq-native-relay/run")
        yield Path("adapters/moq-native-direct/run")
    if name == "voice-moq-js":
        yield Path("adapters/moq-js-build")
    if name in ("voice-webrtc-chrome", "voice-webrtc-livekit-live"):
        # Loaded by new Worker(), outside the page's import graph.
        yield Path("adapters/chromium/voice-track.mjs")
    if name in ("voice-moq-js", "voice-webrtc-chrome", "voice-webrtc-livekit-live",
                "voice-webrtc-pion-live", "voice-websocket-tcp-netem", "voice-moq-native-netem"):
        adapter = name.removesuffix("-live").removesuffix("-netem")
        yield from (p for p in FILES if p.parent == Path("adapters") / adapter)
    if name == "voice-staged-live":
        yield Path("adapters/moq-js-build")
        yield from (p for p in FILES if p.parts[0] == "adapters" and p.parts[1].startswith("voice-") and p.name in ("run", "build"))
    if name == "build-live":
        yield from (p for p in FILES if p.parts[0] == "adapters" and not p.parts[1].startswith("voice-")
                    and (p.name == "run" or p.suffix in (".js", ".mjs")))


class CacheScopes(unittest.TestCase):
    def test_dependencies(self):
        for name, task in CONFIG["tests"].items():
            with self.subTest(task=name):
                self.assertTrue(task["paths"])
                todo = set(entries(task["run"])) | set(runtime_inputs(name))
                seen = set()
                while todo:
                    path = todo.pop()
                    seen.add(path)
                    if name == "quest-check":
                        # Quest checks that link targets exist, without loading their imports.
                        continue
                    todo.update(dependencies(path) - seen)
                    if path.suffix == ".py":
                        todo.update(p / "__init__.py" for p in path.parents
                                    if p / "__init__.py" in FILES and p / "__init__.py" not in seen)
                if Path("runner/matrix.py") in seen:
                    seen.update(map(Path, ("profiles/epoch-1/policy.toml", "profiles/epoch-1/scenarios.toml", "profiles/av/schema.toml", "profiles/av/epochs.toml", "profiles/epoch-2/policy.toml", "profiles/epoch-2/scenarios.toml", "flake.lock")))
                if Path("grader/voice/registry.py") in seen:
                    # Epoch 99 stands for the next one, which must need no edit to quest.toml.
                    seen.update(map(Path, ("profiles/voice/schema.toml", "profiles/voice/epochs.toml", "profiles/voice-epoch-99/policy.toml")))
                if Path("grader/av/registry.py") in seen:
                    # Keep every A/V epoch profile in the cache key, including the next staged epoch.
                    seen.update(p for p in FILES if p == Path("profiles/av/schema.toml") or p == Path("profiles/av/epochs.toml")
                                or len(p.parts) > 1 and p.parts[0] == "profiles" and p.parts[1].startswith("epoch-"))
                self.assertEqual(sorted(str(p) for p in seen if not covers(task, p)), [])

    def test_scans(self):
        for name in ("shipping-chromium", "integrity-lint", "build", "build-live", "install-scripts", "voice-runner"):
            task = CONFIG["tests"][name]
            if name == "install-scripts":
                patterns = [f"**/{file}" for file in INSTALL]
            elif name == "integrity-lint":
                patterns = ["adapters/**", "quest/**"]
            elif name == "voice-runner":
                # The registry checks execute permission without importing the launchers.
                patterns = ["adapters/voice-*/run"]
            elif name == "build-live":
                patterns = ["adapters/moq-js-*", "adapters/moq-native*", "adapters/moq_relay.py", "adapters/webrtc-*", "adapters/chromium/**", "adapters/live_slots.py", "adapters/test_build.py"]
            else:
                patterns = ["adapters/**"]
            with self.subTest(task=name):
                self.assertFalse(task.get("exclude"))
                self.assertLessEqual(set(patterns), set(task["paths"] + task.get("inputs", [])))

    def test_shell(self):
        for name in ("publish", "site"):
            self.assertEqual(CONFIG["tests"][name]["dev_shell"], "publish")
        for path in FILES:
            if path.suffix in (".js", ".mjs", ".ts"):
                self.assertFalse(covers({"paths": CONFIG["repo"]["shell"]}, path), path)

    def test_no_new_cargo_crates(self):
        allowed = ({Path("adapters/voice-moq-native/Cargo.toml")}
                   if (ROOT / "quest/m8/retire-voice-moq-native-crate.md").is_file() else set())
        self.assertEqual(sorted(str(p) for p in FILES if p.name == "Cargo.toml" and p not in allowed), [])
