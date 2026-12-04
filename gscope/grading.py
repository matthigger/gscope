"""Read and save one question submission's grade, as the grading page does.

    GET  /courses/<c>/questions/<q>/submissions/<qs>/grade    state in props
    POST /courses/<c>/questions/<q>/submissions/<qs>/save_grade
         {rubric_items: {<item id>: {score: "true" | "false"}},
          question_submission_evaluation: {points, comments}}

A grade is the set of rubric items applied, plus a point adjustment added
to the rubric score, plus a comment.  Question submission ids are in the
Question Submission ID column of assignment.export_evaluations.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Iterable, Optional

from .assignment import RubricItem
from .session import GradescopeError, Session


@dataclass
class Grade:
    """One question submission's grade, as its grading page shows it.

    Attributes:
        id (int): the question submission
        question_id (int): its question
        submission_id (int | None): the assignment submission it is part of
        graded (bool): saved at least once
        score (float | None): points as Gradescope computes them; None when
            ungraded, or in a plan not yet saved
        applied (list[int]): ids of the rubric items applied, in rubric
            order
        points (float | None): point adjustment; None for none
        comment (str | None): the grader's comment; None for none
        grader_id (int | None): user id of the last grader
        scoring_type (str | None): 'positive' or 'negative'
        rubric (list[RubricItem]): the question's rubric items, in order
        pages (list[dict]): scanned pages, [{number, url}]; urls expire
    """
    id: int
    question_id: int
    submission_id: Optional[int]
    graded: bool
    score: Optional[float]
    applied: list[int]
    points: Optional[float] = None
    comment: Optional[str] = None
    grader_id: Optional[int] = None
    scoring_type: Optional[str] = None
    rubric: list[RubricItem] = field(default_factory=list)
    pages: list[dict] = field(default_factory=list)

    def state(self) -> tuple:
        """Return what a save sets: (graded, items, adjustment, comment).

        No adjustment and a 0 adjustment compare equal, as do no comment
        and an empty one.
        """
        return (self.graded, frozenset(self.applied), self.points or 0.0,
                self.comment or '')


def _num(x) -> Optional[float]:
    return None if x in (None, '') else float(x)


def _path(course_id: int, question_id: int, qsub_id: int) -> str:
    return (f'/courses/{course_id}/questions/{question_id}/submissions/'
            f'{qsub_id}')


def read(s: Session, course_id: int, question_id: int,
         qsub_id: int) -> Grade:
    """Read a question submission's grade from its grading page.

    Raises:
        GradescopeError: no such question submission, or the page did not
            parse
    """
    page = s.page(f'{_path(course_id, question_id, qsub_id)}/grade')
    d = page.find_props('rubric_items', 'rubric_item_applications')
    sub = d.get('submission') or {}
    ev = d.get('evaluation') or {}
    rubric = sorted((RubricItem.from_json({'question_id': question_id, **i})
                     for i in d['rubric_items']), key=lambda i: i.position)
    on = {int(k) for k, v in d['rubric_item_applications'].items() if v}
    return Grade(
        id=int(qsub_id), question_id=int(question_id),
        submission_id=sub.get('assignment_submission_id'),
        graded=bool(sub.get('graded')), score=_num(sub.get('score')),
        applied=[i.id for i in rubric if i.id in on],
        points=_num(ev.get('points')), comment=ev.get('comments'),
        grader_id=ev.get('user_id'),
        scoring_type=(d.get('question') or {}).get('scoring_type'),
        rubric=rubric,
        pages=[{'number': p.get('number'), 'url': p.get('url')}
               for p in d.get('pages') or []])


def plan(live: Grade, items: Optional[Iterable[int]] = None,
         points: Optional[float] = None,
         comment: Optional[str] = None) -> Grade:
    """Return the grade a save would set; write nothing.

    Args:
        live (Grade): the grade as read
        items (Iterable[int] | None): ids of the rubric items to apply;
            every other item is unapplied.  None keeps the live ones.
        points (float | None): point adjustment; None keeps the live one,
            0 clears it
        comment (str | None): None keeps the live one, '' clears it

    Returns:
        grade (Grade): live with those changes, marked graded, score None

    Raises:
        ValueError: an item id not on the question's rubric
    """
    ids = [i.id for i in live.rubric]
    want = set(live.applied) if items is None else {int(i) for i in items}
    unknown = sorted(want - set(ids))
    if unknown:
        raise ValueError(f'question {live.question_id} has no rubric items '
                         f'{unknown} (its items: {ids})')
    return dataclasses.replace(
        live, graded=True, score=None, applied=[i for i in ids if i in want],
        points=live.points if points is None else float(points),
        comment=live.comment if comment is None else comment)


def save(s: Session, course_id: int, question_id: int, qsub_id: int,
         items: Optional[Iterable[int]] = None,
         points: Optional[float] = None, comment: Optional[str] = None,
         expect: Optional[Grade] = None) -> Grade:
    """Save a question submission's grade, then read it back.

    Sends every rubric item as applied or not, and the adjustment and
    comment, as the grading page's save does.  Arguments not given keep
    their live values, so save(..., items=[...]) changes only the items.
    Does nothing if the grade is already as asked.

    Args:
        items (Iterable[int] | None): ids of the rubric items to apply;
            every other item is unapplied.  None keeps the live ones.
        points (float | None): point adjustment added to the rubric score;
            None keeps the live one, 0 clears it
        comment (str | None): None keeps the live one, '' clears it
        expect (Grade | None): the grade as read earlier; refuse unless the
            live grade still has its items, adjustment and comment

    Returns:
        grade (Grade): as read back, score included

    Raises:
        ValueError: the live grade differs from expect, or an item id is
            not on the question's rubric; nothing is written
        GradescopeError: Gradescope refused, or the grade reads back
            otherwise
    """
    live = read(s, course_id, question_id, qsub_id)
    if expect is not None and expect.state() != live.state():
        raise ValueError(f'question submission {qsub_id} changed since it '
                         f'was read: {_show(expect)} -> {_show(live)}')
    want = plan(live, items, points, comment)
    if want.state() == live.state():
        return live
    on = set(want.applied)
    body = {'rubric_items': {str(i.id): {'score': str(i.id in on).lower()}
                             for i in live.rubric},
            'question_submission_evaluation': {'points': want.points,
                                               'comments': want.comment}}
    path = _path(course_id, question_id, qsub_id)
    s.write('POST', f'{path}/save_grade', body, referer=f'{path}/grade')
    got = read(s, course_id, question_id, qsub_id)
    if got.state() != want.state():
        raise GradescopeError(f'question submission {qsub_id} reads back as '
                              f'{_show(got)}, not {_show(want)}')
    return got


def _show(g: Grade) -> str:
    """Return a one-line summary of what a save sets."""
    graded, items, points, comment = g.state()
    return (f"{'graded' if graded else 'ungraded'}, items {sorted(items)}, "
            f'adjustment {points:+g}, comment {comment!r}')
