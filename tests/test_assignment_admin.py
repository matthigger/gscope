"""Version sets and regrade windows, against the fake."""
import pytest

from gscope import GradescopeError, Session, assignment, course
from gscope.cli import main

from fake_gs import FakeGradescope


@pytest.fixture
def gs():
    return FakeGradescope()


@pytest.fixture
def s(gs):
    return Session(http=gs)


@pytest.fixture
def cli(s, monkeypatch):
    monkeypatch.setattr(Session, 'from_env',
                        classmethod(lambda cls, *a, **k: s))


# ---- version sets -------------------------------------------------------

def test_create_version_set_posts_json_and_reads_back(gs, s):
    v = course.create_version_set(s, 11, 'quiz1_q1', [21, 22])
    (call,) = gs.writes()
    assert call[1] == '/courses/11/assignment_containers'
    assert call[2] == {'title': 'quiz1_q1', 'assignment_ids': [21, 22]}
    assert (v.title, sorted(v.assignment_ids)) == ('quiz1_q1', [21, 22])
    _, sets = course.assignment_table(s, 11)
    assert [x.title for x in sets] == ['quiz0_q1', 'quiz1_q1']


@pytest.mark.parametrize('title,ids,msg', [
    ('quiz0_q1', [21], "'quiz0_q1' already exists"),
    ('new', [21, 21], 'listed 2 times'),
    ('new', [99], 'not in course 11'),
    ('new', [23], "already in set 'quiz0_q1'"),
    ('new', [], 'no assignments'),
    (' ', [21], 'title is empty'),
])
def test_version_set_refusals_write_nothing(gs, s, title, ids, msg):
    with pytest.raises(ValueError, match=msg):
        course.create_version_set(s, 11, title, ids)
    assert gs.writes() == []


def test_version_set_read_back_mismatch(gs, s):
    gs.state['on_container'] = lambda ids: ids[:1]
    with pytest.raises(GradescopeError, match='reads back'):
        course.create_version_set(s, 11, 'quiz1_q1', [21, 22])


def test_cli_version_set_dry_run_then_apply(gs, cli, capsys):
    assert main(['assignment', 'version-set', '11', 'quiz1_q1',
                 '21', '22']) == 0
    assert gs.writes() == []
    out = capsys.readouterr().out
    assert '21  quiz1a_q1' in out and 'dry run: would group 2' in out
    assert main(['assignment', 'version-set', '11', 'quiz1_q1',
                 '21', '22', '--apply']) == 0
    assert 'created version set' in capsys.readouterr().out
    assert main(['assignment', 'version-set', '11', 'quiz1_q1',
                 '21', '--apply']) == 1
    assert 'already' in capsys.readouterr().err


# ---- regrade window ----------------------------------------------------

def regrade_posts(gs):
    return [c for c in gs.writes()
            if 'assignment[regrade_request_end_string]' in (c[2] or {})]


def test_set_regrade_window_resubmits_form_and_reads_back(gs, s):
    assert assignment.regrade_window(s, 11, 21) == (
        True, '', '2026-12-16T23:59')
    got = assignment.set_regrade_window(s, 11, 21, '2026-12-20T23:59')
    assert got == (True, '', '2026-12-20T23:59')
    (call,) = regrade_posts(gs)
    assert call[1] == '/courses/11/assignments/21'
    pairs = call[2].pairs
    assert ('_method', 'patch') in pairs
    assert [v for k, v in pairs
            if k == 'assignment[regrades_enabled]'] == ['0', '1']
    assert ('assignment[regrade_request_start_string]', '') in pairs


def test_set_regrade_window_turns_regrades_on(gs, s):
    gs.state['assignments'][21]['regrade'] = {
        'enabled': False, 'start': '', 'end': ''}
    assert assignment.regrade_window(s, 11, 21) == (False, '', '')
    got = assignment.set_regrade_window(s, 11, 21, '2026-12-20T23:59',
                                        start='2026-12-10T08:00')
    assert got == (True, '2026-12-10T08:00', '2026-12-20T23:59')


def test_set_regrade_window_already_set_writes_nothing(gs, s):
    assignment.set_regrade_window(s, 11, 21, '2026-12-16T23:59')
    assert gs.writes() == []


@pytest.mark.parametrize('start,end,msg', [
    ('', '12/20/2026', 'not YYYY-MM-DDTHH:MM'),
    ('2026-12-21T00:00', '2026-12-20T23:59', 'after end'),
])
def test_set_regrade_window_rejects_bad_dates(gs, s, start, end, msg):
    with pytest.raises(ValueError, match=msg):
        assignment.set_regrade_window(s, 11, 21, end, start)
    assert gs.writes() == []


@pytest.mark.parametrize('side_effect,match', [
    (lambda a: a['regrade'].update(end='2026-12-16T23:59'), 'reads back'),
    (lambda a: a.update(published=True), 'row changed too'),
    (lambda a: a.update(title='other'), 'title changed too'),
])
def test_set_regrade_window_mismatch(gs, s, side_effect, match):
    gs.state['on_patch'] = side_effect
    with pytest.raises(GradescopeError, match=match):
        assignment.set_regrade_window(s, 11, 21, '2026-12-20T23:59')


def test_cli_regrade_window(gs, cli, capsys):
    args = ['assignment', 'regrade-window', '11', '21', '22',
            '--end', '2026-12-20T23:59']
    assert main(args) == 0
    assert gs.writes() == []
    out = capsys.readouterr().out
    assert '21  on, - to 2026-12-16T23:59  ->  on, - to 2026-12-20T23:59' \
        in out
    assert 'dry run' in out
    assert main(args + ['--apply']) == 0
    assert len(regrade_posts(gs)) == 2
    assert 'read back' in capsys.readouterr().out
    assert main(args + ['--apply']) == 0
    assert len(regrade_posts(gs)) == 2
    assert 'already on' in capsys.readouterr().out
    assert main(['assignment', 'regrade-window', '11', '21',
                 '--end', 'tomorrow']) == 1
    assert 'not YYYY-MM-DDTHH:MM' in capsys.readouterr().err
