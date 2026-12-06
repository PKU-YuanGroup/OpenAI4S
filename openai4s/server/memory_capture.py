"""Automatic memory capture after a completed turn (G-125).

Memory only ever grew when someone typed into the Memory page or the agent
called ``host.remember``. After a completed Web turn this makes at most one
small model call that reads the user's own message -- never the agent's answer
(only its limitations, H-49), never a file, never tool output -- and asks for
durable preferences or facts
about the person's work ("plots in English", "works on zebrafish"). What comes
back is filtered again here: one short line each, nothing credential-shaped,
nothing already remembered. Each is saved labelled ``auto``.

H-40: proposed, not imposed. A real run's capture saved one-off task
constraints ("do not install packages", "deliver as docx", "show a plan
first") as standing preferences, and every later session obeyed them. The
extractor now labels each item ``durable`` or ``task`` and only durable ones
are kept; an unlabelled item counts as not durable. And what is kept starts
``pending``: listed for a one-click confirmation (``GET /memory/pending``) and
never injected, searched or exported until a person confirms it.

H-43: where it goes and what it is. Every capture used to land in the global
tier labelled ``preference`` -- 33 of 34 rows in one run -- so a qPCR task's
constraints followed the person into an unrelated simulation. Each item now
names a category (``user`` / ``preference`` / ``project`` / ``fact``, the
Memory page's own blocks) and whom it is about; it is stored in the current
project unless it is a statement about the person (``user`` or
``preference``), which alone goes to the global tier.

H-41: near-duplicates merge. Dedupe was an exact, case-insensitive match, so
"prefers Chinese" was stored in nine wordings. The same call now also shows
the extractor the scope's existing memories (``m1`` ... ``mN``) and it answers
``add``, ``merge`` (``into`` an existing one) or ``skip`` per item; what it
still lets through is caught by a character-similarity check against every
existing row, dismissed ones included. A merge into a still-proposed row
records this session as evidence (and, from the model, the newer wording); a
merge into a confirmed or dismissed row changes nothing, and one into a fact
the agent proposed in its completion (H-46) never rewords it. R1-MEM-12: a
merge into a confirmed row that corrects it (``corrects``: another value, a
negation added or dropped, a content word swapped) is a proposal to replace
it -- ``replaces`` on the row, old -> new in ``memory_proposed`` -- and Keep
takes the old one out of effect. R1-MEM-16: a skip ("an existing memory
already says it") records this session on that memory as a merge does.

H-42: a profile is corroborated, not inferred once. A probe that only asked
whether DESeq2, limma and Seurat were installed left "works in
bioinformatics, habitually uses DESeq2, limma, Seurat". A claim about the
person whose package or tool name the message mentions only in sentences that
check, test or ask whether something is installed is dropped; and a ``user``
(profile) claim is ``held`` -- not even proposed -- until a second, different
session proposes it too, when it becomes ``pending``.

H-49: what the task learned. The extractor read only the question, so what a
task found out -- a package missing, a site blocked, which export route works
here -- was never kept and the next session hit it again. The turn's
limitations (the structured completion's ``limitations``, else the
Limitations section of the answer) now go to the same call as "findings from
the task", from which only project facts may come; a turn whose message says
nothing durable, or a harness-composed one, is still asked about them.

H-51: said where it happened. The capture ran silently after the turn and
the person found 33 new memories in Settings later. When it proposes
something, the session gets one ``memory_proposed`` event (``frame_id``,
``memories``: the ``pending`` rows, each with its own ``project_id``); the
workbench shows them under the answer with Keep and Dismiss, which call
``POST /memory/{id}/confirm`` / ``dismiss`` with that scope. ``held`` rows
are not put to the person yet (H-42), so they are not in it.

Bounds, all of them enforced before the call is made:

* memory on and the person's capture switch on (``memory_prefs``);
* a message long enough to say anything (``MIN_MESSAGE_CHARS``) and not one
  that only asks (R1-MEM-25: a one-line question, ``only_asks``),
  or findings from the task (H-49) that this session's capture has not read
  yet (R1-MEM-26);
* the daily allowance (``memory_prefs.DAILY_CALL_CAP`` calls).

The call is metered like a title call (non-enforcing overhead row on the
session). It runs on a background thread, so it can never delay or fail the
turn. In team mode a capture is the session owner's and lands in the
session's project, never the global tier every member inherits.
"""

from __future__ import annotations

import difflib
import json
import re
import threading
import time
from typing import Any, Callable

from openai4s import memory_prefs

# R1-MEM-30: `_same_word` is the search's word-form match ("clustering" /
# "clusters", "normalise" / "normalization"), so a rewording is compared
# word by word.
from openai4s.storage.memories import (
    CONFIRMED,
    DISMISSED,
    FORGOTTEN,
    GLOBAL_SCOPE,
    HELD,
    PENDING,
    REVIEW_STATUSES,
    MemoryLimitError,
    _same_word,
    source_of,
)

#: A shorter message says nothing durable; no call is made for it.
MIN_MESSAGE_CHARS = 20

#: The most of the user's message the extractor reads.
MAX_SOURCE_CHARS = 2000

#: The most memories one capture saves, and how long each is asked to be.
MAX_ITEMS = 3
MAX_ITEM_CHARS = 200
#: R1-MEM-17: how long a kept line may be. A fact a little over what was asked
#: for is kept whole: dropped, it was lost without a word (a
#: ``host.submit_output`` completion is never told the length), and cut, it
#: could lose the clause that qualifies it. A paragraph is still refused.
MAX_LINE_CHARS = 300

CAPTURE_MAX_TOKENS = 600

#: H-40: what each proposed item is labelled. Only ``durable`` is kept.
DURABLE = "durable"
TASK = "task"
LIFETIMES = (DURABLE, TASK)

