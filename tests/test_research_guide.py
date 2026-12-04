"""Checks of the researcher guide (docs/RESEARCH_GUIDE.md) that can be made without the data or the live page.

    .venv/bin/python -m unittest tests.test_research_guide -v

- Every page word the guide quotes, written as bold double-quoted text (**"Open in SQL mode"**), occurs verbatim in the
  page's files (infra/site/index.html or infra/site/js/*.js). A label the page composes from pieces ("Open " + "Q4") is
  not written that way.
- Every question the guide names (Q1 to Q10, Q7a, Q7b, Q7c, or a file id such as q03_opportunities) is in the library.
- Every relative link, and every #anchor within the guide, leads somewhere.
- The repository is public: no account number, site or bucket address, bucket-style name or email.
- Its length stays within the design's 400 to 700 lines (design §7.8).

The guide's numbers are checked by rerunning its examples (the plan's Task 4), not here.
"""
import glob
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = os.path.join(ROOT, "docs", "RESEARCH_GUIDE.md")
QUERIES = os.path.join(ROOT, "research", "queries")
SITE = os.path.join(ROOT, "infra", "site")

PAGE_WORD = re.compile(r'\*\*"([^"]+)"\*\*')
QUESTION = re.compile(r"\bQ(\d+)([a-z]?)\b")
QUERY_ID = re.compile(r"\bq\d\d[a-z]?_[a-z0-9_]*[a-z0-9]")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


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


class ResearchGuideTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read(GUIDE) if os.path.exists(GUIDE) else None

    def setUp(self):
        self.assertIsNotNone(self.text, f"{GUIDE} does not exist")

    def test_quoted_page_words_exist(self):
        site = [read(os.path.join(SITE, "index.html"))]
        site += [read(path) for path in sorted(glob.glob(os.path.join(SITE, "js", "*.js")))]
        words = PAGE_WORD.findall(self.text)
        self.assertTrue(words, 'the guide quotes no page word as **"..."**')
        missing = sorted({w for w in words if not any(w in source for source in site)})
        self.assertEqual(missing, [], "page words quoted in the guide that are not in infra/site/index.html or js/*.js")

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
        own = anchors(self.text)
        broken = []
        for line in outside_code_blocks(self.text):
            for target in LINK.findall(line):
                if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):       # http:, https:, mailto: ...
                    continue
                path, _, anchor = target.partition("#")
                if path == "":
                    if anchor not in own:
                        broken.append(target)
                    continue
                resolved = os.path.normpath(os.path.join(os.path.dirname(GUIDE), path))
                if not os.path.exists(resolved):
                    broken.append(target)
                elif anchor and resolved.endswith(".md") and anchor not in anchors(read(resolved)):
                    broken.append(target)
        self.assertEqual(broken, [], "relative links in the guide that lead nowhere")

    def test_no_secrets(self):
        patterns = {
            "a 12-digit number (an account id)": r"(?<!\d)\d{12}(?!\d)",
            "a CloudFront address": r"cloudfront\.net",
            "an AWS address": r"amazonaws\.com",
            "an email address": r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
            "a bucket-style name": r"prediction-market-arb-",
        }
        found = {what: re.findall(p, self.text, re.I) for what, p in patterns.items()}
        self.assertEqual({what: hits for what, hits in found.items() if hits}, {})

    def test_length(self):
        lines = len(self.text.splitlines())
        self.assertGreaterEqual(lines, 400)
        self.assertLessEqual(lines, 700)


if __name__ == "__main__":
    unittest.main()
