"""Tells office details from personal ones. No file access and no list of names.

Two halves that share no pattern. Seeing a person is loose: a capitalized word that
is not in the lists below may be a name, and any "@" or long number may be personal.
Accepting an office's detail is strict: the whole of it must be of a known form.
"""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import NamedTuple
from urllib.parse import SplitResult, urlsplit

from .registry import STATE_NAMES


# Words that are no name when capitalized. Leave out words that are also common
# names, except those the pages cannot do without: grant, state names.
def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_KNOWN = """
a about above abuse academic accept accepted access accompanying accountability act
activity additional additionally address adult advisory after agency aging agreement
air all allowable amount an and annual anticipated any applicable applicant
application apply approval approve approved area as assistance assisted association
assurance at attachment audit authority available avoid award background based be
behavioral benefit board branch briefly brochure budget building bureau by cabinet
calendar call care center centers certificate certification certified cfr checklist
city civil click cmp cmprp cms code comment commission commitment committee
commonwealth community complaint complete completed completing complex compliance
comply conference consult consumer contact content contract contractual control cost
council county criteria date deadline decision define dementia department dept
describe description developmental disability disease disorder division do document
download draft due duration during each east education egrams electronic eligibility
eligible email end enforcement entity equipment evaluation examples excel exclude
excluded executive expected explain facility family faq fax federal fee final finance
financial first fiscal floor following for form from fund funded funding fx general
get give goal good government grant grantee group guidance guide guideline handbook
has have health healthcare hearing help here home hospital hours how human i
identification identify if illness improve improvement in include individual
information initiative inspection instructions insurance intake integrity into is
issues it itemize job jobs justify label last law letter license licensed licensing
licensure life link list local location long ltc mail mailing main management
measurement media medicaid medical medicare medicine meet meeting mental monetary
money more must name narrative national new news nf no nofo non north not note notice
number nurse nursing objective of office official ombudsman on once online only open
operations opportunity option or organization other our outcome overview page
participating party payment pdf penalty per performance personnel ph phase phone plan
planning please po policy portal portfolio post prevention previously primary privacy
private process professional program programs project projected proposal protection
provide provider public purpose quality question quick recipient record redacted
regional register registration regulation regulatory rehabilitation reinvestment
related report request requested required requirement research resident residential
resource response resubmission result review rfa rfp room rule rural safety sample
sanction schedule search section senior serious service services sharing should sign
signature site skilled social south spreadsheet staff standard standing start state
statewide stop street submission submit submitted substance suite summary support
survey switchboard system tax tdd team technical technology telephone template term
that the then these this those title to toll total training travel tty type uid unit
united updated us use utilization veterans visit visitation we web webinar website
welcome west when where which who with work workforce worksheet written year yes you
your zip
"""
_KNOWN_WORDS = _set(_KNOWN) | {
    word.lower() for name in STATE_NAMES.values() for word in name.split()
}
_MONTHS = _set(
    "january february march april may june july august september october november "
    "december"
)
_HONORIFICS = _set("mr mrs ms miss mx dr prof professor rev")
_CREDENTIALS = _set(
    "rn lpn cna bsn msn dnp aprn np phd edd md mph mpa mha mba msw lcsw nha lnha cpa "
    "jd esq"
)
_JOBS = _set(
    "director coordinator manager specialist administrator supervisor analyst officer "
    "chief commissioner secretary consultant surveyor assistant associate inspector "
    "president chair chairperson liaison representative counsel attorney auditor "
    "superintendent deputy governor senator head lead"
)
_REACH = _set("contact attn attention email call ask")
_BEFORE_NAME = _set("to by")  # only the word right after it: "send it to Maria"
_DIRECT = _set("direct cell cellular mobile personal desk ext extension")
_CLOSE = 4  # words on each side of a phone number that must be ordinary
_AROUND = 12  # words on each side of a phone number that are searched for signs
_STREETS = _set(
    "street st avenue ave road rd boulevard blvd drive dr lane ln way parkway pkwy "
    "highway hwy place pl court ct circle square"
)
_STATES = "|".join([*STATE_NAMES.values(), *STATE_NAMES])


