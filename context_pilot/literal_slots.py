"""Conservative literal facts for the supported rolling-window rule slice."""

import re

import verifier

SMALL = dict(
    zip(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
        ],
        range(20),
    )
)
TENS = dict(
    zip(
        ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"],
        range(20, 100, 10),
    )
)
WORD = "|".join([*SMALL, *TENS, "hundred", "thousand", "and"])
NUMBER = rf"(?:[-+]?\d[\d,]*(?:\.\d+)?|(?:{WORD})(?:[ -]+(?:{WORD}))*)"
DURATION = re.compile(
    rf"(?<![\w.,])(?P<number>{NUMBER})[ -]*(?:elapsed[ -]+)?(?P<unit>minutes?|mins?|hours?|hrs?|days?|seconds?|[mhd])\b",
    re.IGNORECASE,
)
CAP = re.compile(
    rf"\b(?:at most|no more than|up to|limited to|maximum of|cap of)\s+(?P<number>{NUMBER})\s+(?:prior\s+)?(?:(?:successfully|successful|completed)\s+)*(?:refund(?:s| attempts?| completions?| requests?)?|attempts?)\b",
    re.IGNORECASE,
)


def cardinal(text):
    text = text.lower().strip()
    if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", text):
        return int(text.replace(",", ""))
    words = text.replace("-", " ").split()
    if len(words) == 1:
        return SMALL.get(words[0], TENS.get(words[0]))
    if (
        len(words) == 2
        and words[0] in TENS
        and words[1] in SMALL
        and 1 <= SMALL[words[1]] <= 9
    ):
        return TENS[words[0]] + SMALL[words[1]]
    return None


def canonical_window(value):
    seconds = verifier.seconds(value)
    return f"{seconds // 3600}h" if seconds % 3600 == 0 else f"{seconds // 60}m"


def key(field, value):
    if field == "window":
        try:
            return canonical_window(value)
        except ValueError:
            return value
    return value


def duration(sentence, family):
    text = sentence.lower()
    matches = list(DURATION.finditer(sentence))
    matches += list(
        re.finditer(
            r"\b(?P<number>an?|per|each|rolling)\s+(?P<unit>hours?|minutes?|days?)\b",
            sentence,
            re.IGNORECASE,
        )
    )
    matches.sort(key=lambda m: m.start())
    if re.search(
        r"\bexcluding (?:the )?cutoff\b|\bfrom now\b|\bwill (?:be )?(?:approve|approved|authorize|authorise)\b",
        text,
    ):
        return {
            "status": "ambiguous",
            "reason": "Future or strict-cutoff semantics require clarification",
        }
    if re.search(
        r"\b(?:business|working|calendar) days?\b|\b(?:today|yesterday|midnight|weekends?|holidays?)\b",
        text,
    ):
        return {
            "status": "ambiguous",
            "reason": "Calendar-relative time is outside the rolling-duration slice",
        }
    if not matches:
        if re.search(rf"\b(?:within|last|past|rolling)\s+(?:the\s+)?{NUMBER}\b", text):
            return {
                "status": "ambiguous",
                "reason": "Time expression needs an explicit supported unit",
            }
        return {"status": "absent"}
    if (
        len(matches) != 1
        or re.search(
            r"\b(?:between|either|or)\b",
            re.sub(r"\b(?:at|on) or before\b", "before", text),
        )
        or re.search(
            rf"{NUMBER}\s*(?:to|through|[-–—])\s*{NUMBER}\s*(?:minutes?|hours?|days?)\b",
            text,
        )
    ):
        return {
            "status": "ambiguous",
            "reason": "Multiple or alternative durations require clarification",
        }
    if re.search(r"\b(?:not|never|without|unless|except)\b|n[’']t\b", text):
        return {
            "status": "ambiguous",
            "reason": "Negated or conditional time requires clarification",
        }
    match = matches[0]
    count = (
        1
        if match["number"].lower() in ("a", "an", "per", "each", "rolling")
        else cardinal(match["number"])
    )
    unit = match["unit"].lower()
    if count is None or count <= 0 or unit.startswith("s"):
        return {
            "status": "ambiguous",
            "reason": "Unsupported or nonpositive duration quantity",
        }
    prefix = text[: match.start()]
    suffix = text[match.end() :]
    opener = re.search(
        r"(?:\bwithin(?: the (?:last|past|previous|preceding))?|\b(?:in|during|over) the (?:last|past|previous|preceding)|\b(?:last|past|previous|preceding|rolling)|\bno older than|\bno more than)\s*$",
        prefix,
    )
    if family == "limit":
        opener = opener or re.search(
            r"\b(?:in|within|over|per)(?: a| the| any)?(?: rolling)?\s*$", prefix
        )
    window_noun = re.match(r"[ -]*(?:rolling[ -]+)?window\b", suffix)
    negative = re.search(
        r"\b(?:not within|at least|minimum of|longer than|more than|older than|less than|strictly(?: within)?)\s*$",
        prefix,
    )
    if negative and not re.search(r"\bno (?:more|older) than\s*$", prefix):
        return {
            "status": "ambiguous",
            "reason": "Negated or lower-bound time cannot become an upper window",
        }
    if family == "limit" and match["number"].lower() in ("per", "each", "rolling"):
        opener = True
    if not opener and not window_noun:
        return {
            "status": "ambiguous",
            "reason": "Duration is not an unambiguous relative window",
        }
    minutes = count * (
        60 if unit.startswith("h") else 1440 if unit.startswith("d") else 1
    )
    try:
        value = canonical_window(f"{minutes}m")
    except ValueError:
        return {
            "status": "ambiguous",
            "reason": "Duration exceeds the supported 24-hour maximum",
        }
    return {
        "status": "explicit",
        "value": value,
        "quote": sentence[match.start() : match.end()],
        "parser": "relative-duration-v1",
    }


