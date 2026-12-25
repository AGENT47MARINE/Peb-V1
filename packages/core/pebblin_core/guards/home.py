"""Whether a street in a text is where the writer lives (A2, C3, D1).

"My room is on Church Street" gives a home away; "I love live music on Church Street" names a
public place. What decides is a word for a home or for living there, in the street's own clause
or in one that the street's clause goes on from.
"""

import re

_MINE = r"(?:my|our|mer[aie]|ham[ae]?r[aie]|hum[ae]?r[aie]|apn[aie])"
_HOME_NOUN = (
    r"(?:flat|apartment|building|bldg|house|home|room|pg|paying\s+guest|hostel|dorm|society"
    r"|bungalow|villa|studio|penthouse|(?:\d\s?)?bhk|kamr[ae]|maka+n|gha?r|residence|address|pad"
    r"|balcony|terrace|window|doorstep|door|neighbou?rs?)"
)
_NEAR = (
    r"(?:on|at|in|near|off|by|opposite|opp|behind|beside|above|below|over|under|next\s+to"
    r"|close\s+to|across|around|along"
    r"|between|inside|towards?|right|just|exactly|somewhere|pe|par|mein)"
)
HOME_NOUN = re.compile(_HOME_NOUN, re.IGNORECASE)

# Everyday phrases that hold a word for a home or for living, and speak of neither.
_NO_HOME = re.compile(
    r"\blive\s+(?:(?:\w+\s+)?(?:music|gigs?|bands?|shows?|sets?|performances?|concerts?|comedy"
    r"|cricket|match(?:es)?|streams?|sessions?|sports?|jazz|theatre|acts?|singers?)|for|life|laugh"
    r"|it\s+up)\b"
    r"|\b(?:can|could|would)\s+(?:\w+\s+)?live\s+(?:on|off)\b"
    r"|\b(?:do|did|you|u|if\s+you)\s+(?:\w+\s+)?(?:live|stay|living|staying|reside|based)\b"
    r"|\bstay(?:s|ed|ing)?\s+(?:\w+\s+)?(?:away|calm|up|out|late|awake|back|tuned|fit|hydrated|sane"
    r"|happy|hungry|curious|quiet|silent|dry|warm|cool|put|strong|positive|over"
    r"|in\s+(?:touch|bed|shape|or))\b"
    r"|\b(?:coffee|tea|full|open|opera|ale|play|haunted|custom|halfway|dream|favou?rite|fav|old"
    r"|heritage|colonial|publishing|steak|pancake)\s+"
    r"(?:coffee\s+|tea\s+)?(?:houses?|homes?|buildings?)\b"
    r"|\bhouse\s+(?:part(?:y|ies)|music|plants?|hunting|wine|blend|band)\b"
    r"|\bflat\s+(?:whites?|tyres?|tires?|out)\b|\bbuilding\s+blocks?\b"
    r"|\b(?:walk\w*|run\w*|ran|jog\w*|cycl\w*|way|go|goes|going|went|gone|head\w*|driv\w*|drove"
    r"|train|bus|cab|auto|metro|flight|come(?!\s+home\s+to\b)|came|coming"
    r"|get|getting|got|then|back|take\w*|took|reach\w*|rid(?:e|es|ing)|rode|rush\w*|bring\w*"
    r"|brought|carr\w+|before|feels?\s+like|second|away\s+from)"
    r"\s+(?:(?:me|us|them|it)\s+)?home\b"
    r"|(?<!come )\bhome[\s-]+(?:cook\w*|made|team|food|ground|run|workout|bar|decor"
    r"|away|to\s+(?!me\b|us\b))"
    r"|\bgha?r\s+(?:\w+\s+)?(?:ja\w+|aa\w*|laut\w*|wapas|k[aie]\s+khan\w+)\b",
    re.IGNORECASE,
)

