"""Deterministic spoken-form normalization for English voice transcripts."""

import re
import unicodedata

TEXT_NORMALIZER_VERSION = 1

_MONTHS = {name: index for index, name in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)}
_UNITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_TEENS = ("ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_ORDINALS = {0: "zeroth", 1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth", 11: "eleventh", 12: "twelfth", 13: "thirteenth", 14: "fourteenth", 15: "fifteenth", 16: "sixteenth", 17: "seventeenth", 18: "eighteenth", 19: "nineteenth", 20: "twentieth", 30: "thirtieth", 40: "fortieth", 50: "fiftieth", 60: "sixtieth", 70: "seventieth", 80: "eightieth", 90: "ninetieth"}
_ORDINAL_SUFFIX = re.compile(r"^(\d[\d,]*)(?:st|nd|rd|th)$")
_INTEGER = re.compile(r"^\d[\d,]*$")
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")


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
        return _ORDINALS[number].rstrip(",").split()
    if number < 100:
        return [_TENS[number // 10]] + _ORDINALS[number % 10].split()
    if number < 1000:
        prefix = _under_thousand(number // 100) + ["hundred"]
        return _under_thousand(number // 100) + (["hundredth"] if number % 100 == 0 else ["hundred"] + _ordinal(number % 100))
    for scale, name in ((1_000_000, "million"), (1000, "thousand")):
        if number >= scale:
            return _cardinal(number // scale) + [name + ("th" if number % scale == 0 else "")] + ([] if number % scale == 0 else _ordinal(number % scale))
    raise ValueError("unsupported ordinal")


def _year(number):
    if number < 1100 or number > 2099:
        return _cardinal(number)
    if number >= 2000:
        if number < 2010:
            return ["two", "thousand"] + ([] if number == 2000 else _cardinal(number % 100))
        if number < 2020:
            return ["twenty"] + _cardinal(number % 100)
        high, low = divmod(number, 100)
        return ["twenty", _TENS[low // 10]] + ([] if low == 0 else _under_thousand(low % 10))
    high, low = divmod(number, 100)
    return _cardinal(high) + (["hundred"] if low == 0 else (["oh", _UNITS[low]] if low < 10 else _cardinal(low)))


def _clean(text):
    text = unicodedata.normalize("NFKC", str(text)).casefold()
    return (text.replace("’", "'").replace("‘", "'").replace("ʼ", "'")
            .replace("–", "-").replace("—", "-").replace("‑", "-"))


def _raw_tokens(text):
    return re.findall(r"\d+(?:[\d,]*\d)?(?:st|nd|rd|th)?|[a-z]+(?:'[a-z]+)?", _clean(text))


def _expand(tokens):
    output = []
    street_words = {"street", "road", "avenue", "boulevard", "lane", "drive", "highway", "court", "place"}
    for index, token in enumerate(tokens):
        if token in ("mr", "mr."):
            output.append(["mister"])
        elif token in ("mrs", "mrs."):
            output.append(["missus"])
        elif token in ("dr", "dr."):
            output.append(["doctor"])
        elif token in ("prof", "prof."):
            output.append(["professor"])
        elif token in ("jr", "jr."):
            output.append(["junior"])
        elif token in ("sr", "sr."):
            output.append(["senior"])
        elif token == "st":
            previous = tokens[index - 1] if index else ""
            following = tokens[index + 1] if index + 1 < len(tokens) else ""
            output.append(["street"] if previous in street_words or following in ("st", "near", "on", "at", "the", "and", "of", "in", "") else ["saint"])
        elif token in _MONTHS and index + 1 < len(tokens):
            output.append([token])
        elif (match := _ORDINAL_SUFFIX.match(token)):
            output.append(_ordinal(int(match.group(1))))
        elif _INTEGER.match(token):
            number = int(token.replace(",", ""))
            previous = tokens[index - 1] if index else ""
            is_grouped = "," in token
            if not is_grouped and previous in _MONTHS and 1 <= number <= 31:
                output.append(_ordinal(number))
            elif not is_grouped and 1100 <= number <= 2099 and len(token) == 4:
                output.append(_year(number))
            else:
                output.append(_cardinal(number))
        else:
            output.append(re.findall(r"[a-z]+(?:'[a-z]+)?", token))
    return output


def normalize_words(text):
    """Return normalized spoken tokens for text."""
    tokens = _raw_tokens(text)
    expanded = _expand(tokens)
    return [word for group in expanded for word in group]


def normalize_word_groups(text):
    """Return one normalized token group for every raw lexical word."""
    tokens = _raw_tokens(text)
    return _expand(tokens)


def normalize_aligned(words):
    """Normalize raw words while preserving one expanded group per input word."""
    raw = []
    owners = []
    for owner, word in enumerate(words):
        for token in _raw_tokens(word):
            raw.append(token)
            owners.append(owner)
    groups = [[] for _ in words]
    for owner, expanded in zip(owners, _expand(raw)):
        groups[owner].extend(expanded)
    return groups


def normalize(text):
    """Normalize text to deterministic spoken-form tokens."""
    return normalize_words(text)
