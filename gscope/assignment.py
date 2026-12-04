"""An assignment's questions, outline and rubric, read from its instructor pages."""
from __future__ import annotations

import csv
import io
import os
import re
import zipfile
from dataclasses import dataclass, field
from typing import Optional

from .course import table_rows
from .session import GradescopeError, Session


@dataclass
class RubricItem:
    id: int
    question_id: int
    description: str
    weight: float           # as Gradescope stores it; see rubric.points_to_weight
    position: int = 0
    group_id: Optional[int] = None

    @classmethod
    def from_json(cls, d: dict) -> 'RubricItem':
        return cls(int(d['id']), int(d['question_id']), d.get('description', ''),
                   float(d.get('weight') or 0), int(d.get('position') or 0), d.get('group_id'))


@dataclass
class Question:
    id: int
    title: str
    weight: float
    scoring_type: Optional[str]          # 'positive' or 'negative'
    parent_id: Optional[int] = None
    type: Optional[str] = None           # 'FreeResponseQuestion', 'QuestionGroup', ...
    index: Optional[int] = None
    children: list['Question'] = field(default_factory=list)
    items: list[RubricItem] = field(default_factory=list)

    @property
    def is_group(self) -> bool:
        return bool(self.children) or self.type == 'QuestionGroup'


@dataclass
class Assignment:
    course_id: int
    id: int
    title: str
    questions: list[Question]            # top level, children nested

    def walk(self):
        """Every question, depth first, groups before their children."""
        todo = list(reversed(self.questions))
        while todo:
            q = todo.pop()
            yield q
            todo.extend(reversed(q.children))

    def question(self, qid: int) -> Question:
        for q in self.walk():
            if q.id == qid:
                return q
        raise KeyError(f'assignment {self.id} has no question {qid}')

    def leaves(self) -> list[Question]:
        return [q for q in self.walk() if not q.children]

    def numbered(self) -> dict[str, Question]:
        """Questions by their number as Gradescope shows it: "1", "2", "2.1", "2.2"."""
        out = {}
        for i, q in enumerate(self.questions, 1):
            out[str(i)] = q
            for j, c in enumerate(q.children, 1):
                out[f'{i}.{j}'] = c
        return out

    def find(self, ref) -> Question:
        """A question by id (int), number ("2.1"), or exact title."""
        if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit() and len(ref) > 3):
            return self.question(int(ref))
        num = self.numbered()
        if str(ref) in num:
            return num[str(ref)]
        hits = [q for q in self.walk() if q.title == ref]
        if len(hits) == 1:
            return hits[0]
        raise KeyError(f'assignment {self.id}: no single question {ref!r} '
                       f'(numbers: {", ".join(num)})')


def _question(d: dict) -> Question:
    return Question(
        id=int(d['id']), title=d.get('title') or '', weight=float(d.get('weight') or 0),
        scoring_type=d.get('scoring_type'), parent_id=d.get('parent_id'), type=d.get('type'),
        index=d.get('index'), children=[_question(c) for c in d.get('children') or []])


def load(s: Session, course_id: int, assignment_id: int) -> Assignment:
    """Questions (nested) with their rubric items, from the Create Rubric page.

    That page holds the whole assignment in one blob.  A question's own grading
    page is less dependable: it sometimes redirects to the submissions list.
    """
    page = s.page(f'/courses/{course_id}/assignments/{assignment_id}/rubric/edit')
    d = page.find_props('questions', 'rubric_items')
    a = Assignment(course_id, assignment_id, (d.get('assignment') or {}).get('title', ''),
                   [_question(q) for q in d['questions']])
    by_id = {q.id: q for q in a.walk()}
    for it in d['rubric_items']:
        item = RubricItem.from_json(it)
        if item.question_id in by_id:
            by_id[item.question_id].items.append(item)
    for q in by_id.values():
        q.items.sort(key=lambda i: i.position)
    return a


def outline(s: Session, course_id: int, assignment_id: int) -> list[dict]:
    """The raw outline (questions, points, page regions) from Edit Outline."""
    page = s.page(f'/courses/{course_id}/assignments/{assignment_id}/outline/edit')
    return page.find_props('outline')['outline']


# ---- creating, deleting, settings ------------------------------------------------

def _form_csrf(s: Session, course_id: int) -> str:
    return s.page(f'/courses/{course_id}/assignments').csrf or s.csrf()


