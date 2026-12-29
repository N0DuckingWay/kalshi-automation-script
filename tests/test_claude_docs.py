"""
File: test_claude_docs.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Keeps the root CLAUDE.md short, its index of docs/claude/ complete, and
    every documentation page easy to read. Claude Code sends CLAUDE.md with every request, and when the file
    changes on disk during a session it sends the whole new file again
    beside the old copy (anthropics/claude-code#98553). At 1.28 MB that
    overflowed long sessions, so its detail moved to docs/claude/, which
    Claude reads only when a task needs it. These tests fail when the root
    grows past its caps, when a docs/claude/ file is missing from the root's
    index (or the index names one that does not exist), or when a notes
    file would be loaded with every request after all. They also fail when
    README.md, CLAUDE.md or a page under docs/ has no sections, a paragraph
    too long to read, or a link that points at nothing.

Dependencies:
    tests/claude_docs.py, for where the notes live. Reads files only.

Notes:
    The checks read claude_docs.ROOT_NOTES, claude_docs.NOTES_DIR and
    claude_docs.REPO_ROOT when called, so a test can point them at a copy.
    Its name ends in _docs.py because it reads Markdown files: CI
    (.github/workflows/ci.yml) runs every tests/test_*_docs.py file on each
    pull request that edits one.
"""

import pathlib
import re

from . import claude_docs

# The largest the root CLAUDE.md may be. Detail belongs in docs/claude/ (see
# its Documentation Standards).
ROOT_CLAUDE_MD_MAX_BYTES = 40_000

# The root CLAUDE.md must have fewer lines than this. Anthropic advises under
# 200: a longer one uses more of each request and is followed less closely.
ROOT_CLAUDE_MD_MAX_LINES = 200

# The longest line a page may have outside a code block. A paragraph is one
# line, so a longer one is a wall of text: split it into bullets.
DOC_LINE_MAX_CHARS = 1_500

# The root's section that lists every docs/claude/ file
INDEX_HEADING = "## Where the Detail Is"


def _index_paths(root_text: str) -> list[str]:
    """
    The docs/claude/ files the root's index table names, in its order.

    Args:
        root_text (str): the root CLAUDE.md's text.

    Returns:
        list[str]: each row's first cell, a path relative to docs/claude/.
    """
    assert INDEX_HEADING in root_text, f"CLAUDE.md has no {INDEX_HEADING!r} section"
    section = root_text.split(INDEX_HEADING, 1)[1].split("\n## ", 1)[0]
    return re.findall(r"^\| `([^`]+\.md)` \|", section, re.MULTILINE)


def _imports(root_text: str) -> list[str]:
    """
    The `@path` imports in a CLAUDE.md, outside code blocks and code spans.

    Claude Code loads an imported file with CLAUDE.md, at the same cost, and
    reads no import inside code (so "`@dataclass`" is not one).

    Args:
        root_text (str): the text to search.

    Returns:
        list[str]: each import as written, such as "@docs/claude/x.md".
    """
    text = re.sub(r"```.*?```", "", root_text, flags=re.DOTALL)
    text = re.sub(r"`[^`\n]*`", "", text)
    return re.findall(r"(?<![\w@])@[\w~.-]*[/.][\w~./-]*", text)


def _doc_pages() -> list[pathlib.Path]:
    """
    The pages people and Claude read: README.md, CLAUDE.md and docs/.

    Returns:
        list[pathlib.Path]: the two root files, then each Markdown file under
        docs/ sorted by path.
    """
    repo = claude_docs.REPO_ROOT
    return [repo / "README.md", claude_docs.ROOT_NOTES, *sorted((repo / "docs").rglob("*.md"))]


def _prose_lines(text: str) -> list[tuple[int, str]]:
    """
    A page's lines outside its fenced code blocks.

    Args:
        text (str): the page's text.

    Returns:
        list[tuple[int, str]]: each line's number, counted from 1, and its text.
    """
    lines, in_code = [], False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif not in_code:
            lines.append((number, line))
    return lines


def _headings(text: str) -> list[tuple[int, int, str]]:
    """
    A page's headings, outside code blocks.

    Args:
        text (str): the page's text.

    Returns:
        list[tuple[int, int, str]]: each heading's line number, its level (1
        for "#") and its words.
    """
    found = ((number, re.match(r"(#{1,6}) +(.+?) *$", line))
             for number, line in _prose_lines(text))
    return [(number, len(match[1]), match[2]) for number, match in found if match]


