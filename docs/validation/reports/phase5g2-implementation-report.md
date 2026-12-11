# Phase 5G.2 implementation report: bulk conversion

Date: 2026-12-07. Base: Phase 5G.1, commit `13f879c` (pushed). **Not committed;
awaiting checkpoint approval.**

**Scope:**
- **Done:** generic bulk-conversion optimisation within the Phase 5G.1 backend contract.
- **Not done:** Arrow, additional rpy2 extensions, new dependencies, conversion-policy
  changes.

One confirmed **pre-existing safety defect** found during this work was fixed (section 3).

## 1. Changes

| Area | Before | After |
|---|---|---|
| NA mask (`inspect`, used by every conversion and every automatic return value) | built element by element through rpy2 (about half of all R → pandas time) | read in bulk from R's logical buffer (standard library only) |
| R → pandas/NumPy: logical, integer, double | per-element reads, then NumPy arrays | one buffer copy into NumPy (`_copy_array`); NA applied with the mask (`IntegerArray`/`BooleanArray`); NA doubles → NaN exactly as before |
| R → pandas factor | labels per element, then `pd.Categorical(labels)` | integer codes from the buffer → `Categorical.from_codes` |
| R → pandas/NumPy Date | per-element `datetime.date` | vectorised floor of the day count; the same NA/NaN rule and the same out-of-range error (same first value, same message) |
| POSIXct | already bulk | single copy instead of two |
| Character (≥ 1,000 elements; all paths: native, NumPy, pandas, automatic return) | per-element reads through rpy2 | the new R helper `utf8_pack`: one UTF-8 buffer (packed into an integer vector, native byte order) plus byte lengths, decoded in Python. Exact fallback to per-element reads if R cannot build the buffer or a string is not valid UTF-8 |
| pandas → R: NumPy and nullable bool/int/float, categorical codes, datetimes | `tolist()` plus per-element checks and construction | NA-aware bulk construction `vector_from_array(kind, array, na=mask)`; the same type selection (integer vs exact double), the same `IntegerOverflowError` (first offending value, same message), NumPy NaN kept as NaN, pandas NA → typed R NA |
| NumPy bool → R | per element | bulk |
| Backend contract | `vector_from_array(kind, array)` | `vector_from_array(kind, array, na=None)`; R's NA encodings stay inside the backend (ADR 0011) |

**Not changed (measured, not worthwhile):**
- Python → R strings remain per element (about 1.4M strings/s).
- A packed reverse transfer was tested and rejected: R's `substring` on one long UTF-8
  string is quadratic.
- object, string and `uint64` pandas columns keep the element-wise path.

## 2. Correctness evidence
- **Conversion contract** (now 79 cases, one added: `character-bytes-encoding`): all pass;
  2 declared not yet validated. Expected behaviour is unchanged apart from the added case.
- **Precision, conversion, original, backend conformance, isolation and runtime-safety
  suites:** all pass.
- **New `tests/test_bulk_conversion.py` (16 tests):**
  - the bulk paths against native R `identical()` and independently written values:
    5,000-element strings with emoji, empty strings and NA; all-empty and all-NA;
    Latin-1-marked strings;
  - NA vs NaN and signed zero;
  - factors with NA and unused levels;
  - fractional and out-of-range Dates;
  - empty vectors;
  - nullable pandas types;
  - overflow messages.
- **Differential check** (scratch, not committed): the pre-5G.2 element-wise
  implementation vs the new one on the same R objects and pandas inputs (edge cases plus
  randomised data up to 50,000 elements). **60 of 60 comparisons identical:**
  - values, dtypes and NA masks;
  - raw double bit patterns (NA vs NaN);
  - error types and messages;
  - R-side `identical()` for pandas → R.
