"""An in-memory stand-in for the slice of Gradescope gscope talks to.

Pages are rendered from a small state dict the same way Gradescope ships them:
JSON in data-react-props attributes plus a csrf-token meta tag.  Writes mutate
the state, so a test can push a rubric and read it back.  All data is made up.
"""
import csv
import html
import io
import json
import re
import zipfile
from urllib.parse import urlparse

import requests

CSRF = 'test-csrf-token'


def props_attr(d):
    return f'<div data-react-props="{html.escape(json.dumps(d), quote=True)}"></div>'


def page(title, *blobs):
    return (f'<html><head><title>{title} | Gradescope</title>'
            f'<meta name="csrf-token" content="{CSRF}"></head><body>'
            + ''.join(props_attr(b) for b in blobs) + '</body></html>')


class Form(dict):
    """A form-encoded body: the last value per name, as Rails reads it, plus every pair."""

    def __init__(self, pairs):
        super().__init__(pairs)
        self.pairs = list(pairs)


class Resp:
    def __init__(self, url, status=200, text='', history=(), headers=None,
                 content=None):
        self.url, self.status_code, self.text = url, status, text
        self.content = text.encode() if content is None else content
        self.history = list(history)
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(self.status_code)


def default_state():
    return {
        'courses': {11: {'shortname': 'TEST101 Fall', 'name': 'Test Course 101'}},
        'assignments': {
            21: {'course': 11, 'title': 'quiz1a_q1', 'questions': [
                {'id': 31, 'title': 'Bayes', 'weight': '20.0', 'scoring_type': 'negative',
                 'parent_id': None, 'type': 'FreeResponseQuestion', 'children': None}]},
            22: {'course': 11, 'title': 'quiz1a_q2', 'questions': [
                {'id': 32, 'title': 'Perceptron', 'weight': '20.0', 'scoring_type': 'negative',
                 'parent_id': None, 'type': 'QuestionGroup', 'children': [
                     {'id': 33, 'title': '2.1', 'weight': '16.0', 'scoring_type': 'negative',
                      'parent_id': 32, 'type': 'FreeResponseQuestion', 'children': None},
                     {'id': 34, 'title': '2.2', 'weight': '4.0', 'scoring_type': 'positive',
                      'parent_id': 32, 'type': 'FreeResponseQuestion', 'children': None}]}]},
            # A version-set member the dashboard leaves out, as it does older ones.
            23: {'course': 11, 'title': 'quiz0b_q1', 'questions': [], 'container': 41,
                 'version_name': 'Version B', 'dashboard': False},
            # A dated (online) assignment, also off the dashboard.
            24: {'course': 11, 'title': 'hw1_survey', 'questions': [], 'dashboard': False,
                 'type': 'OnlineAssignment',
                 'dates': {'releaseDate': '2026-09-18T08:14', 'dueDate': '2026-09-29T23:59'}},
        },
        'containers': {41: {'course': 11, 'title': 'quiz0_q1'}},
        'items': [],            # rubric item dicts, as Gradescope returns them
        'next_id': 1000,
        'batches': [],          # {id, assignment, filename, pages}
        'submissions': [],      # {id, assignment, batch_id, user_ids}
        'roster_users': [{'id': 501, 'name': 'Ada Lovelace', 'email': 'ada@x.edu', 'sid': '001', 'role': 'student'},
                         {'id': 502, 'name': 'Grace Hopper', 'email': 'Grace@X.edu', 'sid': '002', 'role': 'student'}],
        'roster_csv': 'First Name,Last Name,SID,Email,Role\nAda,Lovelace,001,ada@x.edu,Student\n',
        # Question submissions: {id: {question, submission, applied (item
        # ids), points (str | None), comments, grader (user id | None),
        # graded}}.  A save makes 'me', the logged-in user, the grader.
        'qsubs': {},
        'me': 777,
    }