def _anchors(text: str) -> set[str]:
    """
    The #anchors a page's headings get on GitHub.

    GitHub takes the heading's words in lower case, drops punctuation other
    than hyphens and underscores, and turns each space into a hyphen; a
    repeated heading gets -1, -2 and so on.

    Args:
        text (str): the page's text.

    Returns:
        set[str]: the anchors, without the "#".
    """
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    for _, _, words in _headings(text):
        words = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", words)
        slug = re.sub(r"[^\w\- ]", "", words.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(f"{slug}-{count}" if count else slug)
    return anchors


class TestRootClaudeMd:
    """The root CLAUDE.md is short, indexes every notes file, and is the only
    notes file sent with every request."""

    def test_the_root_claude_md_stays_small(self):
        size = len(claude_docs.ROOT_NOTES.read_bytes())
        assert size <= ROOT_CLAUDE_MD_MAX_BYTES, (
            f"CLAUDE.md is {size:,} bytes, over its {ROOT_CLAUDE_MD_MAX_BYTES:,}-byte cap. "
            "Claude Code sends it with every request and again whole each time it changes, "
            "so move detail into the docs/claude/ file for its area (its Documentation "
            "Standards say how) rather than raising the cap")

    def test_the_root_claude_md_stays_under_200_lines(self):
        lines = len(claude_docs.ROOT_NOTES.read_text(encoding="utf-8").splitlines())
        assert lines < ROOT_CLAUDE_MD_MAX_LINES, (
            f"CLAUDE.md has {lines} lines and must stay under {ROOT_CLAUDE_MD_MAX_LINES}; "
            "move detail into the docs/claude/ file for its area")

    def test_the_index_names_every_notes_file(self):
        named = _index_paths(claude_docs.ROOT_NOTES.read_text(encoding="utf-8"))
        assert len(named) == len(set(named)), "the index names a file twice"
        present = sorted(path.relative_to(claude_docs.NOTES_DIR).as_posix()
                         for path in claude_docs.NOTES_DIR.rglob("*.md"))
        assert present, "docs/claude/ holds no notes"
        missing = sorted(set(present) - set(named))
        assert not missing, f"docs/claude/ files the root's index does not name: {missing}"
        gone = sorted(set(named) - set(present))
        assert not gone, f"the root's index names files docs/claude/ does not have: {gone}"

    def test_no_notes_file_is_loaded_with_every_request(self):
        # A file named CLAUDE.md below the root loads whenever Claude reads a file
        # beside it, and an @-import loads with the root: either would put the
        # detail back into every request
        repo = claude_docs.REPO_ROOT
        nested = sorted(str(path.relative_to(repo))
                        for folder in (claude_docs.NOTES_DIR.parent, repo / "kalshi_betting",
                                       repo / "tests")
                        for path in folder.rglob("*") if path.name.lower() == "claude.md")
        assert not nested, f"notes files named CLAUDE.md: {nested}"
        imports = _imports(claude_docs.ROOT_NOTES.read_text(encoding="utf-8"))
        assert not imports, f"CLAUDE.md imports {imports}; name the file in the index instead"

    def test_the_import_search_reads_imports_and_not_code(self):
        # @dataclass in a code span, a commit trailer's address and a fenced
        # example are not imports; a bare @path is
        text = ("Use `@dataclass`. noreply@anthropic.com\n```\n@docs/x.md\n```\n"
                "See @docs/claude/overview.md and @README.md.")
        assert _imports(text) == ["@docs/claude/overview.md", "@README.md."]


class TestDocsStayReadable:
    """Every notes and guide page has sections, short paragraphs and working links."""

    def test_every_page_has_sections(self):
        problems = []
        for page in _doc_pages():
            name = page.relative_to(claude_docs.REPO_ROOT)
            headings = _headings(page.read_text(encoding="utf-8"))
            if not any(level == 2 for _, level, _ in headings):
                problems.append(f"{name} has no '## ' heading")
            problems += [f"{name}:{number} skips a heading level"
                         for (_, before, _), (number, level, _)
                         in zip(headings, headings[1:], strict=False)
                         if level > before + 1]
        assert not problems, "\n".join(problems)

    def test_no_paragraph_is_a_wall_of_text(self):
        long = [f"{page.relative_to(claude_docs.REPO_ROOT)}:{number} has {len(line):,} characters"
                for page in _doc_pages()
                for number, line in _prose_lines(page.read_text(encoding="utf-8"))
                if len(line) > DOC_LINE_MAX_CHARS]
        assert not long, (f"lines over {DOC_LINE_MAX_CHARS:,} characters; split each into "
                          "bullets:\n" + "\n".join(long))

    def test_every_link_points_at_something(self):
        broken = []
        for page in _doc_pages():
            for number, line in _prose_lines(page.read_text(encoding="utf-8")):
                line = re.sub(r"`[^`]*`", "", line)
                for target in re.findall(r"\]\(([^)\s]+)\)", line):
                    if re.match(r"[a-z]+:", target):
                        continue  # a web or mail address: no test reads the network
                    path, _, anchor = target.partition("#")
                    linked = (page.parent / path).resolve() if path else page
                    if not linked.exists() or (
                            anchor and linked.suffix == ".md"
                            and anchor not in _anchors(linked.read_text(encoding="utf-8"))):
                        broken.append(f"{page.relative_to(claude_docs.REPO_ROOT)}:{number} "
                                      f"links to {target}")
        assert not broken, "links that point at nothing:\n" + "\n".join(broken)
