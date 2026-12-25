"""Finding the name someone meant when they typed it with a mistake.

Used by a BloxLookup with `did_you_mean = True`. Needs rapidfuzz, which only
these lookups use: `pip install "django-blox[spelling]"`. blox.E014 says so
when it is missing.
"""

import re
import unicodedata

NUMBER = re.compile(r"\d+")
#: Between "12" and "mm", so "12mm" and "12 mm" read the same.
JOIN = re.compile(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)")

#: How close the words must be, out of 100, to be offered at all.
CLOSE_ENOUGH = 70


def normal(text):
    """Lower case, with marks and spacing evened out."""
    # Letters, their accents and vowel signs, and numbers. `\w` would drop the
    # vowel signs of Indian scripts and make different words the same.
    kept = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in str(text).casefold())
    return " ".join(JOIN.sub(" ", kept).split())


def nearest(text, labels, limit=5):
    """Positions in `labels` of the closest ones, best first.

    Word by word, because people mistype one word of a longer name: against
    the whole name "cemnt" is further from "Cement 45 grade" than from "Tent".
    """
    from rapidfuzz import fuzz

    typed = normal(text)
    words = typed.split()
    if not words:
        return []
    joined, scored = typed.replace(" ", ""), []
    for i, label in enumerate(labels):
        name = normal(label)
        if not name:
            continue
        parts = name.split()
        by_word = max(
            sum(max(fuzz.ratio(word, part) for part in parts) for word in words) / len(words),
            fuzz.ratio(joined, name.replace(" ", "")),
        )
        if by_word >= CLOSE_ENOUGH:
            scored.append((-(0.75 * by_word + 0.25 * fuzz.ratio(typed, name)), i))
    return [i for _, i in sorted(scored)[:limit]]


def slips(word):
    """Wrong letters allowed: one in a word, two in a long one, none in a very short one."""
    return 0 if len(word) < 3 else 1 if len(word) < 8 else 2


def alike(a, b):
    """Whether two names could be one name with a typing mistake.

    A different number is a different thing, however close the spelling:
    "Bolt 10mm" and "Bolt 12mm".
    """
    from rapidfuzz.distance import OSA

    a, b = normal(a), normal(b)
    if sorted(NUMBER.findall(a)) != sorted(NUMBER.findall(b)):
        return False
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    left, right = a.split(), b.split()
    if len(left) != len(right):
        return False
    for word in left:
        match = min(right, key=lambda other: OSA.distance(word, other))
        if OSA.distance(word, match) > slips(word):
            return False
        right.remove(match)
    return True


class Names:
    """`alike` against many names at once, for a file of thousands of rows.

    Comparing each row with each name is millions of comparisons. Here each
    different word is compared once, and only names sharing a close word for
    every word are looked at.
    """

    def __init__(self):
        self.names = []    # (label, mark)
        self.joined = {}   # a name without its spaces -> positions in names
        self.at = {}       # word -> positions in names
        self.words = []    # the keys of `at`, in the order they came
        self.close = {}    # word -> (how many of `words` it was compared with, close ones)

    def add(self, label, mark=None):
        words = normal(label).split()
        if not words:
            return
        at = len(self.names)
        self.names.append((label, mark))
        self.joined.setdefault("".join(words), set()).add(at)
        for word in words:
            if word not in self.at:
                self.at[word] = set()
                self.words.append(word)
            self.at[word].add(at)

    def near(self, word):
        from rapidfuzz import process
        from rapidfuzz.distance import OSA

        done, close = self.close.get(word, (0, []))
        if done < len(self.words):
            close = close + [hit[0] for hit in process.extract(
                word, self.words[done:], scorer=OSA.distance, score_cutoff=slips(word), limit=None)]
            self.close[word] = (len(self.words), close)
        return close

    def like(self, text):
        """The (label, mark) of every name that is `alike`, in the order added."""
        words = normal(text).split()
        if not words:
            return []
        found = set(self.joined.get("".join(words), ()))
        found |= set.intersection(*(
            set().union(*(self.at[near] for near in self.near(word))) for word in set(words)))
        return [self.names[at] for at in sorted(found) if alike(text, self.names[at][0])]