def create_exam(s: Session, course_id: int, title: str, template_pdf,
                anonymized: bool = False, rubric_locking: str = 'all_edit',
                when_to_create_rubric: str = 'while_grading') -> int:
    """Create an "Exam / Quiz" (instructor-uploaded scans) assignment; returns its id.

    The same multipart form the Create Assignment dialog submits: title, the
    template PDF, and the dialog's defaults for instructor-uploaded exams.
    """
    from pathlib import Path
    path = Path(template_pdf).expanduser()
    data = {'authenticity_token': _form_csrf(s, course_id),
            'assignment[title]': title,
            'assignment[submissions_anonymized]': '1' if anonymized else '0',
            'assignment[student_submission]': 'false',
            'assignment[when_to_create_rubric]': when_to_create_rubric,
            'assignment[rubric_locking_setting]': rubric_locking}
    with open(path, 'rb') as f:
        r = s.request('POST', f'/courses/{course_id}/assignments', data=data,
                      files={'template_pdf': (path.name, f, 'application/pdf')},
                      allow_redirects=False)
    loc = r.headers.get('Location', '')
    m = re.search(rf'/courses/{course_id}/assignments/(\d+)', loc)
    if r.status_code not in (301, 302, 303) or not m:
        raise GradescopeError(f'create assignment {title!r}: HTTP {r.status_code}, '
                              f'redirect {loc or "none"} (Gradescope re-shows the form on errors)')
    return int(m.group(1))


def delete(s: Session, course_id: int, assignment_id: int) -> None:
    """Delete an assignment with its template, outline and every submission."""
    r = s.request('POST', f'/courses/{course_id}/assignments/{assignment_id}',
                  data={'_method': 'delete', 'authenticity_token': _form_csrf(s, course_id)},
                  allow_redirects=False)
    if r.status_code not in (200, 302, 303, 204):
        raise GradescopeError(f'delete assignment {assignment_id}: HTTP {r.status_code}')


def set_grading_options(s: Session, course_id: int, question_id: int,
                        scoring_type: str = 'negative', floor: bool = True, ceiling: bool = True) -> None:
    """A question's scoring type and its floor/ceiling at 0 and full marks."""
    if scoring_type not in ('negative', 'positive'):
        raise ValueError(f'scoring_type must be negative or positive, not {scoring_type!r}')
    s.write('POST', f'/courses/{course_id}/questions/{question_id}/save_grading_options',
            {'question': {'id': question_id, 'scoring_type': scoring_type,
                          'floor': '1' if floor else '0', 'ceiling': '1' if ceiling else '0'}})


# ---- renaming ----------------------------------------------------------------------

_REGRADE_DATE = re.compile(
    r'js-regradeRequest(Start|End)Date" data-object="assignment" data-value="([^"]*)"')
_TITLE_FIELD = 'assignment[title]'
# Table columns that move on their own while TAs grade or a regrade window
# opens; everything else in an assignment's row must survive a rename.
_VOLATILE = ('title', 'num_active_submissions', 'grading_progress',
             'open_regrade_request_count', 'regrade_requests_open')


def _date_props(edit) -> Optional[dict]:
    return next((d for d in edit.props if 'hardDueDateEnabled' in d), None)


def _date_fields(edit) -> list[tuple[str, str]]:
    """Return the date fields the Settings page's date picker would submit.

    The picker is a React component, so its inputs are not in the served HTML;
    rebuild them from its props.  Undated assignments (Exam / Quiz) send none.
    """
    d = _date_props(edit)
    if not d or not (d.get('releaseDate') or d.get('dueDate')):
        return []
    out = [('assignment[release_date_string]', d.get('releaseDate') or '')]
    if not d.get('syncLmsDueDate'):
        out.append(('assignment[due_date_string]', d.get('dueDate') or ''))
    if d.get('hardDueDateEnabled'):
        out += [('assignment[allow_late_submissions]', '1'),
                ('assignment[hard_due_date_string]', d.get('hardDueDate') or '')]
    return out


