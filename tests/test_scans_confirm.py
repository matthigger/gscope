"""Confirming unsplit scan batches, and one-submission uploads."""
import pytest

from gscope import GradescopeError, Session, scans, submissions
from gscope.cli import main

from fake_gs import FakeGradescope


@pytest.fixture
def gs():
    g = FakeGradescope()
    g.state['split_into'] = 0
    return g


@pytest.fixture
def s(gs):
    return Session(http=gs)


@pytest.fixture
def cli(s, monkeypatch):
    monkeypatch.setattr(Session, 'from_env',
                        classmethod(lambda cls, *a, **k: s))


@pytest.fixture
def pdf(tmp_path):
    f = tmp_path / 'one_student.pdf'
    f.write_bytes(b'%PDF')
    return f


def test_confirm_split_single_submission_keeps_rotations(gs, s, pdf):
    b = scans.upload(s, 11, 21, pdf)
    assert scans.batch(s, 11, 21, b.id).needs_manual_split
    after = scans.confirm_split(s, 11, 21, b.id)
    assert after.num_submissions == 1
    (sent,) = gs.state['page_infos']
    assert sent == [[{'number': 1, 'deleted': False, 'rotation': 0},
                     {'number': 2, 'deleted': False, 'rotation': 0},
                     {'number': 3, 'deleted': False, 'rotation': 180},
                     {'number': 4, 'deleted': False, 'rotation': 0}]]


def test_confirm_split_groups(gs, s, pdf):
    b = scans.upload(s, 11, 21, pdf)
    assert scans.confirm_split(s, 11, 21, b.id, [[0], [3, 2]]) \
        .num_submissions == 2
    assert [[p['number'] for p in g] for g in gs.state['page_infos'][0]] \
        == [[1], [4, 3]]


@pytest.mark.parametrize('groups', [[], [[0], []], [[0, 1], [1]], [[4]]])
def test_confirm_split_rejects_bad_groups(gs, s, pdf, groups):
    b = scans.upload(s, 11, 21, pdf)
    with pytest.raises(ValueError, match='distinct indices 0..3'):
        scans.confirm_split(s, 11, 21, b.id, groups)
    assert 'page_infos' not in gs.state


def test_confirm_split_refuses_a_split_batch(gs, s, pdf):
    gs.state['split_into'] = 2
    b = scans.upload(s, 11, 21, pdf)
    with pytest.raises(ValueError, match='with 2 submissions'):
        scans.confirm_split(s, 11, 21, b.id)


def test_confirm_split_read_back_mismatch(gs, s, pdf):
    b = scans.upload(s, 11, 21, pdf)
    gs.state['create_limit'] = 1
    with pytest.raises(GradescopeError, match='1 submissions read back'):
        scans.confirm_split(s, 11, 21, b.id, [[0, 1], [2, 3]])


# ---- cli ----------------------------------------------------------------

def test_cli_one_submission_dry_run(gs, cli, pdf, capsys):
    assert main(['scans', 'upload', '11', '21', str(pdf),
                 '--match', 'grace@x.edu']) == 0
    assert gs.writes() == []
    assert ('would upload 1 file(s) each as one submission for 502 Grace '
            'Hopper <Grace@X.edu>') in capsys.readouterr().out


def test_cli_one_submission_match_apply(gs, cli, pdf, capsys):
    assert main(['scans', 'upload', '11', '21', str(pdf),
                 '--match', 'sid:002', '--apply']) == 0
    out = capsys.readouterr().out
    assert 'one_student.pdf: 1 submissions' in out and 'read back' in out
    (sub,) = submissions.list_all(Session(http=gs), 11, 21)
    assert sub.user_ids == [502]


def test_cli_one_submission_rematches_a_wrong_auto_match(gs, cli, pdf):
    gs.state['split_into'] = 1
    gs.state['auto_match'] = 501
    assert main(['scans', 'upload', '11', '21', str(pdf),
                 '--match', '502', '--apply']) == 0
    (sub,) = submissions.list_all(Session(http=gs), 11, 21)
    assert sub.user_ids == [502]
    assert 'page_infos' not in gs.state


def test_cli_one_submission_refuses_auto_split_into_two(gs, cli, pdf,
                                                        capsys):
    gs.state['split_into'] = 2
    assert main(['scans', 'upload', '11', '21', str(pdf),
                 '--one-submission', '--apply']) == 1
    assert 'made 2 submissions, not 1' in capsys.readouterr().err


@pytest.mark.parametrize('extra,msg', [
    (['PDF2', '--match', '501'], 'exactly one PDF'),
    (['--one-submission', '--no-wait'], 'drop --no-wait'),
    (['--match', 'Ada Lovelace'], 'not a user id'),
])
def test_cli_one_submission_refusals(gs, cli, pdf, capsys, extra, msg):
    extra = [str(pdf) if x == 'PDF2' else x for x in extra]
    assert main(['scans', 'upload', '11', '21', str(pdf)] + extra
                + ['--apply']) == 1
    assert msg in capsys.readouterr().err
    assert gs.writes() == []


def test_cli_match_refuses_a_student_with_a_submission(gs, cli, pdf,
                                                       capsys):
    gs.state['submissions'].append({'id': 1, 'assignment': 21,
                                    'batch_id': None, 'user_ids': [501]})
    assert main(['scans', 'upload', '11', '21', str(pdf),
                 '--match', 'ada@x.edu', '--apply']) == 1
    assert 'already has submission 1' in capsys.readouterr().err
    assert gs.writes() == []
