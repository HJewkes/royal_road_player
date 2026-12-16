"""Does a rendered take say its text? Whisper's words and the phones must agree it does not.

Neither signal is enough alone. Whisper spells invented names its own way, so its
word error rate flags correct takes; phone distance is too coarse on short words.
A take is flagged only when its number-aware word error rate reaches one cut and
the phones of a word Whisper misheard are at least another cut away from the text's.
"""

import re
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path

from src.config import get_settings
from src.validation.alignment import exact_matcher
from src.validation.defects import Token, _canon_tokens, tokenize
from src.validation.phonemes import (
    chunk_word_verdicts,
    clean_ipa,
    g2p,
    get_phoneme_recognizer,
    load_slice,
)
from src.validation.transcriber import WhisperTranscriber

# "1,200" is one number, but tokenize splits on the comma.
_DIGIT_GROUP_COMMA = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
# One slipped phone in a one- or two-letter word already reads as a large distance.
MIN_EVIDENCE_LETTERS = 3
# espeak gives one reading of a spelling, so "read" never meets "red" without the other.
_OTHER_READINGS: dict[str, tuple[str, ...]] = {"read": ("ɹɛd",), "lead": ("lɛd",)}


@dataclass(frozen=True, order=True)
class TakeScore:
    """How far a take is from its text. Lower is better; a flagged take loses to any other."""

    flagged: bool
    wer: float
    evidence: float
    heard: str = field(compare=False)
    misheard: tuple[str, ...] = field(compare=False)


class TakeChecker:
    """Scores takes against their texts with a transcriber and a phoneme recognizer."""

    def __init__(self, transcriber, recognizer, wer_cut: float, distance_cut: float):
        self._transcriber = transcriber
        self._recognizer = recognizer
        self.wer_cut = wer_cut
        self.distance_cut = distance_cut

    @classmethod
    def from_settings(cls) -> "TakeChecker":
        settings = get_settings()
        return cls(
            WhisperTranscriber(settings.chatterbox_check_model), get_phoneme_recognizer(),
            wer_cut=settings.chatterbox_check_wer, distance_cut=settings.chatterbox_check_phone_distance,
        )

    def score(self, takes: list[Path], texts: list[str]) -> list[TakeScore | None]:
        """A score per take, in order; None for one that could not be transcribed, which is not a pass.

        Only takes at or over the word error cut reach the recognizer, so the
        evidence of every other take is 0.
        """
        heard = self._transcriber.transcribe(takes)
        errors = [None if h is None else spoken_wer(text, h) for text, h in zip(texts, heard, strict=True)]
        suspects = [i for i, error in enumerate(errors) if error and error[0] >= self.wer_cut]
        evidence = self._phone_evidence(suspects, takes, texts, errors)
        return [
            None if error is None else self._score(error, evidence.get(i, 0.0), heard[i])
            for i, error in enumerate(errors)
        ]

    def release(self) -> None:
        """Free the transcriber's GPU memory."""
        self._transcriber.release()

    def _score(self, error: tuple[float, list[Token]], evidence: float, heard: str) -> TakeScore:
        wer, misheard = error
        flagged = wer >= self.wer_cut and evidence >= self.distance_cut
        return TakeScore(flagged, wer, evidence, heard, tuple(t.original for t in misheard))

    def _phone_evidence(self, suspects: list[int], takes, texts, errors) -> dict[int, float]:
        """Per suspect take, the largest phone distance over its misheard words."""
        if not suspects:
            return {}
        phones = self._recognizer.recognize_batch([load_slice(takes[i], None, None) for i in suspects])
        return {
            i: _largest_distance(texts[i], actual, errors[i][1])
            for i, actual in zip(suspects, phones, strict=True)
        }


def spoken_wer(text: str, heard: str) -> tuple[float, list[Token]]:
    """Word error rate of `heard` against `text`, and the source words misheard.

    Numbers compare by value, spelled-out initials as one word, and a run of words
    that sounds the same on both sides ("read" for "red") counts as correct.
    """
    source, spoken = _spoken_tokens(text), _spoken_tokens(heard)
    matcher = exact_matcher([t.norm for t in source], [t.norm for t in spoken])
    errors, misheard = 0, []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal" or _sounds_same(source[i1:i2], spoken[j1:j2]):
            continue
        errors += max(i2 - i1, j2 - j1)
        misheard.extend(source[i1:i2])
    return errors / max(1, len(source)), misheard


def _spoken_tokens(text: str) -> list[Token]:
    plain = _DIGIT_GROUP_COMMA.sub("", text.replace("’", "'"))
    tokens = [
        Token(t.original, t.norm.replace("'", ""), t.start) for t in _canon_tokens(tokenize(plain))
    ]
    return _join_initials(tokens)


def _join_initials(tokens: list[Token]) -> list[Token]:
    """Runs of single letters as one token, so "C. A." matches "CA"."""
    out = []
    for is_letter, run in groupby(tokens, key=lambda t: len(t.norm) == 1 and t.norm.isalpha()):
        letters = list(run)
        if is_letter:
            original = " ".join(t.original for t in letters)
            out.append(Token(original, "".join(t.norm for t in letters), letters[0].start))
        else:
            out.extend(letters)
    return out


def _is_number(token: Token) -> bool:
    return token.norm.startswith("#")


def _sounds_same(source: list[Token], spoken: list[Token]) -> bool:
    """Whether two runs of words, joined, are homophones: some reading of each has the same phones.

    Numbers never are: they match by value.
    """
    if any(_is_number(t) for t in source + spoken):
        return False
    a, b = ("".join(t.norm for t in side) for side in (source, spoken))
    return a == b or bool(_readings(a) & _readings(b))


def _readings(word: str) -> set[str]:
    return {p for p in (g2p(word), *map(clean_ipa, _OTHER_READINGS.get(word, ()))) if p}


def _largest_distance(text: str, phones: str, misheard: list[Token]) -> float:
    """Largest phone distance over the misheard words. A number's norm has no letters, so it never counts."""
    words = [t.original for t in misheard if sum(map(str.isalpha, t.norm)) >= MIN_EVIDENCE_LETTERS]
    return max((v["distance"] for v in chunk_word_verdicts(text, phones, words)), default=0.0)
