"""Evaluation exports, reading and saving grades, and rubric item edits."""
import csv
import json

import pytest

from gscope import GradescopeError, Session, assignment, grading, rubric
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


# ---- unsafe zip member names --------------------------------------------

def zip_of(names):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for n in names:
            z.writestr(n, 'Assignment Submission ID,Question Submission ID\n')
    return buf.getvalue()


@pytest.fixture
def serve_zip(gs, monkeypatch):
    def serve(names):
        body = zip_of(names)
        monkeypatch.setattr(gs, 'export_evaluations',
                            lambda url, b, c, a: Resp(url, 200,
                                                      content=body))
    return serve


@pytest.mark.parametrize('member,name', [
    ('../evil.csv', 'evil.csv'), ('a/../../x.csv', 'x.csv'),
    ('C:\\x.csv', 'x.csv'), ('/abs/y.csv', 'y.csv'), ('dir\\z.csv', 'z.csv')])
def test_export_evaluations_keeps_only_the_base_name(s, serve_zip, member,
                                                      name):
    serve_zip([member])
    assert list(assignment.export_evaluations(s, 11, 21)) == [name]


def test_export_evaluations_skips_unsafe_names(s, serve_zip):
    serve_zip(['C:x.csv', 'a/..', 'ok.csv'])
    assert list(assignment.export_evaluations(s, 11, 21)) == ['ok.csv']


def test_export_evaluations_refuses_duplicate_base_names(s, serve_zip):
    serve_zip(['a/1_Q.csv', 'b/1_Q.csv'])
    with pytest.raises(GradescopeError, match="two files named '1_Q.csv'"):
        assignment.export_evaluations(s, 11, 21)


@pytest.mark.parametrize('name', ['../evil.csv', 'a/../../x.csv',
                                  'C:\\x.csv'])
def test_cli_evaluations_refuses_to_write_outside_dir(cli, tmp_path,
                                                      monkeypatch, capsys,
                                                      name):
    monkeypatch.setattr(assignment, 'export_evaluations',
                        lambda s, c, a: {name: [['x']]})
    out = tmp_path / 'eval'
    assert main(['evaluations', '11', '21', '-o', str(out)]) == 1
    assert 'refusing to write' in capsys.readouterr().err
    assert list(tmp_path.rglob('*.csv')) == []


# ---- reading and saving grades ------------------------------------------

def saves(gs):
    return [c for c in gs.writes() if c[1].endswith('/save_grade')]


def test_read_grade(s):
    g = grading.read(s, 11, 31, 801)
    assert (g.id, g.question_id, g.submission_id) == (801, 31, 701)
    assert (g.graded, g.score, g.applied, g.grader_id) == (
        True, 16.0, [62], 778)
    assert (g.points, g.comment, g.scoring_type) == (
        None, None, 'negative')
    assert [i.id for i in g.rubric] == [61, 62, 63]
    assert g.pages[0] == {'number': 1, 'url': 'https://s3.example/p1.jpg'}
    u = grading.read(s, 11, 31, 802)
    assert (u.graded, u.score, u.applied, u.grader_id) == (
        False, None, [], None)


def test_read_unknown_qsub(s):
    with pytest.raises(GradescopeError, match='HTTP 404'):
        grading.read(s, 11, 31, 999)


def test_save_items_only_sends_every_item_and_keeps_the_rest(gs, s):
    gs.state['qsubs'][801].update(points='1.0', comments='see page 2')
    g = grading.read(s, 11, 31, 801)
    got = grading.save(s, 11, 31, 801, items=[63], expect=g)
    (call,) = saves(gs)
    assert call[2] == {
        'rubric_items': {'61': {'score': 'false'}, '62': {'score': 'false'},
                         '63': {'score': 'true'}},
        'question_submission_evaluation': {'points': 1.0,
                                           'comments': 'see page 2'}}
    assert call[3]['Referer'].endswith('/submissions/801/grade')
    assert (got.applied, got.points, got.comment, got.score) == (
        [63], 1.0, 'see page 2', 13.0)
    assert got.grader_id == 777


def test_save_narrow_payload_matches_items_only_grading(gs, s):
    grading.save(s, 11, 31, 802, items=[61])
    (call,) = saves(gs)
    assert call[2]['question_submission_evaluation'] == {
        'points': None, 'comments': None}
    assert grading.read(s, 11, 31, 802).score == 20.0


def test_save_adjustment_and_comment(gs, s):
    got = grading.save(s, 11, 31, 802, items=[], points=-2.5,
                       comment='Units missing.')
    assert (got.applied, got.points, got.comment, got.score) == (
        [], -2.5, 'Units missing.', 17.5)
    got = grading.save(s, 11, 31, 802, points=0, comment='')
    assert (got.points or 0, got.comment or '') == (0, '')
    assert len(saves(gs)) == 2


