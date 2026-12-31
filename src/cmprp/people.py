"""Tells office details from personal ones. No file access and no list of names.

A capitalized word that is not in the lists below may be a name. When unsure, the
text shows a person.
"""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import NamedTuple
from urllib.parse import urlsplit

from .registry import STATE_NAMES


# Words that are no name when capitalized. Leave out words that are also common
# names, except those the pages cannot do without: grant, state names.
def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_KNOWN = """
a about above abuse accept accepted access accountability act activity additional
address adult advisory after agency aging agreement air all allowable amount an and
annual any applicable applicant application apply approval approve approved area as
assistance assisted association assurance at attachment audit authority available
award background based be behavioral benefit board branch brochure budget building
bureau by cabinet calendar call care center centers certificate certification
certified cfr checklist city civil click cmp cmprp cms code commission committee comment
commonwealth community complaint complete completed completing complex compliance
conference content consumer contact contract control cost council county criteria date
deadline decision dementia department dept description developmental disability
disease disorder division document download draft due duration during e-mail each east
education egrams electronic eligibility eligible email enforcement evaluation examples excel
excluded executive facility family faq fax federal fee fee-for-service final finance
financial first fiscal floor following for form from fund funded funding fx general
get goal good government grant grantee group guidance guide guideline
handbook have health healthcare hearing help here home hospital hours how human if
illness improve improvement in include individual information initiative inspection
instructions insurance intake integrity into is issues it job jobs last law letter
license licensed licensing licensure life link list local location long long-term ltc
mail mailing main management media medicaid medical medicare medicine meeting mental
monetary money more must name narrative national new news nf no nofo north not note
notice number nurse nursing objective of office official ombudsman on online only open
operations opportunity option or organization other our outcome overview page party
payment pdf penalty per performance personnel ph phase phone plan planning please po
policy portal portfolio post prevention primary privacy process professional program
programs project projected proposal protection provider public purpose quality
question quick recipient redacted regional register registration regulation regulatory
rehabilitation reinvestment related report request required requirement research
resident residential resource response review rfa rfp room rule rural safety
sample sanction schedule search section senior serious service services site skilled
social south spreadsheet staff standard standing state statewide stop street
submission submit submitted substance suite summary support survey switchboard system
tdd team technical technology telephone template term that the then these this those
title to toll toll-free total training travel tty type unit united updated us use
utilization veterans visit visitation we web webinar website welcome west when where
which who with work workforce worksheet written year you your zip
"""
_KNOWN_WORDS = _set(_KNOWN) | {
    word.lower() for name in STATE_NAMES.values() for word in name.split()
}
_MONTHS = _set(
    "january february march april may june july august september october november "
    "december"
)
_JOBS = _set(
    "director coordinator manager specialist administrator supervisor analyst officer "
    "chief commissioner secretary consultant surveyor assistant associate inspector "
    "president chair chairperson liaison representative counsel attorney auditor "
    "superintendent deputy governor senator head lead"
)
_REACH = _set("contact attn attention email e-mail call c/o ask")
_BEFORE_NAME = _set("to by")  # only the word right after it: "send it to Maria"
_HONORIFICS = _set("mr mrs ms miss mx dr prof professor rev")
_CREDENTIALS = _set(
    "RN LPN CNA BSN MSN DNP APRN NP PhD EdD MD MPH MPA MHA MBA MSW LCSW NHA LNHA CPA "
    "JD Esq"
)

# Email addresses

EMAIL = re.compile(
    r"(?<![\w.%+'-])(?<!\w-\s)[\w.%+'-]+@[\w-]+(?:\.[\w-]+)+(?![\w@-]|\.\w)"
)
_HIDDEN_AT = re.compile(r"\w\s*[\[({]\s*at\s*[\])}]\s*\w", re.IGNORECASE)
_OFFICE_WORDS = "cmprp|cmp|grants|licens(?:ing|ure|e)|health|info|nursing|programs?"
_MORE_WORDS = "grant|care|homes?|facilit(?:y|ies)|survey|quality|funds?|projects?"
_MORE_WORDS += "|applications?|office|mail|questions|contact|reinvestment|ltc|rfa|rfp"
_WORDS = rf"(?:{_OFFICE_WORDS}|{_MORE_WORDS})+"
_STATE_CODES = "|".join(STATE_NAMES).lower()
_INITIALS = "[bcdfghjklmnpqrstvwxz]{2,5}"  # an acronym: without a vowel, no name
_PART = rf"(?:(?:{_STATE_CODES}|{_INITIALS})?{_WORDS}\d*|{_INITIALS})"
_MAILBOX = re.compile(rf"{_PART}(?:[._-]{_PART})*")

