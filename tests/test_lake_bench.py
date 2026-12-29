"""lake_bench: a filter on the partition columns must open fewer files, and the numbers must add up."""
import lake
import lake_bench
from conftest import run_script
from fakes import good_year


def small_lake(tmp_path):
    for year in (2022, 2023):
        for city in ("leh", "pune", "surat"):
            lake.write_partition(tmp_path, year, city, good_year(year))
    return tmp_path


def test_a_narrower_filter_opens_fewer_files(tmp_path):
    results = lake_bench.bench(small_lake(tmp_path), repeats=1)
    assert [r["files"] for r in results] == [6, 3, 1]
    assert [r["rows"] for r in results] == [6 * 8760, 3 * 8760, 8760]
    assert results[0]["mb"] > results[1]["mb"] > results[2]["mb"] > 0


def test_the_filter_uses_the_newest_year_and_the_first_city_by_name(tmp_path):
    results = lake_bench.bench(small_lake(tmp_path), repeats=1)
    assert results[1]["name"] == "one year (2023)" and results[2]["name"] == "one city and year (leh, 2023)"


def test_an_empty_lake_gives_no_results(tmp_path):
    assert lake_bench.bench(tmp_path) == []


def test_the_table_shows_the_share_of_files_opened(tmp_path):
    text = lake_bench.render(lake_bench.bench(small_lake(tmp_path), repeats=1))
    assert "100.0%" in text and "50.0%" in text and "16.7%" in text


def test_the_script_runs_from_the_command_line(tmp_path):
    small_lake(tmp_path / "lake")
    r = run_script("lake_bench.py", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "one city and year" in r.stdout