def test_save_nothing_to_change_writes_nothing(gs, s):
    g = grading.save(s, 11, 31, 801, items=[62])
    assert gs.writes() == [] and g.score == 16.0


def test_save_marks_an_ungraded_submission_graded(gs, s):
    assert grading.save(s, 11, 31, 802).graded
    assert len(saves(gs)) == 1


def test_save_refuses_when_grade_changed_since_read(gs, s):
    g = grading.read(s, 11, 31, 801)
    gs.state['qsubs'][801]['applied'] = [63]
    with pytest.raises(ValueError, match='changed since it was read'):
        grading.save(s, 11, 31, 801, items=[61], expect=g)
    assert gs.writes() == []


def test_save_refuses_unknown_items(gs, s):
    with pytest.raises(ValueError, match='no rubric items \\[99\\]'):
        grading.save(s, 11, 31, 801, items=[62, 99])
    assert gs.writes() == []


def test_save_read_back_mismatch(gs, s):
    gs.state['on_save'] = lambda g: g.update(comments=None)
    with pytest.raises(GradescopeError, match='reads back'):
        grading.save(s, 11, 31, 801, comment='Check step 2.')


def test_cli_grade_show(cli, capsys):
    assert main(['grade', 'show', '11', '31', '801']) == 0
    out = capsys.readouterr().out
    assert '801 (question 31, submission 701): 16 pts, grader 778' in out
    assert '[x] 62  -4  Sign wrong.' in out and '[ ] 63  -8' in out
    assert main(['grade', 'show', '11', '31', '801', '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['applied'] == [62] and d['rubric'][1]['id'] == 62


def test_cli_grade_save(gs, cli, capsys):
    args = ['grade', 'save', '11', '31', '801', '--items', '61',
            '--comment', 'Nice.']
    assert main(args) == 0
    assert gs.writes() == []
    out = capsys.readouterr().out
    assert 'save:' in out and 'comment: Nice.' in out and 'dry run' in out
    assert main(args + ['--apply']) == 0
    out = capsys.readouterr().out
    assert 'saved; read back:' in out and ': 20 pts, grader 777' in out
    assert main(args + ['--apply']) == 0
    assert 'already saved' in capsys.readouterr().out
    assert len(saves(gs)) == 1
    assert main(['grade', 'save', '11', '31', '801', '--items', '',
                 '--apply']) == 0
    assert grading.read(Session(http=gs), 11, 31, 801).applied == []
    assert main(['grade', 'save', '11', '31', '801', '--items', '5',
                 '--apply']) == 1
    assert 'no rubric items [5]' in capsys.readouterr().err


# ---- rubric item edits ----------------------------------------------------

def test_edit_item_text_and_points_read_back(gs, s):
    it = rubric.edit_item(s, 11, 21, 62, 'Sign wrong (one place).', -3)
    (call,) = gs.writes()
    assert call[1] == '/courses/11/questions/31/rubric/update_entries'
    assert call[2]['rubric_items'] == {
        '62': {'description': 'Sign wrong (one place).', 'weight': 3.0}}
    assert (it.description, it.weight) == ('Sign wrong (one place).', 3.0)


def test_edit_item_keeps_what_is_not_given(gs, s):
    assert rubric.edit_item(s, 11, 21, 63, points=-6).description == \
        'Sign wrong.'
    assert rubric.edit_item(s, 11, 21, 63, points=-6).weight == 6.0
    assert len(gs.writes()) == 1


@pytest.mark.parametrize('kw,err', [
    ({}, ValueError), ({'description': ' '}, ValueError)])
def test_edit_item_refusals(gs, s, kw, err):
    with pytest.raises(err):
        rubric.edit_item(s, 11, 21, 62, **kw)
    with pytest.raises(KeyError, match='no rubric item 99'):
        rubric.edit_item(s, 11, 21, 99, points=-1)
    assert gs.writes() == []


def test_edit_item_read_back_mismatch(gs, s, monkeypatch):
    monkeypatch.setattr(gs, 'update', lambda url, body, c, q: Resp(url, 200,
                                                                   '{}'))
    with pytest.raises(GradescopeError, match='reads back'):
        rubric.edit_item(s, 11, 21, 62, points=-5)


def test_cli_rubric_edit(gs, cli, capsys):
    args = ['rubric', 'edit', '11', '21', '62', '--points', '-5']
    assert main(args) == 0
    assert gs.writes() == []
    out = capsys.readouterr().out
    assert 'now  -4  Sign wrong.' in out and 'new  -5  Sign wrong.' in out
    assert main(args + ['--apply']) == 0
    assert 'read back and verified' in capsys.readouterr().out
    assert gs.state['items'][1]['weight'] == '5.0'
    assert main(['rubric', 'edit', '11', '21', '99', '--text', 'x']) == 1
    assert 'no rubric item 99' in capsys.readouterr().err
    assert main(['rubric', 'edit', '11', '21', '62']) == 1
    assert 'give --text' in capsys.readouterr().err
