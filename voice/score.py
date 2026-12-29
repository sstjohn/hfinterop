# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Score a transcript against the script: word errors, and errors in each callsign, report, name and place.

Both sides are folded the same way first. Numbers become single digits, so
"59", "5-9", "fifty-nine" and "five nine" agree. A word holding both letters
and a digit is a callsign written compactly, and becomes phonetics, so "Q3FBX"
agrees with "Quebec three Foxtrot Bravo X-ray"; so does one written in pieces,
"Q3 FBX" or "Q-3-F-B-X". The recognizer's spellings of
phonetic words ("Gulf", "Alpha", "Juliet") fold to the phonetic alphabet's,
and contractions are spelled out.
"""
import re

from voice.script import PHONETIC, Field

UNITS = {w: i for i, w in enumerate(('zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine',
                                     'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen',
                                     'seventeen', 'eighteen', 'nineteen'))}
TENS = {w: 10*i for i, w in enumerate(('twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety'), 2)}
SPELLING = {'alpha': 'alfa', 'gulf': 'golf', 'juliet': 'juliett', 'whisky': 'whiskey', 'metres': 'meters', 'metre': 'meter'}
CONTRACTIONS = ((r"\b(it|that|there|here|what)'s\b", r'\1 is'), (r"n't\b", ' not'), (r"'re\b", ' are'), (r"'m\b", ' am'),
                (r"'ll\b", ' will'), (r"'ve\b", ' have'), (r"'d\b", ' would'))


def words(text):
    text = re.sub(r'\bx[\s-]+ray\b', 'xray', text.lower().replace('\u2019', "'"))
    for pattern, full in CONTRACTIONS:
        text = re.sub(pattern, full, text)
    return [SPELLING.get(w, w) for w in re.findall(r"[a-z0-9']+", text.replace('-', ' ').replace("'", ''))]


CALLSIGN = re.compile('[a-z]{1,2}[0-9][a-z]{1,3}')
# Short words a split callsign must not swallow: "Q6 is" is not Q6IS.
WORDS = frozenset('a i am an and are as at be by do for go he his if in is it me my no of on or our so the to up us we you'.split())


def piece(word, previous):
    """Whether word can continue a callsign written in pieces after previous."""
    if word in WORDS:
        return False
    return len(word) == 1 or bool(re.search('[0-9]', word)) or (len(word) <= 3 and word.isalpha() and previous[-1:].isdigit())


def joined(words):
    """Callsigns written in pieces ("Q6 YG", "Q-6-Y-G") joined into one word; other words as they are."""
    out, i = [], 0
    while i < len(words):
        end, j, run = i+1, i, ''
        while j < len(words) and piece(words[j], run):
            run += words[j]
            j += 1
            if j-i > 1 and CALLSIGN.fullmatch(run):
                end = j
        out.append(''.join(words[i:end]))
        i = end
    return out


def normalize(text):
    out = []
    pending = None

    def flush():
        nonlocal pending
        if pending is not None:
            out.extend(str(pending))
            pending = None

    for w in joined(words(text)):
        if w in TENS:
            flush()
            pending = TENS[w]
        elif w in UNITS:
            if pending is not None and pending % 10 == 0 and pending >= 20 and UNITS[w] < 10:
                pending += UNITS[w]
                flush()
            else:
                flush()
                pending = UNITS[w]
        elif w.isdigit():
            flush()
            out.extend(w)
        elif re.search('[a-z]', w) and re.search('[0-9]', w):
            flush()
            out.extend(c if c.isdigit() else PHONETIC[c.upper()] for c in w)
        else:
            flush()
            out.append(w)
    flush()
    return out


def reference(sentences):
    """Normalized tokens of the sentences, and the token span of each field."""
    tokens, spans = [], []
    for sentence in sentences:
        for part in sentence['parts']:
            piece = normalize(part.spoken() if isinstance(part, Field) else part)
            if isinstance(part, Field):
                spans.append((part.kind, part.value, len(tokens), len(tokens)+len(piece)))
            tokens.extend(piece)
    return tokens, spans


def align(ref, hyp):
    """Levenshtein alignment: per reference token whether it matched, and the insertions before each."""
    n, m = len(ref), len(hyp)
    cost = [[0]*(m+1) for _ in range(n+1)]
    for i in range(n+1):
        cost[i][0] = i
    for j in range(m+1):
        cost[0][j] = j
    for i in range(1, n+1):
        for j in range(1, m+1):
            cost[i][j] = min(cost[i-1][j-1]+(ref[i-1] != hyp[j-1]), cost[i-1][j]+1, cost[i][j-1]+1)
    matched, inserted = [False]*n, [0]*(n+1)
    counts = dict(substitutions=0, deletions=0, insertions=0)
    i, j = n, m
    while i or j:
        if i and j and cost[i][j] == cost[i-1][j-1]+(ref[i-1] != hyp[j-1]):
            matched[i-1] = ref[i-1] == hyp[j-1]
            counts['substitutions'] += not matched[i-1]
            i, j = i-1, j-1
        elif i and cost[i][j] == cost[i-1][j]+1:
            counts['deletions'] += 1
            i -= 1
        else:
            counts['insertions'] += 1
            inserted[i] += 1
            j -= 1
    return matched, inserted, counts


def score(sentences, transcript):
    ref, spans = reference(sentences)
    hyp = normalize(transcript)
    matched, inserted, counts = align(ref, hyp)
    errors = sum(counts.values())
    fields = {}
    for kind, value, lo, hi in spans:
        right = all(matched[lo:hi]) and not any(inserted[lo+1:hi])
        entry = fields.setdefault(kind, dict(count=0, errors=0, missed=[]))
        entry['count'] += 1
        if not right:
            entry['errors'] += 1
            entry['missed'].append(value)
    return dict(reference_words=len(ref), hypothesis_words=len(hyp), errors=errors,
                wer=errors/len(ref) if ref else None, **counts, fields=fields)
