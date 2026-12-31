"""The Lambda package (infra/build_lambda.py): the right files go in, the zip is repeatable, and it works on Lambda's Linux.

pip is not run here (no network): these tests cover the logic around it.
"""
import os
import zipfile

import pytest

import build_lambda as bl


def test_the_zip_holds_exactly_the_project_modules_that_topup_needs():
    assert bl.local_modules() == ["cities", "history_checks", "history_client", "topup"]


def test_the_code_uses_only_libraries_that_the_zip_or_lambda_has():
    modules, third = bl.import_closure()
    assert {"requests", "duckdb"} <= set(third)                         # duckdb is imported inside a function: still found
    assert set(third) <= bl.LIBRARIES | bl.RUNTIME_HAS
    assert not {"dlt", "pandas", "pyspark"} & set(third)                # big libraries that would not fit


def test_a_new_library_in_the_code_stops_the_build_with_a_clear_message(tmp_path, monkeypatch):
    (tmp_path / "topup.py").write_text("import json\nimport pandas\nimport helper\n")
    (tmp_path / "helper.py").write_text("import os\nimport numpy\n")
    monkeypatch.setattr(bl, "PIPELINES", tmp_path)
    modules, third = bl.import_closure()
    assert modules == ["helper", "topup"] and third == ["numpy", "pandas"]     # json and os are standard library
    with pytest.raises(SystemExit, match="numpy.*pandas|pandas.*numpy"):
        bl.local_modules()


def test_libraries_are_pinned_to_one_exact_version():
    assert all("==" in r for r in bl.REQUIREMENTS)
    assert {r.split("==")[0] for r in bl.REQUIREMENTS} == bl.LIBRARIES


def make_package(folder):
    (folder / "pkg" / "__pycache__").mkdir(parents=True)
    # bytes, not text: on Windows write_text would change \n to \r\n and the test would compare other bytes
    (folder / "topup.py").write_bytes(b"print('hi')\n")
    (folder / "pkg" / "mod.py").write_bytes(b"x = 1\n")
    (folder / "pkg" / "lib.so").write_bytes(b"\x7fELF")
    (folder / "pkg" / "__pycache__" / "mod.cpython-312.pyc").write_bytes(b"junk")
    (folder / "stray.pyc").write_bytes(b"junk")


def test_the_zip_has_the_files_with_forward_slashes_and_no_compiled_cache(tmp_path):
    (tmp_path / "src").mkdir()
    make_package(tmp_path / "src")
    z = bl.make_zip(tmp_path / "src", tmp_path / "out" / "t.zip")
    with zipfile.ZipFile(z) as f:
        assert f.namelist() == ["pkg/lib.so", "pkg/mod.py", "topup.py"]
        assert f.read("topup.py") == b"print('hi')\n"


def test_files_are_readable_on_linux_and_libraries_can_be_loaded(tmp_path):
    """A zip made on Windows has no permission bits, and Lambda then says 'Permission denied'."""
    (tmp_path / "src").mkdir()
    make_package(tmp_path / "src")
    z = bl.make_zip(tmp_path / "src", tmp_path / "t.zip")
    with zipfile.ZipFile(z) as f:
        modes = {i.filename: i.external_attr >> 16 for i in f.infolist()}
        assert all(i.create_system == 3 for i in f.infolist())
    assert modes["topup.py"] == 0o644 and modes["pkg/mod.py"] == 0o644 and modes["pkg/lib.so"] == 0o755


def test_the_same_files_give_the_same_bytes_even_when_the_file_dates_differ(tmp_path):
    (tmp_path / "src").mkdir()
    make_package(tmp_path / "src")
    first = bl.make_zip(tmp_path / "src", tmp_path / "a.zip").read_bytes()
    for p in (tmp_path / "src").rglob("*"):
        os.utime(p, (1_000_000_000, 1_000_000_000))                  # a different file date
    second = bl.make_zip(tmp_path / "src", tmp_path / "b.zip").read_bytes()
    assert first == second


def test_a_changed_file_changes_the_zip(tmp_path):
    (tmp_path / "src").mkdir()
    make_package(tmp_path / "src")
    first = bl.make_zip(tmp_path / "src", tmp_path / "a.zip").read_bytes()
    (tmp_path / "src" / "topup.py").write_bytes(b"print('changed')\n")
    assert bl.make_zip(tmp_path / "src", tmp_path / "b.zip").read_bytes() != first


def test_no_temporary_file_is_left_after_zipping(tmp_path):
    (tmp_path / "src").mkdir()
    make_package(tmp_path / "src")
    bl.make_zip(tmp_path / "src", tmp_path / "out" / "t.zip")
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["t.zip"]


def test_sizes_count_files_and_megabytes(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "big.py").write_bytes(b"a" * 2_000_000)
    z = bl.make_zip(tmp_path / "src", tmp_path / "t.zip")
    zipped, unzipped, count = bl.sizes_mb(z)
    assert count == 1 and unzipped == pytest.approx(2.0) and zipped < 0.1


@pytest.fixture
def fake_stage(monkeypatch):
    def stage(folder):
        folder.mkdir(parents=True)
        (folder / "topup.py").write_text("x = 1\n")
    monkeypatch.setattr(bl, "stage", stage)


def test_the_build_returns_0_for_a_small_zip(tmp_path, fake_stage, capsys):
    assert bl.main(["--out", str(tmp_path / "build" / "topup.zip")]) == 0
    assert (tmp_path / "build" / "topup.zip").exists() and not (tmp_path / "build" / "topup_package").exists()
    assert "1 files" in capsys.readouterr().out


def test_the_build_returns_1_and_says_why_when_the_zip_is_too_big_for_lambda(tmp_path, fake_stage, monkeypatch, capsys):
    monkeypatch.setattr(bl, "MAX_UNZIPPED_MB", 0.000001)
    assert bl.main(["--out", str(tmp_path / "topup.zip")]) == 1
    assert "TOO BIG" in capsys.readouterr().out
