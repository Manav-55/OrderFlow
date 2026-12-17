#!/usr/bin/env python3
"""Build build/orderflow.zip, the deployment package used by every Lambda function.

Works the same on Windows, macOS and Linux:
  * dependencies are downloaded as Linux/arm64 wheels (what the Lambda runtime runs), whatever
    machine this script runs on
  * file order and timestamps are fixed, so identical code always gives an identical zip hash and
    Terraform does not show a pointless change

    python scripts/package.py
"""

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
PACKAGE_DIR = BUILD / "package"
OUTPUT = BUILD / "orderflow.zip"

LAMBDA_PYTHON = "3.13"
LAMBDA_PLATFORM = "manylinux2014_aarch64"
FIXED_TIMESTAMP = (2020, 1, 1, 0, 0, 0)
SIZE_WARNING_MB = 40  # Lambda's limit for a direct zip upload is 50 MB


def install_dependencies() -> None:
    subprocess.run(
        [
            sys.executable, "-m", "pip", "install",
            "--quiet", "--no-compile", "--upgrade",
            "--requirement", str(ROOT / "services" / "requirements.txt"),
            "--target", str(PACKAGE_DIR),
            "--platform", LAMBDA_PLATFORM,
            "--implementation", "cp",
            "--python-version", LAMBDA_PYTHON,
            "--only-binary=:all:",
        ],
        check=True,
    )


def copy_source() -> None:
    shutil.copytree(
        ROOT / "services" / "orderflow",
        PACKAGE_DIR / "orderflow",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )


def write_zip() -> None:
    with zipfile.ZipFile(OUTPUT, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(PACKAGE_DIR.rglob("*")):
            if path.is_dir():
                continue
            info = zipfile.ZipInfo(path.relative_to(PACKAGE_DIR).as_posix(), FIXED_TIMESTAMP)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    PACKAGE_DIR.mkdir(parents=True)

    install_dependencies()
    copy_source()
    write_zip()

    size_mb = OUTPUT.stat().st_size / 1024 / 1024
    print(f"built {OUTPUT.relative_to(ROOT)} ({size_mb:.1f} MB)")
    if size_mb > SIZE_WARNING_MB:
        print(f"WARNING: package is larger than {SIZE_WARNING_MB} MB", file=sys.stderr)


if __name__ == "__main__":
    main()
