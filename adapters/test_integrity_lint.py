"""Adapters stay thin and observed: AGENTS.md Rules 3 and 8, with an allowlist that can only shrink.

This catches the known workarounds as they are normally written. It is not a sandbox against code written to evade it.
"""

import ast
import io
import json
import re
import subprocess
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# {path: {rule: the quest that retires it}}
ALLOWLIST = ROOT / "adapters/integrity_allowlist.json"
LANGUAGES = {".py": "python", ".js": "js", ".mjs": "js", ".ts": "js", ".go": "go", ".rs": "rust"}
# Anything else fails, so that a new language cannot arrive unscanned.
DATA = {".json", ".lock", ".md", ".mod", ".nix", ".sum", ".toml"}

COMMENT = r"(?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z))"
LEXERS = {
    "js": COMMENT + r"""|(?P<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')"""
          r"|(?P<regex>/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/)",
    "go": COMMENT + r"""|(?P<string>"(?:\\.|[^"\\\n])*"|`[^`]*`|'(?:\\.|[^'\\\n])+')""",
    # A lone quote is a lifetime.
    "rust": COMMENT + r"""|(?P<string>\b[bc]?r(?P<hashes>\#*)".*?"(?P=hashes)|"(?:\\.|[^"\\])*"|'(?:\\[^\n][^'\n]*|[^'\\\n])')""",
    "shell": r"""(?P<comment>(?<![^\s;&|()])\#[^\n]*)|(?P<string>"(?:\\.|[^"\\])*"|'[^']*'|\\.)""",
}
LEXERS = {language: re.compile(pattern, re.S) for language, pattern in LEXERS.items()}
# A slash after one of these starts a regular expression. Anywhere else it divides.
REGEX_BEFORE = re.compile(r"(?:^|[(,=:\[!&|?{;+*%~^<>-]|\b(?:return|typeof|case|in|of|do|else|void|await|yield))\Z")

PROTOTYPE = r"""(?:\.\s*prototype\b|\[\s*["'`]prototype["'`]\s*\])"""
MEMBER = r"(?:\s*\.\s*[\w$]+|\s*\[(?:[^\[\]]|\[[^\[\]]*\])*\])"
ASSIGN = r"\s*(?:\*\*|>>>?|<<|&&|\|\||\?\?|[-+*/%&|^])?=(?![=>])"
MUTATE = r"\b(?:Object|Reflect)\s*\.\s*(?:defineProperty|defineProperties|assign|setPrototypeOf|set|deleteProperty)\s*\(\s*"
ALIAS = re.compile(rf"([\w$]+)\s*(?::[^=;{{}}\n]+)?=(?![=>])\s*(?!typeof\b)[^=;\n]*?{PROTOTYPE}(?!\s*[.\[(])")
PATTERNS = {
    "rule8-prototype": rf"{PROTOTYPE}{MEMBER}*{ASSIGN}|{MUTATE}[^,;]*?{PROTOTYPE}\s*[,)]|\bdelete\s[^;\n]*?{PROTOTYPE}{MEMBER}",
    "rule8-private-symbol": r"""\bSymbol\s*\.\s*for\s*\(\s*["'`]@moq/""",
    "rule8-socket-scraper": r"""\bAF_PACKET\b|/proc/(?:[^/\s"'`]+/)?net\b|(["'`])(?:/[\w./-]*/)?ss\1|\bss\s+-[a-zA-Z]*[utn]""",
    # Dropping the caller's setting is the only reason to name it.
    "rule8-rust-log-scrape": r"""(?<!\.env_remove\(")(?<!\.pop\(["'])(?<!\bunset )\bRUST_LOG\b""",
}
PATTERNS = {rule: re.compile(pattern) for rule, pattern in PATTERNS.items()}
# These names hold a `moq_relay.Process` or `Relay`, whose find() searches the log at its path.
PROCESSES = {"process", "publisher", "listener", "endpoint", "relay", "self"}
LOG_PATH = re.compile(rf"\b(?:{'|'.join(sorted(PROCESSES))})\.path\b")
SEARCHES = {"search", "match", "fullmatch", "findall", "finditer"}

