# weio-ai 1.0.6 clean-install matrix

Candidate source is `53ae29143a4c582af3cc4b62c269432a64c90e68`. The exact wheel and sdist are pinned in `../expanded-release-matrix/qualified-dist/SHA256SUMS`.

| CPython | Interpreter | Wheel | Source distribution | Receipt |
| --- | --- | --- | --- | --- |
| 3.9.25 | Existing Node14 interpreter | 284 tests passed, uninstall passed | 284 tests passed, uninstall passed | [3.9](../evidence/expanded-m14-install-py39.txt) |
| 3.10.22 | Pinned standalone interpreter | 284 tests passed, uninstall passed | 284 tests passed, uninstall passed | [3.10](../evidence/expanded-m14-install-py310.txt) |
| 3.11.18 | Pinned standalone interpreter | 284 tests passed, uninstall passed | 284 tests passed, uninstall passed | [3.11](../evidence/expanded-m14-install-py311.txt) |
| 3.12.3 | Existing Node14 interpreter | 284 tests passed, uninstall passed | 284 tests passed, uninstall passed | [3.12](../evidence/expanded-m14-install-py312.txt) |
| 3.13.18 | Pinned standalone interpreter | 284 tests passed, uninstall passed | 284 tests passed, uninstall passed | [3.13](../evidence/expanded-m14-install-py313.txt) |

Each row used two fresh virtual environments. The sdist was installed directly through pip with the build backend supplied by the pinned local wheelhouse. Each installation passed `pip check`, `weio --version`, `weio --help`, and an import and version check against the virtual environment. The offline subset covered all help snapshots, CLI auth and routing, the `/v1` contract, and local HTTP failure paths. Uninstall checks confirmed that the CLI entry point and Python import were removed.

The same qualified wheel and sdist also passed 284 offline tests each in fresh CPython 3.15.2 environments. Both installs passed version, help, import, dependency, and uninstall checks. The interpreter archive and dependency wheels were verified by SHA-256. [3.15 test receipt](../evidence/m17-release-py315-install.txt) · [Dependency pins](../expanded-release-matrix/wheelhouses/3.15/SHA256SUMS)

The build passed strict Twine and checks for wheel and sdist metadata and module parity. A disposable environment with `readme_renderer[md]` rendered the package README. The rendered HTML and both archives passed the retired-wording scan. [Build and Twine receipt](../evidence/expanded-m14-build.txt) · [Renderer receipt](../evidence/expanded-m8-readme-render.txt) · [Interpreter pins](../evidence/expanded-m8-interpreters.txt)

Run a matrix row from the lane checkout by giving the measured interpreter, the qualified distribution directory, and that interpreter's wheelhouse. The runner checks and uses the recorded SHA-256 manifests and disables pip's persistent cache.

```bash
lane=/home/counsel/weio-runs/grokbot-longhorizon/lanes/cli-pypi
matrix="$lane/expanded-release-matrix"
"$lane/venv/bin/python" -B "$lane/repo/tests/check_install_matrix.py" \
  /usr/bin/python3.12 "$matrix/qualified-dist" "$matrix/wheelhouses/3.12"
```
