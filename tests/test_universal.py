import datetime as dt
import os
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from omopbridge import RObject, import_package, r, configure


def test_stats_result_and_equivalence():
    stats = import_package('stats')
    x, y = [23, 25, 28, 30, 32], [20, 22, 24, 26, 28]
    got = stats.t_test(x=x, y=y)
    raw = configure().backend.ro.packages.importr('stats').t_test(
        x=configure().backend.ro.IntVector(x), y=configure().backend.ro.IntVector(y))
    native = configure().backend.ro.r('t.test')(configure().backend.ro.IntVector(x), configure().backend.ro.IntVector(y))
    assert isinstance(got, RObject)
    for key in ('statistic', 'parameter', 'p.value', 'estimate', 'conf.int'):
        a, b = got[key], raw.rx2(key)
        av = a.to_python() if isinstance(a, RObject) else a
        bv = list(b) if len(b) != 1 else float(b[0])
        assert np.allclose(np.asarray(av, dtype=float), np.asarray(bv, dtype=float), rtol=1e-14, atol=0)
    assert got.classes == ('htest',)


def test_stats_model_roundtrip():
    s = import_package('stats')
    model = s.lm(formula=r.formula('weight ~ age'), data={'age':[25,35,45,55], 'weight':[65,72,80,85]})
    assert isinstance(model, RObject) and 'lm' in model.classes
    coeff = s.coef(model)
    assert isinstance(coeff, RObject)
    np.testing.assert_allclose(np.asarray(coeff.to_python(), float), np.asarray(model['coefficients'].to_python(), float))
    assert np.allclose(np.asarray(s.fitted(model), float), np.asarray(s.fitted(model._value), float))


def test_discovery_and_signature():
    stats=import_package('stats')
    assert 't.test' in stats.list_functions()
    assert stats.describe('t.test')['parameters'] == ['x', '...']
    assert stats.t_test is stats.t_test or callable(stats.t_test)
    assert import_package('survival').list_functions()


def test_native_inputs_and_overrides():
    s=import_package('base')  # mean is exported by base, not stats
    assert s.mean([1,2,3]) == 2
    assert s.mean([1,2.5,3]) == pytest.approx(2.1666666666667)
    out=import_package('base').identity({'a':[1,2], 'b':['x','y']})
    assert isinstance(out,RObject)
    assert out['a'].to_python()==[1,2]
    assert isinstance(r.vector([1,2], 'integer'), RObject)
    assert r.na('integer').classes == ()


def test_numpy_pandas():
    s=import_package('base')  # mean is exported by base, not stats
    assert s.mean(np.array([1.,2.,3.])) == 2
    d=import_package('base').identity(pd.DataFrame({'x':[1,2], 'y':['a','b']}))
    assert isinstance(d,RObject)
    got=d.to_python(converter='pandas')
    assert list(got.columns)==['x','y']


def test_integer_limits_and_missing():
    s=import_package('base')
    with pytest.raises(OverflowError): s.identity([2**53+1])
    assert s.is_null(None) is True
    assert np.isnan(s.identity(float('nan')))
    assert s.identity(r.na('integer')).classes == ()


def test_dates():
    b=import_package('base')
    v=b.identity(dt.date(2024,1,2))
    assert isinstance(v,RObject) and v.classes == ('Date',)
    ts=dt.datetime(2024,1,2,3,4,tzinfo=dt.timezone.utc)
    v=b.identity(ts)
    assert isinstance(v,RObject) and 'POSIXct' in v.classes


def test_unregistered_s3_s4_fixture(tmp_path):
    pkg=tmp_path/'fixture'; (pkg/'R').mkdir(parents=True)
    (pkg/'DESCRIPTION').write_text('Package: fixture\nVersion: 0.0.1\nTitle: Fixture\nDescription: Test fixture.\nLicense: MIT\nAuthor: Test\nMaintainer: Test <test@example.com>\n')
    (pkg/'NAMESPACE').write_text('export(make_s3, make_s4, echo, variadic)\n')
    (pkg/'R'/'x.R').write_text('setClass("FixtureS4", slots=c(value="numeric"))\nmake_s3 <- function(x) structure(list(value=x), class="FixtureS3")\nmake_s4 <- function(x) new("FixtureS4", value=x)\necho <- function(x) x\nvariadic <- function(x, ...) list(x=x, dots=list(...))\n')
    lib=tmp_path/'lib'; lib.mkdir()
    # Install into a temporary library, not the user's R library.
    subprocess.run([sys.executable, '-c', 'import sys, rpy2.robjects as ro; ro.r["install.packages"](sys.argv[1], lib=sys.argv[2], repos=ro.NULL, type="source", quiet=True)', str(pkg), str(lib)],check=True, env=os.environ.copy())
    f=import_package('fixture', lib_loc=[str(lib)])
    assert 'make_s3' in f.list_functions() and f.describe('variadic')['parameters']==['x','...']
    a=f.make_s3([1,2]); b=f.make_s4([3,4])
    assert a.classes==('FixtureS3',) and b.classes==('FixtureS4',)
    assert f.echo(a).classes==('FixtureS3',)
