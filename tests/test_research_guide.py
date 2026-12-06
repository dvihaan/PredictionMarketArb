"""Checks of the researcher guide (docs/RESEARCH_GUIDE.md) that can be made without the data or the live page.

    .venv/bin/python -m unittest tests.test_research_guide -v

- Every page word the guide quotes, written as bold double-quoted text (**"Open in SQL mode"**), is text the page
  shows: it occurs in a string literal of infra/site/js/*.js ('…', "…" or a piece of `…${…}…`) or in the text or an
  attribute value of infra/site/index.html, never only in a comment, in CSS or inside a longer word. A phrase of
  several words may be part of a literal, with word boundaries at its ends. A single word must be a whole literal, so
  "To" is not found in "Too many" or in "From is after To", and "Run" not in "Run again"; the one exception is a word
  the page composes ("Caveats (" + count), listed in COMPOSED. A label the page composes from pieces ("Open " + "Q4")
  is not written that way. The renames test renames words on a copy of the page, so a label that changed is caught.
- Every *italic* name in the guide is a filter label of a query (`-- param name: kind | Label | default: …`).
- Every question the guide names (Q1 to Q10, Q7a, Q7b, Q7c, or a file id such as q03_opportunities) is in the library.
- Every relative link, and every #anchor within the guide, leads somewhere; the same for the handoff notes
  (docs/HANDOFF_NOTES.md).
- The repository is public: no account number, site or bucket address, bucket-style or database name, key id, access
  key, private key or email in the guide, the README or the handoff notes (README's first@example.com and
  second@example.com and an s3://<placeholder> are fine).
- Its length stays within 400 to 760 lines (design §7.8 and §8.6).

The guide's numbers are checked by rerunning its examples (the plan's Task 4), not here.
"""
import glob
import html.parser
import os
import re
import shutil
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = os.path.join(ROOT, "docs", "RESEARCH_GUIDE.md")
README = os.path.join(ROOT, "README.md")
HANDOFF = os.path.join(ROOT, "docs", "HANDOFF_NOTES.md")
QUERIES = os.path.join(ROOT, "research", "queries")
SITE = os.path.join(ROOT, "infra", "site")

PAGE_WORD = re.compile(r'\*\*"([^"]+)"\*\*')
ITALIC = re.compile(r"(?<![*\w])\*(?![\s*])([^*]+?)(?<![\s*])\*(?![*\w])")
PARAM = re.compile(r"^-- param \w+: [^|\n]*\|\s*([^|\n]+?)\s*\|", re.M)
QUESTION = re.compile(r"\bQ(\d+)([a-z]?)\b")
QUERY_ID = re.compile(r"\bq\d\d[a-z]?_[a-z0-9_]*[a-z0-9]")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")

# Single words the page builds from pieces, so that only the first word is a literal: a word here may be quoted as the first
# word of a longer literal. The value says where the page composes it. Every other single word must be a whole literal.
COMPOSED = {
    "Caveats": '"Caveats (" + count: the card, the details panel and the side panel (js/details.js, js/guided.js)',
}