#: H-43: the Memory page's blocks. ``user`` is who the person is (field, role,
#: organisms, tools they habitually use); ``preference`` how they want the
#: agent to work everywhere; ``project`` this project's aims, data, conventions
#: and design decisions; ``fact`` something learned about this environment or
#: data.
USER, PREFERENCE, PROJECT, FACT = "user", "preference", "project", "fact"
CATEGORIES = (USER, PREFERENCE, PROJECT, FACT)
#: Only these may be about the person and go to the global tier.
PERSON_CATEGORIES = (USER, PREFERENCE)
#: Whom an item is about.
PERSON, PROJECT_SCOPE = "person", "project"
ABOUT = (PERSON, PROJECT_SCOPE)

#: H-41: what the extractor does with each item, given the existing memories.
ADD, MERGE, SKIP = "add", "merge", "skip"
ACTIONS = (ADD, MERGE, SKIP)
#: The most existing memories shown to the extractor (newest first), and how
#: much of each.
MAX_EXISTING = 40
MAX_EXISTING_CHARS = 200
#: Two lines at least this similar (difflib ratio over their letters and
#: digits, case folded) are one memory, whatever the extractor answered.
SIMILARITY_THRESHOLD = 0.8

#: H-42: a ``user`` (profile) claim is held until this many different
#: sessions have proposed it; only then is it put to the person.
CORROBORATING_SESSIONS = 2

#: H-49: where a structured completion says what the task could not do or
#: found about its environment (the keys the completion renderer reads).
FINDINGS_KEYS = ("limitations", "caveats", "限制", "局限性")
#: The most of those findings the extractor reads.
MAX_FINDINGS_CHARS = 1500
MAX_FINDINGS_LINES = 10
#: R1-MEM-26: how many sessions' already-read findings lines are kept (in
#: memory: after a restart a line is read at most once more).
MAX_SESSIONS_READ = 256
#: A prose answer's own Limitations section, for a turn with no structured
#: completion ("## Limitations", "**Caveats:**", "限制与局限：").
_FINDINGS_HEADING = re.compile(
    r"(?i)^(?:#{1,6}\s*)?(?:\*\*|__)?\s*(?:limitations?|caveats?|known issues|"
    r"environment notes?|限制与局限|限制|局限性?|注意事项)[^\n]{0,40}$"
)
_ANY_HEADING = re.compile(
    r"^(?:#{1,6}\s|(?:\*\*|__)[^\n]+(?:\*\*|__)\s*[:：]?\s*$|[^\n]{1,40}[:：]$)"
)
_LIST_MARKER = re.compile(r"^(?:[-*+•]\s+|\d+[.)]\s+)")

#: H-42: a clause with one of these is a check, not a habit: a name that
#: appears only in such clauses says nothing about what the person uses. A
#: bare "install" is not one ("do not install packages" checks nothing).
_PROBE_CUES = re.compile(
    r"(?i)(?<![a-z])(check(s|ed|ing)?|test(s|ed|ing)?|verif(y|ies|ied|ying)|"
    r"whether|installed|available|availability|probe[sd]?)(?![a-z])"
    r"|是否|有没有|装没装|装了没|装了吗|检查|测试|验证|可用"
)
#: Clauses: sentence ends, semicolons and commas -- not the enumeration
#: comma, so "检查 DESeq2、limma 是否安装" stays one clause.
_SENTENCES = re.compile(r"[^.!?;,。！？；，\n]+")
_NAMES = re.compile(r"[A-Za-z][A-Za-z0-9_+-]*")
#: Words a claim and a message share without naming anything.
_COMMON = frozenset(
    "a an and or of in on for to with by at as is are be it its this that "
    "these those the user users person they them their he she his her i me "
    "my we our you your use uses using used usually often always prefer "
    "prefers works work s t d ll re ve m".split()
)

#: R1-MEM-25: a message that only asks states nothing to keep: one short line
#: that asks for information.
MAX_ASKING_CHARS = 200
#: A sentence end inside the message (not the dot of 0.05 or counts.tsv).
_SENTENCE_END = re.compile(r"[.!?;](?=\s)|[。！？；]")
#: A request put as a question is an instruction, and an instruction can carry
#: a standing preference ("in Chinese as usual"): it is read as before.
_REQUEST = re.compile(
    r"(?i)^(?:please|kindly|can you|could you|would you|will you|can we|"
    r"could we|would you mind)\b|\bplease\b"
    r"|^(?:请|麻烦|帮我|帮忙|能不能|能否|可不可以|可否|可以|能)"
    r"|(?:可以|好|行)吗[？?]?$"
)
#: What makes an asking line state something after all: a standing rule, a
#: reason given as fact, or the person saying who they are or what they use.
_STATES = re.compile(
    r"(?i)\b(?:always|never|from now on|going forward|in (?:the )?future|"
    r"by default|every time|each time|whenever|as usual|as always|as before|"
    r"prefer\w*|remember|rather than|instead|stop using|keep using|call me|"
    r"don'?t|do not|given|since|because|considering)\b"
    r"|(?:^|[,:;]\s*|\b(?:and|but|so|as)\s+)(?:i|we)(?:['’](?:m|re)\b|\s+(?:am|are|"
    r"work|study|use|usually|mostly|only|have|tend|run)\b)"
    r"|(?:^|[,:;]\s*)(?:my|our)\s+(?:lab|group|team|field|research|work)\b"
    r"|以后|今后|往后|从现在|从今|总是|一直|始终|永远|每次|默认|统一|不要|别再|"
    r"记住|改用|偏好|习惯|照旧|照常|老样子|既然|因为|由于|鉴于|考虑到"
    r"|我们?(?:是|在|做|研究|用|一般|通常|主要|实验室|组|课题组)|我的实验室"
)