def settings(s: Session, course_id: int, assignment_id: int, edit=None) -> dict:
    """Read everything a rename must leave alone, plus the title.

    Args:
        edit (Page | None): the Settings page, if already fetched

    Returns:
        settings (dict): {title, row_title, form, dates, regrade, row}; form is the
            Settings form's fields without title and token, dates the date
            picker's props, regrade the regrade form's fields and window, row
            the Assignments-page row without its volatile columns
    """
    base = f'/courses/{course_id}/assignments/{assignment_id}'
    edit = edit or s.page(f'{base}/edit')
    fields = edit.form('assignment_form')
    titles = [v for k, v in fields if k == _TITLE_FIELD]
    if len(titles) != 1:
        raise GradescopeError(f'assignment {assignment_id}: Settings form has '
                              f'{len(titles)} title fields')
    try:
        reg = s.page(f'{base}/regrade_requests')
        reg_fields = [f for f in reg.form(f'edit_assignment_{assignment_id}')
                      if f[0] != 'authenticity_token']
        window = _REGRADE_DATE.findall(reg.html)
    except GradescopeError:
        reg_fields = window = None
    row = next((r for r in table_rows(s, course_id)
                if r.get('id') == f'assignment_{assignment_id}'), None)
    if row is None:
        raise GradescopeError(f'assignment {assignment_id} is not on the Assignments page')
    return {'title': titles[0],
            'form': [f for f in fields if f[0] not in (_TITLE_FIELD, 'authenticity_token')],
            'dates': _date_props(edit),
            'regrade': {'fields': reg_fields, 'window': window},
            'row': {k: v for k, v in row.items() if k not in _VOLATILE},
            'row_title': row.get('title')}


def rename(s: Session, course_id: int, assignment_id: int, title: str,
           expect: Optional[str] = None) -> None:
    """Retitle an assignment, leaving every other setting as it is.

    Resubmits the Settings page's form (the same PATCH its Save button sends)
    with each field as served and only the title replaced, then reads the
    assignment back.  Works for Exam / Quiz, online and programming
    assignments, version-set members included.

    Args:
        title (str): the new title
        expect (str | None): refuse unless the current title is exactly this

    Raises:
        ValueError: empty title, current title is not expect, or already title
        GradescopeError: Gradescope re-showed the form, the title did not take,
            or any other setting, date, regrade window or the publish state
            differs on read-back
    """
    if not title.strip():
        raise ValueError('new title is empty')
    base = f'/courses/{course_id}/assignments/{assignment_id}'
    edit = s.page(f'{base}/edit')
    before = settings(s, course_id, assignment_id, edit)
    if expect is not None and before['title'] != expect:
        raise ValueError(f'assignment {assignment_id} is titled {before["title"]!r}, '
                         f'not {expect!r}')
    if before['title'] == title:
        raise ValueError(f'assignment {assignment_id} is already titled {title!r}')
    data = [(k, title if k == _TITLE_FIELD else v) for k, v in edit.form('assignment_form')]
    data += _date_fields(edit)
    r = s.request('POST', base, data=data, headers={'Referer': s.url(f'{base}/edit')},
                  allow_redirects=False)
    if r.status_code not in (301, 302, 303):
        raise GradescopeError(f'rename assignment {assignment_id}: HTTP {r.status_code} '
                              '(Gradescope re-shows the form on errors)')
    after = settings(s, course_id, assignment_id)
    if after['title'] != title or after['row_title'] != title:
        raise GradescopeError(f'rename assignment {assignment_id}: title reads back as '
                              f'{after["title"]!r} / {after["row_title"]!r}, not {title!r}')
    changed = [k for k in ('form', 'dates', 'regrade', 'row') if before[k] != after[k]]
    if changed:
        detail = '; '.join(f'{k}: {before[k]!r} -> {after[k]!r}' for k in changed)
        raise GradescopeError(f'rename assignment {assignment_id}: title changed, but so did '
                              f'{", ".join(changed)}.  Restore by hand: {detail}')


# ---- regrade window ----------------------------------------------------

_WHEN = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d')
_REGRADES_ON = 'assignment[regrades_enabled]'


def _check_window(start: str, end: str) -> None:
    """Raise ValueError unless each date is blank or well formed, in order."""
    for name, when in (('start', start), ('end', end)):
        if when and not _WHEN.fullmatch(when):
            raise ValueError(f'{name} {when!r} is not YYYY-MM-DDTHH:MM')
    if start and end and start > end:
        raise ValueError(f'start {start} is after end {end}')


def regrade_window(s: Session, course_id: int,
                   assignment_id: int) -> tuple[bool, str, str]:
    """Read whether regrade requests are on, and their window.

    Returns:
        window (tuple[bool, str, str]): (enabled, start, end); dates as
            'YYYY-MM-DDTHH:MM' in the course's time zone, '' when unset
    """
    reg = s.page(f'/courses/{course_id}/assignments/{assignment_id}'
                 '/regrade_requests')
    fields = reg.form(f'edit_assignment_{assignment_id}')
    dates = dict(_REGRADE_DATE.findall(reg.html))
    on = [v for k, v in fields if k == _REGRADES_ON][-1:] == ['1']
    return on, dates.get('Start', ''), dates.get('End', '')