# An address that is not one of README's two placeholders (the lookbehind stops a match from starting inside one).
EMAIL = (r"(?<![\w.+-])(?!(?:first|second)@example\.com(?![\w-]|\.[\w-]))[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

SECRETS = {
    "a 12-digit number (an account id)": r"(?<!\d)\d{12}(?!\d)",
    "a CloudFront address": r"cloudfront\.net",
    "an AWS address": r"amazonaws\.com",
    "an email address other than the README's placeholders (first@example.com, second@example.com)": EMAIL,
    "a bucket-style name": r"prediction-market-arb-",
    "an S3 address that is not a placeholder (s3://<bucket>, s3://$X, s3://{x})": r"s3://(?![<${])",
    "the Glue database name": r"prediction_market_arb",
    "a UUID (such as a Kalshi key id)": r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    "an AWS access key id": r"AKIA[0-9A-Z]{16}",
    "a PEM private key": r"-----BEGIN",
}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def outside_code_blocks(text):
    """The lines of `text` that are not inside a fenced code block."""
    lines, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            lines.append(line)
    return lines


def slug(heading):
    """GitHub's anchor for a heading: lower case, markup and punctuation dropped (letters, digits, spaces, hyphens and
    underscores stay), each space a hyphen."""
    text = re.sub(r"`([^`]*)`", r"\1", heading)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.replace("*", "").lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(text):
    """Every anchor of a Markdown file's headings, a repeated heading numbered -1, -2, ... as GitHub does."""
    seen, out = {}, set()
    for line in outside_code_blocks(text):
        m = HEADING.match(line)
        if not m:
            continue
        base = slug(m.group(2))
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.add(base if n == 0 else f"{base}-{n}")
    return out


# ---- the text the page shows ---------------------------------------------------------------------------------------

# A / starts a regular expression (not a division) after these tokens: a regex may hold quotes, which must not be
# taken for strings.
REGEX_AFTER_PUNCT = set("(,=:[!&|?{};+-*%<>~^")
REGEX_AFTER_WORD = {"return", "typeof", "case", "in", "of", "new", "delete", "void", "throw", "else", "do", "instanceof",
                    "yield", "await"}


def _quoted(src, i):
    """The text of the '…' or "…" literal starting at i, and the index after it."""
    quote, j, buf = src[i], i + 1, []
    while j < len(src):
        c = src[j]
        if c == "\\":
            buf.append(src[j:j + 2])
            j += 2
            continue
        if c == quote:
            return "".join(buf), j + 1
        if c == "\n":
            raise ValueError(f"a line break inside a string literal at offset {i}")
        buf.append(c)
        j += 1
    raise ValueError(f"an unterminated string literal at offset {i}")


def _regex(src, i):
    """The index after the regular expression literal (and its flags) starting at i."""
    j, in_class = i + 1, False
    while j < len(src):
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == "\n":
            raise ValueError(f"a line break inside a regex literal at offset {i}")
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "/":
            j += 1
            while j < len(src) and src[j].isalpha():
                j += 1
            return j
        j += 1
    raise ValueError(f"an unterminated regex literal at offset {i}")


class Part(str):
    """A text piece of a template literal that has `${…}` in it: part of a longer string, not a whole literal."""


def _template(src, i, pieces):
    """Adds the text pieces of the `…${…}…` literal starting at i (its expressions scanned as code) to `pieces`, each as
    (start, end, text), a `Part` when the literal has an expression; returns the index after it."""
    j, buf, start, own = i + 1, [], i + 1, []
    while j < len(src):
        c = src[j]
        if c == "\\":
            buf.append(src[j:j + 2])
            j += 2
            continue
        if c == "`":
            own.append(len(pieces))
            pieces.append((start, j, "".join(buf)))
            if len(own) > 1:
                for k in own:
                    pieces[k] = (*pieces[k][:2], Part(pieces[k][2]))
            return j + 1
        if src.startswith("${", j):
            own.append(len(pieces))
            pieces.append((start, j, "".join(buf)))
            buf = []
            j = _code(src, j + 2, pieces, in_expression=True)
            start = j
            continue
        buf.append(c)
        j += 1
    raise ValueError(f"an unterminated template literal at offset {i}")


def _code(src, i, pieces, in_expression=False):
    """Scans JavaScript code from i, adding every string literal's text to `pieces` (as (start, end, text): where the text
    lies in `src`, the quotes left out) and skipping comments and regex literals. Inside a template expression it returns
    the index after the } that closes it, else the end."""
    depth, last = 0, ""
    while i < len(src):
        c = src[i]
        if c.isspace():
            i += 1
        elif src.startswith("//", i):
            end = src.find("\n", i)
            i = len(src) if end < 0 else end
        elif src.startswith("/*", i):
            end = src.find("*/", i + 2)
            if end < 0:
                raise ValueError(f"an unterminated comment at offset {i}")
            i = end + 2
        elif c in "'\"":
            text, end = _quoted(src, i)
            pieces.append((i + 1, end - 1, text))
            i = end
            last = "literal"
        elif c == "`":
            i = _template(src, i, pieces)
            last = "literal"
        elif c == "/" and (last == "" or last in REGEX_AFTER_PUNCT or last in REGEX_AFTER_WORD):
            i = _regex(src, i)
            last = "literal"
        elif c.isalnum() or c in "_$":
            j = i
            while j < len(src) and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            last = src[i:j]
            i = j
        else:
            if c == "{":
                depth += 1
            elif c == "}":
                if in_expression and depth == 0:
                    return i + 1
                depth -= 1
            last = c
            i += 1
    if in_expression:
        raise ValueError("an unterminated template expression")
    return i


def _literal_spans(src):
    """(start, end, text) of every string literal of JavaScript `src` in order (a template literal as its pieces):
    src[start:end] is the text between the quotes."""
    pieces = []
    _code(src, 0, pieces)
    return sorted(pieces)


def js_literals(src):
    """The text of every string literal of JavaScript `src` (a template literal as its pieces), comments left out."""
    return [text for _, _, text in _literal_spans(src)]


def rename_literal(source, old, new):
    """JavaScript `source` with every string literal whose whole value is `old` (found as js_literals finds them: '…',
    "…" and a `…` without an expression) rewritten to `new`. Nothing else changes: not a comment, a longer literal that
    holds `old`, or a piece of a template literal with an expression."""
    out, last = [], 0
    for start, end, text in _literal_spans(source):
        if text == old and not isinstance(text, Part):
            out += [source[last:start], new]
            last = end
    out.append(source[last:])
    return "".join(out)


class _HtmlText(html.parser.HTMLParser):
    """The text and attribute values of an HTML page, without comments, CSS or scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pieces, self.skipping = [], 0

    def handle_starttag(self, tag, attrs):
        self.pieces += [value for _, value in attrs if value]
        if tag in ("style", "script"):
            self.skipping += 1

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping and data.strip():
            self.pieces.append(" ".join(data.split()))


def page_text(site):
    """The pieces of text the page in folder `site` can show: index.html's text and attribute values, and every string
    literal of js/*.js."""
    parser = _HtmlText()
    parser.feed(read(os.path.join(site, "index.html")))
    pieces = list(parser.pieces)
    for path in sorted(glob.glob(os.path.join(site, "js", "*.js"))):
        try:
            pieces += js_literals(read(path))
        except ValueError as e:
            raise ValueError(f"{os.path.basename(path)}: {e}") from e
    return pieces


def shows(pieces, word):
    """Whether `word` is in one of the pieces as the guide uses it: a phrase anywhere in a piece with word boundaries at
    its ends; a single word as a whole literal (not a piece of a template literal with an expression), or, for a word in
    COMPOSED, as the first word of a piece. So "Run" is not found in "Run again" or in "Run (Ctrl+Enter)"."""
    if not re.search(r"\s", word):
        if word in COMPOSED:
            first = re.compile(r"\s*" + re.escape(word) + (r"(?!\w)" if re.match(r"\w", word[-1]) else ""))
            return any(first.match(piece) for piece in pieces)
        return any(piece == word and not isinstance(piece, Part) for piece in pieces)
    lead = r"(?<!\w)" if re.match(r"\w", word[0]) else ""
    tail = r"(?!\w)" if re.match(r"\w", word[-1]) else ""
    phrase = re.compile(lead + re.escape(word) + tail)
    return any(phrase.search(piece) for piece in pieces)


def missing_page_words(guide, site=SITE):
    """The bold-quoted page words of `guide` (its text) that the page in folder `site` does not show."""
    pieces = page_text(site)
    return sorted({word for word in PAGE_WORD.findall(guide) if not shows(pieces, word)})


def italic_names(guide):
    """Every *italic* span of `guide` outside code, white space made single."""
    body = "\n".join(outside_code_blocks(guide))
    body = re.sub(r"`[^`\n]*`", "", body)
    return sorted({" ".join(m.split()) for m in ITALIC.findall(body)})


class ResearchGuideTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read(GUIDE) if os.path.exists(GUIDE) else None

    def setUp(self):
        self.assertIsNotNone(self.text, f"{GUIDE} does not exist")

    def test_quoted_page_words_exist(self):
        self.assertTrue(PAGE_WORD.findall(self.text), 'the guide quotes no page word as **"..."**')
        self.assertEqual(missing_page_words(self.text), [],
                         "page words quoted in the guide that the page does not show (infra/site/index.html, js/*.js)")

    def test_page_word_check_catches_renames(self):
        """A renamed label is caught wherever the page has it as a whole literal, and still where a comment, a longer
        word or another sentence holds the old text: each rename, on a copy of the page, makes its word go missing.
        Each (file, word, new word) renames the word in every js file of the copy, and the named file must have it."""
        renames = [("details.js", "Pin details", "Keep open"),
                   ("guide.js", "Building blocks", "Snippets"),
                   ("sqlmode.js", "To", "Until"),
                   ("guided.js", "Run", "Go"),
                   ("assistant.js", "Ask", "Send"),
                   ("sqlmode.js", "Undo", "Revert")]
        for name, word, new in renames:
            with self.subTest(word=word), tempfile.TemporaryDirectory() as tmp:
                site = os.path.join(tmp, "site")
                shutil.copytree(SITE, site, ignore=shutil.ignore_patterns("test", "vendor"))
                self.assertNotEqual(rename_literal(read(os.path.join(site, "js", name)), word, new),
                                    read(os.path.join(site, "js", name)), f"{name} has no literal {word!r}")
                for path in glob.glob(os.path.join(site, "js", "*.js")):
                    renamed = rename_literal(read(path), word, new)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(renamed)
                self.assertIn(word, missing_page_words(self.text, site))

    def test_rename_literal_changes_whole_literals_only(self):
        """Only a '…', "…" or expression-free `…` literal that is the word: not a comment, a longer literal or a piece of
        a template literal with an expression."""
        source = 'a = "Run"; b = \'Run again\'; // "Run"\nc = `Run ${x}`; d = `${y}Run`; e = "A \\"Run\\" b"; f = `Run`;'
        self.assertEqual(rename_literal(source, "Run", "Go"),
                         'a = "Go"; b = \'Run again\'; // "Run"\nc = `Run ${x}`; d = `${y}Run`; e = "A \\"Run\\" b"; f = `Go`;')

    def test_single_words_are_whole_literals(self):
        """Only a word in COMPOSED is found as the first word of a longer literal; any other single word needs a literal
        of its own, not a piece of a composed one ("Open " + an id, `Open ${id}`); a phrase may be part of one."""
        pieces = js_literals('a("Run again"); b("Run (Ctrl+Enter)"); c("Open " + id); d(`Open ${id}`); e(`Caveats (${n})`);'
                             ' f("Choose fewer days: too many"); g("Go")')
        self.assertEqual(COMPOSED.keys(), {"Caveats"})
        self.assertFalse(shows(pieces, "Run"))
        self.assertFalse(shows(pieces, "Open"))
        self.assertTrue(shows(pieces, "Caveats"))
        self.assertTrue(shows(pieces, "Go"))
        self.assertTrue(shows(pieces, "Choose fewer days"))
        self.assertTrue(shows(pieces, "Run again"))
        self.assertFalse(shows(pieces, "fewer"))

    def test_italic_names_are_filter_labels(self):
        labels = {m for path in glob.glob(os.path.join(QUERIES, "*.sql")) for m in PARAM.findall(read(path))}
        self.assertIn("Rule status", labels)                      # the header format is still the one read here
        self.assertEqual([n for n in italic_names(self.text) if n not in labels], [],
                         "italic names in the guide that are not a filter label in research/queries/")

    def test_query_ids_exist(self):
        files = {os.path.basename(p)[:-4] for p in glob.glob(os.path.join(QUERIES, "*.sql"))}
        missing = set()
        for number, letter in QUESTION.findall(self.text):
            prefix = f"q{int(number):02d}{letter}"
            if not any(f.startswith(prefix) and (letter or f[len(prefix)] in "_abc") for f in files):
                missing.add(f"Q{number}{letter}")
        missing |= {qid for qid in QUERY_ID.findall(self.text) if qid not in files}
        self.assertEqual(sorted(missing), [], "questions named in the guide that are not in research/queries/")

    def test_relative_links_resolve(self):
        for doc in (GUIDE, HANDOFF):
            text = read(doc)
            own = anchors(text)
            broken = []
            for line in outside_code_blocks(text):
                for target in LINK.findall(line):
                    if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):       # http:, https:, mailto: ...
                        continue
                    path, _, anchor = target.partition("#")
                    if path == "":
                        if anchor not in own:
                            broken.append(target)
                        continue
                    resolved = os.path.normpath(os.path.join(os.path.dirname(doc), path))
                    if not os.path.exists(resolved):
                        broken.append(target)
                    elif anchor and resolved.endswith(".md") and anchor not in anchors(read(resolved)):
                        broken.append(target)
            with self.subTest(file=os.path.relpath(doc, ROOT)):
                self.assertEqual(broken, [], "relative links that lead nowhere")

    def test_email_pattern_allows_only_the_placeholders(self):
        self.assertEqual(re.findall(EMAIL, 'ALERT_EMAILS="first@example.com,second@example.com"; see first@example.com.', re.I), [])
        for text in ("someone@example.com", "first@example.com.example.org", "xfirst@example.com", "first@example.org",
                     "a.b+c@mail.example.co.uk"):
            self.assertNotEqual(re.findall(EMAIL, text, re.I), [], text)

    def test_no_secrets(self):
        for path in (GUIDE, README, HANDOFF):
            text = read(path)
            found = {what: re.findall(p, text, re.I) for what, p in SECRETS.items()}
            with self.subTest(file=os.path.relpath(path, ROOT)):
                self.assertEqual({what: hits for what, hits in found.items() if hits}, {})

    def test_length(self):
        """400 to 760 lines: the design's 400 to 700 (§7.8), with 60 more for the pair explorer and daily report (§8.6)."""
        lines = len(self.text.splitlines())
        self.assertGreaterEqual(lines, 400)
        self.assertLessEqual(lines, 760)


if __name__ == "__main__":
    unittest.main()
