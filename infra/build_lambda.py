"""Build build/topup.zip: the daily top-up and its libraries, in the form AWS Lambda needs.

    python infra/build_lambda.py            # writes build/topup.zip (about 25 MB, needs internet for pip)
    python infra/build_lambda.py --out some/other.zip

Lambda runs Linux on x86-64 with Python 3.12. This script can run on Windows or Mac: pip is told to
download the Linux wheels (--platform), not the ones for your own computer.

The zip holds:
- the project modules that topup.py needs (found by reading the imports, see local_modules)
- duckdb and requests with their libraries
It does not hold boto3: the Lambda runtime has it.

The zip is the same, byte for byte, when the files are the same (fixed dates, sorted names). So `terraform plan`
shows a change only when the code or a library really changed.
"""
import argparse
import ast
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPELINES = ROOT / "pipelines"
ENTRY = "topup"
DEFAULT_OUT = ROOT / "build" / "topup.zip"

PYTHON_VERSION = "3.12"                       # the Lambda runtime in infra/topup.tf
REQUIREMENTS = ["duckdb==2.0.1", "requests==2.34.2"]
# Wheels for Amazon Linux 2023 (glibc 2.34). pip takes any of these tags.
PLATFORMS = ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"]
RUNTIME_HAS = {"boto3"}                       # in the Lambda runtime already: do not pack it
LIBRARIES = {"duckdb", "requests"}            # the only third-party imports the code may use

MAX_ZIP_MB = 50                               # Lambda limit for a direct upload (zipped)
MAX_UNZIPPED_MB = 250                         # Lambda limit for the code after unzip
FIXED_DATE = (2026, 1, 1, 0, 0, 0)            # any fixed date: keeps the zip identical between builds


def imports_of(path):
    """Top-level names imported anywhere in a Python file (also inside functions)."""
    names = set()
    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def import_closure(entry=None, folder=None):
    """(project modules needed, third-party names needed) when `entry` runs."""
    entry, folder = entry or ENTRY, folder or PIPELINES
    local, third, todo = set(), set(), [entry]
    while todo:
        name = todo.pop()
        if name in local:
            continue
        local.add(name)
        for imp in imports_of(Path(folder) / f"{name}.py"):
            if (Path(folder) / f"{imp}.py").exists():
                todo.append(imp)
            elif imp not in sys.stdlib_module_names:
                third.add(imp)
    return sorted(local), sorted(third)


def local_modules():
    modules, third = import_closure()
    unknown = set(third) - LIBRARIES - RUNTIME_HAS
    if unknown:
        raise SystemExit(f"{ENTRY}.py needs {sorted(unknown)}, which the Lambda zip does not have. "
                         f"Add it to REQUIREMENTS and LIBRARIES in infra/build_lambda.py.")
    return modules


def install_libraries(target):
    cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
           "--target", str(target), "--only-binary=:all:", "--implementation", "cp",
           "--python-version", PYTHON_VERSION, "--no-compile"]
    for p in PLATFORMS:
        cmd += ["--platform", p]
    subprocess.run(cmd + REQUIREMENTS, check=True)
    shutil.rmtree(Path(target) / "bin", ignore_errors=True)       # command-line scripts: not needed in Lambda


def stage(folder):
    """Put libraries and project modules into `folder`."""
    folder = Path(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    install_libraries(folder)
    for name in local_modules():
        shutil.copyfile(PIPELINES / f"{name}.py", folder / f"{name}.py")


def files_to_pack(folder):
    folder = Path(folder)
    return sorted(p for p in folder.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")


def make_zip(folder, zip_path):
    """Zip `folder`. Same files in, same bytes out. Linux permission bits are set: a zip made on Windows has none,
    and Lambda would then fail with 'Permission denied' when it reads the code."""
    folder, zip_path = Path(folder), Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = zip_path.with_name(zip_path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in files_to_pack(folder):
            info = zipfile.ZipInfo(p.relative_to(folder).as_posix(), FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3                                  # Unix
            info.external_attr = (0o755 if p.suffix == ".so" else 0o644) << 16
            z.writestr(info, p.read_bytes())
    tmp.replace(zip_path)
    return zip_path


def sizes_mb(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        unzipped = sum(i.file_size for i in z.infolist())
        count = len(z.infolist())
    return Path(zip_path).stat().st_size / 1e6, unzipped / 1e6, count


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=str(DEFAULT_OUT), help="where to write the zip")
    a = p.parse_args(argv)
    out = Path(a.out)
    work = out.parent / "topup_package"
    print(f"project modules: {', '.join(local_modules())}")
    print(f"libraries: {', '.join(REQUIREMENTS)} (Linux wheels for Python {PYTHON_VERSION})")
    stage(work)
    make_zip(work, out)
    shutil.rmtree(work, ignore_errors=True)
    zipped, unzipped, count = sizes_mb(out)
    print(f"{out}: {count} files, {zipped:.1f} MB zipped, {unzipped:.1f} MB unzipped")
    if zipped > MAX_ZIP_MB or unzipped > MAX_UNZIPPED_MB:
        print(f"TOO BIG for a direct upload to Lambda (limits: {MAX_ZIP_MB} MB zipped, {MAX_UNZIPPED_MB} MB unzipped)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