def only_asks(text: str) -> bool:
    """R1-MEM-25: is ``text`` one short line that only asks for information?

    A question ("Which normalisation does this use?", "用的是哪种标准化？").
    Not an instruction, nor a request put as a question ("Can you ...?",
    "请……", "……好吗？"), nor a question that says something as well: a
    standing rule ("always", "以后"), a reason given as fact ("since",
    "因为"), who the person is or what they use ("I work on", "我们实验室"),
    or a second sentence. The capture reads those as before.
    """

    raw = str(text or "").strip()
    if not raw or "\n" in raw or len(raw) > MAX_ASKING_CHARS:
        return False
    body = raw.rstrip(".!?。！？ ")
    if not body or _SENTENCE_END.search(body):
        return False
    if _REQUEST.search(raw) or _STATES.search(raw):
        return False
    return raw[-1] in "?？" or body.endswith(("吗", "呢"))


_SYSTEM = (
    "You maintain a research assistant's long-term memory about its user. "
    "Read the user's message and propose at most three preferences or facts "
    'about the user or their research work. Label each one. "durable": it '
    "would still help in a future, unrelated session -- preferred languages, "
    "tools or conventions, their field, organisms or systems they study, how "
    'they like results presented. "task": a constraint or detail of this one '
    'request, even when phrased as always or never -- for example "do not '
    'install packages", "show me a plan first", "deliver it as docx", "if a '
    'site needs a login, use another source". Only durable items are kept, so '
    'when in doubt say task. Give each a category: "user" (who the person '
    'is: field, role, organisms, tools they habitually use), "preference" '
    '(how they want the assistant to work in every project), "project" (this '
    'project\'s aims, data, conventions, design decisions) or "fact" '
    "(something learned about this environment or data). And say whom it is "
    'about: "person" only for a statement about the person themselves, '
    '"project" for everything else. A tool, package or method the message '
    "only checks, tests or asks whether it is installed is not something the "
    "person habitually uses. Do NOT propose data values, file contents, "
    "paths, URLs, credentials, keys, passwords, or anyone's contact details. "
    "Write each as one short sentence in the message's language. When "
    "existing memories are listed (m1, m2, ...), compare each item with them: "
    '"action" is "add" for something new, "merge" with "into" set to that '
    'memory\'s id when the item restates, refines or corrects it, and "skip" '
    'with "into" set to the id of an existing memory that already says it. '
    '"Findings from the task", '
    "when given, are what this task learned about its environment and data "
    "-- what was missing, blocked or worked; they are not the user's words, "
    'so from them propose only "project" or "fact" items that would save a '
    "later session in this project from finding it out again, never anything "
    "about the person. Reply with a JSON array only, "
    'each element {"text": "...", "lifetime": "durable" or "task", '
    '"category": "...", "scope": "person" or "project", "action": "add", '
    '"merge" or "skip", "into": "m1" or null}, or [] when nothing is worth '
    "keeping."
)

#: Words that mark a line as being about a credential, whatever its shape.
#: R1-MEM-18: not a bare "pass" -- samples pass QC, a second pass, reads that
#: pass the filter.
_SECRET_WORDS = re.compile(
    r"(?i)\b(pass(word|wd|phrase|code)|secret|token|api[\s_-]?key|private[\s_-]?key|"
    r"credential|ssh[\s_-]?key)\b"
    # R1-MEM-19: no \b around a Chinese word -- there is none between two
    # Chinese characters. Not the genetic code (遗传密码, 密码子) nor 密码学.
    r"|(?<!遗传)密码(?![子学])|密钥|秘钥|口令|令牌"
)


def _today(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(clock()))


#: R1-MEM-22: endings of data and code files, which a fact names ("the counts
#: are in counts_matrix_2026_batch3.tsv") and the log redactor reads as a key.
_FILE_EXTENSIONS = frozenset(
    "tsv csv txt json yaml yml toml xlsx xls parquet feather arrow h5 h5ad hdf5 "
    "loom mtx rds rda rdata npz npy pkl zarr fa fasta fna faa fq fastq gz bz2 "
    "zip tar tgz bam sam cram bai crai vcf bcf bed bedgraph bigwig bw gtf gff "
    "gff3 mzml mzxml pdb cif sdf mol2 png pdf svg jpg jpeg tif tiff py r ipynb "
    "rmd qmd md html log sh nf smk".split()
)
#: One piece of a file name between separators: a word, a number, or the two
#: run together once ("batch3", "GRCh38", "L001", "5prime", "2026"). A key
#: interleaves them ("4f9a8b7c", "wJalrXUtnF") and fails.
_NAME_PIECE = re.compile(r"\d{0,14}[A-Z]*[a-z]*\d{0,14}[a-z]?")
#: Where well-known keys start; such a token is never a file name.
_KEY_PREFIX = re.compile(
    r"(?i)^(?:[spr]k[-_]|gh[pousr]_|github_pat_|glpat-|xox[abposr]-|akia|asia|"
    r"aiza|ya29\.|hf_|npm_|pypi-|eyj)"
)


def _file_name(token: str) -> bool:
    """R1-MEM-22: ``token`` names a data or code file, not a credential.

    It ends in a known file extension or has directories, no part of it
    starts like a known key, and every piece between ``/ . _ -`` reads as a
    name -- so a key, a hex or base64 run, stays refused with or without an
    extension glued on.
    """

    segments = token.split("/")
    if any(_KEY_PREFIX.match(segment) for segment in segments):
        return False
    parts = segments[-1].split(".")
    if parts[-1].lower() not in _FILE_EXTENSIONS and len(segments) < 2:
        return False
    while len(parts) > 1 and parts[-1].lower() in _FILE_EXTENSIONS:
        parts.pop()
    pieces = re.split(r"[/._-]", "/".join([*segments[:-1], ".".join(parts)]))
    return all(_NAME_PIECE.fullmatch(piece) for piece in pieces if piece)


