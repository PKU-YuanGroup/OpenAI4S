"""Property tests for the release gate's exact matches.

| bug class | property | fixes |
|---|---|---|
| a release check accepted a host or a version by substring | `test_the_release_gate_matches_hosts_and_versions_exactly` | 71beb12ee, 80da865a4 |
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scripts.release_pipeline as pipeline  # noqa: E402

_HOSTS = (
    "github.com",
    "www.github.com",
    "GitHub.COM",
    "user@github.com",
    "github.com:443",
    "github.com.evil.example",
    "evil-github.com",
    "gitlab.com",
    "[oops",
)
_SCHEMES = ("https", "http", "ftp", "git")


def _expected_host(candidate: str) -> bool:
    scheme, sep, rest = candidate.partition("://")
    if not sep or scheme not in ("http", "https"):
        return False
    authority = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    if authority.startswith("["):
        return False
    return authority.split(":", 1)[0].lower() in ("github.com", "www.github.com")


_VERSION = st.from_regex(
    r"\d{1,2}\.\d{1,2}\.\d{1,2}(rc\d|\.dev\d|a\d)?", fullmatch=True
)
_SUFFIXES = ("-py3-none-any.whl", ".tar.gz", "-arm64.dmg", "-windows-x64.zip")


@given(
    lines=st.lists(
        st.tuples(
            st.sampled_from(("Homepage", "Source", "Docs")),
            st.sampled_from(_SCHEMES),
            st.sampled_from(_HOSTS),
            st.sampled_from(("/PKU-YuanGroup/OpenAI4S", "/x/", "")),
        ),
        max_size=4,
    ),
    release=_VERSION,
    built=st.lists(
        st.tuples(
            st.sampled_from(("openai4s", "OpenAI4S")),
            _VERSION,
            st.sampled_from(_SUFFIXES),
        ),
        max_size=4,
    ),
)
def test_the_release_gate_matches_hosts_and_versions_exactly(lines, release, built):
    """The signed source URI comes from the first project URL whose host *is*
    GitHub's, or the gate refuses; and a distribution is staged for a release
    only when the version its filename carries is that release's, whole.

    Generalises: 71beb12ee, 80da865a4.
    """

    candidates = [f"{scheme}://{host}{path}" for _key, scheme, host, path in lines]
    document = "".join(
        f'{key} = "{url}"\n' for (key, *_rest), url in zip(lines, candidates)
    )
    environ = {
        name: value
        for name, value in os.environ.items()
        if name not in ("GITHUB_REPOSITORY", "GITHUB_SERVER_URL")
    }
    with (
        tempfile.TemporaryDirectory() as tmp,
        unittest.mock.patch.dict(os.environ, environ, clear=True),
        unittest.mock.patch.object(pipeline, "ROOT", Path(tmp)),
    ):
        (Path(tmp) / "pyproject.toml").write_text(document, encoding="utf-8")
        chosen = next((url for url in candidates if _expected_host(url)), None)

        def no_origin(*_args: object, **_kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(returncode=1, stdout=b"")

        if chosen is None:
            with pytest.raises(pipeline.ReleaseError):
                pipeline.canonical_source_uri(runner=no_origin)
        else:
            assert pipeline.canonical_source_uri(runner=no_origin) == (
                f"git+{chosen.rstrip('/')}"
            )

    for name, version, suffix in built:
        filename = f"{name}-{version}{suffix}"
        assert pipeline._asset_version(filename) == version
        assert (pipeline._asset_version(filename) == release) is (version == release)
