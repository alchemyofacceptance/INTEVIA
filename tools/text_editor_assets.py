"""Fetch, build and check INTEVIA’s pinned ProseMirror modules and their original MIT notices."""
import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

# ProseMirror, orderedmap, rope-sequence and w3c-keyname are MIT-licensed.
# Original credits ship at core/static/core/vendor/prosemirror/<set-id>/<package>.LICENSE.txt.
ROOT = Path(__file__).resolve().parents[1]
PINS = ROOT / "tools/text_editor_pins.json"
VENDOR = ROOT / "core/static/core/vendor/prosemirror"
PINS_SHA256 = "3b3243e74c47fd06b0344696e215d20bf015eb888958d970d9c627ced374ad32"
IDENT = rb"[A-Za-z_$][A-Za-z_$0-9]*"
NAMES = IDENT + rb"(?:, " + IDENT + rb")*"
IMPORT = re.compile(rb"^import (?P<binding>" + IDENT + rb"|\{ " + NAMES +
                    rb" \}) from '(?P<target>[a-z0-9-]+)';$", re.MULTILINE)
EXPORT = re.compile(rb"^export (?:default (" + IDENT + rb");$|\{ (" + NAMES +
                    rb") \};$|(?:var|function) (" + IDENT + rb")\b)", re.MULTILINE)
EXTERNAL = re.compile(rb"\b(?:import|export)\b|\b(?:require|eval|Function|fetch|XMLHttpRequest|"
                      rb"WebSocket|EventSource|sendBeacon|Worker|SharedWorker|importScripts)\s*\("
                      rb"|sourceMappingURL|\.src\s*=")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def set_id(packages):
    rows = (f"{name}.js {pin['web']}\n" for name, pin in sorted(packages.items()))
    return sha("".join(rows).encode("ascii"))


def read_pins(path=PINS):
    raw = path.read_bytes()
    require(sha(raw) == PINS_SHA256, "Package pins differ from the reviewed record")
    pins = json.loads(raw)
    packages = pins["packages"]
    require(len(packages) == 10 and pins["set_id"] == set_id(packages), "Package set ID differs")
    require(sum(len(pin["imports"]) for pin in packages.values()) == 15, "Import inventory differs")
    for name, pin in packages.items():
        for dep, required in pin["dependencies"].items():
            require(dep in packages and required.startswith("^"), f"{name}: unknown dependency {dep}")
            minimum = tuple(map(int, required[1:].split(".")))
            selected = tuple(map(int, packages[dep]["version"].split(".")))
            require(minimum[0] > 0 and minimum[0] == selected[0] and minimum <= selected,
                    f"{name}: incompatible {dep} version")
    return pins


def tar_digest(pin):
    return base64.b64decode(pin["integrity"].removeprefix("sha512-"), validate=True)


def archive_bytes(name, pin, cache, offline):
    expected = tar_digest(pin)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (expected.hex() + ".tgz")
    if target.exists() or target.is_symlink():
        require(target.is_file() and not target.is_symlink(), f"{name}: invalid cache entry")
        data = target.read_bytes()
    else:
        require(not offline, f"{name}: archive missing from offline cache")
        url = f"https://registry.npmjs.org/{name}/-/{name}-{pin['version']}.tgz"
        with urllib.request.urlopen(url, timeout=30) as response:
            require(response.geturl() == url, f"{name}: unexpected archive URL")
            data = response.read(pin["archive_bytes"] + 1)
    require(len(data) == pin["archive_bytes"] and hashlib.sha512(data).digest() == expected,
            f"{name}: archive integrity mismatch")
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
            temporary = Path(tmp.name)
        try:
            temporary.write_bytes(data)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return data


