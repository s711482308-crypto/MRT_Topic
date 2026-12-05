"""Launch with the project's isolated virtualenv interpreter."""

import argparse
import importlib.metadata
import importlib.util
import json
import os
import site
import sys
import sysconfig
from pathlib import Path


def verify_environment() -> dict:
    """Reject other interpreters and installation schemes before loading the app."""
    expected = (Path(__file__).resolve().parent / ".venv").resolve()
    prefix = Path(sys.prefix).resolve()
    if prefix == Path(sys.base_prefix).resolve() or prefix != expected:
        raise RuntimeError(f"Use this project's virtualenv Python: {expected / 'Scripts' / 'python.exe'}")
    if not sys.flags.isolated:
        raise RuntimeError("Launch the virtualenv Python with -I, or use the MRT start.ps1 helper.")
    config = dict(line.split("=", 1) for line in (expected / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
                  if "=" in line)
    config = {key.strip().lower(): value.strip().lower() for key, value in config.items()}
    if config.get("include-system-site-packages") != "false" or site.ENABLE_USER_SITE is not False:
        raise RuntimeError("The project virtualenv must disable system and user site-packages.")
    scheme = {name: Path(sysconfig.get_path(name)).resolve() for name in ("purelib", "platlib", "scripts")}
    if any(not path.is_relative_to(expected) for path in scheme.values()):
        raise RuntimeError("Python installation paths must stay inside backend/.venv.")
    pip = importlib.util.find_spec("pip")
    if pip is None or pip.origin is None or not Path(pip.origin).resolve().is_relative_to(expected):
        raise RuntimeError("pip must be installed inside backend/.venv.")
    return {
        "executable": sys.executable, "prefix": str(prefix), "base_prefix": sys.base_prefix,
        **{key: str(value) for key, value in scheme.items()}, "pip": pip.origin, "devnull": os.devnull,
    }


def check_dependencies(development: bool = False) -> dict:
    """Inspect installed metadata without loading models or contacting an index."""
    from pip._vendor.packaging.requirements import Requirement

    root = Path(__file__).resolve().parent.parent
    missing = []

    def inspect(path):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line == "-e .":
                continue
            if line.startswith("-r "):
                inspect(path.parent / line[3:].strip())
                continue
            requirement = Requirement(line)
            if requirement.marker and not requirement.marker.evaluate():
                continue
            try:
                installed = importlib.metadata.version(requirement.name)
            except importlib.metadata.PackageNotFoundError:
                installed = None
            if installed is None or not requirement.specifier.contains(installed, prereleases=True):
                missing.append(str(requirement))

    inspect(root / "backend" / ("requirements-dev.txt" if development else "requirements.txt"))
    for package in ("server", "app"):
        module = importlib.util.find_spec(package)
        expected = root / "backend" / "src" / package / "__init__.py"
        if module is None or module.origin is None or Path(module.origin).resolve() != expected.resolve():
            missing.append(f"editable:{package}")
    return {"ready": not missing, "missing": missing}


def main():
    parser = argparse.ArgumentParser(description="MRT Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--check-environment", action="store_true", help="Verify virtualenv isolation and exit")
    parser.add_argument("--check-dependencies", action="store_true", help="Check installed requirement versions and exit")
    parser.add_argument("--dev", action="store_true", help="Include development requirements in the dependency check")
    args = parser.parse_args()
    try:
        environment = verify_environment()
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"Environment check failed: {exc}\n")
    if args.check_environment:
        print(json.dumps(environment))
        return
    if args.check_dependencies:
        print(json.dumps(check_dependencies(args.dev)))
        return

    # Yield idle Intel OpenMP workers between CPU YOLO and ONNX calls.
    os.environ.setdefault("KMP_BLOCKTIME", "1")
    import uvicorn

    # Windows Proactor can leave pending UDP writes waiting forever on close.
    # Select the socket loop at process startup, without changing app imports.
    uvicorn.run("app.application:build_app", factory=True,
                host=args.host, port=args.port, workers=1,
                loop="asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
                app_dir=str(Path(__file__).resolve().parent / "src"))


if __name__ == "__main__":
    main()