# Phone numbers

_GAP = r"(?: ?[-./] ?| )?"
_AREA = r"[2-9][0-9][0-9]"
PHONE = re.compile(
    rf"(?<![\w$\u00a3\u20ac\u00a5+/-])(?<![0-9][.,])(?<!\+1[ .-])(?:\+?1{_GAP})?"
    rf"(?:\({_AREA}\)|{_AREA}){_GAP}[2-9][0-9][0-9]{_GAP}[0-9]{{4}}"
    r"(?![\w%]|[-./][0-9])"
)
_LOCAL_PHONE = re.compile(r"(?<![\w$.,-])[2-9][0-9]{2}-[0-9]{4}(?![\w-])")
_DIRECT = re.compile(
    r"\b(?:direct|cell|cellular|mobile|personal|desk|ext|extension)\b|\bx ?[0-9]",
    re.IGNORECASE,
)
_NOT_VOICE = re.compile(r"\b(?:fax|facsimile|fx|text|tty|tdd)\W*$", re.IGNORECASE)
_BEFORE, _AFTER = 120, 40  # characters around a phone number that say whose it is

# Addresses

_STATES = "|".join([*STATE_NAMES.values(), *STATE_NAMES])
_ADDRESS_END = re.compile(rf"[ ,]+(?:{_STATES})[.,]? [0-9]{{5}}(?:-[0-9]{{4}})?")
_STREETS = _set(
    "street st avenue ave road rd boulevard blvd drive dr lane ln way parkway pkwy "
    "highway hwy place pl court ct circle square"
)
_BUILDINGS = _set("building bldg tower complex plaza center city")
_ADDRESS_WORDS = _set("n s e w ne nw se sw box capitol room rm ste fl mail stop")
_HOUSE_NUMBER = re.compile(r"[0-9]{1,5}[A-Za-z]?|[0-9]+(?:st|nd|rd|th)", re.IGNORECASE)

# Web addresses

URL = re.compile(r"(?<!\w)https?://[^\s<>\"'|]+", re.IGNORECASE)
_CUT_URL = re.compile(r"/\s[a-z0-9]|[-_=&?%]")  # may go on after a line break


# Words


class Word(NamedTuple):
    text: str
    gap: str  # what stands before it

    @property
    def key(self) -> str:
        return self.text.lower().removesuffix("'s")

    @property
    def capital(self) -> bool:
        return self.text[0].isupper()


_HIDDEN = re.compile("[\u00ad\u200b\u200c\u200d\u2060\ufeff]")
_SAME = str.maketrans(
    dict.fromkeys("\u2018\u2019\u201b", "'")
    | dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")
)
_EXPLAINED = re.compile(r"(?<=[a-z] )\(([A-Z]{3,8})\)")
_WORD = re.compile(r"(?i:c/o)|[^\W\d_]+(?:['-][^\W\d_]+)*|[0-9]\w*")


def plain(text: str) -> str:
    """The text without hidden characters and with one kind of hyphen and quote."""
    text = _HIDDEN.sub("", unicodedata.normalize("NFKC", text))
    return text.translate(_SAME)


def _words(text: str) -> list[Word]:
    text = re.sub(r"(?<=[^\W\d_])-\s+(?=[^\W\d_])(?=[a-z])", "", text)  # split words
    text = re.sub(r"\b[Pp]h\. ?[Dd]\b", "PhD", text)
    text = re.sub(r"\b([A-Z])\.([A-Z])\.(?:([A-Z])\.)?", r"\1\2\3", text)  # R.N.
    words, end = [], 0
    for found in _WORD.finditer(text):
        words.append(Word(found[0], text[end : found.start()]))
        end = found.end()
    return words


def _is_known(word: str) -> bool:
    if word in _KNOWN_WORDS or word in _JOBS or word in _REACH:
        return True
    if word.endswith("s") and word[:-1] in _KNOWN_WORDS | _JOBS:
        return True
    if word.endswith("ies") and f"{word[:-3]}y" in _KNOWN_WORDS:
        return True
    return "-" in word and all(map(_is_known, word.split("-")))


