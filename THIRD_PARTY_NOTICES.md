# Third-party dependency and asset notices

The application source and interface are newly implemented for this project. They include no participant photographs, pretrained face model weights, downloaded icons, downloaded fonts, or remote UI assets. The application uses the Haar cascade shipped in the installed OpenCV Python wheel. Its face pipeline uses OpenCV LBPH; no external recognition weights are bundled.

## Resolved dependency inventory

The installed environment was inventoried on 2026-12-07 on Windows x64 with Python 3.13.15. Exact distribution versions are recorded in [requirements-lock.txt](requirements-lock.txt); [requirements.txt](requirements.txt) declares broader ranges. License labels below are taken from installed package metadata. This is a package inventory, not a grant to redistribute binaries without each package's required notices.

| Distribution | Installed version | License metadata |
| --- | ---: | --- |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| argon2-cffi | 25.1.0 | MIT |
| argon2-cffi-bindings | 26.2.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| cffi | 2.1.1 | MIT-0 |
| charset-normalizer | 3.5.3 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| cryptography | 46.0.7 | Apache-2.0 OR BSD-3-Clause |
| et-xmlfile | 2.0.0 | MIT |
| FastAPI | 0.165.2 | MIT |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| idna | 3.21 | BSD-3-Clause |
| NumPy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| opencv-contrib-python | 4.14.0.94 | Apache-2.0 |
| openpyxl | 3.1.5 | MIT |
| opentelemetry-api | 1.46.1 | Apache-2.0 |
| Pillow | 13.0.0 | MIT-CMU |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| ReportLab | 4.5.1 | BSD; see distribution license file |
| Starlette | 1.10.0 | BSD-3-Clause |
| typing-inspection | 0.4.5 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| Uvicorn | 0.55.0 | BSD-3-Clause |

## Bundled notices and limits

- OpenCV's installed wheel includes `cv2/LICENSE.txt` and `cv2/LICENSE-3RD-PARTY.txt`. The OpenCV distribution describes OpenCV itself as Apache-2.0 and identifies additional bundled components; consult the exact platform wheel before binary redistribution. Its wheel may include FFmpeg under LGPLv2.1 and, for non-headless Linux builds, Qt under LGPLv3. This project uses `opencv-contrib-python`, so preserve the chosen wheel's notices if redistributing that binary.
- NumPy's wheel contains component-specific license files. Keep the wheel's license directory intact when redistributing its binary.
- ReportLab ships font license files. Keep them with the package when bundling its runtime.
- Python itself and its standard library retain the Python Software Foundation license.

This is a snapshot of packages installed for one Python 3.13.15 Windows x64 environment. Dependency closure and platform-specific bundled components can differ elsewhere. Before distributing a bundled installer, inspect the exact selected wheels' license and third-party notice files and include required notices.

## Project license

The independent application files are marked All Rights Reserved; see [LICENSE](LICENSE). That notice applies only to original project materials and does not replace, sublicense, or remove terms for dependencies or their bundled components. This is a technical package notice, not legal advice.
