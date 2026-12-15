"""Edge cases from the 2026-12-14 compatibility testing that the suite did not cover. Each result is
compared bit for bit with an independent Rscript process given the same input."""
import struct
import subprocess
import threading
import warnings

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")

import omopbridge as ob
from omopbridge import RSession, import_package, r

pytestmark = pytest.mark.equivalence
HEX = ("cat(sapply(v, function(z) paste(rev(as.character(writeBin(z, raw(), endian = 'little'))), "
       "collapse = '')), sep = '\\n')")


def rscript(code):
    return subprocess.run(["Rscript", "-e", code], capture_output=True, text=True, check=True).stdout.strip()


def values(v):
    v = v.to_python() if hasattr(v, "to_python") else v
    return list(v) if isinstance(v, (list, tuple)) else [v]


def bits(vals):
    return [struct.pack(">d", float(v)).hex() for v in vals]


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    x = np.random.default_rng(20261214).standard_normal(20_000) * 1e3 + 1e-3
    path = tmp_path_factory.mktemp("edges") / "x.bin"
    x.astype("<f8").tofile(path)
    return x, f"x <- readBin('{path.as_posix()}', 'double', n = {x.size}, size = 8, endian = 'little');"


def test_statistics_on_numpy_data_are_bit_identical_to_rscript(data):
    x, read = data
    base, stats = import_package("base"), import_package("stats")
    model = stats.lm(r.eval("y ~ z", convert="preserve"), data=pd.DataFrame({"y": x[1:], "z": x[:-1]}))
    ours = []
    for v in (stats.sd(x), stats.var(x), base.mean(x), base.sum(x),
              stats.quantile(x, probs=[0.1, 0.5, 0.99], names=False), stats.coef(model)):
        ours += values(v)
    native = rscript(read + "z <- x[-length(x)]; y <- x[-1]; v <- c(sd(x), var(x), mean(x), sum(x), "
                     "quantile(x, c(.1, .5, .99), names = FALSE), coef(lm(y ~ z)));" + HEX).split()
    assert bits(ours) == native


def test_grouped_sums_over_a_large_data_frame_are_bit_identical(data):
    x, read = data
    n = 300_000
    frame = pd.DataFrame({"x": np.resize(x, n), "g": np.resize(np.array(["a", "b", "c"]), n)})
    ours = values(r.eval("function(d) unname(c(tapply(d$x, d$g, sum)))")(frame))
    native = rscript(read + f"d <- data.frame(x = rep_len(x, {n}), g = rep_len(c('a', 'b', 'c'), {n})); "
                     "v <- unname(tapply(d$x, d$g, sum));" + HEX).split()
    assert bits(ours) == native


def test_a_factor_with_a_value_outside_its_levels_matches_r():
    s = r.eval("factor(c('\\u00e9', NA, 'b'), levels = c('b', '\\u00e9', 'z'), exclude = NULL)",
               convert="preserve").to_python(converter="pandas")
    native = rscript("f <- factor(c('\\u00e9', NA, 'b'), levels = c('b', '\\u00e9', 'z'), exclude = NULL); "
                     "cat(levels(f), sep = '|'); cat('\\n'); cat(as.integer(f), sep = '|')").splitlines()
    assert list(s.cat.categories) == native[0].split("|")
    codes = ["NA" if c < 0 else str(c + 1) for c in s.cat.codes]
    assert codes == native[1].split("|")


def test_parallel_sessions_reproduce_rscript_random_numbers():
    a, b = RSession(), RSession()
    out = {}

    def run(key, session, seed):
        out[key] = values(session.r.eval(f"set.seed({seed}); sum(rnorm(5e5))"))[0]
    threads = [threading.Thread(target=run, args=("a", a, 1)), threading.Thread(target=run, args=("b", b, 2))]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
    finally:
        a.stop()
        b.stop()
    native = [float(rscript(f"set.seed({s}); cat(sprintf('%.17g', sum(rnorm(5e5))))")) for s in (1, 2)]
    assert [out["a"], out["b"]] == native


def test_a_warning_raised_in_r_c_code_reaches_python():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        value = values(r.eval("as.integer(3e9)"))
    assert value == [None]
    assert any(isinstance(w.message, ob.RWarning) and "integer" in str(w.message) for w in caught)