def _credential_shaped(text: str) -> bool:
    """A token ``redact_text`` would hide, unless it is a file name.

    The decision is the capture's own: ``redact_text`` is shared with the
    logs and telemetry, where hiding a file name costs nothing.
    """

    from openai4s.observability import redact_text

    if redact_text(text) == text:
        return False
    for word in text.split(" "):
        if redact_text(word) == word:
            continue
        token = word.strip("\"'`,;:()[]{}<>").rstrip(".")
        if "://" in token or not _file_name(token):
            return True
    return False


def refusal(item: Any) -> str | None:
    """Why one extracted line may not be stored, or ``None`` when it may.

    R1-MEM-22: the reason is counted (``memory_prefs.note_refused``), so a
    refusal is not silence.
    """

    if not isinstance(item, str) or not " ".join(item.split()):
        return "empty"
    text = " ".join(item.split())
    if "\n" in item.strip():
        return "multi_line"
    if len(text) > MAX_LINE_CHARS:
        return "too_long"
    if "```" in text:
        return "code"
    if _SECRET_WORDS.search(text) or _credential_shaped(text):
        return "credential"
    return None


def acceptable(item: Any) -> str | None:
    """One extracted line as it may be stored, or ``None``."""

    if refusal(item) is not None:
        return None
    return " ".join(str(item).split())


def _label(value: Any, allowed: tuple[str, ...]) -> str | None:
    text = str(value or "").strip().casefold()
    return text if text in allowed else None


def parse_candidates(
    content: str, on_refused: Callable[[str], None] | None = None
) -> list[dict]:
    """The extractor's JSON array of labelled items, filtered; [] otherwise.

    R1-MEM-22: ``on_refused`` hears the reason for each line the filter
    refuses.

    Each kept item is ``{"text", "lifetime", "category", "scope"}``. A bare
    string or an item with no recognisable lifetime is not durable by anyone's
    say-so and is dropped (H-40): the extractor was asked to label, and an
    unlabelled answer is the one-off constraint the label exists to catch.

    H-43: ``scope`` is ``person`` only when the item says so *and* its
    category is one that can be about the person; everything else is the
    project's, and a project item is always ``project`` or ``fact``. An
    unknown category becomes ``preference`` for a person item and ``fact`` for
    a project one.
    """

    raw = str(content or "").strip()
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        values = json.loads(raw[start : end + 1])
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    kept: list[dict] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, dict):
            continue
        reason = refusal(value.get("text"))
        if reason not in (None, "empty") and on_refused is not None:
            on_refused(reason)
        text = " ".join(str(value.get("text")).split()) if reason is None else None
        lifetime = _label(value.get("lifetime"), LIFETIMES)
        if not text or lifetime is None or text.casefold() in seen:
            continue
        seen.add(text.casefold())
        about = _label(value.get("scope"), ABOUT) or PROJECT_SCOPE
        category = _label(value.get("category"), CATEGORIES) or (
            PREFERENCE if about == PERSON else FACT
        )
        if category not in PERSON_CATEGORIES:
            about = PROJECT_SCOPE
        elif about == PROJECT_SCOPE:
            # A "preference" for this project is one of its conventions; kept
            # as `preference` it would hide every global preference there
            # (a project's own block overrides the global one).
            category = PROJECT
        # H-41: what to do with it; an unknown action is an add, which the
        # similarity check still catches.
        action = _label(value.get("action"), ACTIONS) or ADD
        into = str(value.get("into") or "").strip().casefold() or None
        kept.append(
            {
                "text": text,
                "lifetime": lifetime,
                "category": category,
                "scope": about,
                "action": action,
                # R1-MEM-16: a skip names the memory that already says it.
                "into": into if action in (MERGE, SKIP) else None,
            }
        )
        if len(kept) >= MAX_ITEMS:
            break
    return kept


def _letters(text: str) -> str:
    return "".join(re.findall(r"\w+", str(text or "").casefold()))


def similarity(a: str, b: str) -> float:
    """How alike two memory lines are, 0..1, ignoring case and punctuation."""

    left, right = _letters(a), _letters(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


#: A CJK character is a word of its own when two lines are compared word by
#: word (Chinese has no spaces).
_CJK_CHAR = re.compile(r"([぀-ヿ㐀-䶿一-鿿가-힯])")
#: Words that turn a line into its opposite when one of two lines adds them.
_NEGATIONS = frozenset(
    "not no never don doesn didn isn aren won without avoid 不 别 勿 无 没 未 非".split()
)


#: R1-MEM-15: phrases that retract what a memory said without a negation word
#: or a number ("Seurat instead of Scanpy", "turned out to be wrong",
#: "switched to Nextflow", 改用, 有误). Not "now", "replaced" or 错误: a
#: restatement says those as often as a correction does.
_RETRACTS = re.compile(
    r"(?i)(?<![a-z])(?:instead of|rather than|in place of|any ?more|turned out|"
    r"wrong|incorrect|mistaken|outdated|out of date|obsolete|deprecated|"
    r"superseded|(?:switch|chang|mov)(?:e|ed|es|ing)? (?:from|to|over))(?![a-z])"
    r"|改用|改为|改成|换成|换用|而是|有误|错了|是错的|过时|弃用|废弃|取代"
)


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _CJK_CHAR.sub(r" \1 ", str(text or "").casefold()))


#: R1-MEM-23: Chinese characters one rewording swaps for another without
#: changing the fact -- particles, copulas, locatives, light verbs, "and"
#: ("阈值是" / "阈值为", "本项目" / "这个项目", "用 GAPDH" / "是 GAPDH").
#: Not 或 (or), 可 / 能 / 会 (may), 把 / 被, 从 / 到 / 向 or pronouns: a
#: swap of those changes what the line says.
_CJK_FILLERS = frozenset(
    "的了着过是为在于里内中用使以采进做和与及跟也都就本这个些一共总要需吗呢吧啊"
)