_CUES = re.compile(
    # Living somewhere.
    r"\b(?:(?:live|lived|living|stay|stayed|staying|resid(?:e|ed|es|ing)|dwell|relocated|shifted"
    r"|shifting)\b|(?:rent|renting|rented)\s+(?:an?\b|the\b|here|out\b|"
    rf"{_NEAR}\b)|(?:moved|moving|move)\s+(?:back\s+)?(?:to|into|in|here|near|out\s+to)\b"
    rf"|(?:settled|grew\s+up|grown\s+up|raised|put\s+up)(?=\W*$|\s+(?:and|{_NEAR})\b))"
    r"|(?:\b(?:i'm|i\s+am|im|we're|we\s+are|been|currently|now|still)\s+(?:\w+\s+)?|^\W*)based\b"
    rf"|\b{_MINE}\s+(?:\w+\s+)?(?!heart|soul|mind)\w+\s+lives\b"
    rf"|(?<!heart )(?<!soul )(?<!mind )\blives\s+{_NEAR}\b|\bresidents?\b"
    rf"|\bbeen\s+{_NEAR}\b.*\bsince\b"
    r"|\br[ae]h(?:a|na)?t[aeiy]\s+(?:h(?:oo|u)n?|h|hai?n|tha|thi|the)\b"
    r"|\bre?h\s+rah[aei]\b"
    # A home of the writer's, or of their family and friends.
    rf"|\b{_MINE}\s+(?:[\w'-]+\s+){{0,3}}?{_HOME_NOUN}\b"
    rf"|\b{_MINE}\s+(?:\w+'s\s+)?(?:(?:new|old|own|current|rented|little|tiny|small)\s+)?place\b"
    rf"|\b{_MINE}\s+(?:street|road(?!\s+trip)|lane|gali|gully|area|locality|colony|block)\b"
    rf"|\b{_MINE}\s+(?:\w+\s+)?neighbou?rhood\b(?!\s+\w+\s+{_NEAR}\b)"
    # A home with no owner named: "Home is X", "House: X", "a flat on X", "Neighbours on X".
    rf"|^\W*(?:the\s+)?(?:place|{_HOME_NOUN})(?=\s*(?:$|[:=?-]|'s\b|(?:is|{_NEAR}|hai)\b))"
    rf"|\b(?:have|got|own|bought|buy|share|sharing|took|found|rent\w*|in|from)\s+(?:an?|the|this)"
    rf"\s+(?:[\w'-]+\s+){{0,3}}?{_HOME_NOUN}\b"
    r"|\b(?:have|got|own|bought|rent\w*|share|sharing)\s+a\s+place\b"
    r"|\b(?:i'm|i\s+am|im|we're)\s+(?:originally\s+)?from\b"
    r"|\bhome\b|\bgha?r\b(?!\s+se\b)"
    # Come and find me there.
    r"|\b(?:come|deliver|delivered)\s+(?:(?:over|home)\s+)?to(?:\s+(?:the|a))?\s*$"
    r"|\b(?:pick|drop)(?:ping)?\s+me\b"
    r"|\b(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|last|top|ground)\s+"
    r"(?:gate|floor|door|house|building)\b",
    re.IGNORECASE,
)

# Where one clause ends and the next begins.
_CLAUSE = re.compile(
    r"\s*(?:[,;:()]|\s[-\u2013]+\s|\u2014)\s*"
    r"|\s+(?:and|but|so|then|where|because|cos|while|though|although|yet|aur|lekin|phir)\s+",
    re.IGNORECASE,
)
# "I live and work on X": the clause goes on until something is said of the verb.
_BARE_LIVE = re.compile(r"\b(?:live|living|stay|staying)\W*$", re.IGNORECASE)
# A clause that goes on from the one before: "it's on X", "near the cafe on X", "five minutes
# from X". It says where, whatever else it names.
_GOES_ON = re.compile(
    rf"^\W*(?:(?:it|that|this|which|its|wo|woh|ye|yeh)(?:'s|\s+is)?\s+)?"
    rf"(?:(?:right|just|exactly|literally|actually)\s+)*{_NEAR}\b(?!\s+(?:\w+\s+)?(?:mornings?"
    r"|evenings?|nights?|weekends?|weekdays|(?:sun|mon|tues|wednes|thurs|fri|satur)days?|days)\b)"
    r"|\b(?:mins?|minutes?|steps?|doors?|floors?|metres?|meters?|km|stone's\s+throw|walking"
    r"\s+distance)\b",
    re.IGNORECASE,
)
# What people do, or feel, at a public place. A clause about that is not about a home.
_LEISURE = re.compile(
    r"\b(?:lov(?:e|es|ed|ing)|ador\w+|enjoy\w*|(?<!, )(?:i|we|also|really)\s+like|likes|liked"
    r"|walk\w*|run|runs|running|jog|jogs|jogging|cycl\w+|rid(?:e|es|ing)|driv(?:es|ing)"
    r"|stroll\w*|wander\w*|roam\w*|explor\w+|eat|eats|eating|ate|drink\w*|sip\w*|shop|shops"
    r"|shopping|danc\w+|read|reads|reading|chill\w*|hang|hanging|spend\w*|go|goes|going|went"
    r"|visit\w*|escap\w+|miss|crav\w+|dream\w*|photograph\w*|sketch\w*|sing|sings|singing"
    r"|watch\w*|sit|sits|sitting|meet|meets|sunsets?|sunrises?|favou?rite|fav|best|therapy"
    r"|cardio|happy|happiest|heaven|magic|vibes?|dates?|music|gigs?|songs?|playlists?|jazz"
    r"|heart|soul|books?|bookshops?|part(?:y|ies)|coffee|chai|breakfast|brunch|food|momos?"
    r"|dosas?|kebabs?|ice\s+cream|(?:week(?:end|day)|morning|evening|night|(?:sun|satur)day)s?"
    r"|pasand|pyaar|ghoom\w*|peet[aei]|khaat?[aei]|sukoon)\b",
    re.IGNORECASE,
)
# Words that put the writer there all the same: "love waking up to X", "the best part is X below".
_THERE = re.compile(
    r"\b(?:here|below|downstairs|upstairs|outside|wak(?:e|es|ing)|windows?|balcony)\b",
    re.IGNORECASE,
)
_IT_IS = re.compile(rf"^\W*(?:it|that|this)(?:'s|\s+is)\s+(?:\w+\s+)?{_NEAR}\W*$", re.IGNORECASE)
_THATS_WHERE = re.compile(
    r"^\W*(?:(?:that|it|this)(?:'s|\s+is)|home|where)\b|\bthere\b", re.IGNORECASE
)
_JUST_A_PLACE = re.compile(rf"^\W*(?:{_NEAR}\W+)*(?:the\W+)?$", re.IGNORECASE)


