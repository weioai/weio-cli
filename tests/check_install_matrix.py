"""Check the sealed wheel and sdist in separate clean virtual environments."""

import argparse
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from check_packaged_cli import CONTRACT_TESTS, FIXTURES, RELEASE_VERSION, read_source_file


def check_install(interpreter, artifact, wheelhouse, fixtures, label):
    with TemporaryDirectory(prefix="weio-clean-install-") as directory:
        root = Path(directory)
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("WEIO_", "PYTEST_", "PIP_"))}
        env.update(PYTHONPATH="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", WEIO_NO_UPDATE_CHECK="1",
                   WEIO_CONFIG_DIR=str(root / "config"))
        for name, contents in fixtures.items():
            (root / name).write_bytes(contents)

        subprocess.run([interpreter, "-B", "-m", "venv", root / "venv"], cwd=root, env=env, check=True)
        python = root / "venv/bin/python"
        weio = root / "venv/bin/weio"
        pip = [python, "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir"]
        install = [*pip, "install", "--no-index", "--no-compile", "--find-links", wheelhouse]
        subprocess.run([python, "--version"], cwd=root, env=env, check=True)
        tools = ["pytest", "setuptools>=77", "wheel"] if label == "sdist" else ["pytest"]
        subprocess.run([*install, *tools], cwd=root, env=env, check=True)
        subprocess.run([*install, "--no-build-isolation", artifact], cwd=root, env=env, check=True)
        subprocess.run([*pip, "check"], cwd=root, env=env, check=True)
        version = subprocess.check_output([weio, "--version"], cwd=root, env=env, text=True).strip()
        if version != f"weio-cli {RELEASE_VERSION}":
            raise ValueError(f"unexpected installed version for {label}")
        print(version, flush=True)
        help_text = subprocess.check_output([weio, "--help"], cwd=root, env=env, text=True)
        if "usage: weio " not in help_text:
            raise ValueError(f"missing CLI help for {label}")
        subprocess.run([
            python, "-B", "-c",
            "from importlib.metadata import version; from pathlib import Path; import sys, weio_cli; "
            "assert version('weio-ai') == weio_cli.__version__ == sys.argv[1]; "
            "assert Path(weio_cli.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())",
            RELEASE_VERSION,
        ], cwd=root, env=env, check=True)
        print(f"PASS {label} installed version, help, and import", flush=True)
        subprocess.run([python, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *CONTRACT_TESTS],
                       cwd=root, env=env, check=True)
        subprocess.run([*pip, "uninstall", "--yes", "weio-ai"], cwd=root, env=env, check=True)
        subprocess.run([python, "-B", "-c",
                        "from importlib.util import find_spec; assert find_spec('weio_cli') is None"],
                       cwd=root, env=env, check=True)
        if weio.exists():
            raise ValueError(f"CLI entry point remained after uninstalling {label}")
        print(f"PASS {label} uninstall removed the CLI and import", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("interpreter", type=Path)
    parser.add_argument("dist", type=Path)
    parser.add_argument("wheelhouse", type=Path)
    args = parser.parse_args()
    dist, wheelhouse = args.dist.resolve(), args.wheelhouse.resolve()
    for directory in (dist, wheelhouse):
        subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=directory, check=True)
    name = f"weio_ai-{RELEASE_VERSION}"
    wheel = dist / f"{name}-py3-none-any.whl"
    sdist = dist / f"{name}.tar.gz"
    with tarfile.open(sdist, "r:gz") as archive:
        fixtures = {item: read_source_file(archive, f"{name}/tests/{item}") for item in FIXTURES}
    for label, artifact in (("wheel", wheel), ("sdist", sdist)):
        print(f"Clean installation from {artifact.name}", flush=True)
        check_install(args.interpreter.absolute(), artifact, wheelhouse, fixtures, label)


if __name__ == "__main__":
    main()
