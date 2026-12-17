"""Onset/offset refinement on synthetic energy envelopes (10 ms frames)."""

import numpy as np

from whiscriber.engines.timing import refine_segments, speaker_for, tighten


def env(total_s, loud):
    """-70 dB silence with loud (-10 dB) spans [(start, end), ...]."""
    db = np.full(int(total_s * 100), -70.0)
    for a, b in loud:
        db[int(a * 100):int(b * 100)] = -10.0
    return db


def test_first_word_stretched_back_over_silence():
    # word placed 1.0-4.0 but sound only at 3.5-4.0
    db = env(6, [(3.5, 4.0), (4.1, 4.6)])
    s, e = tighten(db, 1.0, 4.0, "last")
    assert 3.4 <= s <= 3.5 and e == 4.0


def test_last_word_stretched_forward():
    db = env(6, [(1.0, 1.4)])
    s, e = tighten(db, 1.0, 3.5, "first")
    assert s == 1.0 and 1.4 <= e <= 1.5


def test_single_word_keeps_loudest_island():
    # a short tail of the previous speaker at the start, the real answer at the end
    db = env(6, [(1.0, 1.1), (2.6, 3.2)])
    db[100:110] = -30.0  # quieter tail
    s, e = tighten(db, 1.0, 3.2, "loudest")
    assert 2.5 <= s <= 2.6


def test_leaves_normal_words_alone():
    db = env(6, [(1.0, 1.8)])
    assert tighten(db, 1.0, 1.8, "last") is None  # no silence inside
    assert tighten(db, 1.0, 1.4, "last") is None  # short word


def test_soft_onset_kept():
    db = env(6, [(3.0, 3.5)])
    db[280:300] = -55.0  # breathy onset 15 dB above the -70 floor
    s, _ = tighten(db, 1.0, 3.5, "last")
    assert s <= 2.83


def test_refine_segments_and_speaker():
    db = env(10, [(2.0, 2.3), (5.5, 6.2)])
    turns = [{"start": 0.5, "end": 2.4, "speaker": "EXP"}, {"start": 5.4, "end": 6.3, "speaker": "CHILD"}]
    segs = [
        {"start": 2.0, "end": 2.3, "speaker": "EXP", "words": [{"start": 2.0, "end": 2.3, "speaker": "EXP"}]},
        # child's answer stretched back into the experimenter's turn -> labelled EXP
        {"start": 2.3, "end": 6.2, "speaker": "EXP", "words": [{"start": 2.3, "end": 6.2, "speaker": "EXP"}]},
    ]
    out, rep = refine_segments(segs, db, turns)
    assert out[0] == segs[0]
    assert 5.4 <= out[1]["start"] <= 5.5 and out[1]["speaker"] == "CHILD"
    assert rep.summary()["segments_changed"] == 1 and rep.summary()["speakers_changed"] == 1
    assert segs[1]["start"] == 2.3  # input not modified


def test_only_limits_changes():
    db = env(10, [(5.5, 6.2)])
    segs = [{"start": 2.3, "end": 6.2, "speaker": None, "words": [{"start": 2.3, "end": 6.2}]}]
    out, rep = refine_segments(segs, db, [], only=set())
    assert out == segs and not rep.changed


def test_quiet_child_after_loud_adult_tail():
    # pilot case: loud tail of the question at 15.3, silence, quiet child vocalising from 19.7,
    # word "First" stretched 15.3-21.86 by the aligner
    db = np.full(2500, -60.0)
    db[1530:1550] = 0.0  # loud adult tail
    db[1970:2130] = -28.0  # quiet child (32 dB above the floor)
    db[2140:2240] = -5.0  # "First place."
    s, e = tighten(db, 15.31, 21.86, "last")
    assert 19.6 <= s <= 19.7


def test_vocal_lead_in_extends_onset():
    db = np.full(3000, -60.0)
    db[1000:1500] = -10.0  # previous speaker 10-15 s
    db[1970:2160] = -28.0  # child hums from 19.7 s
    db[2168:2240] = -5.0  # first word at 21.68
    segs = [{"start": 10.0, "end": 15.0, "speaker": "A", "words": [{"start": 10.0, "end": 15.0}]},
            {"start": 21.68, "end": 22.4, "speaker": "B",
             "words": [{"start": 21.68, "end": 21.94}, {"start": 22.1, "end": 22.4}]}]
    # default: only a suggestion
    out, rep = refine_segments(segs, db, [])
    assert out[1]["start"] == 21.68 and 19.6 <= out[1]["vocal_onset"] <= 19.7
    assert rep.summary()["vocal_onset_suggestions"] == 1 and not rep.changed
    # apply mode moves the onset
    out, rep = refine_segments(segs, db, [], lead_in="apply")
    assert 19.6 <= out[1]["start"] <= 19.7
    assert out[1]["words"][0]["start"] == 21.68  # word timing itself unchanged
    # idempotent
    out2, rep2 = refine_segments(out, db, [], lead_in="apply")
    assert out2 == out and not rep2.changed


def test_lead_in_stops_at_previous_segment_and_noise():
    db = np.full(3000, -60.0)
    db[1000:2168] = -10.0  # previous speaker talks right up to the word
    db[2168:2240] = -5.0
    segs = [{"start": 10.0, "end": 21.5, "speaker": "A", "words": [{"start": 10.0, "end": 21.5}]},
            {"start": 21.68, "end": 22.4, "speaker": "B", "words": [{"start": 21.68, "end": 22.4}]}]
    out, _ = refine_segments(segs, db, [], lead_in="apply")
    assert out[1]["start"] >= 21.6
    # constant background noise (no quiet floor) -> nothing to extend
    noisy = np.full(3000, -20.0)
    noisy[2168:2240] = -5.0
    out, rep = refine_segments(segs[1:], noisy, [], lead_in="apply")
    assert out[0]["start"] == 21.68


def test_speaker_for_nearest():
    turns = [{"start": 1.0, "end": 2.0, "speaker": "A"}]
    assert speaker_for(2.1, 2.4, turns) == "A"
    assert speaker_for(3.0, 3.5, turns) is None
