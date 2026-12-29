"""Build the checkout's native Voice adapters and mediasoup browser bundle before capture."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from runner.build_cache import cached, key


def tool(name):
    """Nix store paths identify the whole pinned tool. Hash mutable wrappers too."""
    path = Path(shutil.which(name) or name).resolve(strict=True)
    if path.is_relative_to("/nix/store"):
        return str(path)
    return str(path), key([path])


def compile_adapter(name):
    src = Path("adapters") / name
    common = [Path("adapters/compile.py"), src / "build"]
    artifact = name
    if name in ("voice-webrtc-pion", "voice-websocket-tcp"):
        def sources():
            return [src / "go.mod", src / "go.sum", *(p for p in src.glob("*.go") if not p.name.endswith("_test.go"))]

        opus = subprocess.check_output(["pkg-config", "--cflags", "--libs", "opus"], text=True)
        settings = [tool("go"), tool("pkg-config"), tool(os.environ.get("CC", "cc")), opus]
        settings += [os.environ.get(var) for var in ("GOFLAGS", "GOOS", "GOARCH", "GOAMD64", "GOARM64",
                                                    "CGO_ENABLED", "CGO_CFLAGS", "CGO_LDFLAGS")]

        def build(output):
            subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false", "-o", output, "."],
                           cwd=src, check=True)

    elif name == "voice-moq-native":
        def sources():
            return [Path("flake.lock"), src / "Cargo.toml", src / "Cargo.lock", *(src / "src").rglob("*.rs")]

        settings = [tool("cargo"), tool(os.environ.get("RUSTC", "rustc")), tool(os.environ.get("CC", "cc")),
                    os.environ.get("RUSTFLAGS"), os.environ.get("CARGO_ENCODED_RUSTFLAGS")]

        def build(output):
            subprocess.run(["cargo", "build", "--quiet", "--locked", "--release"], cwd=src, check=True)
            target = src / os.environ.get("CARGO_TARGET_DIR", "target")
            shutil.copy2(target / "release" / name, output)

    elif name == "webrtc-mediasoup-sfu":
        artifact += ".js"
        peer = src / "peer.js"

        def sources():
            return [peer, src / "package.json", src / "package-lock.json"]

        modules = Path(os.environ["BENCH_MEDIASOUP_SFU"]).resolve()
        esbuild = modules / "node_modules/.bin/esbuild"
        settings = [str(modules), tool(str(esbuild)), tool("node")]
        if os.environ.get("ESBUILD_BINARY_PATH"):
            settings.append(tool(os.environ["ESBUILD_BINARY_PATH"]))

        def build(output):
            # Resolve imports from the pinned tree even with a local node_modules.
            subprocess.run([esbuild, "--sourcefile=peer.js", "--bundle", "--format=esm", "--external:./media.mjs",
                            "--external:./webrtc-stats.mjs", "--log-level=warning", f"--outfile={output}"],
                           input=peer.read_bytes(), cwd=modules, check=True)

    else:
        raise ValueError(f"unknown adapter {name}")

    def identify():
        return f"{name}-{key(common + sources(), settings)}"

    cached("builds", identify, Path(".tmp") / artifact, build)


if __name__ == "__main__":
    compile_adapter(sys.argv[1])
