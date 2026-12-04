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