# Text and words


class Word(NamedTuple):
    text: str
    gap: str  # what stands before it

    @property
    def key(self) -> str:
        return self.text.lower().removesuffix("'s")


_HIDDEN = re.compile("[\u00ad\u200b\u200c\u200d\u2060\ufeff]")
_SAME = str.maketrans(
    dict.fromkeys("\u2018\u2019\u201b", "'")
    | dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")
)
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*|[0-9]+")
_SPELLINGS = [
    (re.compile(r"\bc\s*/\s*o\b", re.IGNORECASE), "attn"),
    (re.compile(r"\be\s?-\s?mail", re.IGNORECASE), "email"),
    (re.compile(r"\bph\.?\s*d\b", re.IGNORECASE), "phd"),
    # "DoeDirector": the text of a page can lose the space between two words.
    (re.compile(r"(?<=[a-z]{2})(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]{2})"), " "),
    (re.compile(r"\b([rmj])\.\s([nd])\b\.?", re.IGNORECASE), r"\1\2 "),  # "R. N."
    (
        re.compile(r"\b([a-z])\.([a-z])\b\.?(?:([a-z])\b\.?)?", re.IGNORECASE),
        r"\1\2\3 ",
    ),
]
_SPLIT_WORD = re.compile(r"(?<=[^\W\d_])-\s+(?=[a-z])")
_WEB = re.compile(r"https?://[a-z0-9./_?=&%#~+-]*")  # up to a capital letter


def plain(text: str) -> str:
    """The text without hidden characters and with one kind of hyphen and quote."""
    text = _HIDDEN.sub("", unicodedata.normalize("NFKC", text))
    return text.translate(_SAME)


def readings(text: str) -> set[str]:
    """The text in every way it can be read: a hidden character, or a hyphen before a
    space, may split a word or stand between two."""
    found = {plain(text), plain(_HIDDEN.sub(" ", text))}
    return found | {_SPLIT_WORD.sub("", reading) for reading in found}


def one_line(text: str) -> str:
    return " ".join(plain(text).split())


def _words(text: str) -> list[Word]:
    text = text.replace("_", " ")
    for pattern, spelling in _SPELLINGS:
        text = pattern.sub(spelling, text)
    words, end = [], 0
    for found in _WORD.finditer(text):
        words.append(Word(found[0], text[end : found.start()]))
        end = found.end()
    return words


def _is_in(word: str, words: frozenset[str]) -> bool:
    singular = f"{word[:-3]}y" if word.endswith("ies") else word.removesuffix("s")
    return word in words or singular in words


_ORDINARY = _KNOWN_WORDS | _JOBS | _REACH | _CREDENTIALS


# Seeing a person


def _streets(words: Sequence[Word]) -> set[int]:
    """The places of the words of "5 N. Elm Street"."""
    return {
        k
        for index, word in enumerate(words)
        if word.key in _STREETS
        for start in range(max(0, index - 4), index)
        if words[start].text.isdigit()
        for k in range(start, index + 1)
    }


def _unknown(words: Sequence[Word]) -> list[bool]:
    """For each word: may it be a name? It is capitalized and not a word we know."""
    streets = _streets(words)
    follows = [word.text for word in words[1:]] + [""]
    return [
        word.text[0].isupper()
        and index not in streets
        and not _is_in(word.key, _ORDINARY)
        and word.text not in STATE_NAMES
        and not (word.key in _MONTHS and follows[index].isdigit())
        for index, word in enumerate(words)
    ]


def _has_sign(words: Sequence[Word]) -> bool:
    """A possible name, and a title, credential, job or "contact" anywhere around."""
    unknown, streets = _unknown(words), _streets(words)
    signs = False
    for index, word in enumerate(words):
        follows = words[index + 1] if index + 1 < len(words) else Word("", "")
        if word.key in _BEFORE_NAME and any(unknown[index + 1 : index + 2]):
            return True
        if word.key in _HONORIFICS | _CREDENTIALS:
            # "Elm Dr", "MD 43000" and "rev. 1" are no titles.
            is_code = word.text in STATE_NAMES or word.key == "rev"
            if index in streets or (is_code and follows.text.isdigit()):
                continue
            # "Ms. Grant" too: after a title a word we know may be a name.
            if word.key in _HONORIFICS and follows.text[:1].isupper():
                return True
            if word.key in _HONORIFICS and follows.gap.startswith("."):
                return True
            signs = True
        signs = signs or _is_in(word.key, _JOBS | _REACH)
    return signs and any(unknown)