def inputs(name, pin, data):
    require(hashlib.sha512(data).digest() == tar_digest(pin), f"{name}: archive integrity mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        names = set()
        for member in archive:
            parts = PurePosixPath(member.name).parts
            require(member.isfile() and parts[:1] == ("package",) and ".." not in parts
                    and member.name == "/".join(parts) and "\\" not in member.name and member.name not in names,
                    f"{name}: invalid or duplicate archive member")
            names.add(member.name)
        def read(relative):
            key = "package/" + relative
            require(key in names, f"{name}: missing {relative}")
            return archive.extractfile(key).read()
        meta = json.loads(read("package.json"))
        require((meta["name"], meta["version"], meta["module"], meta["license"]) ==
                (name, pin["version"], pin["entry"], "MIT"), f"{name}: package identity or entry differs")
        require(meta.get("dependencies", {}) == pin["dependencies"] and not meta.get("peerDependencies")
                and not meta.get("optionalDependencies"), f"{name}: dependencies differ")
        return read(pin["entry"]), read("LICENSE"), read("style/prosemirror.css") if name == "prosemirror-view" else None


def module(name, pin, source):
    require(sha(source) == pin["esm"], f"{name}: upstream module differs")
    imports = list(IMPORT.finditer(source))
    require([m[0].decode("ascii") for m in imports] == pin["imports"], f"{name}: static imports differ")
    exported = set()
    for match in EXPORT.finditer(source):
        if match[1]:
            exported.add(b"default")
        else:
            exported.update((match[2] or match[3]).split(b", "))
    require(not EXTERNAL.search(EXPORT.sub(b"", IMPORT.sub(b"", source))), f"{name}: unreviewed module form or load")
    needed = {}
    for m in imports:
        target = m["target"].decode("ascii")
        require(target in pin["dependencies"] and target not in needed, f"{name}: unexpected import {target}")
        binding = m["binding"]
        needed[target] = set(binding[2:-2].split(b", ")) if binding.startswith(b"{") else {b"default"}
    served = IMPORT.sub(lambda m: m[0][:m.start("target") - m.start()] + b"./" + m["target"] + b".js';", source)
    require(sha(served) == pin["web"], f"{name}: served module differs")
    return served, needed, exported


def check_graph(imports, exports):
    require(set(imports) == set(exports) and len(exports) == 10, "Module set is incomplete")
    require(sum(map(len, imports.values())) == 15, "Expected fifteen static imports")
    for name, dependencies in imports.items():
        for target, bindings in dependencies.items():
            require(target in exports and bindings <= exports[target], f"{name}: unresolved binding from {target}")


def rebuild(pins, cache, directory, offline):
    imports, exports = {}, {}
    directory.mkdir()
    for name, pin in pins["packages"].items():
        source, license_bytes, css = inputs(name, pin, archive_bytes(name, pin, cache, offline))
        served, imports[name], exports[name] = module(name, pin, source)
        require(sha(license_bytes) == pin["MIT"], f"{name}: licence differs")
        (directory / (name + ".js")).write_bytes(served)
        (directory / (name + ".LICENSE.txt")).write_bytes(license_bytes)
        if css is not None:
            require(sha(css) == pins["css"], "View stylesheet differs")
            (directory / "prosemirror.css").write_bytes(css)
    check_graph(imports, exports)


def compare(directory, reference):
    require(reference.is_dir() and not reference.is_symlink(), "Committed asset directory is missing or linked")
    require({p.name for p in directory.iterdir()} == {p.name for p in reference.iterdir()}, "Asset file set differs")
    for built in directory.iterdir():
        path = reference / built.name
        require(path.is_file() and not path.is_symlink() and path.read_bytes() == built.read_bytes(),
                f"Committed bytes differ: {built.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("fetch", "build", "check"))
    parser.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "intevia-editor-archives")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    pins = read_pins()
    if args.mode == "fetch":
        for name, pin in pins["packages"].items():
            archive_bytes(name, pin, args.cache, args.offline)
    else:
        target = VENDOR / pins["set_id"]
        if args.mode == "build":
            VENDOR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=VENDOR if args.mode == "build" else None) as temp:
            built = Path(temp) / "rebuilt"
            rebuild(pins, args.cache, built, args.offline)
            if args.mode == "build" and not target.exists() and not target.is_symlink():
                built.rename(target)
            else:
                compare(built, target)
    print(f"Editor assets {args.mode}: {pins['set_id']}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, tarfile.TarError, KeyError, urllib.error.URLError) as exc:
        sys.exit(f"Editor assets refused: {exc}")
