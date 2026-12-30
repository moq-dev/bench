"""Build and measure the pinned browser consumer entrypoints.

The report is deliberately independent of benchmark run schemas.  Every input is resolved from
Nix-provided paths, and esbuild's splitting output is retained so lazy assets cannot disappear from
the headline number.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGES = ("@moq/net", "@moq/watch", "@moq/publish", "hls.js", "livekit-client")
ENTRYPOINTS = {
    "@moq/net": 'import { Connection } from "@moq/net"; export const connect = (url) => new Connection({ url: new URL(url) });\n',
    "@moq/watch": 'import { Connection } from "@moq/net"; import { Player } from "@moq/watch"; export const player = (canvas, url, name) => { const connection = new Connection({ url: new URL(url) }); return new Player({ origin: connection.origin, name, video: { canvas, visible: "always" }, audio: { volume: 1 } }); };\n',
    "@moq/publish": 'import * as Publish from "@moq/publish"; export const broadcast = (url, name, source, sound) => { const connection = new Publish.Net.Connection({ url: new URL(url) }); const capture = new Publish.Video.Capture({ source }); const broadcast = new Publish.Broadcast({ origin: connection.origin, name, display: capture.out.display }); const video = new Publish.Video.Encoder("video", { broadcast, capture, config: { codec: "avc1.4D401F" } }); const audioCapture = new Publish.Audio.Capture({ source: sound, channelCount: 1 }); const audio = new Publish.Audio.Encoder("audio", { broadcast, capture: audioCapture, config: { codec: "opus" } }); return { broadcast, video, audio }; };\n',
    "hls.js": 'import Hls from "hls.js"; export const player = (video, source) => { const hls = new Hls(); hls.loadSource(source); hls.attachMedia(video); return hls; };\n',
    "livekit-client": 'import { Room } from "livekit-client"; export const room = (url, token) => new Room().connect(url, token);\n',
}


def compressed(data: bytes) -> dict[str, int]:
    """Return reproducible byte counts with fixed compression settings."""
    brotli = shutil.which("brotli")
    if not brotli:
        raise RuntimeError("brotli is required in the Nix shell")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "input"
        source.write_bytes(data)
        result = subprocess.run([brotli, "--quality=11", "--no-copy-stat", "--stdout", source], check=True, capture_output=True)
    return {"raw": len(data), "gzip": len(gzip.compress(data, compresslevel=9, mtime=0)), "brotli": len(result.stdout)}


def package_version(package: str, root: Path) -> str:
    path = root / "node_modules" / package / "package.json"
    return json.loads(path.read_text())["version"]


def measure(output: Path) -> dict:
    required = ["BENCH_MOQ_SRC", "BENCH_MOQ_MODULES", "BENCH_MOQ_LIBAV", "BENCH_LIVEKIT_CLIENT", "BENCH_HLS_JS"]
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError("missing Nix bundle inputs: " + ", ".join(missing))
    esbuild = shutil.which("esbuild")
    if not esbuild:
        raise RuntimeError("esbuild is required in the Nix shell")
    source = Path(os.environ["BENCH_MOQ_SRC"])
    modules = Path(os.environ["BENCH_MOQ_MODULES"])
    libav = Path(os.environ["BENCH_MOQ_LIBAV"])
    livekit = Path(os.environ["BENCH_LIVEKIT_CLIENT"])
    hls = Path(os.environ["BENCH_HLS_JS"])
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bundle-size-") as temp:
        root = Path(temp)
        (root / "node_modules" / "@moq").mkdir(parents=True)
        # Source packages are read from the pinned checkout. Third-party dependencies come from
        # the fixed-output install, with no registry access during measurement.
        for package_dir in (source / "js").iterdir():
            if (package_dir / "package.json").is_file():
                target = root / "node_modules" / "@moq" / package_dir.name
                shutil.copytree(package_dir, target, symlinks=True)
                for directory in [target, *target.rglob("*")]:
                    if directory.is_dir():
                        directory.chmod(0o755)
        shutil.copytree(libav, root / "node_modules" / "@moq" / "libav" / "dist", symlinks=True)
        (root / "node_modules" / "hls.js").symlink_to(hls)
        (root / "node_modules" / "livekit-client").symlink_to(livekit)
        for item in modules.joinpath("node_modules").iterdir():
            target = root / "node_modules" / item.name
            if not target.exists():
                target.symlink_to(item)
        entries = root / "entries"
        entries.mkdir()
        names = {}
        for package, text in ENTRYPOINTS.items():
            name = package.replace("@", "").replace("/", "-")
            path = entries / f"{name}.ts"
            path.write_text(text)
            names[package] = path
        report_packages = []
        for package in PACKAGES:
            name = package.replace("@", "").replace("/", "-")
            outdir = root / "out" / name
            metafile = outdir / "meta.json"
            outdir.mkdir(parents=True)
            subprocess.run([
                esbuild, str(names[package]), "--bundle", "--minify", "--format=esm", "--splitting",
                "--platform=browser", f"--outdir={outdir}", f"--metafile={metafile}",
                "--log-level=warning", "--external:*?worklet",
            ], check=True, cwd=root)
            files = sorted(p for p in outdir.iterdir() if p.is_file() and p.name != "meta.json")
            entry = next((p for p in files if p.name.startswith(name) and p.suffix == ".js"), None)
            if entry is None:
                raise RuntimeError(f"esbuild produced no entry for {package}")
            metadata = json.loads(metafile.read_text())["outputs"]
            by_name = {Path(key).name: value for key, value in metadata.items()}
            initial = {entry.name}
            todo = [entry.name]
            while todo:
                current = todo.pop()
                for imported in by_name.get(current, {}).get("imports", []):
                    if imported.get("kind") == "dynamic-import":
                        continue
                    imported_name = Path(imported["path"]).name
                    if imported_name in by_name and imported_name not in initial:
                        initial.add(imported_name)
                        todo.append(imported_name)
            sizes = {p.name: dict(name=p.name, sizes=compressed(p.read_bytes())) for p in files}
            report_packages.append({
                "name": package,
                "version": package_version(package, root),
                "entry": dict(name=entry.name, sizes={key: sum(sizes[item]["sizes"][key] for item in initial) for key in ("raw", "gzip", "brotli")}),
                "initial_assets": [sizes[item] for item in sorted(initial) if item != entry.name],
                "lazy_assets": [sizes[item] for item in sorted(sizes) if item not in initial],
            })
        # libav is deliberately listed even when esbuild leaves its wasm fallback out of the graph.
        assets = []
        for path in sorted(libav.iterdir()):
            if path.is_file() and (path.suffix in (".mjs", ".wasm") or ".wasm." in path.name):
                assets.append(dict(name=f"@moq/libav/{path.name}", sizes=compressed(path.read_bytes())))
        worklets = {
            "render-worklet": root / "node_modules/@moq/watch/src/audio/render-worklet.ts",
            "capture-worklet": root / "node_modules/@moq/publish/src/audio/capture-worklet.ts",
            "capture-worker": root / "node_modules/@moq/publish/src/video/capture-worker.ts",
        }
        for name, path in worklets.items():
            if not path.is_file():
                raise RuntimeError(f"missing pinned worklet {path}")
            bundled = root / "out" / f"{name}.js"
            subprocess.run([
                esbuild, str(path), "--bundle", "--minify", "--format=esm", "--platform=browser",
                f"--outfile={bundled}", "--log-level=warning",
            ], check=True, cwd=root)
            assets.append(dict(name=f"worklet/{name}.js", sizes=compressed(bundled.read_bytes())))
        if not assets:
            raise RuntimeError("pinned @moq/libav has no JS/WASM assets to disclose")
    report = {
        "format": 1,
        "tool": {"name": "esbuild", "version": subprocess.check_output([esbuild, "--version"], text=True).strip()},
        "compression": {"gzip_level": 9, "brotli_quality": 11},
        "inputs": {
            "moq_revision": os.environ.get("BENCH_MOQ_REVISION", "unknown"),
            "hls.js": json.loads((hls / "package.json").read_text())["version"],
            "livekit-client": json.loads((livekit / "package.json").read_text())["version"],
        },
        "entrypoint_sha256": {package: hashlib.sha256(ENTRYPOINTS[package].encode()).hexdigest() for package in PACKAGES},
        "packages": report_packages,
        "lazy_assets": assets,
    }
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = measure(args.output)
    print(json.dumps({"output": str(args.output), "packages": len(report["packages"]), "lazy_assets": len(report["lazy_assets"])}, sort_keys=True))


if __name__ == "__main__":
    main()
