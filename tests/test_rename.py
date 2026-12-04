"""Assignment renames: the Settings-form round trip, the map planner and the CLI."""
import pytest

from gscope import GradescopeError, Session, assignment, course
from gscope.cli import main
from gscope.session import Page

from fake_gs import CSRF, FakeGradescope


@pytest.fixture
def gs():
    return FakeGradescope()


@pytest.fixture
def s(gs):
    return Session(http=gs)


@pytest.fixture
def cli(s, monkeypatch):
    monkeypatch.setattr(Session, 'from_env', classmethod(lambda cls, *a, **k: s))


def patches(gs):
    return [c for c in gs.writes() if isinstance(c[2], dict) and c[2].get('_method') == 'patch']


def test_form_reads_successful_controls_only(s):
    fields = s.page('/courses/11/assignments/21/edit').form('assignment_form')
    names = [k for k, _ in fields]
    assert 'template_pdf' not in names
    assert 'assignment[time_limit_in_minutes]' not in names
    assert ('assignment[rubric_locking_setting]', 'all_edit') in fields
    assert names.count('assignment[rubric_locking_setting]') == 1
    assert ('assignment[ignored_files]', '*.pyc') in fields
    assert ('assignment[autograder_timeout]', '600') in fields
    assert ('authenticity_token', CSRF) in fields
    with pytest.raises(GradescopeError):
        Page('u', '<form id="other"></form>').form('assignment_form')


def test_rails_checkbox_keeps_hidden_then_checked_value(gs, s):
    gs.state['assignments'][21]['settings'] = {
        'submissions_anonymized': '1', 'rubric_locking_setting': 'no_edit',
        'ignored_files': '', 'autograder_timeout': '1200'}
    fields = s.page('/courses/11/assignments/21/edit').form('assignment_form')
    assert [v for k, v in fields if k == 'assignment[submissions_anonymized]'] == ['0', '1']
    assert ('assignment[autograder_timeout]', '1200') in fields


def test_rename_resubmits_every_field_with_only_the_title_changed(gs, s):
    before = s.page('/courses/11/assignments/21/edit').form('assignment_form')
    settings = dict(gs.state['assignments'][21]['settings'])
    assignment.rename(s, 11, 21, 'quiz1a_q1_bayes', expect='quiz1a_q1')
    (call,) = patches(gs)
    assert call[1] == '/courses/11/assignments/21'
    sent = call[2].pairs
    assert sent == [(k, 'quiz1a_q1_bayes' if k == 'assignment[title]' else v) for k, v in before]
    assert gs.state['assignments'][21]['title'] == 'quiz1a_q1_bayes'
    assert gs.state['assignments'][21]['settings'] == settings


def test_rename_version_set_member(gs, s):
    assignment.rename(s, 11, 23, 'quiz0b_q1_new')
    a = gs.state['assignments'][23]
    assert (a['title'], a['container']) == ('quiz0b_q1_new', 41)


def test_rename_dated_assignment_resubmits_its_dates(gs, s):
    assignment.rename(s, 11, 24, 'hw1_survey_renamed')
    sent = dict(patches(gs)[0][2].pairs)
    assert sent['assignment[release_date_string]'] == '2026-09-18T08:14'
    assert sent['assignment[due_date_string]'] == '2026-09-29T23:59'
    assert gs.state['assignments'][24]['dates']['dueDate'] == '2026-09-29T23:59'


def test_rename_refuses_wrong_expected_title_and_writes_nothing(gs, s):
    with pytest.raises(ValueError, match='not'):
        assignment.rename(s, 11, 21, 'x', expect='quiz9z')
    with pytest.raises(ValueError, match='already titled'):
        assignment.rename(s, 11, 21, 'quiz1a_q1')
    assert gs.writes() == []


def test_rename_raises_when_title_does_not_take(gs, s):
    gs.state['ignore_title'] = True
    with pytest.raises(GradescopeError, match='reads back'):
        assignment.rename(s, 11, 21, 'quiz1a_q1_bayes')


