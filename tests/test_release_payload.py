import io
import stat
import tarfile
import zipfile

import pytest

import check_release_payload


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