def _has_bare_name(words: Sequence[Word]) -> bool:
    """Two unknown words in a row. Too strict for a title or a rule."""
    unknown = _unknown(words)
    return any(
        unknown[i] and unknown[i + 1] and words[i + 1].gap in (" ", "-", ". ", ", ")
        for i in range(len(words) - 1)
    )


# Any run of 7 digits or more may be a phone number, with what is stuck to it.
_LONG_NUMBER = re.compile(
    r"[^\W\d_]{0,20}[+(]*[0-9](?:[\W_]{0,4}[0-9]){6,}"
    r"(?:[\W_]{0,3}(?:extension|extn|ext|x)[\W_]{0,3}[0-9]+|\w+)?",
    re.IGNORECASE,
)
_SUM = r"\$? ?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{2})?"
_NO_PHONE = re.compile(  # sums, dates, years, times and postcodes with nine digits
    rf"(?<![\w$.,/-])(?:{_SUM}(?: ?- ?{_SUM})?|\$ ?[0-9]+(?:\.[0-9]{{2}})?"
    r"|[0-9]{1,2}/[0-9]{1,2}/(?:20)?[0-9]{2}|20[0-9]{2} ?- ?20[0-9]{2}"
    r"|[0-9]{1,2}:[0-9]{2}(?: ?- ?[0-9]{1,2}:[0-9]{2})?|[0-9]{5}-[0-9]{4}"
    rf"|(?i:{'|'.join(month[:3] for month in sorted(_MONTHS))})[a-z]*\.? [0-9]{{1,2}}"
    r"(?:st|nd|rd|th)?,? 20[0-9]{2})(?![\w%]|[-./,][0-9])"
)
_SPELLED_AT = re.compile(
    r"\w\s*[\[({]\s*at\s*[\])}]\s*\w|\w[._]\w+\s+at\s+\w+(?:\.\w|\s+dot\s)",
    re.IGNORECASE,
)
_CITY = re.compile(rf"[^\W\d_]+,? (?:{_STATES})[.,]? [0-9]{{5}}(?:-[0-9]{{4}})?")


# Accepting a mailbox

_LEFT = r"(?<![\w.%+'@/-])(?<![.%+'@_-]\s)(?<![.%+'@_-]\s\s)"
_RIGHT = r"(?![\w@/-]|\s*@|\.\w|\.\s+[a-z])"
EMAIL = re.compile(rf"{_LEFT}[\w.%+'-]+@[\w-]+(?:\.[\w-]+)+{_RIGHT}")
_OFFICE_WORDS = "cmprp|cmp|grants|licens(?:ing|ure|e)|health|info|nursing|programs?"
_MORE_WORDS = "grant|care|homes?|facilit(?:y|ies)|survey|quality|funds?|projects?"
_MORE_WORDS += "|applications?|office|mail|questions|contact|reinvestment|ltc|rfa|rfp"
_STATE_CODES = "|".join(STATE_NAMES).lower()
_INITIALS = "[bcdfghjklmnpqrstvwxz]{2,5}"  # an acronym: without a vowel, no name
_PART = (
    rf"(?:(?:{_STATE_CODES}|{_INITIALS})?(?:{_OFFICE_WORDS}|{_MORE_WORDS})+[0-9]*"
    rf"|{_INITIALS})"
)
_MAILBOX = re.compile(rf"{_PART}(?:[._-]{_PART})*")

# Accepting a phone number

