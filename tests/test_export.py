"""M4 export: answer tables, transcripts, ELAN."""

import csv

from whiscriber.export import export_project
from whiscriber.project.editing import TranscriptEditor
from whiscriber.project.questions import parse_questions_text

from .test_editing import part  # noqa: F401  (fixture)


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_export(part, tmp_path):  # noqa: F811
    proj = part.project
    proj.settings.questions = parse_questions_text("What do cows drink?\nWho is the fourth player?\nHow old are you?")
    proj.save()
    ed = TranscriptEditor(part, "MK")
    ed.code_answer("s0002", "Q1")
    TranscriptEditor(part, "MK").set_outcome("Q2", "not_asked")
    TranscriptEditor(part, "MK").set_participant_id("CB101")
    TranscriptEditor(part, "MK").set_role("SPEAKER_01", "Participant")

    r = export_project(proj)
    assert r.participants == 1 and (r.folder / "answers.xlsx").exists()

    wide = read_csv(r.folder / "answers_wide.csv")
    assert wide[0]["participant_id"] == "CB101"
    assert wide[0]["Q1_answer"] == "Milk." and wide[0]["Q1_outcome"] == "answered"
    assert wide[0]["Q1_answer_onset_s"] == "4.0" and wide[0]["Q1_answer_offset_s"] == "4.5"
    assert wide[0]["Q1_coding"] == "manual" and wide[0]["Q1_coded_by"] == "MK"
    assert wide[0]["Q2_outcome"] == "not asked" and wide[0]["Q3_outcome"] == ""

    long = read_csv(r.folder / "answers_long.csv")
    assert [row["outcome"] for row in long] == ["answered", "not asked", "not coded"]
    assert long[0]["question"] == "What do cows drink?" and long[0]["answer_onset"] == "0:04.000"
    assert long[0]["coding"] == "manual" and long[0]["source"] == "manual"

    tr = read_csv(r.folder / "transcripts" / "CB101_P01.csv")
    assert tr[1]["speaker"] == "Participant" and tr[1]["answer_to"] == "Q1"
    txt = (r.folder / "transcripts" / "CB101_P01.txt").read_text(encoding="utf-8-sig")
    assert "Participant: Milk.   <Q1>" in txt
    srt = (r.folder / "transcripts" / "CB101_P01.srt").read_text(encoding="utf-8")
    assert "00:00:04,000 --> 00:00:04,500" in srt

    from pympi.Elan import Eaf

    eaf = Eaf(str(r.folder / "transcripts" / "CB101_P01.eaf"))
    assert "Participant" in eaf.tiers and "Answers" in eaf.tiers and "default" not in eaf.tiers
    assert eaf.get_annotation_data_for_tier("Answers") == [(4000, 4500, "Q1: Milk.")]

    from openpyxl import load_workbook

    wb = load_workbook(r.folder / "answers.xlsx")
    assert wb.sheetnames == ["Answers (wide)", "Answers (long)", "Questions", "Export info"]
    assert wb["Answers (wide)"]["A2"].value == "CB101"

    # a second export goes to a new folder; project data unchanged
    before = part.transcript_path.read_bytes()
    import time

    time.sleep(1.1)
    r2 = export_project(proj)
    assert r2.folder != r.folder and part.transcript_path.read_bytes() == before


def test_export_options(part):  # noqa: F811
    import json

    from whiscriber.export import ExportOptions
    from whiscriber.project.targets import parse_targets_text

    proj = part.project
    proj.settings.questions = parse_questions_text("What do cows drink?\nHow old are you?")
    proj.settings.targets = parse_targets_text("milk")
    proj.save()
    TranscriptEditor(part, "MK").code_answer("s0002", "Q1")
    TranscriptEditor(part, "MK").set_role("SPEAKER_01", "Participant")

    opt = ExportOptions.from_dict({"answers": False, "targets": False, "all_words": True,
                                   "formats": ["textgrid", "json", "nonsense"]})
    assert opt.formats == ("json", "textgrid")
    r = export_project(proj, options=opt)
    assert sorted(f.name for f in r.files) == ["P01.TextGrid", "P01.json", "export_info.json", "transcript_words.csv"]

    words = read_csv(r.folder / "transcript_words.csv")
    assert len(words) == 6 and words[2]["word"] == "cows" and words[2]["onset_s"] == "1.7"
    assert (words[4]["word"], words[4]["answer_to"], words[4]["target"], words[4]["speaker"]) == ("Milk.", "Q1", "milk", "Participant")
    assert words[5]["answer_to"] == "" and words[5]["target"] == "milk"

    data = json.loads((r.folder / "transcripts" / "P01.json").read_text(encoding="utf-8"))
    assert data["segments"][1]["words"] == [{"text": "Milk.", "start": 4.0, "end": 4.5, "speaker": "Participant"}]
    assert data["answers"][0]["answer"] == "Milk." and data["answers"][0]["answer_onset_s"] == 4.0
    assert [h["onset_s"] for h in data["target_words"]] == [4.0, 5.0]

    tg = (r.folder / "transcripts" / "P01.TextGrid").read_text(encoding="utf-8")
    assert tg.startswith('File type = "ooTextFile"') and "xmax = 10.0" in tg and "size = 6" in tg
    for name in ("SPEAKER_00", "Participant", "SPEAKER_02", "words", "answers", "target words"):
        assert f'name = "{name}"' in tg
    # the Participant tier: silence, the answer, silence
    part_tier = tg.split('name = "Participant"')[1].split("item [")[0]
    assert "intervals: size = 3" in part_tier and 'xmin = 4.0\n            xmax = 4.5\n            text = "Milk."' in part_tier
    assert json.loads((r.folder / "export_info.json").read_text(encoding="utf-8"))["options"]["formats"] == ["json", "textgrid"]

    # filters: nothing is reviewed yet; an unchecked suggestion counts as not coded
    import time

    time.sleep(1.1)
    r = export_project(proj, options=ExportOptions(only_reviewed=True))
    assert r.participants == 0 and r.not_reviewed == ["P01"] and read_csv(r.folder / "answers_wide.csv") == []
    flags = part.flags()
    flags.answers["Q1"].status = "llm_suggested"
    from whiscriber.project.store import write_json_atomic

    write_json_atomic(part.flags_path, flags)
    time.sleep(1.1)
    r = export_project(proj, options=ExportOptions(checked_only=True, formats=()))
    assert read_csv(r.folder / "answers_long.csv")[0]["outcome"] == "not coded" and not (r.folder / "transcripts").exists()
