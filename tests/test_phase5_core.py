"""Phase 5 generic core additions (offline, no OMOP packages)."""
import pytest

from omopbridge import ConversionError, import_package, r


def test_to_pandas_for_data_frames_and_tibble_subclasses():
    datasets = import_package("datasets")
    mt = datasets.dataset("mtcars")
    frame = mt.to_pandas()
    assert frame.equals(mt.to_python(converter="pandas")) and frame.shape == (32, 11)
    assert isinstance(mt.to_python(), dict)  # the native conversion keeps its documented shape
    sub = r.eval('structure(data.frame(a = 1:2), class = c("my_table", "data.frame"))')
    assert sub.to_pandas()["a"].tolist() == [1, 2] and not sub.is_lazy_table
    with pytest.raises(ConversionError, match="data.frame"):
        r.eval('structure(1:2, class = "my_vector")').to_pandas()


def test_lazy_tables_are_never_collected_implicitly():
    lazy = r.eval('structure(list(src = NULL, lazy_query = NULL), class = c("tbl_sql", "tbl_lazy", "tbl"))')
    assert lazy.is_lazy_table
    for convert in (lazy.to_pandas, lambda: lazy.to_python(converter="pandas"),
                    lambda: lazy.to_python(converter="numpy")):
        with pytest.raises(ConversionError, match="collect"):
            convert()


def test_r_functions_can_be_passed_as_arguments():
    base = import_package("base")
    stats = import_package("stats")
    df = r.eval('structure(data.frame(a = 1:3, b = c(2, 4, 6)), class = c("my_table", "data.frame"))')
    assert base.lapply(df, base["class"]).to_python() == {"a": "integer", "b": "numeric"}
    assert base.vapply([[1, 2], [3, 5]], stats.median, 1.0) == [1.5, 4.0]
