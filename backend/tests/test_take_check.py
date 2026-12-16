"""Tests for scoring takes by Whisper's words and the recognizer's phones together."""

from itertools import pairwise
from pathlib import Path

import pytest

from src.config import get_settings
from src.validation import take_check
from src.validation.phonemes import g2p
from src.validation.take_check import TakeChecker, TakeScore, spoken_wer

TEXT = "Marta Kell, C. A. forty-two"


class FakeTranscriber:
    def __init__(self, heard):
        self.heard = heard
        self.released = False

    def transcribe(self, paths):
        return [self.heard[path.stem] for path in paths]

    def release(self):
        self.released = True


class FakeRecognizer:
    """Reads back the phones of whatever sentence each take is said to speak."""

    def __init__(self, spoken=None):
        self.spoken = spoken or {}
        self.asked = []

    def recognize_batch(self, batch):
        self.asked.extend(batch)
        return [g2p(self.spoken[take]) for take in batch]


@pytest.fixture(autouse=True)
def takes_load_as_their_names(monkeypatch):
    monkeypatch.setattr(take_check, "load_slice", lambda path, start, end: path.stem)


def _score_one(text, heard, spoken, wer_cut=0.10, distance_cut=0.40):
    checker = TakeChecker(FakeTranscriber({"take": heard}), FakeRecognizer({"take": spoken}),
                          wer_cut, distance_cut)
    return checker.score([Path("take.wav")], [text])[0]


def _words(misheard):
    return [token.original for token in misheard]


def test_initials_and_numbers_written_differently_score_zero():
    assert spoken_wer(TEXT, "Marta Kell, CA 42") == (0.0, [])


@pytest.mark.parametrize("text, heard", [
    ("Focus: red. Nerve: red.", "Focus, read. Nerve, read."),
    ("I’m sure it wasn't", "I'm sure it wasnt"),
    ("It cost one thousand two hundred crowns", "It cost 1,200 crowns"),
    ("A hard-headed goalkeeper", "A hard headed goal keeper"),
])
def test_same_speech_spelled_differently_scores_zero(text, heard):
    assert spoken_wer(text, heard)[0] == 0.0


def test_misheard_words_are_named_and_counted_against_the_source_length():
    wer, misheard = spoken_wer("the kettle boiled over again", "the cattle truck boiled again")
    assert wer == pytest.approx(3 / 5)
    assert _words(misheard) == ["kettle", "over"]


def test_initials_beside_a_misheard_word_are_not_blamed_with_it():
    wer, misheard = spoken_wer(TEXT, "Marta Dobbs, CA 42")
    assert wer == pytest.approx(1 / 4)
    assert _words(misheard) == ["Kell"]


@pytest.mark.parametrize("text, heard", [
    ("the kettle boiled", "the cattle boiled"),
    ("Marta Kell", "Marta Kill"),
    ("they sit down", "they sat down"),
])
def test_word_heard_with_another_vowel_is_an_error(text, heard):
    assert spoken_wer(text, heard)[0] > 0


def test_wrong_number_beside_a_homophone_is_still_an_error():
    assert spoken_wer("she sold 13 red boats", "she sold 30 read boats")[0] > 0


def test_wrong_number_is_an_error_however_alike_it_sounds():
    wer, misheard = spoken_wer("she sold 13 boats", "she sold 30 boats")
    assert wer == pytest.approx(1 / 4)
    assert _words(misheard) == ["13"]


def test_misread_name_the_phones_agree_on_is_flagged():
    heard = "Carter Kell, CA 42"
    score = _score_one(TEXT, heard, spoken=heard)
    assert score.flagged
    assert 0.40 <= score.evidence < 0.70, "the case must sit under the XTTS short-word and name cuts"
    assert score.misheard == ("Marta",)
    assert score.heard == heard


def test_name_whisper_misspells_but_the_phones_confirm_is_not_flagged():
    score = _score_one(TEXT, "Carter Kell, CA 42", spoken=TEXT)
    assert score.wer >= 0.10
    assert not score.flagged


def test_score_exactly_at_both_cuts_is_flagged():
    heard = "Carter Kell, CA 42"
    score = _score_one(TEXT, heard, spoken=heard)
    at_cuts = {"wer_cut": score.wer, "distance_cut": score.evidence}
    assert _score_one(TEXT, heard, spoken=heard, **at_cuts).flagged


@pytest.mark.parametrize("over", ["wer_cut", "distance_cut"])
def test_score_under_either_cut_is_not_flagged(over):
    heard = "Carter Kell, CA 42"
    score = _score_one(TEXT, heard, spoken=heard)
    cuts = {"wer_cut": score.wer, "distance_cut": score.evidence}
    cuts[over] += 0.001
    assert not _score_one(TEXT, heard, spoken=heard, **cuts).flagged


def test_misread_number_alone_gives_no_phone_evidence():
    score = _score_one("she sold thirteen boats", "she sold seventy boats", spoken="she sold seventy boats")
    assert (score.flagged, score.evidence) == (False, 0.0)


def test_only_takes_over_the_word_cut_reach_the_recognizer_and_scores_keep_their_order():
    recognizer = FakeRecognizer({"bad": "Carter Kell"})
    heard = {"clean": "Marta Kell", "long": None, "bad": "Carter Kell"}
    checker = TakeChecker(FakeTranscriber(heard), recognizer, 0.10, 0.40)
    clean, unscored, bad = checker.score([Path(f"{name}.wav") for name in heard], ["Marta Kell"] * 3)
    assert recognizer.asked == ["bad"]
    assert unscored is None, "a take nobody heard is unscored, not clean"
    assert not clean.flagged and bad.flagged


def test_scores_order_by_flag_then_word_errors_then_evidence():
    def score(flagged, wer, evidence):
        return TakeScore(flagged, wer, evidence, heard="", misheard=())

    ranked = [score(False, 0.5, 0.0), score(True, 0.1, 0.9), score(True, 0.2, 0.4), score(True, 0.2, 0.5)]
    assert all(better < worse for better, worse in pairwise(ranked))


def test_checker_takes_its_model_and_cuts_from_settings(monkeypatch):
    settings = get_settings().model_copy(update={
        "chatterbox_check_model": "example/whisper", "chatterbox_check_wer": 0.07,
        "chatterbox_check_phone_distance": 0.33,
    })
    monkeypatch.setattr(take_check, "get_settings", lambda: settings)
    monkeypatch.setattr(take_check, "get_phoneme_recognizer", FakeRecognizer)
    checker = TakeChecker.from_settings()
    assert (checker.wer_cut, checker.distance_cut) == (0.07, 0.33)
    assert checker._transcriber.model_name == "example/whisper"


def test_release_frees_the_transcriber():
    transcriber = FakeTranscriber({})
    TakeChecker(transcriber, FakeRecognizer(), 0.10, 0.40).release()
    assert transcriber.released
