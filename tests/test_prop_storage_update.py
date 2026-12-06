"""Property tests for the update installer's out-of-process probe.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
probe's two children are replaced by a runner that answers with generated
output, because what they print is exactly what the payload being judged
controls; everything ``probe_installation`` does with that output is real.

| bug class | property | fixes |
|-----------|----------|-------|
| the payload's own probe output crashed the installer, or talked it into accepting a version, schema or location it was not | `test_the_probe_accepts_only_what_it_staged_and_refuses_everything_else` | 3cf0e809b, e620a6034 |
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.update import UpdateRefusal, verify

_VERSION = "1.2.3"
_SCHEMA = 32


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    """A staged payload, a copy elsewhere, and a symlink loop."""
    root = tmp_path_factory.mktemp("update_probe")
    payload = root / "payload"
    (payload / "openai4s").mkdir(parents=True)
    (payload / "openai4s" / "__init__.py").write_text("")
    elsewhere = root / "site-packages"
    (elsewhere / "openai4s").mkdir(parents=True)
    (elsewhere / "openai4s" / "__init__.py").write_text("")
    loop = root / "loop"
    loop.mkdir()
    os.symlink(loop / "b", loop / "a")
    os.symlink(loop / "a", loop / "b")
    return SimpleNamespace(
        pythonpath=str(payload),
        files={
            "staged": str(payload / "openai4s" / "__init__.py"),
            "staged_dotted": str(payload / "openai4s" / "." / "__init__.py"),
            "elsewhere": str(elsewhere / "openai4s" / "__init__.py"),
            "relative": "openai4s/__init__.py",
            "nul": str(payload / "openai4s" / "__init__.py") + "\x00",
            "loop": str(loop / "a" / "openai4s" / "__init__.py"),
            "empty": "",
        },
    )


_VERSIONS = st.one_of(
    st.just(_VERSION), st.sampled_from(["1.2.4", "1.2.3 ", None, 123, ["1.2.3"]])
)
_SCHEMAS = st.one_of(
    st.just(_SCHEMA),
    st.sampled_from([_SCHEMA + 1, str(_SCHEMA), float(_SCHEMA), True, None, 10**40]),
)
_FILES = st.one_of(
    st.sampled_from(["staged", "staged_dotted"]),
    st.sampled_from(["elsewhere", "relative", "nul", "loop", "empty", 7, None]),
)
_CHECK = st.fixed_dictionaries(
    {
        "name": st.sampled_from(["data", "model", "connectors"]),
        "status": st.sampled_from(["ok", "warn", "fail", None]),
    },
    optional={
        "facts": st.sampled_from([{}, {"connector_store_error": "locked"}, [], None])
    },
)
_PASSING = {"status": "ok", "checks": [{"name": "data", "status": "ok"}]}
_DOCTOR = st.one_of(
    st.just(_PASSING),
    st.fixed_dictionaries(
        {
            "status": st.sampled_from(["ok", "warn", "fail", None]),
            "checks": st.one_of(
                st.lists(
                    st.one_of(_CHECK, st.sampled_from([None, "ok", 1])), max_size=4
                ),
                st.sampled_from([None, {}, "checks"]),
            ),
        }
    ),
    st.sampled_from([None, [], "ok", 1]),
)


def _import_stdout(draw_value, files):
    kind, payload = draw_value
    if kind == "text":
        return payload
    if kind == "value":
        return json.dumps(payload)
    version, schema, file_key = payload
    body = {"version": version, "schema_version": schema}
    if file_key is not None:
        body["file"] = (
            files.get(file_key, file_key) if isinstance(file_key, str) else file_key
        )
    return json.dumps(body)


_IMPORT = st.one_of(
    st.tuples(st.just("object"), st.tuples(_VERSIONS, _SCHEMAS, _FILES)),
    st.tuples(st.just("object"), st.tuples(_VERSIONS, _SCHEMAS, _FILES)),
    st.tuples(st.just("value"), st.sampled_from([None, [], "1.2.3", 32, True])),
    st.tuples(
        st.just("text"),
        st.sampled_from(["", "not json", "[" * 5000, '{"version": NaN}', "Infinity"]),
    ),
)


@given(
    use_pythonpath=st.booleans(),
    imported=_IMPORT,
    import_code=st.sampled_from([0, 0, 0, 1]),
    doctor=_DOCTOR,
    doctor_code=st.sampled_from([0, 0, 1, 2]),
)
@example(
    use_pythonpath=True,
    imported=("object", (_VERSION, _SCHEMA, "nul")),
    import_code=0,
    doctor={"status": "ok", "checks": [{"name": "data", "status": "ok"}]},
    doctor_code=0,
)
@example(
    use_pythonpath=True,
    imported=("object", (_VERSION, _SCHEMA, "loop")),
    import_code=0,
    doctor={"status": "ok", "checks": [{"name": "data", "status": "ok"}]},
    doctor_code=0,
)
@example(
    use_pythonpath=False,
    imported=("object", (_VERSION, str(_SCHEMA), None)),
    import_code=0,
    doctor={"status": "ok", "checks": [{"name": "data", "status": "ok"}]},
    doctor_code=0,
)
@example(
    use_pythonpath=False,
    imported=("object", (_VERSION, _SCHEMA, None)),
    import_code=0,
    doctor={"status": "ok", "checks": [{"name": "data", "status": "fail"}]},
    doctor_code=0,
)
def test_the_probe_accepts_only_what_it_staged_and_refuses_everything_else(
    staged, use_pythonpath, imported, import_code, doctor, doctor_code
):
    """Whatever the new code's two children print, the probe either refuses
    with ``UpdateRefusal`` or accepts an installation whose import reported
    exactly the expected version and integer schema -- loaded from the staged
    payload when one was staged -- and whose doctor report fails no check.

    Generalises: 3cf0e809b, e620a6034.
    """
    calls = []

    def runner(argv, env, timeout):
        calls.append(argv)
        if len(calls) == 1:
            return SimpleNamespace(
                returncode=import_code,
                stdout=_import_stdout(imported, staged.files),
                stderr="",
            )
        return SimpleNamespace(
            returncode=doctor_code, stdout=json.dumps(doctor), stderr=""
        )

    try:
        result = verify.probe_installation(
            "/usr/bin/python3",
            _VERSION,
            _SCHEMA,
            pythonpath=staged.pythonpath if use_pythonpath else "",
            runner=runner,
        )
    except UpdateRefusal:
        return
    kind, payload = imported
    assert import_code == 0 and kind == "object", imported
    version, schema, file_key = payload
    assert version == _VERSION and type(schema) is int and schema == _SCHEMA, payload
    assert result["version"] == _VERSION and result["schema_version"] == _SCHEMA
    if use_pythonpath:
        assert file_key in ("staged", "staged_dotted"), file_key
    assert doctor_code in (0, 1), doctor_code
    assert isinstance(doctor, dict) and isinstance(doctor["checks"], list), doctor
    assert doctor["checks"], doctor
    for check in doctor["checks"]:
        assert isinstance(check, dict) and check["status"] in ("ok", "warn"), doctor
    assert {"name": "data", "status": "ok"} in [
        {"name": c["name"], "status": c["status"]} for c in doctor["checks"]
    ], doctor