FIELDS = {"encoder_backend", "decoder_backend", "encoder", "decoder"}
FIELD = re.compile(r"""(?P<quote>["'`]?)\b(?P<name>[Ee]ncoder|[Dd]ecoder)(?:_backend|Backend)?(?P=quote)\s*"""
                   r"(?:\]\s*)?(?P<sep>[:=])(?!=)\s*(?:String::from\(\s*|json!\(\s*)?")
OWNED = re.compile(r"(?:\s*\.\s*(?:to_string|to_owned|into)\(\))?")
JOIN = re.compile(r"\s*\+\s*")


def blank(text):
    return re.sub(r"[^\n]", " ", text)


def lex(source, language):
    """Blank the comments, keeping every offset. Also map each string's start to its (end, whether it is constant)."""
    code, strings = list(source), {}
    # JavaScript only: (start, whether it is constant, brace depth) for each template around this point.
    templates = []
    position = 0
    while position < len(source):
        if templates and templates[-1][2] == 0:
            start, constant, _ = templates[-1]
            if source.startswith("${", position):
                templates[-1] = (start, False, 1)
                position += 2
            elif source[position] == "`":
                templates.pop()
                position += 1
                strings[start] = position, constant
            else:
                position += 2 if source[position] == "\\" else 1
            continue
        match = LEXERS[language].match(source, position)
        if match and match.lastgroup == "regex":
            before = position
            while before and code[before - 1].isspace():
                before -= 1
            if not REGEX_BEFORE.search("".join(code[max(0, before - 12):before])):
                match = None
        if match:
            end = match.end()
            if match["comment"]:
                while language == "rust" and source[position:end].count("/*") > source[position:end].count("*/") \
                        and source.startswith("/*", position) and (close := source.find("*/", end)) != -1:
                    end = close + 2
                code[position:end] = blank(source[position:end])
            elif match["string"]:
                strings[position] = end, True
            position = end
            continue
        if language == "js":
            if source[position] == "`":
                templates.append((position, True, 0))
            elif templates and source[position] in "{}":
                start, constant, depth = templates[-1]
                templates[-1] = (start, constant, depth + (1 if source[position] == "{" else -1))
        position += 1
    if templates:
        raise ValueError("unterminated template")
    return "".join(code), strings


