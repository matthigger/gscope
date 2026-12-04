"""Courses, their assignments, roster and score exports."""
from __future__ import annotations

import csv
import html
import io
import re
from dataclasses import dataclass
from typing import Optional

from .session import GradescopeError, Session

_COURSE_BOX = re.compile(
    r'<a[^>]*class="courseBox[^"]*"[^>]*href="/courses/(\d+)"[^>]*>(.*?)</a>', re.S)
_SHORTNAME = re.compile(r'courseBox--shortname[^>]*>([^<]*)<')
_NAME = re.compile(r'courseBox--name[^>]*>([^<]*)<')


@dataclass
class CourseInfo:
    id: int
    shortname: str
    name: str


@dataclass
class AssignmentInfo:
    id: int
    title: str
    total_points: Optional[float]
    num_submissions: Optional[int]
    grading_progress: Optional[float]
    is_published: Optional[bool]
    url: str
    container_id: Optional[int] = None
    version_name: Optional[str] = None


@dataclass
class VersionSet:
    """An Exam Version Set (assignment_container) and its member assignments."""
    id: int
    title: str
    assignment_ids: list[int]


@dataclass
class Rename:
    """One planned title change, resolved to an assignment id."""
    id: int
    old: str
    new: str
    version_set: Optional[str] = None
    version_name: Optional[str] = None


def courses(s: Session) -> list[CourseInfo]:
    """Every course on the account page (instructor and student alike)."""
    page = s.page('/account')
    out, seen = [], set()
    for cid, body in _COURSE_BOX.findall(page.html):
        if cid in seen:
            continue
        seen.add(cid)
        short = _SHORTNAME.search(body)
        name = _NAME.search(body)
        out.append(CourseInfo(int(cid), html.unescape(short.group(1)).strip() if short else '',
                              html.unescape(name.group(1)).strip() if name else ''))
    return out


def _num(x, typ):
    try:
        return typ(x)
    except (TypeError, ValueError):
        return None


def _info(row: dict) -> AssignmentInfo:
    return AssignmentInfo(
        id=int(str(row['id']).replace('assignment_', '')), title=row.get('title', ''),
        total_points=_num(row.get('total_points'), float),
        num_submissions=_num(row.get('num_active_submissions'), int),
        grading_progress=_num(row.get('grading_progress'), float),
        is_published=row.get('is_published'), url=row.get('url', ''),
        container_id=_num(row.get('container_id'), int), version_name=row.get('version_name'))


def assignments(s: Session, course_id: int) -> list[AssignmentInfo]:
    """Return every assignment in the course, version-set members included.

    Read from the Assignments page: the course dashboard leaves out older
    assignments, version-set members and some online assignments.
    """
    return assignment_table(s, course_id)[0]


def table_rows(s: Session, course_id: int) -> list[dict]:
    """Return the raw rows of the course's Assignments page.

    That page lists every assignment, version-set members included.  Rows
    have type "assignment" or "assignment_container"; a member carries
    container_id.
    """
    return s.page(f'/courses/{course_id}/assignments').find_props('table_data')['table_data']


def assignment_table(s: Session, course_id: int) -> tuple[list[AssignmentInfo], list[VersionSet]]:
    """Return every assignment and every version set, from the Assignments page."""
    rows = table_rows(s, course_id)
    infos = [_info(r) for r in rows if r.get('type') == 'assignment']
    sets = [VersionSet(int(str(r['id']).replace('assignment_container_', '')), r.get('title', ''), [])
            for r in rows if r.get('type') == 'assignment_container']
    by_id = {v.id: v for v in sets}
    for a in infos:
        if a.container_id in by_id:
            by_id[a.container_id].assignment_ids.append(a.id)
    return infos, sets


def plan_version_set(s: Session, course_id: int, title: str,
                     assignment_ids: list[int]) -> list[AssignmentInfo]:
    """Check a new Exam Version Set can be made; write nothing.

    Args:
        title (str): the set's title, not already a set in the course
        assignment_ids (list[int]): members, each in the course and in no
            set yet

    Returns:
        members (list[AssignmentInfo]): the assignments, in the order given

    Raises:
        ValueError: every problem at once: empty title or id list, an id
            listed twice, not in the course or already in a set, or a set
            with this title already
    """
    ids = [int(a) for a in assignment_ids]
    infos, sets = assignment_table(s, course_id)
    by_id = {a.id: a for a in infos}
    set_title = {v.id: v.title for v in sets}
    bad = []
    if not title.strip():
        bad.append('title is empty')
    if not ids:
        bad.append('no assignments given')
    if title in set_title.values():
        bad.append(f'a version set titled {title!r} already exists')
    for aid in dict.fromkeys(ids):
        a = by_id.get(aid)
        if ids.count(aid) > 1:
            bad.append(f'assignment {aid} is listed {ids.count(aid)} times')
        if a is None:
            bad.append(f'assignment {aid} is not in course {course_id}')
        elif a.container_id is not None:
            bad.append(f'assignment {aid} ({a.title}) is already in set '
                       f'{set_title.get(a.container_id, a.container_id)!r}')
    if bad:
        raise ValueError('refusing to create the version set:\n  '
                         + '\n  '.join(bad))
    return [by_id[a] for a in ids]


