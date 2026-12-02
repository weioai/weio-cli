import io
import stat
import tarfile
import zipfile

import pytest

import check_packaged_cli
import check_release_payload

VERSION_FIELD = f"Version: {check_packaged_cli.RELEASE_VERSION}".encode()


def write_archive(path, member_name, data, mode):
    path.parent.mkdir(exist_ok=True)
    if path.suffix == ".whl":
        member = zipfile.ZipInfo(member_name)
        member.create_system = 3
        member.external_attr = (stat.S_IFREG | mode) << 16
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(member, data)
    else:
        member = tarfile.TarInfo(member_name)
        member.mode = mode
        member.size = len(data)
        with tarfile.open(path, "w:gz") as archive:
            archive.addfile(member, io.BytesIO(data))


@pytest.fixture(params=["fixture.whl", "fixture.tar.gz"])
def release_archives(tmp_path, request):
    sealed = tmp_path / "sealed" / request.param
    rebuilt = tmp_path / "rebuilt" / request.param
    write_archive(sealed, "package.py", b"__version__ = '1.0.6'\n", 0o644)
    return sealed, rebuilt, check_release_payload.sha256(sealed.read_bytes())


def test_reports_metadata_only_differences(release_archives, capsys):
    sealed, rebuilt, digest = release_archives
    write_archive(rebuilt, "package.py", b"__version__ = '1.0.6'\n", 0o664)
    assert check_release_payload.main([str(sealed), str(rebuilt), digest]) == 0
    assert capsys.readouterr().out.endswith("member payloads=1 mode_differences=1 archive_sha256_match=no\n")


@pytest.mark.parametrize("name,data,mode,error", [
    ("other.py", b"__version__ = '1.0.6'\n", 0o644, "archive membership differs"),
    ("package.py", b"__version__ = '1.0.7'\n", 0o644, "member type, contents"),
    ("package.py", b"__version__ = '1.0.6'\n", 0o755, "executable permissions differ"),
])
def test_refuses_mismatched_payload(release_archives, name, data, mode, error):
    sealed, rebuilt, digest = release_archives
    write_archive(rebuilt, name, data, mode)
    with pytest.raises(ValueError, match=error):
        check_release_payload.verify(sealed, rebuilt, digest)


def test_refuses_unpinned_seal(release_archives):
    sealed, rebuilt, _ = release_archives
    with pytest.raises(ValueError, match="SHA256 differs"):
        check_release_payload.verify(sealed, rebuilt, "0" * 64)


@pytest.fixture
def package_pair(tmp_path):
    version = check_packaged_cli.RELEASE_VERSION
    prefix = f"weio_ai-{version}"
    readme = b"# Fixture README\n"
    metadata = (b"Metadata-Version: 2.4\nName: weio-ai\n" + VERSION_FIELD + b"\n"
                b"Requires-Python: >=3.9\nLicense-Expression: MIT\n\n" + readme)
    sdist = tmp_path / f"{prefix}.tar.gz"
    wheel = tmp_path / f"{prefix}-py3-none-any.whl"

    def write(wheel_metadata=metadata, *, source=None, wheel_members=None):
        source_members = {"README.md": readme, "PKG-INFO": metadata,
                          "CHANGELOG.md": f"# Changelog\n\n## {version}\n".encode(),
                          "src/weio_cli/__init__.py": f"__version__ = {version!r}\n".encode()}
        source_members.update({f"tests/{name}": b"" for name in check_packaged_cli.FIXTURES})
        source_members.update(source or {})
        with tarfile.open(sdist, "w:gz") as package:
            for name, data in source_members.items():
                member = tarfile.TarInfo(f"{prefix}/{name}")
                member.size = len(data)
                package.addfile(member, io.BytesIO(data))
        with zipfile.ZipFile(wheel, "w") as package:
            package.writestr(f"{prefix}.dist-info/METADATA", wheel_metadata)
            members = {"weio_cli/__init__.py": source_members["src/weio_cli/__init__.py"]}
            members.update(wheel_members or {})
            for name, data in members.items():
                package.writestr(name, data)
        return wheel, sdist

    return write, metadata


def test_accepts_matching_package_metadata(package_pair):
    write, _ = package_pair
    pair = write()
    check_packaged_cli.packaged_metadata_match(*pair)
    check_packaged_cli.packaged_release_match(*pair)


@pytest.mark.parametrize("before,after,error", [
    (b"Fixture README", b"Stale README", "README descriptions differ"),
    (VERSION_FIELD, b"Version: 1.0.5", "package metadata differs for Version"),
    (b"License-Expression: MIT", b"License-Expression: BSD-3-Clause", "package metadata differs for License-Expression"),
])
def test_rejects_package_metadata_drift_before_install(package_pair, monkeypatch, before, after, error):
    write, metadata = package_pair
    wheel, sdist = write(metadata.replace(before, after))

    def unexpected_install(*args, **kwargs):
        pytest.fail("metadata drift reached the install step")

    monkeypatch.setattr(check_packaged_cli.subprocess, "run", unexpected_install)
    with pytest.raises(ValueError, match=error):
        check_packaged_cli.run_contract(wheel, sdist)


@pytest.mark.parametrize("overrides,message", [
    ({"wheel_members": {"weio_cli/cli.py": b"Closed " b"beta"}}, "retired copy in wheel"),
    ({"source": {"docs/guide.md": b"Purchases are\n" b"paused"}}, "retired copy in sdist"),
    ({"wheel_members": {"weio_cli/cli.py": "Closed\u2011beta".encode()}}, "retired copy in wheel"),
    ({"source": {"docs/guide.md": "Purchases\u00a0are\u202fpaused".encode()}}, "retired copy in sdist"),
    ({"source": {"CHANGELOG.md": b"## 1.0.5\n\n## 1.0.6\n"}}, "expected changelog version"),
    ({"source": {"src/weio_cli/__init__.py": b"__version__ = '1.0.5'\n"}}, "expected module version"),
])
def test_rejects_retired_package_copy_and_version_drift(package_pair, overrides, message):
    write, _ = package_pair
    with pytest.raises(ValueError, match=message):
        check_packaged_cli.packaged_release_match(*write(**overrides))


def test_retired_development_classifier_refused(package_pair):
    write, metadata = package_pair
    retired = metadata.replace(VERSION_FIELD, VERSION_FIELD + b"\nClassifier: Development Status :: 4 - Beta")
    with pytest.raises(ValueError, match="retired development status classifier"):
        check_packaged_cli.packaged_release_match(*write(retired))