def _fillers(words: list[str]) -> bool:
    return bool(words) and all(word in _CJK_FILLERS for word in words)


def contradicts(a: str, b: str) -> bool:
    """True when two lines say different things however alike they look.

    One replaces a word or number of the other ("hg38" / "hg19", "English" /
    "Chinese", "0.05" / "0.01"), or adds or drops a negation. Character
    similarity scores such a pair higher than two wordings of one preference,
    so without this a correction was taken for a duplicate of what it corrects.
    """

    left, right = _words(a), _words(b)
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal" and _NEGATIONS & {*left[i1:i2], *right[j1:j2]}:
            return True
        # R1-MEM-23: one Chinese filler for another is a rewording.
        if tag == "replace" and not (_fillers(left[i1:i2]) and _fillers(right[j1:j2])):
            return True
    return False


def _values(words: list[str]) -> set[str]:
    return {word for word in words if any(ch.isdigit() for ch in word)}


def corrects(new: str, old: str) -> bool:
    """R1-MEM-12: does ``new`` correct ``old`` rather than restate it?

    The extractor merges an item that restates, refines or corrects a
    memory, and a restatement is worded differently, so :func:`contradicts`
    (any replaced word) would call nearly every merge a correction. A
    correction here changes a value (a word with a digit: "hg38" for "hg19",
    "0.01" for "0.05", "96" for "384"), adds or drops a negation, or --
    between two lines alike enough to be one memory -- swaps one content
    word for another ("Chinese" for "English", 中 for 英).

    R1-MEM-15: or ``new`` retracts something in words the old line does not
    use ("Seurat instead of Scanpy", "turned out to be wrong", 改用).
    """

    left, right = _words(old), _words(new)
    if bool(_NEGATIONS & set(left)) != bool(_NEGATIONS & set(right)):
        return True
    if _RETRACTS.search(new or "") and not _RETRACTS.search(old or ""):
        return True
    before, after = _values(left), _values(right)
    if before - after and after - before:
        return True
    if similarity(new, old) < SIMILARITY_THRESHOLD:
        return False
    plain = _COMMON | _NEGATIONS
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    return any(
        tag == "replace"
        and i2 - i1 == 1
        and j2 - j1 == 1
        and left[i1] not in plain
        and right[j1] not in plain
        # R1-MEM-23: 是 for 为 rewords; 中 for 英 still corrects.
        and not _fillers([left[i1], right[j1]])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
    )


def closest(text: str, rows: list[dict]) -> dict | None:
    """The existing row ``text`` repeats (at ``SIMILARITY_THRESHOLD``), if any.

    A row ``text`` contradicts is never the one it repeats: a correction is
    a new memory, not a duplicate of the old one.
    """

    best, score = None, 0.0
    for row in rows:
        content = str(row.get("content") or "")
        value = similarity(text, content)
        if value > score and not contradicts(text, content):
            best, score = row, value
    return best if score >= SIMILARITY_THRESHOLD else None


def _content_words(text: str) -> set[str]:
    return {
        word
        for word in _words(text)
        if word not in _COMMON and word not in _CJK_FILLERS
    }


def restates(new: str, old: str) -> bool:
    """R1-MEM-30: does ``new`` say what ``old`` says, in other words?

    For the rows a person turned down or had forgotten, which character
    similarity misses once the words move ("Uses Seurat for single-cell
    clustering." / "The user clusters single-cell data with Seurat."). Every
    content word of ``old`` is in ``new`` in some form, ``new`` adds at most
    one, and the two carry the same numbers and negation, with no retraction
    added. ``old`` needs two content words: one is too little to recognise.
    """

    left, right = _words(new), _words(old)
    if _values(left) != _values(right):
        return False
    if bool(_NEGATIONS.intersection(left)) != bool(_NEGATIONS.intersection(right)):
        return False
    if _RETRACTS.search(new or "") and not _RETRACTS.search(old or ""):
        return False
    mine, theirs = _content_words(new), _content_words(old)
    if len(theirs) < 2:
        return False
    if not all(any(_same_word(word, other) for other in mine) for word in theirs):
        return False
    extra = [w for w in mine if not any(_same_word(w, other) for other in theirs)]
    return len(extra) <= 1


def turned_down(
    text: str, rows: list[dict], statuses: tuple[str, ...] = (DISMISSED, FORGOTTEN)
) -> dict | None:
    """R1-MEM-30: the dismissed or forgotten row ``text`` repeats, if any --
    near-identical (:func:`closest`) or the same in other words
    (:func:`restates`)."""

    gone = [row for row in rows if row.get("status") in statuses]
    same = closest(text, gone) if gone else None
    if same is not None:
        return same
    return next(
        (row for row in gone if restates(text, str(row.get("content") or ""))),
        None,
    )


def probe_only(text: str, source: str) -> bool:
    """H-42: does ``text`` rest on a name the message only checked for?

    True when one of the claim's Latin-script names (a package, tool or
    language: ``DESeq2``, ``limma``, ``R``) appears in the message only in
    clauses that check, test or ask whether something is installed.
    """

    sentences = [part for part in _SENTENCES.findall(source or "") if part.strip()]
    for name in set(_NAMES.findall(text or "")):
        folded = name.casefold()
        if folded in _COMMON or (len(name) == 1 and not name.isupper()):
            continue
        pattern = re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", re.IGNORECASE
        )
        hits = [part for part in sentences if pattern.search(part)]
        if hits and all(_PROBE_CUES.search(part) for part in hits):
            return True
    return False


