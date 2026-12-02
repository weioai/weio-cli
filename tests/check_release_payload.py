"""Compare a pinned release archive with a local rebuild without extracting it."""

import argparse
import hashlib
import stat
import tarfile
import zipfile
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def wheel_members(path):
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            mode = member.external_attr >> 16
            kind = "directory" if member.is_dir() else "file"
            if stat.S_IFMT(mode) not in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG):
                raise ValueError("unexpected wheel member type")
            digest = None if member.is_dir() else sha256(archive.read(member))
            yield member.filename, kind, stat.S_IMODE(mode), digest


def sdist_members(path):
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if member.isdir():
                yield member.name, "directory", member.mode, None
            elif member.isfile():
                with archive.extractfile(member) as file:
                    yield member.name, "file", member.mode, sha256(file.read())
            else:
                raise ValueError("unexpected sdist member type")


def read_members(entries):
    members = {}
    for name, kind, mode, digest in entries:
        if name in members:
            raise ValueError("duplicate archive member")
        members[name] = (kind, mode, digest)
    return members


def verify(sealed, rebuilt, expected_sha):
    if sealed.name != rebuilt.name:
        raise ValueError("archive filenames differ")
    if sha256(sealed.read_bytes()) != expected_sha:
        raise ValueError("sealed archive SHA256 differs from the supplied pin")
    if sealed.name.endswith(".whl"):
        entries = wheel_members
    elif sealed.name.endswith(".tar.gz"):
        entries = sdist_members
    else:
        raise ValueError("expected a wheel or .tar.gz sdist")
    old, new = read_members(entries(sealed)), read_members(entries(rebuilt))
    if old.keys() != new.keys():
        raise ValueError("archive membership differs")
    different_modes = 0
    for name, (kind, mode, digest) in old.items():
        new_kind, new_mode, new_digest = new[name]
        if kind != new_kind or digest != new_digest or (mode ^ new_mode) & 0o7111:
            raise ValueError("member type, contents, or executable permissions differ")
        different_modes += mode != new_mode
    exact = sha256(rebuilt.read_bytes()) == expected_sha
    return len(old), different_modes, exact


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sealed", type=Path)
    parser.add_argument("rebuilt", type=Path)
    parser.add_argument("sealed_sha256")
    args = parser.parse_args(argv)
    try:
        count, modes, exact = verify(args.sealed, args.rebuilt, args.sealed_sha256)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"FAIL {exc}")
        return 1
    print(f"PASS {args.sealed.name} member payloads={count} mode_differences={modes} "
          f"archive_sha256_match={'yes' if exact else 'no'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
