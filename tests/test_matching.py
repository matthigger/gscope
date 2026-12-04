"""Matching submissions to students by user id, email or SID."""
import json

import pytest

from gscope import GradescopeError, Session, submissions
from gscope.cli import main

from fake_gs import FakeGradescope

ROSTER = [{'id': 501, 'name': 'Ada Lovelace', 'email': 'ada@x.edu',
           'sid': '001'},
          {'id': 502, 'name': 'Grace Hopper', 'email': 'Grace@X.edu',
           'sid': '002'},
          {'id': 503, 'name': 'Ada Lovelace', 'email': 'ada2@x.edu',
           'sid': '002'}]


@pytest.fixture
def gs():
    g = FakeGradescope()
    g.state['submissions'] = [
        {'id': 701, 'assignment': 21, 'batch_id': 1, 'user_ids': []},
        {'id': 702, 'assignment': 21, 'batch_id': 1, 'user_ids': [502],
         'automatic': True},
        {'id': 703, 'assignment': 22, 'batch_id': 2, 'user_ids': []}]
    return g


@pytest.fixture
def s(gs):
    return Session(http=gs)


@pytest.fixture
def cli(s, monkeypatch):
    monkeypatch.setattr(Session, 'from_env',
                        classmethod(lambda cls, *a, **k: s))


def owners(gs):
    return {x['id']: x['user_ids'] for x in gs.state['submissions']}


# ---- find_student -------------------------------------------------------

@pytest.mark.parametrize('key,uid', [
    (501, 501), ('501', 501), ('ADA@x.edu', 501), (' grace@x.edu ', 502),
    ('sid:001', 501), ('SID: 001', 501)])
def test_find_student(key, uid):
    assert submissions.find_student(ROSTER, key)['id'] == uid


@pytest.mark.parametrize('key,msg', [
    ('Ada Lovelace', 'not a user id'), ('sid:002', '2 roster users'),
    ('nobody@x.edu', '0 roster users'), (999, '0 roster users')])
def test_find_student_refuses(key, msg):
    with pytest.raises(ValueError, match=msg):
        submissions.find_student(ROSTER, key)


# ---- plan and apply -----------------------------------------------------

def test_plan_and_apply_by_email(gs, s):
    plan = submissions.plan_matches(s, 11, 21, [(701, 'ada@x.edu')])
    assert gs.writes() == []
    assert [(m.submission_id, m.user['id'], m.current, m.done)
            for m in plan] == [(701, 501, [], False)]
    got = submissions.apply_matches(s, 11, 21, plan)
    assert [x.user_ids for x in got] == [[501]]
    assert owners(gs)[701] == [501]


def test_already_matched_is_skipped(gs, s):
    plan = submissions.plan_matches(s, 11, 21, [(702, 'sid:002')])
    assert plan[0].done
    submissions.apply_matches(s, 11, 21, plan)
    assert gs.writes() == []


def test_rematch_needs_replace_and_detaches_first(gs, s):
    with pytest.raises(ValueError, match='pass replace'):
        submissions.plan_matches(s, 11, 21, [(702, 501)])
    plan = submissions.plan_matches(s, 11, 21, [(702, 501)], replace=True)
    submissions.apply_matches(s, 11, 21, plan)
    assert [c[1].rsplit('/', 1)[-1] for c in gs.writes()] == [
        'detach_name', 'identify']
    assert owners(gs)[702] == [501]


@pytest.mark.parametrize('pairs,msg', [
    ([(703, 501)], 'not in assignment 21'),
    ([(701, 501), (701, 502)], 'listed 2 times'),
    ([(701, 'nobody@x.edu')], '0 roster users'),
    ([(701, 502)], 'already has submission 702'),
])
def test_plan_refusals(gs, s, pairs, msg):
    with pytest.raises(ValueError, match=msg):
        submissions.plan_matches(s, 11, 21, pairs)
    assert gs.writes() == []


def test_plan_refuses_a_student_given_twice(gs, s):
    gs.state['submissions'][1]['user_ids'] = []
    with pytest.raises(ValueError, match='user 501 is given 2 times'):
        submissions.plan_matches(s, 11, 21, [(701, 501), (702, 'sid:001')])


def test_apply_read_back_mismatch(gs, s):
    plan = submissions.plan_matches(s, 11, 21, [(701, 501)])
    gs.state['ignore_identify'] = True
    with pytest.raises(GradescopeError, match='701 holds \\[\\]'):
        submissions.apply_matches(s, 11, 21, plan)


def test_read_match_plan(tmp_path):
    p = tmp_path / 'plan.json'
    p.write_text(json.dumps([{'submission': '701', 'student': 'sid:001'},
                             {'submission': 702, 'student': 502}]))
    assert submissions.read_match_plan(p) == [(701, 'sid:001'), (702, 502)]
    p.write_text(json.dumps([{'submission': 701}]))
    with pytest.raises(ValueError, match='entry 0'):
        submissions.read_match_plan(p)
    p.write_text(json.dumps({'701': 501}))
    with pytest.raises(ValueError, match='JSON list'):
        submissions.read_match_plan(p)


# ---- cli ----------------------------------------------------------------

def test_cli_submissions_list_and_json(gs, cli, capsys):
    assert main(['submissions', 'list', '11', '21']) == 0
    assert '2 submissions: 1 matched (1 automatically), 1 unmatched' in \
        capsys.readouterr().out
    assert main(['submissions', 'list', '11', '21', '--json']) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [(r['id'], r['user_ids'], r['automatic']) for r in rows] == [
        (701, [], False), (702, [502], True)]
    assert 'name_crop_url' not in rows[0]


def test_cli_submissions_match(gs, cli, tmp_path, capsys):
    p = tmp_path / 'plan.json'
    p.write_text(json.dumps([{'submission': 701, 'student': 'ada@x.edu'},
                             {'submission': 702, 'student': 'sid:002'}]))
    assert main(['submissions', 'match', '11', '21', str(p)]) == 0
    assert gs.writes() == []
    out = capsys.readouterr().out
    assert 'submission 701 -> 501 Ada Lovelace <ada@x.edu>  (now unmatched)' \
        in out
    assert '(already)' in out and 'would match 1 submissions' in out
    assert main(['submissions', 'match', '11', '21', str(p), '--apply']) == 0
    assert 'read back and verified' in capsys.readouterr().out
    assert owners(gs)[701] == [501]
    p.write_text(json.dumps([{'submission': 702, 'student': 501}]))
    assert main(['submissions', 'match', '11', '21', str(p), '--apply']) == 1
    assert 'already has submission 701' in capsys.readouterr().err


def test_cli_submissions_needs_a_verb(cli, capsys):
    with pytest.raises(SystemExit):
        main(['submissions', '11', '21'])
    assert "invalid choice: '11'" in capsys.readouterr().err