def count_facts(sentence):
    text = sentence.lower()
    facts = {}
    issues = []
    unresolved = []
    caps = list(CAP.finditer(sentence))
    if re.search(r"\b(?:not|never|without)\b|n[’']t\b", text):
        issues.append("Negated count constraints require clarification")
    for marker in re.finditer(r"\b(if|when|unless|except)\b", text):
        subject = (
            text[marker.end() : caps[0].start()]
            if caps and marker.end() <= caps[0].start()
            else ""
        )
        predicate = marker[1] in ("if", "when") and re.fullmatch(
            r"\s+(?:the|that|a|each) (?:agent|customer) (?:has|may have|can make)\s*",
            subject,
        )
        if not predicate:
            issues.append(
                "Conditional count filters are outside this verification slice"
            )
    if len(caps) > 1:
        issues.append("Multiple count caps require clarification")
    elif caps:
        value = cardinal(caps[0]["number"])
        if value is not None:
            if re.search(r"\bprior\b", caps[0][0].lower()):
                if not re.search(r"\bonly (?:if|when)\b", text):
                    issues.append(
                        "Prior-count predicates need an explicit allow condition"
                    )
                value += 1
            facts["max_count"] = value
    customer = bool(re.search(r"\b(?:per|each) customer\b", text))
    agent = bool(re.search(r"\b(?:per|each|same) agent\b|\bagent[ -]wide\b", text))
    if customer and agent:
        issues.append("Multiple count scopes require clarification")
    elif customer or agent:
        facts["per"] = "customer" if customer else "agent"
    elif re.search(r"\b(?:a|that|each) customer\b", text):
        facts["per"] = "customer"
    elif re.search(r"\b(?:the|an|one|same) agent (?:has|may|can|is)\b", text):
        facts["per"] = "agent"
    basis_text = text[caps[0].start() :] if caps else text
    bases = set()
    for attempt in re.finditer(r"\battempts?\b", basis_text):
        before = basis_text[: attempt.start()]
        if re.search(r"\b(?:this|(?:the )?current)\s+$", before):
            continue
        after = basis_text[attempt.end() :]
        completed = re.search(
            r"\b(?:completed|successful)\s+(?:refund\s+)?$", before
        ) or re.match(r"\s+that\s+(?:successfully\s+)?completed\b", after)
        bases.add("completed" if completed else "attempts")
    if re.search(
        r"\b(?:completed|successful) refunds?\b|\b(?:successful )?refund completions?\b|\brefund attempts? that (?:successfully )?completed\b",
        basis_text,
    ):
        bases.add("completed")
    if len(bases) > 1:
        issues.append("Attempt and completion limits cannot be silently combined")
    elif bases:
        facts["count_what"] = bases.pop()
    elif re.search(r"\brefund requests?\b", text):
        unresolved.append("count_what")
    if facts.get("count_what") == "attempts" and re.search(
        r"\b(?:prior|previous)\b|\bexcluding (?:this|the current)\b", text
    ):
        issues.append(
            "Attempt limits excluding the current request need separate semantics"
        )
    return {"values": facts, "issues": issues, "unresolved": unresolved}
