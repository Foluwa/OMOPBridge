# Outstanding experiments for the 64 GB workstation

A concise, living list (created 2026-12-07). Each experiment runs at a **named checkpoint
commit**, on mains power, with the machine otherwise idle, and records its source
fingerprint. Setup guidance: [`docs/reproducing.md`](reproducing.md) §7 (WSL2, memory,
filesystem, datasets).

| # | Experiment | Checkpoint | Why it needs the workstation | Acceptance |
|---|---|---|---|---|
| 1 | **Phase 5G.1 performance acceptance** (backend abstraction overhead) | 5G.1 commit vs `e3960ce` | on the Mac, same-code blocks varied by 10–30%, far above the 2% bound | interleaved pre/post (ideally per repetition, randomised order), ≥ 20 processes per side; per-metric upper 95% bound ≤ +2% (proposal §7) |
| 2 | **Phase 5G.2 performance acceptance** (bulk conversion) | 5G.2 commit vs 5G.1 commit (separate checkpoints) | the same; plus 10M rows | throughput and peak RSS before/after; the contract and all 10 benchmarks unchanged |
| 3 | **PostgreSQL interoperability** (functional and scientific part done on the Mac with PostgreSQL 17.12 in Docker, `docs/audits/postgresql-validation.md`; remaining: the 10 package benchmarks on PostgreSQL, Linux) | the latest approved commit | large-scale runs and Linux | 10 benchmarks, contract cases and the 5B database tests on PostgreSQL; integer64/BIGINT, dates and time zones, write-schema behaviour |
| 4 | **DONE 2026-12-09 in CI (Ubuntu 24.04/26.04)**: full suite, notebooks and benchmarks (`docs/ci-validation.md`). Original: **Linux compatibility** (WSL2 Ubuntu or native) | the same | untested platform | full offline and network suites; notebooks; contract pass counts equal to macOS |
| 5 | **Large-scale CDM benchmarks** (synth 1M, optional 10M) | per checkpoint | memory (10M needs about 48 GB) | Phase 5E framework; equivalence gate before timings |
| 6 | **Batched retrieval and memory** (DBI `dbSendQuery`/`dbFetch`) | after the Pythonic-analytics checkpoint | on in-process DuckDB (Mac) batching did **not** bound whole-process memory (ADR 0012); a client–server database is the open question | bounded R and Python RSS per batch vs full collect; exact types per batch; cleanup, early termination, transactions (DuckDB, PostgreSQL) |
| 6a | **Streaming follow-ups** (from the PostgreSQL streaming checkpoint) | the latest approved commit | scale and interrupt behaviour | (i) an R-level interrupt (Ctrl-C) while RPostgres is inside `dbFetch`: the result is cleared and the connection stays usable; (ii) streaming memory beyond 4M rows (e.g. 10M–100M) with a fixed batch size; (iii) server-side tuning (`work_mem`) effects |
| 3a | **The 10 package benchmarks on PostgreSQL** | the latest approved commit | runtime; scientific coverage beyond the 5B workflow | all 10 benchmarks with `OMOPBRIDGE_POSTGRES_URL`; statuses as on DuckDB or explained |
| 8a | **DONE 2026-12-09 on GitHub Actions (Linux)**: Java packages equal native R; reticulate unsupported (`docs/feasibility/linux-experiment-8a.md`). Original item: **Java-based OHDSI packages and reticulate on Linux** (from feasibility stage 2) | the latest approved commit | on macOS arm64 the JVM crashes at start-up inside rpy2-embedded R (plain rpy2 too), and reticulate hangs at shutdown | rJava, SqlRender, DatabaseConnector, FeatureExtraction and PatientLevelPrediction through OMOPBridge vs native R; clean interpreter shutdown with reticulate (`docs/feasibility/analytical-feasibility-stage2.md`). **Pack prepared, not executed:** `docs/feasibility/linux-experiment-8a.md` (steps, environment, native-R reference values) |
| 7 | **DONE 2026-12-09 in CI**: 112/112 packages restored on Linux, R 4.5.2 (`docs/ci-validation.md`). Original: **Clean dependency restoration** | the latest approved commit | the Mac's toolchain cannot link compiled packages (96 of 112) | `omopbridge.restore()` of the validation lockfile into an empty library; versions exact |
| 8 | **Database-native ML/DL workflows** | after the analytical feasibility study | dataset size, memory, optional libtorch | feature tables persisted in the write schema; R and Python models on the same dataset definition (`docs/proposals/clinical-prediction-demonstration.md`) |

**Lessons from the Mac runs, applied to every experiment above:**
- block-level interleaving is not enough when same-code variance exceeds the effect
  size; prefer per-repetition alternation with randomised order;
- record sleep and wake events, power source and thermal state;
- never compare runs from different sessions.