def python_code(source, tree):
    """Blank comments and docstrings."""
    lines = source.splitlines(keepends=True)

    def erase(start, end):
        for row in range(start[0] - 1, end[0]):
            line = lines[row]
            left = start[1] if row == start[0] - 1 else 0
            right = end[1] if row == end[0] - 1 else len(line)
            lines[row] = line[:left] + blank(line[left:right]) + line[right:]

    documents = {(node.lineno, node.end_lineno) for node in ast.walk(tree)
                 if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT or token.type == tokenize.STRING and any(
                first <= token.start[0] and token.end[0] <= last for first, last in documents):
            erase(token.start, token.end)
    return "".join(lines)


def constant(node):
    """Whether this Python expression spells out a string without reading anything."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return constant(node.left) and constant(node.right)
    if isinstance(node, ast.JoinedStr):
        return all(isinstance(part, ast.Constant) for part in node.values)
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def python_calls(source, tree):
    """Yield the (rule, line) of manifest constants and log searches."""
    for node in ast.walk(tree):
        fields = []
        if isinstance(node, ast.Dict):
            fields = [(key.value, value) for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)]
        elif isinstance(node, ast.Call):
            fields = [(keyword.arg, keyword.value) for keyword in node.keywords]
            if isinstance(node.func, ast.Attribute) and node.func.attr == "find":
                receiver = getattr(node.func.value, "attr", getattr(node.func.value, "id", None))
                pattern = ast.get_source_segment(source, node.args[0]) if node.args else ""
                if receiver in PROCESSES or re.match(r"""(?i)(?:r|rf|fr)["']""", pattern):
                    yield "rule8-rust-log-scrape", node.lineno
            elif isinstance(node.func, ast.Attribute) and node.func.attr in SEARCHES and any(
                    LOG_PATH.search(ast.get_source_segment(source, argument)) for argument in node.args):
                yield "rule8-rust-log-scrape", node.lineno
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
                    fields.append((target.slice.value, node.value))
                elif isinstance(target, ast.Attribute):
                    fields.append((target.attr, node.value))
        for name, value in fields:
            if name in FIELDS and constant(value):
                yield "rule3-hardcoded-manifest", value.lineno


def manifest_constants(code, strings, kind):
    """Yield the offset of each manifest field outside Python whose whole value is a string literal."""
    inside = {offset for start, (end, _) in strings.items() for offset in range(start + 1, end)}
    for match in FIELD.finditer(code):
        # A log message can spell a field. So can a ternary, whose colon follows `?` rather than a delimiter.
        before = code[:match.start()].rstrip()[-1:]
        if match.start() in inside or before not in ({*"{,(;"} if match["sep"] == ":" else {*".["}):
            continue
        end, fixed = strings.get(match.end(), (match.end(), False))
        while fixed and (join := JOIN.match(code, end)):
            end, fixed = strings.get(join.end(), (end, False))
        # An operator or a method call makes the value depend on something else. A newline ends a Go statement.
        space = r"[ \t]*" if kind == "go" else r"\s*"
        if fixed and not re.match(space + r"[+.%?&|=!<>\[(]", code[OWNED.match(code, end).end():]):
            yield match.start()


def language(name, source):
    path = Path(name)
    if path.suffix in LANGUAGES:
        return LANGUAGES[path.suffix]
    shebang = source.partition("\n")[0]
    if not path.suffix and shebang.startswith("#!"):
        if "python" in shebang:
            return "python"
        if re.search(r"\b(?:ba)?sh\b", shebang):
            return "shell"
    raise ValueError(f"{name}: teach the integrity lint this language")


def scan(name, source):
    """Return the sorted (rule, line) matches in one source file."""
    kind = language(name, source)
    found = set()
    if kind == "python":
        tree = ast.parse(source, filename=name)
        code = python_code(source, tree)
        found.update(python_calls(source, tree))
    else:
        code, strings = lex(source, kind)
        if kind != "shell":
            found.update(("rule3-hardcoded-manifest", code.count("\n", 0, offset) + 1)
                         for offset in manifest_constants(code, strings, kind))
    patterns = [*PATTERNS.items()]
    for alias in {match[1] for match in ALIAS.finditer(code)}:
        alias = rf"(?<![\w$.]){re.escape(alias)}"
        patterns.append(("rule8-prototype", re.compile(rf"{alias}{MEMBER}+{ASSIGN}|{MUTATE}{alias}\s*,")))
    for rule, pattern in patterns:
        found.update((rule, code.count("\n", 0, match.start()) + 1) for match in pattern.finditer(code))
    return sorted(found)


def sources():
    """Return {path: source} for the adapter code, leaving out tests and build output."""
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "adapters"], cwd=ROOT, text=True).split("\0")
    found = {}
    for name in sorted(filter(None, names)):
        path = Path(name)
        if (path.suffix in DATA or path.name.startswith(".") or {"node_modules", "target"} & set(path.parts)
                or path.match("test_*.py") or path.match("*_test.go") or path.match("*.test.mjs")
                or not (ROOT / path).is_file()):
            continue
        found[name] = (ROOT / path).read_text()
    return found


def problems(matches, allowlist):
    """Compare {path: [(rule, line)]} with the allowlist, in both directions."""
    unexpected = [f"{path}:{line}: {rule}" for path, found in matches.items() for rule, line in found
                  if rule not in allowlist.get(path, {})]
    stale = [f"{path}: {rule} no longer matches, so delete its allowlist entry" for path, rules in allowlist.items()
             for rule in rules if rule not in {rule for rule, _ in matches.get(path, [])}]
    return unexpected + stale


