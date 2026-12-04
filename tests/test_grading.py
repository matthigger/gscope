"""Evaluation exports, reading and saving grades, and rubric item edits."""
import csv

import pytest

from gscope import GradescopeError, Session, assignment
from gscope.cli import main

from fake_gs import FakeGradescope, Resp


def items():
    """Question 31 (negative scoring, 20 pts): three items."""
    return [{'id': 61, 'question_id': 31, 'description': 'Correct',
             'weight': '0.0', 'position': 0, 'group_id': None},
            {'id': 62, 'question_id': 31, 'description': 'Sign wrong.',
             'weight': '4.0', 'position': 1, 'group_id': None},
            {'id': 63, 'question_id': 31, 'description': 'Sign wrong.',
             'weight': '8.0', 'position': 2, 'group_id': None}]


@pytest.fixture
def gs():
    g = FakeGradescope()
    g.state['items'] = items()
    g.state['submissions'] = [
        {'id': 701, 'assignment': 21, 'batch_id': 1, 'user_ids': [501]},
        {'id': 702, 'assignment': 21, 'batch_id': 1, 'user_ids': [502]}]
    g.state['qsubs'] = {
        801: {'question': 31, 'submission': 701, 'applied': [62],
              'points': None, 'comments': None, 'grader': 778,
              'graded': True},
        802: {'question': 31, 'submission': 702, 'applied': [],
              'points': None, 'comments': None, 'grader': None,
              'graded': False}}
    return g


@pytest.fixture
def s(gs):
    return Session(http=gs)


@pytest.fixture
def cli(s, monkeypatch):
    monkeypatch.setattr(Session, 'from_env',
                        classmethod(lambda cls, *a, **k: s))


# ---- evaluations --------------------------------------------------------

def test_export_evaluations_keeps_rows_and_duplicate_columns(s):
    csvs = assignment.export_evaluations(s, 11, 21)
    assert list(csvs) == ['1_Bayes.csv']
    rows = csvs['1_Bayes.csv']
    assert rows[0][:2] == ['Assignment Submission ID',
                           'Question Submission ID']
    assert rows[0][9:12] == ['Correct', 'Sign wrong.', 'Sign wrong.']
    assert rows[1][:2] == ['701', '801'] and rows[1][9:12] == [
        'false', 'true', 'false']
    assert rows[1][7] == '16.0' and rows[1][5] == 'ada@x.edu'
    assert [r[0] for r in rows[3:] if r] == [
        'Point Values', 'Rubric Numbers', 'Scoring Method']


def test_export_evaluations_not_a_zip(gs, s, monkeypatch):
    monkeypatch.setattr(gs, 'export_evaluations',
                        lambda url, body, c, a: Resp(url, 200, '<html>'))
    with pytest.raises(GradescopeError, match='not a zip'):
        assignment.export_evaluations(s, 11, 21)


def test_cli_evaluations_writes_csvs(cli, tmp_path, capsys):
    out = tmp_path / 'eval'
    assert main(['evaluations', '11', '21', '-o', str(out)]) == 0
    assert '1_Bayes.csv: 2 submissions' in capsys.readouterr().out
    rows = list(csv.reader(open(out / '1_Bayes.csv', encoding='utf-8')))
    assert rows[2][:2] == ['702', '802']