def _unknown(words: Sequence[Word]) -> list[bool]:
    """For each word: is it capitalized and not a word we know?"""

    def is_date(index: int) -> bool:
        follows = words[index + 1].text[0] if index + 1 < len(words) else ""
        return words[index].key in _MONTHS and follows.isdigit()

    streets = {
        k
        for index, word in enumerate(words)
        if word.key in _STREETS
        for start in range(max(0, index - 4), index)
        if words[start].text[0].isdigit()
        for k in range(start, index)
    }
    return [
        word.capital
        and index not in streets  # "5 N. Elm Street"
        and not _is_known(word.key)
        and word.text not in STATE_NAMES
        and word.text not in _CREDENTIALS
        and not is_date(index)
        for index, word in enumerate(words)
    ]


def _runs(words: Sequence[Word]) -> list[range]:
    """Capitalized words that stand next to each other, with "J." as a word."""
    runs: list[range] = []
    for index, word in enumerate(words):
        if not word.capital:
            continue
        joined = word.gap == " " or (
            word.gap == ". " and len(words[index - 1].text) == 1
        )
        if runs and runs[-1].stop == index and joined:
            runs[-1] = range(runs[-1].start, index + 1)
        else:
            runs.append(range(index, index + 1))
    return runs


def _has_signs(words: Sequence[Word]) -> bool:
    """A capitalized name next to a title, a credential, a job or "contact"."""
    unknown = _unknown(words)
    full = {
        i for run in _runs(words) if len(run) > 1 and any(unknown[k] for k in run)
        for i in run
    }  # fmt: skip

    def near(names: Iterable[int], index: int, before: int, after: int) -> bool:
        return any(index - before <= name <= index + after for name in names)

    single = [i for i, is_unknown in enumerate(unknown) if is_unknown]
    for index, word in enumerate(words):
        follows = words[index + 1] if index + 1 < len(words) else None
        if word.key in _HONORIFICS and follows:
            dotted = follows.gap.startswith(".")
            written = word.text.istitle() and follows.capital
            if (dotted or written) and not follows.text[0].isdigit():
                return True
        if word.text in _CREDENTIALS and near({*full, *single}, index, 2, 1):
            return True
        if word.key in _JOBS and (near(full, index, 6, 6) or near(single, index, 2, 2)):
            return True
        if word.key in _REACH and (
            near(full, index, 3, 6) or near(single, index, 0, 4)
        ):
            return True
        joined = follows and follows.gap == " "
        if word.key in _BEFORE_NAME and joined and index + 1 in {*full, *single}:
            return True
    return False


def _has_bare_name(words: Sequence[Word]) -> bool:
    """Two unknown words in a row. Too strict for a title or a rule."""
    unknown = _unknown(words)
    return any(
        unknown[i] and unknown[i + 1] for run in _runs(words) for i in run[:-1]
    )  # fmt: skip


def _touches_name(words: Sequence[Word], last: bool) -> bool:
    """Is the capitalized run at the end, or the start, not made of known words?"""
    unknown = _unknown(words)
    places = [i for i, word in enumerate(words) if not word.text[0].isdigit()]
    if not places:
        return False
    place = places[-1] if last else places[0]
    return any(place in run and any(unknown[i] for i in run) for run in _runs(words))


# Values


def is_address(value: str) -> bool:
    """A postal address in which every word has its place: a known word, the name of
    a street or building, or the city."""
    text = " ".join(plain(value).split())
    end = None
    for found in _ADDRESS_END.finditer(text):
        end = found if found.end() == len(text) else end
    if not end or "@" in text or "://" in text or PHONE.search(text):
        return False
    names, in_street, has_number = 0, False, False
    for word in _words(text[: end.start()]):
        # A name may not go on over a comma. "N." and "St." are no end.
        if names and word.gap.strip():
            return False
        if word.text[0].isdigit():
            if names or not _HOUSE_NUMBER.fullmatch(word.text):
                return False
            in_street = has_number = True
        elif word.key in _BUILDINGS or (in_street and word.key in _STREETS):
            if names > 3:
                return False
            names, in_street = 0, False
        elif word.key in _ADDRESS_WORDS or _is_known(word.key):
            if names:
                return False
        else:
            names += 1
    return has_number and names <= 2


def find_url(value: str, text: str) -> bool:
    """Is this https address written out on the page, and not cut there?"""
    if not value.startswith("https://") or "@" in value or not urlsplit(value).hostname:
        return False
    page = plain(text)
    for found in URL.finditer(page):
        whole = found[0].rstrip(".,;:!?)]}")
        rest = page[found.start() + len(whole) - 1 :]
        if whole == value and not _CUT_URL.match(rest):
            return True
    return False


