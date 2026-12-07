`cdm["person"]` is an `RObject` wrapping a **lazy database table**, not a pandas DataFrame, so it has no pandas methods like `.head()`. Call R's `head()` instead. It runs as `LIMIT 5` in DuckDB, and you then collect just those rows:

```python
utils = import_package("utils")    # R's head() lives in the utils package
dplyr = import_package("dplyr")

dplyr.collect(utils.head(cdm["person"], 5)).to_pandas()
```

Or collect first and use pandas' `head`. That's fine for a small table like GiBleed's `person`, but it pulls the whole table into memory:

```python
df = dplyr.collect(cdm["person"]).to_pandas()
df.head(5)
```

The first form is better for large tables, because only 5 rows ever leave the database.

The rule of thumb:
- **`RObject`:** use R functions (`dplyr`, `utils`, `base`) through OMOPBridge.
- **After `.to_pandas()`:** you have a real pandas DataFrame, and every pandas method works.