@pytest.mark.parametrize('side_effect,what', [
    (lambda a: a['settings'].update(submissions_anonymized='1'), 'form'),
    (lambda a: a.update(published=True), 'row'),
    (lambda a: a['regrade'].update(end=''), 'regrade'),
    (lambda a: a.setdefault('dates', {}).update(releaseDate='2026-01-01T00:00'), 'dates'),
])
def test_rename_raises_when_anything_else_changes(gs, s, side_effect, what):
    gs.state['on_patch'] = side_effect
    with pytest.raises(GradescopeError, match=f'so did {what}'):
        assignment.rename(s, 11, 21, 'quiz1a_q1_bayes')


def test_assignment_table_includes_version_set_members(s):
    infos, sets = course.assignment_table(s, 11)
    assert 23 in [a.id for a in infos]
    # assignments() lists what the dashboard leaves out, so setup and
    # rubric title lookups see version-set members too.
    assert [a.id for a in course.assignments(s, 11)] == [a.id for a in infos]
    assert [(v.id, v.title, v.assignment_ids) for v in sets] == [(41, 'quiz0_q1', [23])]


def test_read_rename_map(tmp_path):
    p = tmp_path / 'm.tsv'
    p.write_text('old\tnew\n# note\n\nquiz1a_q1\tquiz1a_q1_bayes\n quiz0b_q1 \t quiz0b_q1_x\n')
    assert course.read_rename_map(p) == [('quiz1a_q1', 'quiz1a_q1_bayes'),
                                         ('quiz0b_q1', 'quiz0b_q1_x')]
    p.write_text('quiz1a_q1 quiz1a_q1_bayes\n')
    with pytest.raises(ValueError, match='m.tsv:1'):
        course.read_rename_map(p)


@pytest.mark.parametrize('pairs,msg', [
    ([('nope', 'x')], "no assignment titled 'nope'"),
    ([('quiz1a_q1', 'quiz1a_q2')], "'quiz1a_q2' already exists"),
    ([('quiz1a_q1', 'quiz0_q1')], "'quiz0_q1' already exists"),
    ([('quiz1a_q1', 'a'), ('quiz1a_q2', 'a')], "'a' is given 2 times"),
    ([('quiz1a_q1', 'a'), ('quiz1a_q1', 'b')], "'quiz1a_q1' is listed 2 times"),
])
def test_plan_refusals(s, pairs, msg):
    with pytest.raises(ValueError, match=msg):
        course.plan_renames(s, 11, pairs)


def test_plan_refuses_ambiguous_old_title(gs, s):
    gs.state['assignments'][22]['title'] = 'quiz1a_q1'
    with pytest.raises(ValueError, match="2 assignments titled 'quiz1a_q1' \\(21, 22\\)"):
        course.plan_renames(s, 11, [('quiz1a_q1', 'x')])


def _map(tmp_path, text):
    p = tmp_path / 'map.tsv'
    p.write_text(text)
    return str(p)


def test_cli_dry_run_writes_nothing(gs, cli, tmp_path, capsys):
    m = _map(tmp_path, 'quiz1a_q1\tquiz1a_q1_bayes\nquiz0b_q1\tquiz0b_q1_x\n')
    assert main(['rename', '11', m]) == 0
    assert gs.writes() == []
    out = capsys.readouterr().out
    assert '21  quiz1a_q1 -> quiz1a_q1_bayes' in out
    assert '23  quiz0b_q1 -> quiz0b_q1_x  [quiz0_q1, Version B]' in out
    assert 'dry run: would rename 2 assignments' in out


def test_cli_refusal_writes_nothing(gs, cli, tmp_path, capsys):
    m = _map(tmp_path, 'quiz1a_q1\tquiz1a_q1_bayes\nmissing\tx\n')
    assert main(['rename', '11', m, '--apply']) == 1
    assert gs.writes() == []
    assert "no assignment titled 'missing'" in capsys.readouterr().err


def test_cli_apply_renames_and_reads_back(gs, cli, tmp_path, capsys):
    m = _map(tmp_path, 'quiz1a_q1\tquiz1a_q1_bayes\nquiz0b_q1\tquiz0b_q1_x\n')
    assert main(['rename', '11', m, '--apply']) == 0
    assert len(patches(gs)) == 2
    assert [gs.state['assignments'][k]['title'] for k in (21, 23)] == ['quiz1a_q1_bayes', 'quiz0b_q1_x']
    assert 'renamed 2 assignments' in capsys.readouterr().out