class Offices:
    """The official hosts and pages of one state, and what they show to be an
    office's."""

    def __init__(self, urls: Iterable[str], texts: Iterable[str]) -> None:
        hosts = (urlsplit(url).hostname or "" for url in urls)
        self._hosts = {host.removeprefix("www.") for host in hosts} - {""}
        self._texts = [plain(text) for text in texts]
        # "OHFLAC" is no name when a page explains it: "... Certification (OHFLAC)".
        found = {name for text in self._texts for name in _EXPLAINED.findall(text)}
        self._acronym = re.compile(rf"\b(?:{'|'.join(sorted(found)) or '(?!)'})\b")

    def _words(self, text: str) -> list[Word]:
        text = URL.sub(" ; ", text)
        return _words(self._acronym.sub(lambda m: m[0].lower(), text))

    def is_official(self, host: str) -> bool:
        host = host.lower()
        return (
            host.endswith((".gov", ".us")) or host.removeprefix("www.") in self._hosts
        )

    def is_mailbox(self, value: str) -> bool:
        """An official mailbox whose name is made of office words and acronyms."""
        if not EMAIL.fullmatch(value):
            return False
        name, host = value.lower().split("@")
        return (
            self.is_official(host)
            and bool(_MAILBOX.fullmatch(name))
            and bool(re.search(_OFFICE_WORDS, name))
        )

    def is_contact_page(self, value: str) -> bool:
        """An official address whose every part is a known word, one of them contact."""
        url = urlsplit(value)
        path = re.sub(r"\.(?:html?|aspx|php)$", "", url.path.lower())
        words = re.findall(r"[^\W\d_]+", path)
        return (
            self.is_official(url.hostname or "")
            and "contact" in words
            and not url.query
            and all(_is_known(w) or re.fullmatch(_INITIALS, w) for w in words)
        )

    def is_office_phone(self, value: str) -> bool:
        """Is the number on a page, and never close to a sign of a person?"""

        def digits(number: str) -> str:
            return re.sub(r"\D", "", number)[-10:]  # without the 1 in front

        places = [
            self._is_personal(text, *found.span())
            for text in self._texts
            for found in PHONE.finditer(text)
            if digits(found[0]) == digits(value)
        ]
        return bool(places) and not any(places)

    def _is_personal(self, text: str, start: int, end: int) -> bool:
        first, last = max(0, start - _BEFORE), end + _AFTER
        while first and not text[first - 1].isspace():
            first -= 1
        while last < len(text) and not text[last].isspace():
            last += 1
        before, after = text[first:start], text[end:last]
        if _DIRECT.search(before[-_AFTER:]) or _DIRECT.search(after):
            return True
        parts = []
        for part in (before, after):
            part = self._without_mailboxes(part)
            if "@" in part:
                return True
            parts.append(self._words(part))
        return (
            any(_has_signs(words) or _has_bare_name(words) for words in parts)
            or _touches_name(parts[0], last=True)
            or _touches_name(parts[1], last=False)
            or any(word.key in _JOBS for word in parts[0][-4:])
        )

    def _without_mailboxes(self, text: str) -> str:
        return EMAIL.sub(lambda m: " ; " if self.is_mailbox(m[0]) else m[0], text)

    def shows_person(self, text: str, bare: bool = False) -> bool:
        """A name with a sign next to it, or a personal email or phone number.
        `bare` also refuses two unknown capitalized words in a row."""
        text = self._without_mailboxes(plain(text))
        if "@" in text or _HIDDEN_AT.search(text):
            return True
        if not all(self.is_office_phone(m[0]) for m in PHONE.finditer(text)):
            return True
        text = PHONE.sub(" ; ", text)
        words = self._words(text)
        return (
            bool(_LOCAL_PHONE.search(text))
            or _has_signs(words)
            or (bare and _has_bare_name(words))
        )

    # Contact fields

    def has_form(self, field: str, value: str) -> bool:
        """Does the value look like one of an office, whatever the page says?"""
        value = plain(value).strip()
        if field == "contact_email":
            return self.is_mailbox(value)
        if field == "contact_phone":
            return bool(PHONE.fullmatch(value))
        if field == "mailing_address":
            return is_address(value)
        return value.startswith("https://") and self.is_contact_page(value)

    def is_on_page(self, field: str, value: str, text: str) -> bool:
        """Is a value of the right form whole on this page? Not for addresses."""
        value, page = plain(value).strip(), plain(text)
        if field == "contact_email":
            return any(found[0] == value for found in EMAIL.finditer(page))
        if field == "contact_phone":
            return self.is_office_phone(value) and any(
                found[0] == value and not _NOT_VOICE.search(page[: found.start()])
                for found in PHONE.finditer(page)
            )
        return find_url(value, text)