def _cue(clause: str) -> bool:
    return _CUES.search(_NO_HOME.sub(" ~ ", clause)) is not None


def _of_leisure(text: str) -> bool:
    return bool(_LEISURE.search(text)) and not _THERE.search(text)


def _clauses(sentence: str) -> list[tuple[int, int]]:
    """(start, end) of each clause."""
    found, start = [], 0
    for mark in _CLAUSE.finditer(sentence):
        if _BARE_LIVE.search(sentence[start : mark.start()]):
            continue
        found.append((start, mark.start()))
        start = mark.end()
    return [*found, (start, len(sentence))]


def is_leisure(text: str, start: int, end: int, ends: list[int]) -> bool:
    """Whether the sentence around `text[start:end]`, a street, tells of leisure there."""
    first = max((e for e in ends if e <= start), default=0)
    last = min((e for e in ends if e >= end), default=len(text))
    return _of_leisure(f"{text[first:start]} ~ {text[end:last]}")


def is_home(text: str, start: int, end: int, ends: list[int]) -> bool:
    """Whether `text[start:end]`, a street, is a home. `ends`: where the sentences end.

    A cue counts in the street's own clause. In another clause of the sentence it counts too,
    unless the street's clause tells of something else: "I live in Mumbai and love walks on X".
    The sentence before counts when it asks ("Home? X"), or when the street's sentence only says
    where ("I live alone. It's on X."); the one after, when it points back ("X. I live there.").
    """
    first = max((e for e in ends if e <= start), default=0)
    last = min((e for e in ends if e >= end), default=len(text))
    # The street's own words say nothing of a home: "Homely Street", "Gharonda Lane".
    before = text[first:start].replace("\u2019", "'")
    after = text[end:last].replace("\u2019", "'")
    sentence = f"{before}\u0001{after}"
    at = len(before)
    parts = _clauses(sentence)
    own = next(sentence[a:b] for a, b in parts if a <= at <= b)
    if _cue(own.replace("\u0001", " ~ ")) or _cue(own.split("\u0001")[0]):
        return True
    if _of_leisure(own) and not _GOES_ON.search(own):
        return False
    if any(_cue(sentence[a:b]) for a, b in parts if not a <= at <= b):
        return True
    previous = text[max((e for e in ends if e < first), default=0) : first].replace("\u2019", "'")
    following = text[last : min((e for e in ends if e > last), default=len(text))]
    following = following.replace("\u2019", "'")
    asked = previous.rstrip().endswith("?")
    if asked:  # "Where do you live?", asked by the writer of themselves
        previous = re.sub(r"\b(?:you|u)\b", "i", re.sub(r"\bdo\s+", "", previous))
    rest = after.strip(" .!\n")
    goes_on = _IT_IS.search(before) or (
        _JUST_A_PLACE.search(before) and (not rest or rest.startswith(","))
    )
    if (asked or goes_on and not _of_leisure(sentence)) and any(
        _cue(previous[a:b]) for a, b in _clauses(previous.rstrip(" ?.!\n"))
    ):
        return True
    return bool(_THATS_WHERE.search(following)) and _cue(following)