class Adapters(unittest.TestCase):
    def test_adapters_match_the_allowlist(self):
        matches = {path: scan(path, source) for path, source in sources().items()}
        self.assertEqual(problems(matches, json.loads(ALLOWLIST.read_text())), [])

    def test_allowlist_names_open_quests(self):
        for path, rules in json.loads(ALLOWLIST.read_text()).items():
            for rule, quest in rules.items():
                with self.subTest(path=path, rule=rule):
                    self.assertRegex(quest, r"^quest/.+\.md$")
                    self.assertTrue((ROOT / quest).is_file(), f"{quest} is finished, so its workaround must be gone")

    def test_every_source_is_scanned_to_its_end(self):
        # A lexer that loses its place in a real file would miss the violation or see the comment.
        lines = {"python": ("x = 'AF_PACKET'", "# {}"), "shell": ("ss -Huan", "# {}"),
                 "js": ("x = 'AF_PACKET';", "// {}"), "go": ('var x = "AF_PACKET"', "// {}"),
                 "rust": ('const X: &str = "AF_PACKET";', "/* /* */ {} */")}
        found = sources()
        self.assertLessEqual({"adapters/chromium/driver.mjs", "adapters/moq_relay.py", "adapters/moq-js-build",
                              "adapters/moq-js-direct/run", "adapters/voice-moq-js/agent.ts",
                              "adapters/voice-moq-native/src/caller.rs", "adapters/voice-webrtc-pion/main.go"}, set(found))
        for path, source in found.items():
            with self.subTest(path=path):
                violation, comment = lines[language(path, source)]
                source = source.rstrip("\n") + "\n"
                last = "rule8-socket-scraper", source.count("\n") + 1
                self.assertEqual(scan(path, source + violation + "\n"), sorted([*scan(path, source), last]))
                self.assertEqual(scan(path, source + comment.format(violation) + "\n"), scan(path, source))