def set_regrade_window(s: Session, course_id: int, assignment_id: int,
                       end: str, start: str = '') -> tuple[bool, str, str]:
    """Turn regrade requests on with this window; leave the rest alone.

    Resubmits the Regrade Requests page's form (the PATCH its Save button
    sends) with regrades on and the two date strings its date pickers add,
    then reads the assignment back.  Does nothing if the window is already
    set.

    Args:
        end (str): last moment requests are taken, 'YYYY-MM-DDTHH:MM' in
            the course's time zone; '' for no end
        start (str): first moment, same form; '' for no start (requests
            open when grades are published)

    Returns:
        window (tuple[bool, str, str]): (enabled, start, end), read back

    Raises:
        ValueError: a date not in that form, or start after end
        GradescopeError: Gradescope refused, the window reads back
            otherwise, or any other setting, date or the publish state
            changed
    """
    _check_window(start, end)
    want = (True, start, end)
    base = f'/courses/{course_id}/assignments/{assignment_id}'
    if regrade_window(s, course_id, assignment_id) == want:
        return want
    before = settings(s, course_id, assignment_id)
    reg = s.page(f'{base}/regrade_requests')
    data = [f for f in reg.form(f'edit_assignment_{assignment_id}')
            if f[0] != _REGRADES_ON]
    data += [(_REGRADES_ON, '0'), (_REGRADES_ON, '1'),
             ('assignment[regrade_request_start_string]', start),
             ('assignment[regrade_request_end_string]', end)]
    r = s.request('POST', base, data=data,
                  headers={'Referer': s.url(f'{base}/regrade_requests')},
                  allow_redirects=False)
    if r.status_code >= 400:
        raise GradescopeError(f'regrade window of assignment {assignment_id}'
                              f': HTTP {r.status_code}')
    got = regrade_window(s, course_id, assignment_id)
    if got != want:
        raise GradescopeError(f'regrade window of assignment {assignment_id}'
                              f' reads back as {got}, not {want}')
    after = settings(s, course_id, assignment_id)
    changed = [k for k in ('title', 'form', 'dates', 'row')
               if before[k] != after[k]]
    if changed:
        detail = '; '.join(f'{k}: {before[k]!r} -> {after[k]!r}'
                           for k in changed)
        raise GradescopeError(f'regrade window of assignment {assignment_id}'
                              f' set, but {", ".join(changed)} changed too.  '
                              f'Restore by hand: {detail}')
    return got


# ---- evaluations --------------------------------------------------------

def export_evaluations(s: Session, course_id: int,
                       assignment_id: int) -> dict[str, list[list[str]]]:
    """Download Export Evaluations: one CSV per question, parsed into rows.

    A CSV has a header row (Assignment Submission ID, Question Submission
    ID, First Name, Last Name, SID, Email, Sections, Score, Submission
    Time, one column per rubric item headed by its description,
    Adjustment, Comments, Grader, Tags), a row per submission with 'true'
    or 'false' under each item, then a blank row and footer rows (Point
    Values, Rubric Numbers, Scoring Method).  Rows stay lists, as two items
    may share a description.

    Returns:
        csvs (dict[str, list[list[str]]]): {file name: rows, header
            first}, file names as in the export (e.g. '1.2_Title.csv'), in
            the export's order
    """
    path = f'/courses/{course_id}/assignments/{assignment_id}' \
        '/export_evaluations'
    r = s.request('GET', path)
    if r.status_code != 200:
        raise GradescopeError(f'GET {path}: HTTP {r.status_code}')
    try:
        z = zipfile.ZipFile(io.BytesIO(r.content))
    except zipfile.BadZipFile:
        raise GradescopeError(f'GET {path}: not a zip file') from None
    out = {}
    with z:
        for member in z.namelist():
            name = _member_name(member)
            if name is None or not name.lower().endswith('.csv'):
                continue
            if name in out:
                raise GradescopeError(f'GET {path}: two files named {name!r}'
                                      ' in the zip')
            text = z.read(member).decode('utf-8-sig')
            out[name] = list(csv.reader(io.StringIO(text)))
    return out


def _member_name(member: str) -> Optional[str]:
    """Return a zip member's base file name, or None if it is unsafe.

    The name becomes a file name on disk (gscope evaluations), so any
    directory part, with either slash, is dropped, and a name left empty,
    '.', '..' or holding a drive letter (':') is refused.
    """
    name = os.path.basename(member.replace('\\', '/'))
    if name in ('', '.', '..') or ':' in name:
        return None
    return name
