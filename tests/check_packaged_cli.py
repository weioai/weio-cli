"""Run the v1 fixtures from a trusted local build against its offline wheel install."""

import argparse
import ast
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory

from check_release_payload import read_members, sdist_members, wheel_members


CONTRACT_TESTS = (
    "test_cli_help.py", "test_cli_v1_wire.py", "test_doctor_completion.py",
    "test_platform_cli.py", "test_v1_contract.py", "test_v1_http_transport.py",
    "test_device_login.py", "test_r10_refusals.py",
)
FIXTURES = ("cli_help.json", "conftest.py", "check_v1_readonly.py", "v1_contract_fixture.py", *CONTRACT_TESTS)
RELEASE_VERSION = "1.0.10"
_WORD_SEPARATOR = r"[\s\u2010-\u2015-]+"
RETIRED_WORDING = re.compile(
    rf"\b(?:closed{_WORD_SEPARATOR}beta|purchases?{_WORD_SEPARATOR}(?:are{_WORD_SEPARATOR})?paused)\b",
    re.IGNORECASE,
)


def contains_retired_wording(data: bytes) -> bool:
    return RETIRED_WORDING.search(data.decode("utf-8", errors="replace")) is not None


def packaged_modules_match(wheel, sdist):
    wheel_modules = {
        name: digest for name, (kind, _, digest) in read_members(wheel_members(wheel)).items()
        if kind == "file" and name.startswith("weio_cli/") and name.endswith(".py")
    }
    source_prefix = sdist.name.removesuffix(".tar.gz") + "/src/"
    sdist_modules = {
        name.removeprefix(source_prefix): digest
        for name, (kind, _, digest) in read_members(sdist_members(sdist)).items()
        if kind == "file" and name.startswith(source_prefix + "weio_cli/") and name.endswith(".py")
    }
    if not wheel_modules or wheel_modules != sdist_modules:
        raise ValueError("wheel and sdist Python modules differ")
    print(f"PASS {len(wheel_modules)} packaged Python modules match", flush=True)


def read_source_file(archive, name):
    member = archive.getmember(name)
    if not member.isfile():
        raise ValueError(f"expected a regular packaged file {name}")
    with archive.extractfile(member) as source:
        return source.read()


def packaged_metadata_match(wheel, sdist):
    source_name = sdist.name.removesuffix(".tar.gz")
    with zipfile.ZipFile(wheel) as archive:
        wheel_metadata = archive.read(f"{source_name}.dist-info/METADATA")
    with tarfile.open(sdist, "r:gz") as archive:
        source_metadata = read_source_file(archive, f"{source_name}/PKG-INFO")
        readme = read_source_file(archive, f"{source_name}/README.md")

    if not readme or any(raw.partition(b"\n\n")[2] != readme for raw in (wheel_metadata, source_metadata)):
        raise ValueError("wheel and sdist README descriptions differ from the packaged README")
    wheel_header, source_header = (BytesParser().parsebytes(raw) for raw in (wheel_metadata, source_metadata))
    fields = ("Name", "Version", "Requires-Python", "Requires-Dist", "Description-Content-Type", "Classifier",
              "License", "License-Expression", "License-File")
    for name in fields:
        if sorted(wheel_header.get_all(name, [])) != sorted(source_header.get_all(name, [])):
            raise ValueError(f"package metadata differs for {name}")
    print("PASS packaged README and distribution metadata match", flush=True)


def packaged_release_match(wheel, sdist):
    source_name = sdist.name.removesuffix(".tar.gz")
    with zipfile.ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{source_name}.dist-info/METADATA"))
        if metadata.get_all("Version") != [RELEASE_VERSION]:
            raise ValueError(f"expected packaged version {RELEASE_VERSION}")
        if "Development Status :: 4 - Beta" in metadata.get_all("Classifier", []):
            raise ValueError("retired development status classifier")
        for member in archive.infolist():
            if not member.is_dir() and contains_retired_wording(archive.read(member)):
                raise ValueError(f"retired copy in wheel member {member.filename}")
        module = ast.parse(archive.read("weio_cli/__init__.py"))
        version_values = [
            ast.literal_eval(node.value)
            for node in module.body if isinstance(node, ast.Assign)
            if any(isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets)
        ]
        if version_values != [RELEASE_VERSION]:
            raise ValueError(f"expected module version {RELEASE_VERSION}")
    with tarfile.open(sdist, "r:gz") as archive:
        changelog = read_source_file(archive, f"{source_name}/CHANGELOG.md")
        latest = re.search(rb"^## ([^\r\n]+)", changelog, re.MULTILINE)
        if latest is None or latest[1] != RELEASE_VERSION.encode():
            raise ValueError(f"expected changelog version {RELEASE_VERSION}")
        for member in archive:
            if member.isfile():
                with archive.extractfile(member) as source:
                    if contains_retired_wording(source.read()):
                        raise ValueError(f"retired copy in sdist member {member.name}")
    print(f"PASS clean release copy and version {RELEASE_VERSION} in both archives", flush=True)


def run_contract(wheel, sdist):
    packaged_modules_match(wheel, sdist)
    packaged_metadata_match(wheel, sdist)
    packaged_release_match(wheel, sdist)
    with TemporaryDirectory(prefix="weio-packaged-cli-") as directory:
        root = Path(directory)
        installed = root / "installed"
        source_name = sdist.name.removesuffix(".tar.gz")
        with tarfile.open(sdist, "r:gz") as archive:
            for name in FIXTURES:
                (root / name).write_bytes(read_source_file(archive, f"{source_name}/tests/{name}"))
        env = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
                   PYTHONPATH=str(installed), PYTEST_ADDOPTS="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                   WEIO_CONFIG_DIR=str(root / "config"), WEIO_NO_UPDATE_CHECK="1")
        python = [sys.executable, "-B"]
        subprocess.run([*python, "-m", "pip", "install", "--no-index", "--no-deps", "--no-compile",
                        "--target", installed, wheel], cwd=root, env=env, check=True)
        subprocess.run([*python, "-c",
                        "import pathlib, sys, weio_cli; "
                        "from importlib.metadata import distribution; "
                        "assert pathlib.Path(weio_cli.__file__).resolve().is_relative_to(sys.argv[1]); "
                        "assert distribution('weio-ai').version == weio_cli.__version__",
                        installed], cwd=root, env=env, check=True)
        subprocess.run([*python, installed / "bin/weio", "--version"], cwd=root, env=env, check=True)
        for command in ([], ["login"], ["tui"]):
            help_text = subprocess.check_output([*python, installed / "bin/weio", *command, "--help"],
                                                cwd=root, env=env)
            if contains_retired_wording(help_text):
                raise ValueError("retired copy in rendered CLI help")
        print("PASS rendered CLI help uses current release copy", flush=True)
        subprocess.run([*python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *CONTRACT_TESTS],
                       cwd=root, env=env, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("sdist", type=Path)
    args = parser.parse_args(argv)
    try:
        run_contract(args.wheel.resolve(), args.sdist.resolve())
    except (KeyError, ValueError, OSError, tarfile.TarError, zipfile.BadZipFile,
            subprocess.CalledProcessError) as exc:
        print(f"FAIL packaged CLI contract: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