_AREA = r"[2-9][0-9]{2}"
PHONE = re.compile(
    rf"(?<![0-9])(?:\+?1[-. ])?(?:\({_AREA}\)[-. ]?|{_AREA}[-./ ]?)"
    rf"{_AREA}[-. ]?[0-9]{{4}}(?![0-9])"
)
_POSTCODE_BEFORE = re.compile(
    r"^[0-9]{5}(?:-[0-9]{4})?[\s,]+(?=(?:\+?1[-. ])?\(?[2-9])"
)
_NOT_VOICE = _set("fax facsimile fx text tty tdd")

# Accepting an address

_ADDRESS_END = re.compile(rf"[ ,]+(?:{_STATES})[.,]? [0-9]{{5}}(?:-[0-9]{{4}})?$")
_BUILDINGS = _set("building bldg tower complex plaza center city")
_ADDRESS_WORDS = _set(
    "n s e w ne nw se sw a b c d box capitol room rm ste fl mail stop st nd rd th po"
)


def is_address(value: str) -> bool:
    """A postal address in which every word has its place: a known word, the name of
    a street or building, or the city right before the state."""
    text = one_line(value)
    end = _ADDRESS_END.search(text)
    if not end or "@" in text or "://" in text:
        return False
    names, in_street, has_number = 0, False, False  # names: unknown words so far
    for word in _words(text[: end.start()]):
        if names and word.gap.strip():  # a name may not go on over a comma
            return False
        if word.text.isdigit():
            if names or len(word.text) > 5:
                return False
            in_street = has_number = True
        elif word.key in _BUILDINGS or (in_street and word.key in _STREETS):
            if names > 3:
                return False
            names, in_street = 0, False
        elif _is_in(word.key, _JOBS | _REACH | _HONORIFICS | _CREDENTIALS):
            return False
        elif word.key in _ADDRESS_WORDS or _is_in(word.key, _KNOWN_WORDS):
            if names:
                return False
        else:
            names += 1
    return has_number and names <= 1  # two could be a person, not a city


# Accepting a web address


def _parse(url: str) -> SplitResult | None:
    """None when it is malformed. The error would repeat its text."""
    try:
        parts = urlsplit(url)
        return parts if parts.hostname and parts.port is None else None
    except ValueError:
        return None


def is_web_address(value: str) -> bool:
    """A complete https address. One that ends in "-" or "=" may have been cut."""
    whole = re.fullmatch(r"https://[\w./?#=&%~+:,;-]*[^\W_]/?", value, re.ASCII)
    return bool(whole and _parse(value))


# Whole values


def whole(value: str) -> re.Pattern:
    """Matches the value, on one line, with nothing touching it."""
    right = _RIGHT + r"(?![?#=&%~+]|[,:;]\w)"
    right += r"(?!\s[a-z0-9])" if value.endswith("/") else ""
    return re.compile(_LEFT + re.escape(one_line(value)) + right)


