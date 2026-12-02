# weio-ai 1.0.6 release runbook

Coordinate publication with the release owner, Claude-02. The GitHub workflow publishes the qualified pair below through the existing PyPI trusted publisher. Its local preflight can run without credentials.

R2 was built from `7e9c965e9fdcad5e6cd966d5fc12907172986bdd`. The release handoff lists the clean-install receipts for this exact wheel and source distribution.

| File | SHA-256 |
| --- | --- |
| `weio_ai-1.0.6-py3-none-any.whl` | `55c6d67aca874abd2d32a99cc01d2c6af287477267b7ff08ccee7dc24d3749b4` |
| `weio_ai-1.0.6.tar.gz` | `72c441236c90bb0ee45303998713dace79f6bf744b395a659d1c40b61aa3faef` |

## Local preflight

Start in the reviewed 1.0.6 release checkout and run this in the same shell immediately before an authorized rehearsal or release. Both filenames and digests are literal so substituting a different local manifest cannot change the candidate.

```bash
set -euo pipefail
release_checkout="$(git rev-parse --show-toplevel)"
test -f "$release_checkout/tests/check_published_release.py"
lane=/home/counsel/weio-runs/grokbot-longhorizon/lanes/cli-pypi
python="$lane/venv/bin/python"
matrix="$lane/expanded-release-matrix"
cd "$release_checkout/release/weio-ai-106"
printf '%s  %s\n' \
  55c6d67aca874abd2d32a99cc01d2c6af287477267b7ff08ccee7dc24d3749b4 weio_ai-1.0.6-py3-none-any.whl \
  72c441236c90bb0ee45303998713dace79f6bf744b395a659d1c40b61aa3faef weio_ai-1.0.6.tar.gz |
  sha256sum -c -
"$python" -B -m twine check --strict weio_ai-1.0.6-py3-none-any.whl weio_ai-1.0.6.tar.gz
```

## TestPyPI rehearsal

Use the approved TestPyPI publishing identity. Run the local preflight, upload the two named files to TestPyPI, and then run the download and smoke section with the TestPyPI index. Keep TestPyPI credentials out of command arguments and receipts. Resolve any existing version collision before sending a file. [TestPyPI guide](https://packaging.python.org/en/latest/guides/using-testpypi/)

```bash
"$python" -B -m twine upload --non-interactive --repository-url https://test.pypi.org/legacy/ \
  weio_ai-1.0.6-py3-none-any.whl weio_ai-1.0.6.tar.gz
index=https://test.pypi.org/simple/
```

## Production upload

Confirm that PyPI has no 1.0.6 files and that the release owner has a single active publish route. If there is a prior or partial upload, reconcile its filenames and digests before any new attempt.

For the GitHub route, merge the reviewed release changes in `weioai/weio-cli` and verify both committed artifacts against the hashes above. Use the existing `pypi` environment and tag that exact reviewed commit `v1.0.6`. The tag starts `.github/workflows/release.yml`. It checks both hashes, the packaged README, tests and strict Twine before requesting an OIDC token. Record the tag commit and the terminal workflow run, then verify the published files below.

If using the direct Twine route, run the local preflight with the approved publishing identity before uploading this exact pair. [Twine documentation](https://twine.readthedocs.io/en/stable/)

```bash
"$python" -B -m twine upload --non-interactive --repository-url https://upload.pypi.org/legacy/ \
  weio_ai-1.0.6-py3-none-any.whl weio_ai-1.0.6.tar.gz
index=https://pypi.org/simple/
```

## Download and smoke from the selected index

After publication, check that the selected index lists exactly the qualified pair with the expected digests and a non-yanked status. The download commands require the approved hashes and fetch the wheel and sdist separately. The smoke runner installs both from the download directory in fresh environments using the local wheelhouse for dependencies. Record filenames, digests, Python version, and the smoke results. [pip download](https://pip.pypa.io/en/stable/cli/pip_download/)

A loopback package index verified these download and smoke steps on Python 3.12. Pip rejected an altered wheel against the approved hash before installation. [Local rehearsal receipt](../evidence/m16-release-index-smoke.txt)

```bash
metadata="${index%/simple/}/pypi/weio-ai/1.0.6/json"
curl --fail --silent --show-error --max-time 15 "$metadata" |
  "$python" -B "$release_checkout/tests/check_published_release.py"

download="$(mktemp -d)"
printf '%s\n' 'weio-ai==1.0.6 --hash=sha256:55c6d67aca874abd2d32a99cc01d2c6af287477267b7ff08ccee7dc24d3749b4 --hash=sha256:72c441236c90bb0ee45303998713dace79f6bf744b395a659d1c40b61aa3faef' > "$download/requirements.txt"
"$python" -B -m pip --isolated --disable-pip-version-check download --no-cache-dir \
  --index-url "$index" --no-deps --only-binary=:all: --require-hashes \
  --dest "$download" -r "$download/requirements.txt"
"$python" -B -m pip --isolated --disable-pip-version-check download --no-cache-dir \
  --index-url "$index" --no-deps --no-binary=:all: --no-build-isolation --require-hashes \
  --dest "$download" -r "$download/requirements.txt"
cp "$release_checkout/release/weio-ai-106/SHA256SUMS" "$download/SHA256SUMS"
(cd "$download" && sha256sum -c SHA256SUMS)
"$python" -B "$release_checkout/tests/check_install_matrix.py" /usr/bin/python3.12 \
  "$download" "$matrix/wheelhouses/3.12"
```

## Rollback and yank

If a digest, installation, or smoke check fails after publication, stop the release and record the failure privately. With Patrick's authorization, open the [weio-ai releases page](https://pypi.org/manage/project/weio-ai/releases/), select **Options → Yank** for exactly 1.0.6, enter an approved reason, and confirm. Verify the yanked marker on the public release page. PyPI yanking applies to the whole release, and an exact version pin can still resolve it. If 1.0.5 is still the approved non-yanked fallback, run `python -m pip install --index-url https://pypi.org/simple/ "weio-ai==1.0.5"` in the affected environment, then verify `weio --version` and `weio --help`. Qualify any replacement under a new version. [PyPI yanking guide](https://docs.pypi.org/project-management/yanking/)
