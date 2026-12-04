"""Submissions of an assignment, and matching scanned ones to students.

    GET   /courses/<c>/assignments/<a>/submissions?page=N           {submissions, detailed_submissions}
    GET   /courses/<c>/assignments/<a>/submissions/matching_status  {processed_fraction, ...}
    PATCH /courses/<c>/assignments/<a>/submissions/<s>/identify     assignment_submission[user_id]
    PATCH /courses/<c>/assignments/<a>/submissions/<s>/detach_name

Gradescope matches scans to the roster on its own, from the outline's name
and SID regions; identify fixes the ones it could not.  plan_matches and
apply_matches do a list of fixes with checks and a read-back, naming each
student by user id, email or SID, never by name.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

from .session import GradescopeError, Session


@dataclass
class Submission:
    id: int
    batch_id: Optional[int]
    user_ids: list[int]
    automatic: bool             # matched to the roster by Gradescope
    graded: bool
    grading_progress: Optional[float]
    name_crop_url: Optional[str] = field(default=None, repr=False)   # the scanned name region, for matching by eye

    @property
    def matched(self) -> bool:
        return bool(self.user_ids)


def _base(course_id: int, assignment_id: int) -> str:
    return f'/courses/{course_id}/assignments/{assignment_id}/submissions'


def _json(s: Session, path: str):
    r = s.request('GET', path, headers={'Accept': 'application/json'})
    if r.status_code != 200:
        raise GradescopeError(f'GET {path}: HTTP {r.status_code}')
    return r.json()


def list_all(s: Session, course_id: int, assignment_id: int, max_pages: int = 100) -> list[Submission]:
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        d = _json(s, f'{_base(course_id, assignment_id)}?page={page}')
        det = d.get('detailed_submissions') or {}
        new = [k for k in det if k not in seen]
        if not new:
            break
        for k in new:
            seen.add(k)
            x = det[k]
            crop = (x.get('masked_identification_region_crop') or {}).get('url')
            out.append(Submission(int(x['id']), x.get('batch_id'), list(x.get('active_user_ids') or []),
                                  bool(x.get('ownership_created_automatically')), bool(x.get('graded')),
                                  x.get('grading_progress'), crop))
    return out


def matching_status(s: Session, course_id: int, assignment_id: int) -> float:
    """Fraction of submissions Gradescope has finished trying to match, 0 to 1."""
    return float(_json(s, f'{_base(course_id, assignment_id)}/matching_status').get('processed_fraction') or 0)


def identify(s: Session, course_id: int, assignment_id: int, submission_id: int, user_id: int) -> None:
    """Match a submission to a roster user (ids from course.roster_users).

    On a submission that is already matched, the user replaces its owner.
    """
    r = s.request('PATCH', f'{_base(course_id, assignment_id)}/{submission_id}/identify',
                  data={'assignment_submission[user_id]': str(user_id)},
                  headers={'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest',
                           'X-CSRF-Token': s.csrf()})
    if r.status_code not in (200, 204):
        raise GradescopeError(f'identify submission {submission_id}: HTTP {r.status_code}')


def detach(s: Session, course_id: int, assignment_id: int, submission_id: int) -> None:
    """Remove the student from a submission (to fix a wrong match)."""
    s.write('PATCH', f'{_base(course_id, assignment_id)}/{submission_id}/detach_name', None)


def roster_users(s: Session, course_id: int, assignment_id: int) -> list[dict]:
    """Roster with Gradescope user ids (id, name, email, sid, role), as Manage Scans sees it."""
    d = _json(s, f'/courses/{course_id}/assignments/{assignment_id}/submission_batches')
    return d.get('roster', [])


# ---- matching by plan ---------------------------------------------------

def find_student(roster: list[dict], key) -> dict:
    """Find the one roster user a key names.  Never matches by name.

    Args:
        roster (list[dict]): rows of roster_users, {id, name, email, sid,
            role}
        key (int | str): a Gradescope user id (an int, or all digits), an
            email (holds '@', any case), or 'sid:' and a student id

    Returns:
        user (dict): the roster row

    Raises:
        ValueError: no user, or more than one, has that id, email or SID
    """
    text = str(key).strip()
    if text.lower().startswith('sid:'):
        want = text[4:].strip()
        hits = [u for u in roster if str(u.get('sid') or '').strip() == want]
        what = f'SID {want!r}'
    elif '@' in text:
        hits = [u for u in roster
                if str(u.get('email') or '').strip().lower() == text.lower()]
        what = f'email {text!r}'
    elif text.isdigit():
        hits = [u for u in roster if str(u.get('id')) == text]
        what = f'user id {text}'
    else:
        raise ValueError(f'{key!r} is not a user id, an email or sid:SID')
    if len(hits) != 1:
        raise ValueError(f'{len(hits)} roster users have {what}')
    return hits[0]


@dataclass
class Match:
    """One planned match of a submission to a roster user.

    Attributes:
        submission_id (int): the assignment submission
        user (dict): the roster row, {id, name, email, sid, role}
        current (list[int]): user ids the submission holds now
    """
    submission_id: int
    user: dict
    current: list[int]

    @property
    def done(self) -> bool:
        """True when the submission already holds exactly this user."""
        return self.current == [self.user['id']]


def read_match_plan(path) -> list[tuple[int, object]]:
    """Read a match plan: a JSON list of {submission, student}.

    student is any key find_student takes: a user id, an email, or
    'sid:' and a student id.

    Returns:
        pairs (list[tuple[int, object]]): (submission id, student key)

    Raises:
        ValueError: not a list of objects with both keys
    """
    with open(path, encoding='utf-8') as f:
        d = json.load(f)
    if not isinstance(d, list):
        raise ValueError(f'{path}: want a JSON list of '
                         '{"submission": ID, "student": KEY}')
    out = []
    for n, e in enumerate(d):
        if not isinstance(e, dict) or 'submission' not in e \
                or 'student' not in e:
            raise ValueError(f'{path}: entry {n} needs "submission" and '
                             f'"student", got {e!r}')
        out.append((int(e['submission']), e['student']))
    return out


def plan_matches(s: Session, course_id: int, assignment_id: int,
                 pairs: list[tuple[int, object]],
                 replace: bool = False) -> list[Match]:
    """Resolve students and check each match can be made; write nothing.

    Args:
        pairs (list[tuple[int, object]]): (submission id, student key), see
            find_student
        replace (bool): allow taking a submission off the student it is
            matched to now

    Returns:
        plan (list[Match]): one per pair, in order

    Raises:
        ValueError: every problem at once: a submission not in the
            assignment or listed twice, a student not found or given twice,
            a student who already has another submission here, or (without
            replace) a submission matched to someone else
    """
    subs = {x.id: x for x in list_all(s, course_id, assignment_id)}
    roster = roster_users(s, course_id, assignment_id)
    bad, out = [], []
    sids = [int(p[0]) for p in pairs]
    uids = []
    for sub_id, key in pairs:
        sub_id = int(sub_id)
        x = subs.get(sub_id)
        if x is None:
            bad.append(f'submission {sub_id} is not in assignment '
                       f'{assignment_id}')
        if sids.count(sub_id) > 1:
            bad.append(f'submission {sub_id} is listed '
                       f'{sids.count(sub_id)} times')
        try:
            u = find_student(roster, key)
        except ValueError as e:
            bad.append(f'submission {sub_id}: {e}')
            continue
        uids.append(u['id'])
        if x is None:
            continue
        m = Match(sub_id, u, list(x.user_ids))
        others = [y.id for y in subs.values()
                  if y.id != sub_id and u['id'] in y.user_ids]
        if others:
            bad.append(f'{u.get("name")} (user {u["id"]}) already has '
                       f'submission {others[0]}; detach it first')
        if m.current and not m.done and not replace:
            bad.append(f'submission {sub_id} is matched to user '
                       f'{m.current}; pass replace to rematch it')
        out.append(m)
    for uid in dict.fromkeys(uids):
        if uids.count(uid) > 1:
            bad.append(f'user {uid} is given {uids.count(uid)} times')
    if bad:
        raise ValueError('refusing to match:\n  '
                         + '\n  '.join(dict.fromkeys(bad)))
    return out


def apply_matches(s: Session, course_id: int, assignment_id: int,
                  plan: list[Match]) -> list[Submission]:
    """Make the planned matches, then read the submissions back.

    A submission matched to someone else is detached first.  Matches
    already in place are skipped.

    Returns:
        submissions (list[Submission]): the planned ones, as read back

    Raises:
        GradescopeError: a submission does not hold exactly its planned
            user on read-back
    """
    for m in plan:
        if m.done:
            continue
        if m.current:
            detach(s, course_id, assignment_id, m.submission_id)
        identify(s, course_id, assignment_id, m.submission_id, m.user['id'])
    live = {x.id: x for x in list_all(s, course_id, assignment_id)}
    bad = []
    for m in plan:
        x = live.get(m.submission_id)
        got = x.user_ids if x else 'nothing (submission gone)'
        if got != [m.user['id']]:
            bad.append(f'submission {m.submission_id} holds {got}, '
                       f'not [{m.user["id"]}]')
    if bad:
        raise GradescopeError('matches did not take: ' + '; '.join(bad))
    return [live[m.submission_id] for m in plan]