class Offices:
    """The official hosts and pages of one state, and what they show to be an
    office's."""

    def __init__(self, urls: Iterable[str], texts: Iterable[str]) -> None:
        parts = filter(None, map(_parse, urls))
        self._hosts = {part.hostname.removeprefix("www.") for part in parts}
        texts = [plain(text) for text in texts]
        self._mailboxes = {
            found
            for text in texts
            for found in EMAIL.findall(text)
            if self.is_mailbox(found)
        }
        self._texts = [_NO_PHONE.sub(" ; ", text) for text in texts]
        # "OHFLAC" is no name when a page explains it: "... Certification (OHFLAC)".
        explained = re.compile(r"(?<=[a-z] )\(([A-Z]{3,8})\)")
        found = {name for text in texts for name in explained.findall(text)}
        self._acronym = re.compile(rf"\b(?:{'|'.join(sorted(found)) or '(?!)'})\b")

    def _words(self, text: str) -> list[Word]:
        text = _WEB.sub(" ; ", text)
        return _words(self._acronym.sub(lambda m: m[0].lower(), text))

    def _is_official(self, host: str) -> bool:
        return (
            host.endswith((".gov", ".us")) or host.removeprefix("www.") in self._hosts
        )

    def is_mailbox(self, value: str) -> bool:
        """An official mailbox whose name is made of office words and acronyms."""
        if not EMAIL.fullmatch(value):
            return False
        name, host = value.lower().split("@")
        return (
            self._is_official(host)
            and bool(_MAILBOX.fullmatch(name))
            and bool(re.search(_OFFICE_WORDS, name))
        )

    def is_contact_page(self, value: str) -> bool:
        """An official address whose every part is a known word, one of them contact."""
        url = _parse(value) if is_web_address(value) else None
        if not url or url.query or url.fragment:
            return False
        path = re.sub(r"\.(?:html?|aspx|php)$", "", url.path.lower())
        words = re.findall(r"[^\W\d_]+", path)
        return (
            self._is_official(url.hostname or "")
            and "contact" in words
            and all(_is_in(w, _ORDINARY) or re.fullmatch(_INITIALS, w) for w in words)
        )

    def is_office_phone(self, value: str) -> bool:
        """Is the number on a page, always whole and never close to a sign of a
        person?"""
        if not PHONE.fullmatch(value):
            return False
        digits = re.sub(r"\D", "", value)[-10:]  # without the 1 in front
        places = [
            bool(PHONE.fullmatch(_POSTCODE_BEFORE.sub("", found[0])))
            and not self._is_personal(
                text[: found.end()], text[found.end() :], found[0]
            )
            for text in self._texts
            for found in _LONG_NUMBER.finditer(text)
            if digits in re.sub(r"\D", "", found[0])
        ]
        return bool(places) and all(places)

    def _is_personal(self, before: str, after: str, number: str) -> bool:
        """What stands around a phone number, the same on both sides."""
        size = _AROUND * 20
        phone = _POSTCODE_BEFORE.sub("", number)
        sides = []
        for side in (before.removesuffix(phone)[-size:], after[:size]):
            side = self._without_mailboxes(side)
            sides.append(self._words(_CITY.sub(" ; ", side)))
        left, right = sides[0][-_AROUND:], sides[1][:_AROUND]
        close = left[-_CLOSE:], right[:_CLOSE]
        return (
            any(_has_sign(words) or _has_bare_name(words) for words in (left, right))
            or any("@" in word.gap for word in left + right)
            or any(any(_unknown(words)) for words in close)
            or any(_is_in(w.key, _JOBS | _DIRECT) for words in close for w in words)
        )

    def _without_mailboxes(self, text: str) -> str:
        """Without the mailboxes of offices that a page shows whole."""
        return EMAIL.sub(lambda m: " ; " if m[0] in self._mailboxes else m[0], text)

    def shows_person(self, text: str, bare: bool = False) -> bool:
        """A name with a sign, or an email or long number that is not an office's.
        `bare` also refuses two unknown capitalized words in a row."""
        return any(self._shows_person(version, bare) for version in readings(text))

    def _shows_person(self, text: str, bare: bool) -> bool:
        text = self._without_mailboxes(text)
        if "@" in text or _SPELLED_AT.search(text):
            return True
        text = _NO_PHONE.sub(" ; ", text)
        words = self._words(text)
        return (
            _has_sign(words)
            or (bare and _has_bare_name(words))
            or not all(
                self.is_office_phone(_POSTCODE_BEFORE.sub("", found[0]))
                for found in _LONG_NUMBER.finditer(text)
            )
        )

    # Contact fields

    def has_form(self, field: str, value: str) -> bool:
        """Does the value look like one of an office, whatever the page says?"""
        value = one_line(value)
        if field == "contact_email":
            return self.is_mailbox(value)
        if field == "contact_phone":
            return bool(PHONE.fullmatch(value))
        if field == "mailing_address":
            return is_address(value)
        return self.is_contact_page(value)

    def is_on_page(self, field: str, value: str, text: str) -> bool:
        """Is a value of the right form whole on this page?"""
        found = whole(value).search(one_line(text))
        if not found or field != "contact_phone":
            return bool(found)
        label = [word.key for word in _words(found.string[: found.start()])[-1:]]
        return self.is_office_phone(one_line(value)) and not _NOT_VOICE & {*label}