def create_version_set(s: Session, course_id: int, title: str,
                       assignment_ids: list[int]) -> VersionSet:
    """Group assignments into a new Exam Version Set, then read it back.

    Sends the JSON POST the Assignments page sends; Gradescope stores the
    set as an assignment_container.  Arguments as plan_version_set.

    Returns:
        version_set (VersionSet): the set as read back

    Raises:
        ValueError: see plan_version_set; nothing is written
        GradescopeError: Gradescope refused, or the set reads back with
            other members (or not at all)
    """
    ids = [a.id for a in plan_version_set(s, course_id, title,
                                          assignment_ids)]
    s.write('POST', f'/courses/{course_id}/assignment_containers',
            {'title': title, 'assignment_ids': ids},
            referer=f'/courses/{course_id}/assignments')
    _, sets = assignment_table(s, course_id)
    hits = [v for v in sets if v.title == title]
    if len(hits) != 1 or sorted(hits[0].assignment_ids) != sorted(ids):
        got = [sorted(v.assignment_ids) for v in hits]
        raise GradescopeError(f'version set {title!r}: reads back as {got}, '
                              f'not {sorted(ids)}')
    return hits[0]


def read_rename_map(path) -> list[tuple[str, str]]:
    """Read old<TAB>new title pairs, skipping blank lines, # comments and an old/new header.

    Raises:
        ValueError: a line without exactly one tab, or with an empty title
    """
    out = []
    with open(path, encoding='utf-8-sig') as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip('\r\n')
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            parts = line.split('\t')
            if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
                raise ValueError(f'{path}:{n}: want "old<TAB>new", got {line!r}')
            old, new = parts[0].strip(), parts[1].strip()
            if not out and (old.lower(), new.lower()) == ('old', 'new'):
                continue
            out.append((old, new))
    return out


def plan_renames(s: Session, course_id: int, pairs: list[tuple[str, str]]) -> list[Rename]:
    """Resolve old titles to assignment ids, version-set members included; write nothing.

    Args:
        pairs (list[tuple[str, str]]): (old title, new title), matched exactly

    Raises:
        ValueError: every problem at once: an old title missing, on more than
            one assignment, or listed twice; a new title already in the course
            (assignment or version set) or given twice
    """
    infos, sets = assignment_table(s, course_id)
    set_title = {v.id: v.title for v in sets}
    by_title: dict[str, list[AssignmentInfo]] = {}
    for a in infos:
        by_title.setdefault(a.title, []).append(a)
    taken = set(by_title) | set(set_title.values())
    olds = [o for o, _ in pairs]
    news = [n for _, n in pairs]
    bad, out = [], []
    for old, new in pairs:
        hits = by_title.get(old, [])
        if not hits:
            bad.append(f'no assignment titled {old!r}')
        elif len(hits) > 1:
            bad.append(f'{len(hits)} assignments titled {old!r} '
                       f'({", ".join(str(a.id) for a in hits)})')
        if olds.count(old) > 1:
            bad.append(f'{old!r} is listed {olds.count(old)} times')
        if new in taken:
            bad.append(f'new title {new!r} already exists in the course')
        if news.count(new) > 1:
            bad.append(f'new title {new!r} is given {news.count(new)} times')
        if len(hits) == 1:
            a = hits[0]
            out.append(Rename(a.id, old, new, set_title.get(a.container_id), a.version_name))
    if bad:
        raise ValueError('refusing to rename:\n  ' + '\n  '.join(dict.fromkeys(bad)))
    return out


def _csv(s: Session, path: str) -> list[dict]:
    r = s.request('GET', path)
    r.raise_for_status()
    return list(csv.DictReader(io.StringIO(r.content.decode('utf-8-sig'))))


def roster(s: Session, course_id: int) -> list[dict]:
    """memberships.csv: First Name, Last Name, SID, Email, Role, Section..."""
    return _csv(s, f'/courses/{course_id}/memberships.csv')


def scores(s: Session, course_id: int, assignment_id: int) -> list[dict]:
    """One assignment's scores.csv, one row per student."""
    return _csv(s, f'/courses/{course_id}/assignments/{assignment_id}/scores.csv')