def _clip(text: str) -> str:
    line = " ".join(str(text or "").split())
    if len(line) <= MAX_EXISTING_CHARS:
        return line
    return line[: MAX_EXISTING_CHARS - 1] + "…"


def _list_items(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [" ".join(str(item).split()) for item in value if str(item).strip()]


def _answer_section(answer: str) -> list[str]:
    """The lines under a "Limitations" / "限制" heading of a prose answer."""

    lines: list[str] = []
    inside = False
    for raw in str(answer or "").splitlines():
        line = raw.strip()
        if _FINDINGS_HEADING.match(line):
            inside = True
            continue
        if not inside:
            continue
        if _ANY_HEADING.match(line):
            if lines:
                break
            continue
        text = _LIST_MARKER.sub("", line).strip()
        if text:
            lines.append(text)
        if len(lines) >= MAX_FINDINGS_LINES:
            break
    return lines


def turn_findings(completion: Any, answer: str = "") -> str:
    """H-49: what a finished turn reported about its environment, as lines.

    The structured completion's ``limitations`` (or ``caveats`` / ``限制`` /
    ``局限性``) when it has them, else the lines under a Limitations heading
    of the answer the person read; at most ``MAX_FINDINGS_CHARS``. Never the
    findings or metrics: those are data values, which memory does not keep.
    """

    spec = completion if isinstance(completion, dict) else {}
    output = spec.get("output", completion)
    lines: list[str] = []
    if isinstance(output, dict):
        for key in FINDINGS_KEYS:
            lines = _list_items(output.get(key))
            if lines:
                break
    if not lines:
        lines = _answer_section(answer)
    text = "\n".join(f"- {line}" for line in lines[:MAX_FINDINGS_LINES])
    return text[:MAX_FINDINGS_CHARS]


def extractor_input(source: str, existing: list[dict], findings: str = "") -> str:
    """The extractor's user message: the person's message, (H-49) what the
    task found, then (H-41) the existing memories it may merge into, as
    ``m1`` ... ``mN``. Just the message when there is nothing else."""

    if not existing and not findings:
        return source
    parts: list[str] = []
    if source:
        parts.append(f"User's message:\n{source}")
    if findings:
        parts.append(f"Findings from the task (not the user's words):\n{findings}")
    if existing:
        listed = "\n".join(
            f"m{index}: {_clip(row.get('content') or '')}"
            for index, row in enumerate(existing, 1)
        )
        parts.append(f"Existing memories:\n{listed}")
    return "\n\n".join(parts)


class MemoryAutoCapture:
    """The post-turn capture, injected with its store, model call and meter."""

    def __init__(
        self,
        *,
        store: Callable[[], Any],
        chat_call: Callable[..., dict] | None = None,
        usage_sink: Callable[[str, Any], None] | None = None,
        team_mode: Callable[[], bool] = lambda: False,
        thread_factory: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.time,
        broadcast: Callable[[str, dict], None] | None = None,
    ) -> None:
        self._store = store
        self._chat_call = chat_call
        self._usage_sink = usage_sink
        self._team_mode = team_mode
        self._thread_factory = thread_factory
        self._clock = clock
        self._broadcast = broadcast
        # R1-MEM-26: per session, the findings lines the extractor has read.
        self._read: dict[str, set[str]] = {}
        self._read_lock = threading.Lock()

    @staticmethod
    def _line_key(line: str) -> str:
        return " ".join(line.split()).casefold()

    def _unread(self, root_frame_id: str, findings: str) -> list[str]:
        """R1-MEM-26: the lines of ``findings`` not yet read in this session."""

        with self._read_lock:
            read = set(self._read.get(root_frame_id, ()))
        return [
            line
            for line in findings.splitlines()
            if line.strip() and self._line_key(line) not in read
        ]

    def _mark_read(self, root_frame_id: str, lines: list[str]) -> None:
        with self._read_lock:
            read = self._read.pop(root_frame_id, set())
            read.update(self._line_key(line) for line in lines)
            self._read[root_frame_id] = read  # the most recent session last
            while len(self._read) > MAX_SESSIONS_READ:
                self._read.pop(next(iter(self._read)))

    def _owner(self, store: Any, root_frame_id: str) -> str | None:
        if not self._team_mode():
            return None
        try:
            owner = store.team.session_owner(root_frame_id)
        except Exception:  # noqa: BLE001 - no owner, no per-person capture
            return None
        if not owner:
            return None
        return str(owner.get("user_id") or "") or None

    def after_turn(
        self,
        root_frame_id: str,
        project_id: str | None,
        user_text: str,
        llm_cfg: Any | Callable[[], Any],
        *,
        completion: Any = None,
        answer: str = "",
    ) -> None:
        """Start a capture for a completed turn on a background thread.

        H-49: ``completion`` (the turn's structured completion) and ``answer``
        (the text the person read) are where its findings come from.
        """

        if not memory_prefs.server_allows_auto():
            return  # no thread at all while the server switch is off

        def target() -> None:
            try:
                cfg = llm_cfg() if callable(llm_cfg) else llm_cfg
                findings = turn_findings(completion, answer)
                saved = self.capture(
                    root_frame_id, project_id, user_text, cfg, findings=findings
                )
                self.announce(root_frame_id, saved)
            except Exception:  # noqa: BLE001 - capture must never break a turn
                return

        factory = self._thread_factory or threading.Thread
        thread = factory(target=target, name="memory-auto-capture", daemon=True)
        thread.start()

    def announce(self, root_frame_id: str, saved: list[dict]) -> dict | None:
        """H-51: tell the session what this capture put to the person.

        Only ``pending`` rows: a ``held`` profile claim waits for another
        session before anyone is asked (H-42). Each row keeps its own
        ``project_id`` -- the scope its Keep and Dismiss must name. Nothing
        is sent when nothing was proposed. The event sent, or ``None``.
        """

        rows = [
            {
                "memory_id": row.get("memory_id"),
                "project_id": row.get("project_id"),
                "block": row.get("block"),
                "content": row.get("content"),
                "status": PENDING,
                # R1-MEM-12: the memory a correction would replace (old -> new).
                **(
                    {"replaces": row["replaces"]}
                    if isinstance(row.get("replaces"), dict)
                    else {}
                ),
            }
            for row in saved or []
            if row.get("status") == PENDING and row.get("memory_id")
        ]
        if not rows or self._broadcast is None:
            return None
        event = {
            "type": "memory_proposed",
            "frame_id": root_frame_id,
            "memories": rows,
        }
        try:
            self._broadcast(root_frame_id, event)
        except Exception:  # noqa: BLE001 - the notice must never undo the capture
            return None
        return event

    def capture(
        self,
        root_frame_id: str,
        project_id: str | None,
        user_text: str,
        llm_cfg: Any,
        *,
        findings: str = "",
    ) -> list[dict]:
        """Run one capture now; the memories it saved."""

        store = self._store()
        user_id = self._owner(store, root_frame_id)
        if self._team_mode() and user_id is None:
            return []
        if not memory_prefs.auto_capture_enabled(store, user_id):
            return []
        # H-59: nothing is captured from a session with its memory off.
        if not memory_prefs.session_memory_enabled(store, root_frame_id):
            return []
        source = re.sub(r"\s+", " ", user_text or "").strip()[:MAX_SOURCE_CHARS]
        # R1-MEM-25: nor a message that only asks for information.
        if len(source) < MIN_MESSAGE_CHARS or only_asks(user_text):
            source = ""
        findings = str(findings or "").strip()[:MAX_FINDINGS_CHARS]
        # R1-MEM-26: a line this session's capture already read (a review
        # follow-up or a plan step repeating the turn's limitations) is not
        # read again; only what is new to the session is.
        lines = self._unread(root_frame_id, findings)
        findings = "\n".join(lines)
        # H-49: what the task found is worth a call even when the person said
        # nothing durable (or nothing at all: a harness-composed turn).
        if not source and not findings:
            return []
        if not memory_prefs.take_call(store, _today(self._clock), user_id):
            return []
        # H-43: the project by default; only a statement about the person goes
        # to the global tier -- and never in team mode, where that tier is
        # every member's.
        project_scope = project_id or "default"
        person_scope = project_scope if self._team_mode() else GLOBAL_SCOPE
        # Every state, dismissed and forgotten included: what a person turned
        # down is not proposed again. The extractor is shown neither.
        existing = store.memories.candidates(
            list(dict.fromkeys([project_scope, person_scope]))
        )
        shown = [row for row in existing if row["status"] not in (DISMISSED, FORGOTTEN)]
        shown = shown[:MAX_EXISTING]
        aliases = {f"m{index}": row for index, row in enumerate(shown, 1)}
        reply = self._ask(
            extractor_input(source, shown, findings), llm_cfg, root_frame_id
        )
        # Only once read: a call that failed leaves its lines for the next turn.
        self._mark_read(root_frame_id, lines)
        candidates = parse_candidates(
            reply,
            # R1-MEM-22: a refused line is counted where the owner sees it.
            lambda reason: memory_prefs.note_refused(
                store, _today(self._clock), reason, user_id
            ),
        )
        if not source:
            # H-49: with no words of the person's, nothing is about the person.
            candidates = [item for item in candidates if item["scope"] != PERSON]
        # H-40: a one-off constraint of this task is not a standing preference.
        items = [item for item in candidates if item["lifetime"] == DURABLE]
        # H-42: a package the message only checked for is not a habit.
        items = [
            item
            for item in items
            if not (item["scope"] == PERSON and probe_only(item["text"], source))
        ]
        saved: list[dict] = []
        for item in items:
            # H-41: the extractor's merge first, then the similarity check
            # for what it let through as new.
            target = aliases.get(item["into"] or "")
            if item["action"] == SKIP:
                # R1-MEM-16: "an existing memory already says it" is this
                # session saying it again: evidence for a proposal, and a held
                # profile claim's second session (H-42). Never a row the item
                # corrects, never a new row.
                if target is not None and corrects(
                    item["text"], str(target.get("content") or "")
                ):
                    target = None
                if target is None:
                    target = closest(item["text"], existing)
                if target is None:
                    continue
            # R1-MEM-12: a merge that corrects a memory in effect is a
            # proposal to replace it; merged, it changed nothing.
            elif (
                target is not None
                and target.get("status") == CONFIRMED
                and corrects(item["text"], str(target.get("content") or ""))
            ):
                try:
                    row = self._replace(
                        store, item["text"], target, existing, root_frame_id
                    )
                except MemoryLimitError:
                    break
                if row is not None:
                    saved.append(row)
                continue
            wording = item["text"] if item["action"] == MERGE and target else None
            if target is None:
                target = closest(item["text"], existing)
            if target is not None:
                revised = self._merge(store, target, wording, root_frame_id)
                if revised is not None:
                    saved.append(revised)
                    sessions = [*(target.get("evidence") or []), root_frame_id]
                    target.update(revised, evidence=list(dict.fromkeys(sessions)))
                continue
            # R1-MEM-30: nor what a person turned down or had forgotten, said
            # again in other words.
            if turned_down(item["text"], existing) is not None:
                continue
            scope = person_scope if item["scope"] == PERSON else project_scope
            try:
                row = store.add_memory(
                    content=item["text"],
                    block=item["category"],
                    project_id=scope,
                    source="auto",
                    # H-40: proposed, not in effect until confirmed. H-42: a
                    # profile claim is held until another session says it too.
                    status=HELD if item["category"] == USER else PENDING,
                    evidence=[root_frame_id],
                )
            except MemoryLimitError:
                break
            saved.append(row)
            existing.append({**row, "evidence": [root_frame_id]})
        return saved

    def _replace(
        self,
        store: Any,
        text: str,
        target: dict,
        existing: list[dict],
        root_frame_id: str,
    ) -> dict | None:
        """R1-MEM-12: propose ``text`` as the replacement of ``target``.

        One proposal per memory: a still-undecided replacement of it gains
        this session (and the newer wording) as any merge does; a replacement
        a person dismissed, or a row that already says ``text``, is not
        proposed again. Otherwise a new proposal goes in the target's own
        scope and category, ``held`` for a claim about the person (H-42).
        The row returned carries ``replaces`` (id and text of the memory).
        """

        replaces = {"memory_id": target["memory_id"], "content": target["content"]}
        for row in existing:
            if row.get("replaces") != target["memory_id"]:
                continue
            if row.get("status") in REVIEW_STATUSES:
                revised = self._merge(store, row, text, root_frame_id)
                if revised is not None:
                    sessions = [*(row.get("evidence") or []), root_frame_id]
                    row.update(revised, evidence=list(dict.fromkeys(sessions)))
                    return {**revised, "replaces": replaces}
                return None
            if row.get("status") == DISMISSED and not corrects(
                text, str(row.get("content") or "")
            ):
                return None
        again = closest(text, [row for row in existing if row is not target])
        if again is not None:
            revised = self._merge(store, again, None, root_frame_id)
            if revised is not None:
                sessions = [*(again.get("evidence") or []), root_frame_id]
                again.update(revised, evidence=list(dict.fromkeys(sessions)))
            return revised
        row = store.memories.add(
            content=text,
            block=target["block"],
            project_id=target["project_id"],
            source="auto",
            status=HELD if target["block"] == USER else PENDING,
            evidence=[root_frame_id],
            replaces=target["memory_id"],
        )
        existing.append({**row, "evidence": [root_frame_id]})
        return {**row, "replaces": replaces}

    @staticmethod
    def _merge(
        store: Any, target: dict, wording: str | None, root_frame_id: str
    ) -> dict | None:
        """Fold an item into the row it repeats; the revised row, or None.

        Only a still-proposed row changes: it gains this session as evidence
        and, when the extractor chose the merge, the newer wording. A confirmed
        memory is the person's and a dismissed one was turned down -- neither
        is touched, and nothing new is proposed beside them.

        H-42: a held profile claim that now has ``CORROBORATING_SESSIONS``
        different sessions behind it moves to ``pending``.

        H-46: a fact the agent proposed in its completion keeps the agent's
        wording. The extractor reads only the message and the limitations --
        the agent did the task -- and it runs seconds after the fact was put
        to the person, who must be able to keep what they read.
        """

        if target.get("status") not in REVIEW_STATUSES:
            return None
        if source_of(str(target.get("memory_id") or "")) == "agent":
            wording = None
        evidence = list(target.get("evidence") or [])
        content = wording if wording and wording != target.get("content") else None
        if root_frame_id in evidence and content is None:
            return None
        sessions = list(dict.fromkeys([*evidence, root_frame_id]))
        corroborated = (
            target.get("status") == HELD and len(sessions) >= CORROBORATING_SESSIONS
        )
        return store.memories.revise_proposal(
            target["memory_id"],
            content=content,
            evidence=sessions,
            status=PENDING if corroborated else None,
        )

    def _ask(self, source: str, llm_cfg: Any, root_frame_id: str) -> str:
        from openai4s.llm.reasoning import with_least_thinking
        from openai4s.llm.usage import charge_call

        # A few labelled lines: with the model's default thinking, Ark ignored
        # the 600-token cap for the reasoning phase and one capture produced
        # 4 914 tokens (4 656 of them reasoning) over 94 s, after every turn.
        llm_cfg = with_least_thinking(llm_cfg)
        chat = self._chat_call
        if chat is None:
            from openai4s.llm import chat as default_chat

            chat = default_chat
        sink = (
            (lambda usage: self._usage_sink(root_frame_id, usage))
            if self._usage_sink is not None
            else None
        )
        messages = [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": source},
        ]
        try:
            result = chat(
                messages,
                llm_cfg,
                max_tokens=CAPTURE_MAX_TOKENS,
                temperature=0,
                # Streamed with the chunks dropped, so a reasoning model that
                # thinks for minutes is not timed out waiting for a header.
                on_delta=lambda *_args, **_kwargs: None,
            )
        except BaseException as error:
            charge_call(sink, error)
            raise
        charge_call(sink, result)
        return str(result.get("content") or "")


__all__ = [
    "ACTIONS",
    "ADD",
    "CATEGORIES",
    "CORROBORATING_SESSIONS",
    "FINDINGS_KEYS",
    "MAX_FINDINGS_CHARS",
    "DURABLE",
    "FACT",
    "LIFETIMES",
    "MAX_ASKING_CHARS",
    "MAX_EXISTING",
    "MAX_ITEMS",
    "MAX_ITEM_CHARS",
    "MAX_LINE_CHARS",
    "MAX_SESSIONS_READ",
    "MERGE",
    "MIN_MESSAGE_CHARS",
    "SIMILARITY_THRESHOLD",
    "SKIP",
    "MemoryAutoCapture",
    "PERSON",
    "PERSON_CATEGORIES",
    "PREFERENCE",
    "PROJECT",
    "PROJECT_SCOPE",
    "TASK",
    "USER",
    "acceptable",
    "closest",
    "contradicts",
    "corrects",
    "extractor_input",
    "only_asks",
    "parse_candidates",
    "probe_only",
    "refusal",
    "restates",
    "similarity",
    "turn_findings",
    "turned_down",
]
