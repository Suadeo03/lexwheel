import re
import warnings
from pathlib import Path

from lexwheel_core import DefaultThresholdsWarning

README = Path(__file__).resolve().parents[1] / "README.md"


def test_readme_example_runs_as_written(tmp_path, monkeypatch):
    block = re.search(r"```python\n(from lexwheel_core import Catalog.*?)```", README.read_text(), re.S)
    assert block, "README keyword-service example missing"
    monkeypatch.chdir(tmp_path)
    ns: dict = {"search_hits": []}
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        exec(block.group(1), ns)  # noqa: S102
    assert any(issubclass(x.category, DefaultThresholdsWarning) for x in w)
    assert (tmp_path / "lexwheel.db").exists() and (tmp_path / "catalog.yaml").exists()
    assert sorted(t.text for t in ns["web_terms"] if t.tags) == ["black friday"]
    ns["cat"].close()