class FakeGradescope:
    """Quacks like requests.Session for Session.request()."""

    def __init__(self, state=None, logged_in=True, sso=True):
        self.state = state or default_state()
        self.logged_in = logged_in
        self.sso = sso                      # False: a session not from single sign-on
        self.cookies = requests.cookies.RequestsCookieJar()
        self.headers = {}
        self.calls = []                     # (method, path, body or None, headers)

    # -- routing ---------------------------------------------------------------
    def request(self, method, url, data=None, headers=None, files=None, **kw):
        path = urlparse(url).path
        body = json.loads(data) if isinstance(data, str) and data else data
        if isinstance(data, (list, tuple)):
            body = Form(data)
        if files:
            body = {**(body or {}), **{k: (v[0], v[1].read()) for k, v in files.items()}}
        self.calls.append((method, path, body, headers or {}))
        if not self.logged_in and path not in ('/', '/login'):
            return Resp('https://www.gradescope.com/', 200, page('Gradescope'),
                        history=[Resp(url, 302)])
        form_token = body.get('authenticity_token') if isinstance(body, dict) else None
        if method != 'GET' and CSRF not in ((headers or {}).get('X-CSRF-Token'), form_token):
            return Resp(url, 422, '{"error":"bad csrf"}')
        for pattern, handler in self.routes():
            m = re.fullmatch(pattern, path)
            if m and handler[0] == method:
                return handler[1](url, body, *m.groups())
        return Resp(url, 404, '{"error":"Not Found"}')

    def routes(self):
        return [
            (r'/account', ('GET', self.account)),
            (r'/courses/(\d+)', ('GET', self.course_page)),
            (r'/courses/(\d+)/memberships\.csv', ('GET', self.roster)),
            (r'/courses/(\d+)/assignments/(\d+)/rubric/edit', ('GET', self.rubric_page)),
            (r'/courses/(\d+)/assignments/(\d+)/outline/edit', ('GET', self.outline_page)),
            (r'/courses/(\d+)/assignments', ('GET', self.assignments_page)),
            (r'/courses/(\d+)/assignment_containers', ('POST', self.create_container)),
            (r'/courses/(\d+)/assignments', ('POST', self.create_assignment)),
            (r'/courses/(\d+)/assignments/(\d+)', ('POST', self.assignment_post)),
            (r'/courses/(\d+)/assignments/(\d+)/edit', ('GET', self.edit_page)),
            (r'/courses/(\d+)/assignments/(\d+)/regrade_requests', ('GET', self.regrade_page)),
            (r'/courses/(\d+)/assignments/(\d+)/outline/', ('PATCH', self.save_outline)),
            (r'/courses/(\d+)/questions/(\d+)/save_grading_options', ('POST', self.grading_options)),
            (r'/courses/(\d+)/assignments/(\d+)/submission_batches', ('GET', self.batches)),
            (r'/courses/(\d+)/assignments/(\d+)/submission_batches', ('POST', self.upload)),
            (r'/courses/(\d+)/assignments/(\d+)/submission_batches/(\d+)', ('GET', self.one_batch)),
            (r'/courses/(\d+)/assignments/(\d+)/submission_batches/(\d+)/create_submissions',
             ('POST', self.create_submissions)),
            (r'/courses/(\d+)/assignments/(\d+)/submissions', ('GET', self.submissions)),
            (r'/courses/(\d+)/assignments/(\d+)/submissions/(\d+)/identify', ('PATCH', self.identify)),
            (r'/courses/(\d+)/assignments/(\d+)/submissions/(\d+)/detach_name', ('PATCH', self.detach)),
            (r'/courses/(\d+)/assignments/(\d+)/export_evaluations', ('GET', self.export_evaluations)),
            (r'/courses/(\d+)/questions/(\d+)/submissions/(\d+)/grade', ('GET', self.grade_page)),
            (r'/courses/(\d+)/questions/(\d+)/submissions/(\d+)/save_grade', ('POST', self.save_grade)),
            (r'/courses/(\d+)/questions/(\d+)/rubric_items', ('POST', self.create_item)),
            (r'/courses/(\d+)/questions/(\d+)/rubric/update_entries', ('PATCH', self.update)),
            (r'/courses/(\d+)/questions/(\d+)/rubric/delete_entries', ('DELETE', self.delete)),
        ]

    # -- pages -----------------------------------------------------------------
    def account(self, url, body):
        boxes = ''.join(
            f'<a class="courseBox" data-loginrequired="false" href="/courses/{cid}">'
            f'<h3 class="courseBox--shortname" title="x">{c["shortname"]}</h3>'
            f'<div class="courseBox--name" title="x">{c["name"]}</div></a>'
            for cid, c in self.state['courses'].items())
        return Resp(url, 200, page('Your Courses').replace('</body>', boxes + '</body>'))

    def course_page(self, url, body, cid):
        if not self.sso and int(cid) in self.state.get('sso_only', ()):
            return Resp(url, 401, json.dumps({'warning': f'{self.state["courses"][int(cid)]["shortname"]} can '
                                              'only be accessed by logging in through your LMS or Single Sign-On.'}))
        rows = [{'type': 'assignment', 'id': f'assignment_{aid}', 'title': a['title'],
                 'url': f'/courses/{cid}/assignments/{aid}', 'total_points': '20.0',
                 'num_active_submissions': 7, 'grading_progress': 0.0, 'is_published': False}
                for aid, a in self.state['assignments'].items()
                if a['course'] == int(cid) and a.get('dashboard', True)]
        return Resp(url, 200, page('Dashboard', {'table_data': rows, 'course_dashboard': True}))

    def roster(self, url, body, cid):
        return Resp(url, 200, self.state['roster_csv'])

    def _qids(self, aid):
        out, todo = [], list(self.state['assignments'][aid]['questions'])
        while todo:
            q = todo.pop()
            out.append(q['id'])
            todo += q.get('children') or []
        return out

    def rubric_page(self, url, body, cid, aid):
        a = self.state['assignments'][int(aid)]
        qids = self._qids(int(aid))
        items = [i for i in self.state['items'] if i['question_id'] in qids]
        return Resp(url, 200, page('Create Rubric', {
            'assignment': {'id': int(aid), 'title': a['title']},
            'questions': a['questions'], 'rubric_items': items, 'rubric_item_groups': []}))

    def outline_page(self, url, body, cid, aid):
        a = self.state['assignments'][int(aid)]
        has = any(x['assignment'] == int(aid) for x in self.state['submissions'])
        return Resp(url, 200, page('Edit Outline', {
            'assignment': {'id': int(aid), 'id_regions': a.get('id_regions')},
            'outline': a['questions'], 'has_submissions_and_students': has}))

    def assignments_page(self, url, body, cid):
        rows = [{'type': 'assignment_container', 'id': f'assignment_container_{k}', 'title': c['title'],
                 'url': f'/courses/{cid}/assignment_containers/{k}', 'is_published': True}
                for k, c in self.state.get('containers', {}).items() if c['course'] == int(cid)]
        for aid, a in self.state['assignments'].items():
            if a['course'] != int(cid):
                continue
            k = a.get('container')
            rows.append({'type': 'assignment', 'id': f'assignment_{aid}', 'title': a['title'],
                         'container_id': k, 'version_name': a.get('version_name'),
                         'is_versioned_assignment': k is not None,
                         'parent_id': f'assignment_container_{k}' if k else None,
                         'url': f'/courses/{cid}/assignments/{aid}', 'total_points': '20.0',
                         'num_active_submissions': 7, 'grading_progress': 0.0,
                         'is_published': a.get('published', False),
                         'submission_window': {'release_date': (a.get('dates') or {}).get('releaseDate')}})
        return Resp(url, 200, page('Assignments', {'table_data': rows}))

    def _settings(self, a):
        return a.setdefault('settings', {'submissions_anonymized': '0', 'rubric_locking_setting': 'all_edit',
                                         'ignored_files': '*.pyc', 'autograder_timeout': '600'})

    def edit_page(self, url, body, cid, aid):
        """The Settings page: a Rails form, plus the date picker's React props."""
        a = self.state['assignments'][int(aid)]
        st = self._settings(a)
        esc = lambda x: html.escape(x, quote=True)
        on = lambda x: ' checked="checked"' if x else ''
        radios = ''.join(f'<input type="radio" value="{v}"{on(st["rubric_locking_setting"] == v)} '
                         f'name="assignment[rubric_locking_setting]" />'
                         for v in ('all_edit', 'instructor_edit', 'no_edit'))
        opts = ''.join(f'<option{" selected=\"selected\"" if st["autograder_timeout"] == v else ""} '
                       f'value="{v}">{v} s</option>' for v in ('600', '1200'))
        dates = {'hardDueDateEnabled': False, 'syncLmsDueDate': False, **(a.get('dates') or {})}
        form = (f'<form class="form js-assignmentForm" id="assignment_form" action="/courses/{cid}/assignments/{aid}" '
                'method="post"><input name="utf8" type="hidden" value="&#x2713;" />'
                '<input type="hidden" name="_method" value="patch" />'
                f'<input type="hidden" name="authenticity_token" value="{CSRF}" />'
                f'<input type="hidden" name="assignment[type]" value="{a.get("type", "PDFAssignment")}" />'
                '<input name="template_pdf" type="file" />'
                f'<input type="text" value="{esc(a["title"])}" name="assignment[title]" id="assignment_title" />'
                '<input name="assignment[submissions_anonymized]" type="hidden" value="0" />'
                f'<input type="checkbox" value="1"{on(st["submissions_anonymized"] == "1")} '
                'name="assignment[submissions_anonymized]" />'
                '<input type="number" disabled="disabled" name="assignment[time_limit_in_minutes]" />'
                + radios +
                f'<textarea name="assignment[ignored_files]">\n{esc(st["ignored_files"])}</textarea>'
                f'<select name="assignment[autograder_timeout]">{opts}</select>'
                + props_attr(dates).replace('<div ', '<div data-react-class="SetupDueDateFormGroup" ')
                + '</form><button form="assignment_form" type="submit">Save</button>')
        return Resp(url, 200, page('Assignment Settings').replace('</body>', form + '</body>'))

    def regrade_page(self, url, body, cid, aid):
        a = self.state['assignments'][int(aid)]
        rg = a.setdefault('regrade', {'enabled': True, 'start': '', 'end': '2026-12-16T23:59'})
        form = (f'<form class="edit_assignment" id="edit_assignment_{aid}" action="/courses/{cid}/assignments/{aid}" '
                f'method="post"><input type="hidden" name="_method" value="patch" />'
                f'<input type="hidden" name="authenticity_token" value="{CSRF}" />'
                '<input name="assignment[regrades_enabled]" type="hidden" value="0" />'
                '<input type="checkbox" value="1"' + (' checked="checked"' if rg['enabled'] else '')
                + ' name="assignment[regrades_enabled]" />'
                f'<div class="js-regradeRequestStartDate" data-object="assignment" data-value="{rg["start"]}"></div>'
                f'<div class="js-regradeRequestEndDate" data-object="assignment" data-value="{rg["end"]}"></div>'
                '<input type="submit" name="commit" value="Save" /></form>')
        return Resp(url, 200, page('Regrade Requests').replace('</body>', form + '</body>'))

    def _new_id(self):
        self.state['next_id'] += 1
        return self.state['next_id'] - 1

    # -- writes ----------------------------------------------------------------
    def create_item(self, url, body, cid, qid):
        it = body['rubric_item']
        pos = sum(1 for i in self.state['items'] if i['question_id'] == int(qid))
        new = {'id': self.state['next_id'], 'question_id': int(qid),
               'description': it['description'], 'weight': f"{float(it['weight']):.1f}",
               'position': pos, 'group_id': it.get('group_id')}
        self.state['next_id'] += 1
        self.state['items'].append(new)
        return Resp(url, 200, json.dumps({k: v for k, v in new.items() if k != 'question_id'}))

    def update(self, url, body, cid, qid):
        for iid, fields in body['rubric_items'].items():
            for i in self.state['items']:
                if i['id'] == int(iid):
                    i.update({k: (f'{float(v):.1f}' if k == 'weight' else v) for k, v in fields.items()})
        return Resp(url, 200, '{}')

    def delete(self, url, body, cid, qid):
        ids = set(body['rubric_item_ids'])
        self.state['items'] = [i for i in self.state['items'] if i['id'] not in ids]
        return Resp(url, 204, '')

    def create_assignment(self, url, body, cid):
        if not body.get('assignment[title]') or 'template_pdf' not in body:
            return Resp(url, 200, page('Create Assignment'))        # the form again
        aid = self._new_id()
        self.state['assignments'][aid] = {'course': int(cid), 'title': body['assignment[title]'],
                                          'questions': [], 'template': body['template_pdf'][0]}
        return Resp(url, 302, '', headers={'Location': f'https://www.gradescope.com/courses/{cid}/assignments/{aid}/outline/edit'})

    def create_container(self, url, body, cid):
        """JSON only: a form-encoded body 422s, as on Gradescope."""
        ids = body.get('assignment_ids') if isinstance(body, dict) else None
        if not isinstance(ids, list):
            return Resp(url, 422,
                        '{"error":"assignment_ids is not a valid array"}')
        k = self._new_id()
        self.state['containers'][k] = {'course': int(cid),
                                       'title': body['title']}
        ids = body['assignment_ids']
        if self.state.get('on_container'):
            ids = self.state['on_container'](ids)
        for aid in ids:
            self.state['assignments'][int(aid)]['container'] = k
        return Resp(url, 200, '{}')

    def assignment_post(self, url, body, cid, aid):
        if body.get('_method') == 'patch':
            return self.update_assignment(url, body, cid, aid)
        if body.get('_method') != 'delete':
            return Resp(url, 404)
        del self.state['assignments'][int(aid)]
        return Resp(url, 302, '', headers={'Location': f'/courses/{cid}/assignments'})

    def update_assignment(self, url, body, cid, aid):
        """Rails update: fields present are saved; a dated assignment's date strings are
        read as sent, so leaving them out clears the dates."""
        a = self.state['assignments'][int(aid)]
        if 'assignment[regrade_request_end_string]' in body:
            return self.update_regrades(url, body, cid, aid)
        if not body.get('assignment[title]'):
            return Resp(url, 200, page('Assignment Settings'))
        if not self.state.get('ignore_title'):
            a['title'] = body['assignment[title]']
        st = self._settings(a)
        for k, v in body.items():
            m = re.fullmatch(r'assignment\[(\w+)\]', k)
            if m and m.group(1) in st:
                st[m.group(1)] = v
        if a.get('dates'):
            a['dates']['releaseDate'] = body.get('assignment[release_date_string]')
            a['dates']['dueDate'] = body.get('assignment[due_date_string]')
        if self.state.get('on_patch'):
            self.state['on_patch'](a)
        return Resp(url, 302, '', headers={'Location': f'/courses/{cid}/assignments/{aid}/edit'})

    def update_regrades(self, url, body, cid, aid):
        """The Regrade Requests form: a checkbox plus two date strings."""
        a = self.state['assignments'][int(aid)]
        rg = a.setdefault('regrade', {'enabled': True, 'start': '',
                                      'end': '2026-12-16T23:59'})
        field = 'assignment[regrade_request_{}_string]'.format
        rg.update(enabled=body.get('assignment[regrades_enabled]') == '1',
                  start=body.get(field('start'), ''), end=body[field('end')])
        if self.state.get('on_patch'):
            self.state['on_patch'](a)
        back = f'/courses/{cid}/assignments/{aid}/regrade_requests'
        return Resp(url, 302, '', headers={'Location': back})

    def save_outline(self, url, body, cid, aid):
        a = self.state['assignments'][int(aid)]

        def build(q, parent):
            qid = q.get('id') or self._new_id()
            kids = q.get('children')
            out = {'id': qid, 'title': q['title'], 'weight': f"{float(q['weight']):.1f}",
                   'scoring_type': 'negative', 'parent_id': parent,
                   'type': 'QuestionGroup' if kids else 'FreeResponseQuestion',
                   'crop_rect_list': q['crop_rect_list'], 'children': None}
            if not q.get('id'):         # Gradescope gives every new question a "Correct" item
                self.state['items'].append({'id': self._new_id(), 'question_id': qid, 'description': 'Correct',
                                            'weight': '0.0', 'position': 0, 'group_id': None})
            if kids:
                out['children'] = [build(c, qid) for c in kids]
            return out
        a['questions'] = [build(q, None) for q in body['question_data']]
        a['id_regions'] = body['assignment']['identification_regions']
        return Resp(url, 200, json.dumps({'path': f'/courses/{cid}/assignments/{aid}/outline/edit'}))

    def _walk(self, qs):
        for q in qs:
            yield q
            yield from self._walk(q.get('children') or [])

    def grading_options(self, url, body, cid, qid):
        for a in self.state['assignments'].values():
            for q in self._walk(a['questions']):
                if q['id'] == int(qid):
                    q['scoring_type'] = body['question']['scoring_type']
        return Resp(url, 200, '{}')

    def _batch_json(self, b):
        n = sum(1 for x in self.state['submissions'] if x['batch_id'] == b['id'])
        return {'id': b['id'], 'page_count': 4, 'complete_status': 'ready',
                'status': 'was_automatically_split' if n else None,
                'num_active_submissions': n,
                'updated_at': '2026-10-01T10:00:00.000-04:00',
                'suggested_page_indices': [[0, 1], [2, 3]],
                'suggested_page_rotations': [[0, 0], [180, 0]],
                'pdf_attachment': {
                    'url': f"https://s3.example/uploads/{b['filename']}?X-Amz=1",
                    'filename': b['filename'],
                    'pages': [{'id': 900 + k, 'number': k + 1}
                              for k in range(4)]}}

    def batches(self, url, body, cid, aid):
        bs = [self._batch_json(b) for b in self.state['batches'] if b['assignment'] == int(aid)]
        return Resp(url, 200, json.dumps({'batches': bs, 'roster': self.state['roster_users']}))

    def one_batch(self, url, body, cid, aid, bid):
        b = next(b for b in self.state['batches'] if b['id'] == int(bid))
        return Resp(url, 200, json.dumps(self._batch_json(b)))

    def _add_submission(self, aid, bid):
        """Add a submission; state['auto_match'] plays the auto-matcher."""
        who = self.state.get('auto_match')
        self.state['submissions'].append(
            {'id': self._new_id(), 'assignment': int(aid), 'batch_id': bid,
             'user_ids': [who] if who else [], 'automatic': bool(who)})

    def upload(self, url, body, cid, aid):
        """Split each scan into state['split_into'] sheets (2; 0 unsplit)."""
        b = {'id': self._new_id(), 'assignment': int(aid),
             'filename': body['file'][0]}
        self.state['batches'].append(b)
        for _ in range(self.state.get('split_into', 2)):
            self._add_submission(aid, b['id'])
        return Resp(url, 200, json.dumps(self._batch_json(b)))

    def create_submissions(self, url, body, cid, aid, bid):
        """Manage Scans' Confirm: one submission per page group."""
        b = next(b for b in self.state['batches'] if b['id'] == int(bid))
        if body.get('batch_updated_at') != self._batch_json(b)['updated_at']:
            return Resp(url, 422, '{"error":"batch changed"}')
        groups = body['page_infos_list']
        self.state.setdefault('page_infos', []).append(groups)
        made = []
        for _ in groups[:self.state.get('create_limit')]:
            self._add_submission(aid, b['id'])
            made.append({'id': self.state['submissions'][-1]['id']})
        return Resp(url, 200, json.dumps(made))

    def submissions(self, url, body, cid, aid):
        page_no = int((urlparse(url).query.split('page=') + ['1'])[1].split('&')[0])
        subs = [x for x in self.state['submissions'] if x['assignment'] == int(aid)] if page_no == 1 else []
        det = {str(x['id']): {'id': x['id'], 'batch_id': x['batch_id'], 'active_user_ids': x['user_ids'],
                              'ownership_created_automatically': x.get('automatic', False),
                              'graded': False, 'grading_progress': 0.0} for x in subs}
        return Resp(url, 200, json.dumps({'submissions': list(det.values()), 'detailed_submissions': det}))

    def identify(self, url, body, cid, aid, sid):
        """Add the user to the owners, so a rematch needs detach_name first."""
        if self.state.get('ignore_identify'):
            return Resp(url, 200, '{}')
        for x in self.state['submissions']:
            if x['id'] == int(sid):
                uid = int(body['assignment_submission[user_id]'])
                x['user_ids'] = x['user_ids'] + [uid]
                x['automatic'] = False
        return Resp(url, 200, '{}')

    def detach(self, url, body, cid, aid, sid):
        for x in self.state['submissions']:
            if x['id'] == int(sid):
                x['user_ids'] = []
        return Resp(url, 200, '{}')

    # -- grading ---------------------------------------------------------
    def _question(self, qid):
        for aid, a in self.state['assignments'].items():
            for q in self._walk(a['questions']):
                if q['id'] == int(qid):
                    return aid, q
        raise KeyError(qid)

    def _items(self, qid):
        return [i for i in self.state['items'] if i['question_id'] == qid]

    def _score(self, g):
        """Rubric score plus adjustment, kept within 0 and full marks."""
        _, q = self._question(g['question'])
        full = float(q['weight'])
        ws = [float(i['weight']) for i in self.state['items']
              if i['id'] in g['applied']]
        neg = q['scoring_type'] == 'negative'
        base = full - sum(ws) if neg else sum(ws)
        return max(0.0, min(full, base + float(g['points'] or 0)))

    def grade_page(self, url, body, cid, qid, qsid):
        g = self.state['qsubs'].get(int(qsid))
        if g is None or g['question'] != int(qid):
            return Resp(url, 404, page('Not Found'))
        aid, q = self._question(qid)
        ev = None
        if g.get('grader') is not None:
            ev = {'points': g['points'], 'comments': g['comments'],
                  'user_id': g['grader'], 'autograded': False,
                  'question_submission_id': int(qsid),
                  'id': 5000 + int(qsid)}
        score = f'{self._score(g):.1f}' if g['graded'] else None
        save = f'/courses/{cid}/questions/{qid}/submissions/{qsid}/save_grade'
        props = {
            'assignment': {'id': aid,
                           'title': self.state['assignments'][aid]['title']},
            'question': {'id': q['id'], 'title': q['title'],
                         'weight': q['weight'],
                         'scoring_type': q['scoring_type'],
                         'assignment_id': aid},
            'submission': {'id': int(qsid), 'question_id': int(qid),
                           'graded': g['graded'], 'score': score,
                           'assignment_submission_id': g['submission']},
            'evaluation': ev,
            'rubric_items': [{**i, 'locked': False}
                             for i in self._items(int(qid))],
            'rubric_item_applications': {str(i): True for i in g['applied']},
            'pages': [{'id': 900 + k, 'number': k + 1,
                       'url': f'https://s3.example/p{k + 1}.jpg'}
                      for k in range(2)],
            'urls': {'save_grade': save}}
        timeout = {'sessionTimeoutMinutes': 60}
        return Resp(url, 200, page('Grade Submission', timeout, props))

    def save_grade(self, url, body, cid, qid, qsid):
        g = self.state['qsubs'][int(qsid)]
        applied = set(g['applied'])
        for iid, v in body['rubric_items'].items():
            if v['score'] == 'true':
                applied.add(int(iid))
            else:
                applied.discard(int(iid))
        ev = body['question_submission_evaluation']
        pts = None if ev['points'] is None else f"{float(ev['points']):.1f}"
        g.update(applied=sorted(applied), graded=True,
                 grader=self.state['me'], points=pts,
                 comments=ev['comments'])
        if self.state.get('on_save'):
            self.state['on_save'](g)
        return Resp(url, 200, json.dumps({'score': self._score(g)}))

    def _eval_csv(self, n, q):
        """One question's CSV, laid out as Gradescope's export."""
        users = {u['id']: u for u in self.state['roster_users']}
        owner = {x['id']: x['user_ids'] for x in self.state['submissions']}
        items = self._items(q['id'])
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(['Assignment Submission ID', 'Question Submission ID',
                    'First Name', 'Last Name', 'SID', 'Email', 'Sections',
                    'Score', 'Submission Time']
                   + [i['description'] for i in items]
                   + ['Adjustment', 'Comments', 'Grader', 'Tags'])
        for qsid, g in self.state['qsubs'].items():
            if g['question'] != q['id']:
                continue
            uid = (owner.get(g['submission']) or [None])[0]
            u = users.get(uid, {})
            first, _, last = (u.get('name') or '').partition(' ')
            score = self._score(g) if g['graded'] else ''
            w.writerow([g['submission'], qsid, first, last,
                        u.get('sid', ''), u.get('email', ''), '', score,
                        '2026-10-01 10:00:00 -0400']
                       + [str(i['id'] in g['applied']).lower()
                          for i in items]
                       + [g['points'] or '', g['comments'] or '',
                          'Tess Grader' if g.get('grader') else '', ''])
        pad = [''] * 8
        w.writerow([])
        w.writerow(['Point Values'] + pad + [i['weight'] for i in items])
        w.writerow(['Rubric Numbers'] + pad
                   + [f'{n}.{k + 1}' for k in range(len(items))])
        w.writerow(['Scoring Method', f"{q['scoring_type']} scoring"])
        return '\ufeff' + out.getvalue()

    def export_evaluations(self, url, body, cid, aid):
        """A zip of a folder holding one CSV per leaf question."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr(f'TEST101_{aid}/', '')
            qs = self.state['assignments'][int(aid)]['questions']
            for n, q in self._numbered(qs):
                if not q.get('children'):
                    title = q['title'].replace(' ', '_')
                    z.writestr(f'TEST101_{aid}/{n}_{title}.csv',
                               self._eval_csv(n, q))
        return Resp(url, 200, headers={'Content-Type': 'application/zip'},
                    content=buf.getvalue())

    def _numbered(self, qs):
        for i, q in enumerate(qs, 1):
            yield str(i), q
            for j, c in enumerate(q.get('children') or [], 1):
                yield f'{i}.{j}', c

    def writes(self):
        return [c for c in self.calls if c[0] != 'GET']
