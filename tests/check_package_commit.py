"""Build a trusted local commit offline and run its archived CLI contract verifier."""

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

from check_packaged_cli import RELEASE_VERSION
from check_release_payload import sha256


def check_commit(commit, test_pythons):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("supply the full Git commit SHA")
    repo = Path(__file__).resolve().parents[1]
    git = ["git", "--no-replace-objects", "-C", repo]
    if subprocess.check_output([*git, "cat-file", "-t", commit], text=True).strip() != "commit":
        raise ValueError("the SHA must identify a commit")
    epoch = subprocess.check_output([*git, "show", "-s", "--format=%ct", commit], text=True).strip()
    env = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
               PYTHONPATH="", SOURCE_DATE_EPOCH=epoch)
    print(f"Candidate source {commit}, SOURCE_DATE_EPOCH={epoch}", flush=True)

    with TemporaryDirectory(prefix="weio-package-commit-") as directory:
        root = Path(directory)
        source = root / "source"
        source.mkdir()
        snapshot = subprocess.check_output([*git, "archive", "--format=tar", commit])
        with tarfile.open(fileobj=io.BytesIO(snapshot)) as archive:
            archive.extractall(source, filter="data")

        checker = source / "tests/check_packaged_cli.py"
        if not checker.is_file():
            raise ValueError("the pinned commit does not include tests/check_packaged_cli.py")
        print(f"Pinned verifier SHA256 {sha256(checker.read_bytes())}", flush=True)

        with (source / "pyproject.toml").open("rb") as project:
            if tomllib.load(project)["project"]["version"] != RELEASE_VERSION:
                raise ValueError(f"expected pyproject version {RELEASE_VERSION}")
        out = root / "dist"
        build = subprocess.run(
            [sys.executable, "-B", "-m", "build", "--no-isolation", "--outdir", out],
            cwd=source, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        if build.returncode:
            print(build.stdout, file=sys.stderr)
            build.check_returncode()
        wheel, = out.glob("*.whl")
        sdist, = out.glob("*.tar.gz")
        for archive in (wheel, sdist):
            print(f"Temporary {archive.name} SHA256 {sha256(archive.read_bytes())}", flush=True)
        subprocess.run([sys.executable, "-B", "-m", "twine", "check", "--strict", wheel.name, sdist.name],
                       cwd=out, env=env, check=True)

        for python in (sys.executable, *test_pythons):
            subprocess.run([python, "--version"], cwd=root, env=env, check=True)
            subprocess.run([python, "-B", checker, wheel, sdist], cwd=root, env=env, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit", help="Full local commit SHA to archive and build.")
    parser.add_argument("--test-python", type=Path, action="append", default=[],
                        help="Additional interpreter with the local runtime and pytest dependencies.")
    args = parser.parse_args(argv)
    try:
        # Keep a virtual environment executable at its original path.
        check_commit(args.commit, [path.absolute() for path in args.test_python])
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        print(f"FAIL package commit check: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
