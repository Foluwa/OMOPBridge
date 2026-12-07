# Analytical feasibility study, stage 2: Java-based OHDSI packages and reticulate

Date: 2026-12-07. Code: commit `5ae172d` plus the uncommitted generic corrections (no
effect on these findings). **No production code was changed for this study.**
Reproduce: `JAVA_HOME=<jdk> python validation/feasibility/stage2_install.py`, then
`python validation/feasibility/stage2.py rjava sql`. Every step runs in a **disposable
subprocess**, through OMOPBridge and in native R, on its own temporary copy of the
checksummed GiBleed DuckDB file.

**Evidence** (local, outside the repository, with `SHA256SUMS`): JVM error reports
(`hs_err_*.log`), the reticulate shutdown stack dumps (OMOPBridge and plain rpy2), the
plain-rpy2 reproduction scripts and the install log, in
`../OMOPBridge-evidence/feasibility-stage2-20261207/`. They contain local paths, so they
are not committed.

**Classification:** neither limitation is an OMOPBridge defect. Both reproduce with
**plain rpy2** and no OMOPBridge code; native R is unaffected by the JVM issue. They are
limitations of the embedded-R runtime (rpy2 ABI mode) on this platform.

## Environment
| Item | Value |
|---|---|
| Java | **Eclipse Temurin 21.0.13.1+2 LTS** (OpenJDK, build 2026-11-17), macOS **aarch64**; official tarball `OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.13.1_2.tar.gz`, SHA-256 `48067f2b7c958ed104a9d8a5749be7d25220b0a356b4d2d1bcfaab3e16ad0b14` (verified) |
| Location | user-owned `~/.local/share/omopbridge/java/temurin-21`; `JAVA_HOME` set per process only. No Homebrew, sudo, system Java configuration or `R CMD javareconf` |
| Version choice | rJava, SqlRender and DatabaseConnector declare no maximum Java version; DatabaseConnector requires Java ≥ 8. Temurin 21 is a current LTS |
| R packages (isolated environment library, CRAN binaries) | rJava 1.0-18, SqlRender 1.20.0, DatabaseConnector 8.0.0, ParallelLogger 3.5.1, Cyclops 3.7.1, FeatureExtraction 3.15.0, PatientLevelPrediction 6.7.1 |

## Results

| Step | Native R (`Rscript`) | Through OMOPBridge |
|---|---|---|
| 1. rJava: `.jinit()`, `System.getProperty`, `Math.addExact(2, 40)` | **works**: Java 21.0.13.1, aarch64, 42 | **JVM crash at start-up** (SIGBUS) |
| 2. SqlRender `render`/`translate` (PostgreSQL, SQL Server); DatabaseConnector `connect(dbms = "duckdb")`, `renderTranslateQuerySql`, `querySql` on GiBleed | **works**: `LIMIT 5` / `TOP 5`, 2,694 persons | blocked: both packages load rJava |
| 3. FeatureExtraction | not run (blocked in OMOPBridge by step 1) | blocked (DatabaseConnector, rJava) |
| 4. PatientLevelPrediction (R-based model) | not run (blocked in OMOPBridge by step 1) | blocked (FeatureExtraction, DatabaseConnector) |

### The JVM crash
- **What happens:** `rJava::.jinit()` → `JNI_CreateJavaVM` → `init_globals` →
  `initialize_stubs` → `CodeHeap::allocate`. `SIGBUS (BUS_ADRALN)` on the first write of
  generated code into the code cache, during VM creation.
- **Not OMOPBridge:** **plain rpy2** (no OMOPBridge) crashes identically. Native R does not.
- **Not a JVM setting:** identical with `-Xint`, a small `ReservedCodeCacheSize`,
  `-Xshare:off` and SerialGC.
- **Not code signing:** the Python host binary has no hardened-runtime flags; R's has the
  `allow-jit` entitlement.
- **Likely cause (unconfirmed):** on Apple silicon, writable code memory is switched per
  thread (`pthread_jit_write_protect_np`). Something in the rpy2-embedded process, plausibly
  the runtime-generated callbacks rpy2 registers in ABI mode, leaves the thread in a state
  the JVM does not expect.
- **Consequence:** on macOS arm64, every Java-based OHDSI package (SqlRender,
  DatabaseConnector, FeatureExtraction, PatientLevelPrediction) **cannot run inside
  OMOPBridge's embedded R**. They run in native R.

**Routes, not attempted (no production or system changes in this study):**
1. **rpy2 compiled "API" mode** (no runtime-generated callbacks). It cannot be built here,
   because the toolchain cannot link.
2. **Linux** (no Apple write-xor-execute rule for code memory). Workstation experiment.
3. **Run JVM-dependent R steps in a separate native-R worker process.** This is the
   master plan's Phase 10 "production workers": an architectural decision, not a fix.

## reticulate (separate investigation)
reticulate 1.47.0, inside OMOPBridge, in a disposable subprocess.

- **Works during the session.** `py_config()` reports the host interpreter ("forced: the
  current process"), so reticulate attaches to the Python running OMOPBridge. Also:
  - `py_eval("40 + 2")` returns 42; NumPy works;
  - the two sides **share one Python interpreter**: a variable created through reticulate
    in R is visible in the host Python.
- **The process hangs at interpreter shutdown,** in rpy2's `endr()` →
  `R_RunExitFinalizers()`: R runs reticulate's finalizers, which call into a Python that is
  itself shutting down. **Plain rpy2 + reticulate hangs identically**, so this is an
  upstream interaction, not OMOPBridge. It needs a decision before any Python-classifier
  workflow (PatientLevelPrediction's Python models use reticulate) is considered usable.
- **scikit-learn is not installed** in the venv, so PatientLevelPrediction's Python
  classifiers were not tried. Installing it is a decision for you.

## Gaps and recommendations

| # | Finding | Recommendation |
|---|---|---|
| S2-1 | JVM cannot start in the rpy2-embedded R on macOS arm64 (upstream; plain rpy2 too) | Test on Linux (workstation). If Java packages must run on macOS, decide on **native-R worker processes** (Phase 10). Do not patch rpy2 or the JVM |
| S2-2 | reticulate works but the process hangs at shutdown (upstream; plain rpy2 too) | Investigate a clean shutdown order (e.g. releasing reticulate's objects before rpy2's `endr`) as a focused, separately approved change; or run reticulate-based steps in workers |
| S2-3 | FeatureExtraction and PatientLevelPrediction not validated through OMOPBridge | Blocked by S2-1 on this platform. Workstation (Linux) experiment, compared with native R |

Workstation additions: rJava/DatabaseConnector/FeatureExtraction/PatientLevelPrediction
through OMOPBridge on Linux; reticulate shutdown behaviour on Linux.
