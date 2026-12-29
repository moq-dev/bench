"""Deterministic spoken-form normalization for English voice transcripts."""

import re
import unicodedata
from typing import NamedTuple

from . import registry

TEXT_NORMALIZER_VERSION = 2 if registry.SELECTED.number >= 4 else 1
SUPPORTED_TEXT_NORMALIZER_VERSIONS = (1, 2)

_MONTHS = {name: index for index, name in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)}
_MONTH_ABBREVIATIONS = dict(zip(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"),
                               ("january", "february", "march", "april", "may", "june", "july", "august", "september", "september", "october", "november", "december")))
_PERIOD_ABBREVIATIONS = set(_MONTH_ABBREVIATIONS) - {"may"}
_UNITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_TEENS = ("ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_ORDINALS = {0: "zeroth", 1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth", 11: "eleventh", 12: "twelfth", 13: "thirteenth", 14: "fourteenth", 15: "fifteenth", 16: "sixteenth", 17: "seventeenth", 18: "eighteenth", 19: "nineteenth", 20: "twentieth", 30: "thirtieth", 40: "fortieth", 50: "fiftieth", 60: "sixtieth", 70: "seventieth", 80: "eightieth", 90: "ninetieth"}
_TOKEN = re.compile(r"[$£€¥]?\d+(?:,\d{3})*(?:st|nd|rd|th)?|[a-z]+(?:'[a-z]+)?|[,;:!?]|\.", re.I)
_TITLES = {"mr": "mister", "mrs": "missus", "prof": "professor", "jr": "junior", "sr": "senior"}


class _Token(NamedTuple):
    owner: int
    text: str
    boundary: bool = False


def _under_thousand(number):
    if number < 10:
        return [_UNITS[number]]
    if number < 20:
        return [_TEENS[number - 10]]
    if number < 100:
        return [_TENS[number // 10]] + ([] if number % 10 == 0 else [_UNITS[number % 10]])
    return [_UNITS[number // 100], "hundred"] + ([] if number % 100 == 0 else _under_thousand(number % 100))


def _cardinal(number):
    if number < 1000:
        return _under_thousand(number)
    for scale, name in ((1_000_000_000, "billion"), (1_000_000, "million"), (1000, "thousand")):
        if number >= scale:
            return _cardinal(number // scale) + [name] + ([] if number % scale == 0 else _cardinal(number % scale))
    raise ValueError("unsupported number")


def _ordinal(number):
    if number in _ORDINALS:
        return [_ORDINALS[number]]
    if number < 100:
        return [_TENS[number // 10]] + [_ORDINALS[number % 10]]
    if number < 1000:
        return _under_thousand(number // 100) + (["hundredth"] if number % 100 == 0 else ["hundred"] + _ordinal(number % 100))
    for scale, name in ((1_000_000, "million"), (1000, "thousand")):
        if number >= scale:
            return _cardinal(number // scale) + [name + ("th" if number % scale == 0 else "")] + ([] if number % scale == 0 else _ordinal(number % scale))
    raise ValueError("unsupported ordinal")


def _year(number):
    if not 1100 <= number <= 2099 or 2000 <= number < 2010:
        return _cardinal(number)
    high, low = divmod(number, 100)
    if not low:
        return _cardinal(high) + ["hundred"]
    return _cardinal(high) + (["oh", _UNITS[low]] if low < 10 else _cardinal(low))


def _tokens(words):
    tokens = []
    for owner, word in enumerate(words):
        text = unicodedata.normalize("NFKC", str(word)).replace("’", "'").replace("‘", "'").replace("ʼ", "'")
        for part in _TOKEN.findall(text):
            if part in ",;:!?.":
                previous = tokens[-1].text.casefold() if tokens else ""
                protected = previous in {"st", "dr", *_TITLES}
                protected |= TEXT_NORMALIZER_VERSION >= 2 and previous in _PERIOD_ABBREVIATIONS
                if tokens and not (part == "." and protected):
                    tokens[-1] = tokens[-1]._replace(boundary=True)
            else:
                tokens.append(_Token(owner, part))
    return tokens


def normalize_aligned(words):
    """Return spoken tokens grouped by source word, retaining context across words."""
    groups = [[] for _ in words]
    tokens = _tokens(words)
    lowercase = not any(token.text[:1].isupper() for token in tokens)
    for i, token in enumerate(tokens):
        previous = tokens[i - 1].text if i and not tokens[i - 1].boundary else ""
        following = tokens[i + 1].text if i + 1 < len(tokens) and not token.boundary else ""
        word = token.text.casefold()
        group = groups[token.owner]
        day = following.casefold().rstrip("stndrh") if following else ""
        if TEXT_NORMALIZER_VERSION >= 2 and word in _MONTH_ABBREVIATIONS and day.isdigit() and 1 <= int(day) <= 31:
            group.append(_MONTH_ABBREVIATIONS[word])
            continue
        if word in ("st", "dr"):
            # Lowercase ASR output lacks the proper-name cue of written transcripts.
            name = following[:1].isupper() or (lowercase and following[:1].isalpha()
                    and following not in {"and", "at", "in", "is", "near", "of", "on", "the", "today"})
            if word == "st":
                group.append("saint" if name and following.casefold() != "st" else "street")
            else:
                group.append("drive" if previous[:1].isupper() and not name else "doctor")
        elif word[0].isalpha():
            group.append(_TITLES.get(word, word))
        else:
            digits = word.lstrip("$£€¥").replace(",", "")
            if not digits.isdigit():
                group.extend(_ordinal(int(digits[:-2])))
                continue
            number = int(digits)
            if word == digits and (previous.casefold() in _MONTHS or TEXT_NORMALIZER_VERSION >= 2 and previous.casefold() in _MONTH_ABBREVIATIONS) and 1 <= number <= 31:
                group.extend(_ordinal(number))
            elif word == digits and len(digits) == 4:
                group.extend(_year(number))
            else:
                group.extend(_cardinal(number))
    return groups


def normalize(text):
    """Normalize text to deterministic spoken-form tokens."""
    return [word for group in normalize_aligned(str(text).split()) for word in group]


def word_errors(said: list[str], heard: list[str]) -> list[dict]:
    """Align two transcripts and list where they differ, in order."""
    rows = [list(range(len(heard) + 1))]
    for i, word in enumerate(said, 1):
        row = [i]
        for j, other in enumerate(heard, 1):
            row.append(min(row[-1] + 1, rows[-1][j] + 1, rows[-1][j - 1] + (word != other)))
        rows.append(row)
    found, i, j = [], len(said), len(heard)
    while i or j:
        if i and j and rows[i][j] == rows[i - 1][j - 1] + (said[i - 1] != heard[j - 1]):
            i, j = i - 1, j - 1
            if said[i] != heard[j]:
                found.append(dict(word=i, heard=heard[j]))
        elif i and rows[i][j] == rows[i - 1][j] + 1:
            i -= 1
            found.append(dict(word=i, heard=None))
        else:
            # Heard before word i, which is nothing the caller said.
            j -= 1
            found.append(dict(before=i, heard=heard[j]))
    return found[::-1]