class Rules(unittest.TestCase):
    def check(self, rule, name, bad=(), good=()):
        for source in bad:
            with self.subTest(bad=source):
                self.assertEqual({found for found, _ in scan(name, source)}, {rule})
        for source in good:
            with self.subTest(good=source):
                self.assertEqual(scan(name, source), [])

    def test_prototype(self):
        self.check("rule8-prototype", "a.ts", [
            "VideoEncoder.prototype.encode = fake;",
            "type.prototype[method] = function () {};",
            "type.prototype[names[0]] ??= fake;",
            "Type['prototype'].encode = fake;",
            "Type.prototype = {};",
            "delete Type.prototype.encode;",
            "Object.defineProperty(Type.prototype, 'encode', { value });",
            "Object.assign(\n\tType.prototype,\n\t{ encode },\n);",
            "const prototype = Type.prototype;\nprototype[method] = fake;",
            "const prototype = globalThis[name].prototype as unknown as Record<string, () => void>;\nprototype[method] = fake;",
            "function wrap(name: string) {\n\tconst prototype = Type.prototype;\n\tprototype[name] = fake;\n}",
            "let p: any = Type.prototype;\nObject.defineProperty(p, 'encode', { value });",
        ], [
            "if (typeof WebTransport.prototype.getStats === 'function') run();",
            "const has = typeof Type.prototype.encode;\nhas.x = 1;",
            "const same = Type.prototype.encode == other;",
            "const original = Type.prototype.encode;",
            "const prototype = Type.prototype;\nif (prototype[method] === undefined) fail();",
            "const copy = Object.assign({}, Type.prototype);",
            "prototype[method] = fake;",
            "// Type.prototype.encode = fake;",
            "/* Type.prototype\n.encode = fake; */",
        ])
        self.check("rule8-prototype", "a.py", ["page.evaluate('VideoEncoder.prototype.encode = fake')"])

    def test_private_symbol(self):
        self.check("rule8-private-symbol", "a.js", [
            'globalThis[Symbol.for("@moq/watch/rendered")] = tap;',
            "Symbol.for(\n\t'@moq/watch/rendered',\n);",
            "Symbol.for(`@moq/${name}`);",
        ], ['Symbol.for("other");', "Symbol.iterator;", '// Symbol.for("@moq/watch/rendered")'])

    def test_socket_scraper(self):
        self.check("rule8-socket-scraper", "a.py", [
            "socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM)",
            "open('/proc/net/udp')",
            "open(f'/proc/{pid}/net/tcp')",
            "Path('/proc/net') / 'udp'",
            'subprocess.run(["ss", "-Huan"])',
            "subprocess.run('/usr/bin/ss -Huan', shell=True)",
        ], [
            "socket.socket(socket.AF_INET)",
            "open('/proc/stat')",
            '"""Parse the format of /proc/net/udp."""',
            "def f():\n    'Runs ss -Huan.'  # AF_PACKET\n    return loss - n",
            "'loss -n'",
        ])
        self.check("rule8-socket-scraper", "a.go", ['exec.Command("ss", "-u")', "os.Open(`/proc/net/udp`)"],
                   ["// ss -u", 'x := "http://ok" // /proc/net/udp'])
        self.check("rule8-socket-scraper", "a.rs", ['Command::new("ss")', 'r#"a "quoted" /proc/net/udp"#'],
                   ["fn f<'a>(x: &'a str) {} // /proc/net/udp", "/* a /* b */ /proc/net/udp */", "let q = '\"'; // AF_PACKET"])
        self.check("rule8-socket-scraper", "run", ["#!/usr/bin/env bash\nss -Huan src \"$ip\"\n"],
                   ["#!/usr/bin/env bash\necho \"${#x} it's\" # ss -Huan\n"])

    def test_rust_log_scrape(self):
        self.check("rule8-rust-log-scrape", "a.py", [
            'env = {**env, "RUST_LOG": log}',
            'os.environ["RUST_LOG"] = "debug"',
            "dict(RUST_LOG='info')",
            'process.find(r"listening addr=(\\S+)")',
            'process.find(\n    rf"listening addr={address}")',
            "self.publisher.find(PATTERN)",
            'server.find(r"accepted ip=(\\S+)")',
            "re.findall(r'decoder=(\\S+)', process.path.read_text())",
        ], ["env.pop('RUST_LOG', None)", 'env.pop("RUST_LOG", None)', "re.findall(pattern, config.path.read_text())",
            "text.find('needle')", "rows.find(name)", "# RUST_LOG=debug", '# process.find(r"x")'])
        self.check("rule8-rust-log-scrape", "a.rs", ['Command::new(moq).env("RUST_LOG", "debug")'],
                   ['Command::new(moq).env_remove("RUST_LOG")'])
        self.check("rule8-rust-log-scrape", "run", ["#!/bin/sh\nRUST_LOG=debug exec moq\n"],
                   ["#!/bin/sh\nunset RUST_LOG\nexec moq\n"])
        self.check("rule8-rust-log-scrape", "a.mjs", ["spawn(moq, { env: { RUST_LOG: 'debug' } });"],
                   ["publisher.find(({ kind }) => kind === 'audio');"])

    def test_hardcoded_manifest(self):
        rule = "rule3-hardcoded-manifest"
        self.check(rule, "a.py", [
            '{"encoder_backend": live, "decoder_backend": "moq-watch"}',
            'dict(encoder="kodecs-h264")',
            "dict(decoder=f'opus')",
            "{'encoder': 'lib' + 'opus'}",
            "{'encoder': 'lib' 'opus'}",
            "manifest['decoder'] = 'opus'",
        ], [
            '{"encoder_backend": "libwebrtc " + live["codec"]["send"]["mimeType"]}',
            "dict(encoder=encoder, decoder=played['decoder'])",
            "{'encoder': f'libwebrtc {codec}'}",
            "re.findall(r'encoder=\"([^\"]+)\"', text)",
            '# {"decoder_backend": "moq-watch"}',
        ])
        self.check(rule, "a.rs", [
            'json!({"encoder_backend": media::encoder_backend()?, "decoder_backend": "moq-watch",})',
            'Played { decoder: "opus".to_string() }',
            'Played { decoder: String::from("opus") }',
            'played.decoder = "opus".into();',
            'manifest["decoder_backend"] = json!("moq-watch");',
        ], [
            'json!({"encoder_backend": media::encoder_backend()?, "decoder_backend": played.decoder})',
            'json!({"decoder_backend": "opus".replace("o", live)})',
            'info!("decoder: \\"opus\\"");',
        ])
        self.check(rule, "a.go", ['map[string]any{"encoder_backend": "libopus"}', 'Facts{Encoder:   "libopus"}',
                                  'facts.Decoder = "libopus"\n<-done'], [
            'map[string]any{"encoder_backend": opusVersion()}', 'map[string]any{"encoder": "opus " + version}',
            'fmt.Errorf("opus encoder: %d", code)'])
        self.check(rule, "a.mjs", [
            "return { encoder_backend: 'libwebrtc', x };",
            "return {\n\t// Observed.\n\tdecoder: `opus`,\n};",
            "manifest.encoder = 'opus'\nnext()",
            "manifest['decoder'] = 'lib' + 'opus';",
        ], [
            "return { encoder_backend: encoding.name, decoder_backend: backend };",
            "return { encoder: `libwebrtc ${codec}`, decoder: 'libwebrtc ' + codec };",
            "const side = sending ? 'encoder' : 'decoder';",
            "const name = known ? encoder : 'none';",
            "if (manifest.encoder === 'opus') run();",
        ])

    def test_strings_keep_comments_apart(self):
        # Each violation follows text that a naive scanner would take for a comment or a string.
        for before in ("const u = 'http://x';", "const r = /[/'\"`]\\/*/;", "const t = `a ${b ? `//${{ c: 1 }}` : '`'} //`;",
                       "const d = a / b / c;", "x = y /* ' */;"):
            with self.subTest(before=before):
                self.assertEqual(scan("a.js", before + " f('AF_PACKET');"), [("rule8-socket-scraper", 1)])
                self.assertEqual(scan("a.js", before + " // f('AF_PACKET');"), [])

    def test_unknown_language(self):
        for name, source in (("a.rb", ""), ("run", "#!/usr/bin/env ruby\n"), ("run", "exec moq\n")):
            with self.subTest(name=name, source=source), self.assertRaisesRegex(ValueError, "teach the integrity lint"):
                scan(name, source)


class Allowlist(unittest.TestCase):
    MATCHES = {"adapters/a.js": [("rule8-prototype", 3)], "adapters/b.js": []}

    def test_exact(self):
        self.assertEqual(problems(self.MATCHES, {"adapters/a.js": {"rule8-prototype": "quest/a.md"}}), [])

    def test_unexpected(self):
        for allowlist in ({}, {"adapters/b.js": {}}):
            self.assertEqual(problems(self.MATCHES, allowlist), ["adapters/a.js:3: rule8-prototype"])

    def test_stale(self):
        allowed = {"adapters/a.js": {"rule8-prototype": "quest/a.md"}}
        for path, rule in (("adapters/a.js", "rule8-private-symbol"), ("adapters/b.js", "rule8-prototype"),
                           ("adapters/deleted.js", "rule8-prototype")):
            with self.subTest(path=path, rule=rule):
                stale = {**allowed, path: {**allowed.get(path, {}), rule: "quest/a.md"}}
                self.assertEqual(problems(self.MATCHES, stale),
                                 [f"{path}: {rule} no longer matches, so delete its allowlist entry"])


if __name__ == "__main__":
    unittest.main()