- **10 scientific benchmarks** (runs `20261207T1429…`–`…T1438…`): 0 failed; 210 result
  sets: 204 exact, 3 equivalent, 3 not validated.
  - **CohortCharacteristics: 17 exact + 1 equivalent**, against 16 + 2 in every earlier
    run. The `timing` result set compared exactly this time. **This is not an improvement
    in scientific accuracy.** In the same run, native R compared with native R still
    differs on `timing` by 9.6e-15 (relative), the same magnitude as before: R's own
    computation is not bit-reproducible between runs (floating-point summation order), so
    whether a given OMOPBridge run matches the reference exactly is chance. The
    differential check shows the 5G.2 conversion paths are bit-identical to the previous
    ones on doubles, so the conversion cannot have changed these values. `characteristics`
    remains equivalent (7.7e-15). This is the same class of native-R variability as
    DrugUtilisation's.
- **Regression suites and notebooks** (source fingerprint `f6054bd7…`, identical at the
  start and end of the run):
  - original suite: 43 passed;
  - offline: **414 passed, 13 skipped, 0 failed**;
  - network: **422 passed, 5 skipped, 0 failed**;
  - 8 notebooks (fresh kernels, ABI mode): 0 cell errors, no home paths in outputs.

  Skips are unchanged in number and reason: network opt-in, 2 contract cases declared not
  yet validated, PostgreSQL not configured, toolchain link probe, and the GitLab
  compiled fixture.

## 3. Pre-existing safety defect found and fixed
- **Defect:** a character vector containing a string with R's `Encoding "bytes"` made
  rpy2's per-element string translation raise an R error outside R's error handling, and
  **the embedded R aborted the whole Python process** ("unable to initialize the JIT",
  exit 134). This existed before 5G.2, for any length; found while testing the bulk
  path's fallback.
- **Fix:**
  - the `inspect` helper reports `bytes_encoded`;
  - explicit conversion raises `ConversionError` with guidance (`iconv`, `Encoding<-`);
  - automatic return values stay `RObject`.
- **Tests:** the contract case `character-bytes-encoding` and `test_bulk_conversion.py`
  (10 and 5,000 elements; the runtime stays alive).
- **Related, unchanged:** unmarked invalid UTF-8 still raises Python's
  `UnicodeDecodeError` (an error, not a crash or silent corruption), as before.

## 4. Performance (targeted local screening; not acceptance)
Development Mac on mains power. A single run per configuration, so this is screening
evidence only. Formal acceptance is workstation experiment 2
(`docs/workstation-validation.md`), against the 5G.1 checkpoint.

**1M rows, 7 columns** (integer ID, integer with NA, integer, double with NA, logical,
character with NA, Date), same machine and session:

| | 5G.1 (`13f879c`) | 5G.2 | Change |
|---|---|---|---|
| R → pandas | 12.84 s (77,856 rows/s) | 0.82 s (1,214,405 rows/s) | about 15.7× faster |
| pandas → R | 3.80 s (263,071 rows/s) | 0.76 s (1,310,179 rows/s) | about 5× faster |
| Peak RSS (process) | 495 MB | 409 MB | −17% |

**200k rows, mixed types incl. factor and POSIXct** (`bench.py`), before → after:
- R → pandas 2.25 s → 0.078 s;
- pandas → R 0.51 s → 0.148 s (strings 0.144 s of that).

**Not measured here, deferred to the workstation:**
- 5E workflow-level acceptance;
- 10M rows;
- the per-call overhead of automatic returns (the bulk NA mask should reduce it).

The +2% criterion for 5G.1 remains **inconclusive** and is carried forward; 5G.2 is
measured as its own checkpoint.

## 5. Limitations
- Character transfer needs the strings to fit in one R string (R's size limit). Larger
  vectors fall back to the per-element path automatically.
- The bulk string threshold (1,000 elements) was chosen by measurement on one machine.
- Matrices keep the two-copy buffer path.
- Python → R strings are per element.
- Arrow, sparse interchange and batched retrieval remain future work (Phase 9 and the
  Pythonic-analytics proposal).

## 6. Recommended checkpoint
One commit, "Phase 5G.2: bulk conversion", containing:
- `omopbridge/conversion.py`, `_rpy2_backend.py`, `backend.py`, `runtime.py` (the
  `utf8_pack` helper and the `bytes_encoded` field);
- the tests: `test_bulk_conversion.py` (new), the contract case,
  `test_rpy2_backend.py`, `_fake_backend.py`;
- `docs/conversion-compatibility.md` (regenerated), ADR 0011, README, the status lines
  and this report.
