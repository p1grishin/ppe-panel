"""Offline checks for the release contract and worker. No Docker socket needed."""
import json
import unittest
from unittest.mock import patch

import update as worker
from ppe import release


def row(number, previous, letter):
    return dict(tag_name='v' + number, body=(
        f'- Note {number}\r\n\r\nPPE-Previous: v{previous}\r\n'
        f'PPE-Image: ghcr.io/{worker.REPO}@sha256:{letter * 64}\r\n'))


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.rows = [row('2.1.10','2.1.9','b'), row('2.1.9','2.1.8','a'),
                     row('2.2.0','2.1.10','c'), dict(tag_name='v3.0.0', prerelease=True),
                     dict(tag_name='v4.0.0', draft=True), dict(tag_name='audio-1')]
        self.net = patch.object(release, 'fetch', side_effect=lambda *_: json.dumps(self.rows).encode())
        self.net.start()
        self.addCleanup(self.net.stop)
        self.running = '2.1.8'
        self.calls = []

    def plan(self):
        return release.latest(worker.REPO, self.running)

    def test_page_and_order(self):
        rows = self.rows
        pages = [[rows[2]] + [{'tag_name':'other'}]*99, rows[:2]+rows[3:]]
        with patch.object(release,'fetch',side_effect=[json.dumps(p) for p in pages]):
            plan = self.plan()
        self.assertEqual([i['target'] for i in plan['steps']], ['2.1.9','2.1.10','2.2.0'])
        self.assertEqual(plan['steps'][0]['notes'], '- Note 2.1.9')
        self.assertEqual(plan['token'], self.plan()['token'])
        self.assertFalse(release.latest(worker.REPO, '2.2.0')['newer'])

    def test_block_gap_and_foreign_image(self):
        middle = self.rows.pop(0)
        with self.assertRaises(release.UpdateError):
            self.plan()
        middle['body'] = middle['body'].replace(worker.REPO, 'other/project')
        self.rows.append(middle)
        with self.assertRaises(release.UpdateError):
            self.plan()

    def execute(self, job, fail=''):
        def docker(operation, *args, **kw):
            if operation == 'pull':
                self.calls.append(args[0][-1])
                return ''
            number = {'a':'2.1.9', 'b':'2.1.10','c':'2.2.0'}[args[-1][-1]]
            return json.dumps({'org.opencontainers.image.version':number,
                               'org.opencontainers.image.source':'https://github.com/'+worker.REPO})

        def deploy(config, old, target, image, report):
            self.assertEqual(config[0]['Id'], self.running)
            self.assertEqual(old, self.running)
            if target == fail:
                raise worker.Failure('rollback')
            self.running = target
            return target

        with patch.object(worker,'settings',side_effect=lambda: [{'Id':self.running}]), \
             patch.object(worker,'health',side_effect=lambda ident: ident), \
             patch.object(worker,'docker',side_effect=docker), patch.object(worker,'deploy',side_effect=deploy):
            worker.install(job, lambda *_: None)

    def test_resume(self):
        with self.assertRaisesRegex(worker.Failure, 'Шаг 2 из 3'):
            self.execute(self.plan(), '2.1.10')
        self.assertEqual(self.running, '2.1.9')
        self.assertEqual(self.calls, ['a','b'])
        self.execute(self.plan())
        self.assertEqual(self.calls, ['a','b','b','c'])
        self.assertEqual(self.running, '2.2.0')

    def test_plan_lock(self):
        job = self.plan()
        self.rows[1]['body'] += 'A correction'
        with self.assertRaises(worker.Failure):
            self.execute(job)
        del job['token']
        with self.assertRaises(worker.Failure):
            self.execute(job)
        self.assertFalse(self.calls)


class AudioNamesTest(unittest.TestCase):
    def test_migrate_and_keep_manual(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ppe.db import Database
        from ppe.instruction_names import MANAGED, migrate_names, target_names
        key = 'ege_09_written'
        old = 'github-' + key + '-' + 'a'*16 + '.mp3'
        with TemporaryDirectory() as folder:
            db = Database(Path(folder), Path('static'))
            db.initialize()
            with db.write() as cx:
                for name, digest in [(old,'a'*64), (key+'.mp3','b'*64)]:
                    cx.execute("INSERT INTO media VALUES('instructions',?,?,5,'audio/mpeg')", (name,digest))
                sid = cx.execute('SELECT id FROM subjects WHERE preset_key=?', (key,)).fetchone()[0]
                cx.execute('UPDATE subjects SET audio_file=? WHERE id=?', (old,sid))
                db.set_setting(cx,MANAGED,{sid:[old,'a'*64]})
            migrate_names(db)
            migrate_names(db)
            with db.read() as cx:
                managed = db.get_setting(cx,MANAGED)
                names = dict(cx.execute("SELECT name,sha256 FROM media WHERE category='instructions'"))
                rows = cx.execute('SELECT * FROM subjects').fetchall()
                self.assertEqual(names[key+'.mp3'],'b'*64)
                self.assertNotIn(old,names)
                self.assertEqual(managed[sid], [key+' (2).mp3','a'*64])
                self.assertEqual(target_names(rows,{key:{}},managed,names)[key], key+' (2).mp3')


class HeadquartersTest(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ppe.db import Database
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(Path(directory.name), Path('static'))
        self.db.initialize()
        self.db.save_room_registry([dict(number='0201')])
        self.room = dict(number='0201', subject_id='preset_ege_06_standard', organization_ids=['A'])
        self.db.save_rooms([self.room], dict(organizations=[
            dict(id='A', name='Маяк', code='13780'), dict(id='B', name='Лицей', code='222222')]))
        state = self.db.snapshot()
        self.sid = state['active_session_id']
        self.rev = state['revision']

    def mark(self, checked, code='exam_finished'):
        return self.db.set_hq_mark(self.sid, '0201', code, checked, self.db.snapshot()['revision'])

    def test_organization_column_and_form(self):
        view = self.db.viewer('0201')
        self.assertEqual(view['system_values']['organization_code'], '013780')
        self.assertIn('013780', view['meta']['org_text'])
        self.db.save_rooms([dict(self.room, organization_ids=['A', 'B'])])
        view = self.db.viewer('0201')
        self.assertEqual(view['system_values']['organization_code'], '')
        for code in ['013780', '222222']:
            self.assertIn(code, view['meta']['org_text'])

    def test_mark_and_real_event(self):
        from ppe.db import DomainError
        self.mark(True)
        self.assertEqual(self.mark(True)['marks'], ['exam_finished'])
        self.assertEqual(self.mark(False)['marks'], [])
        self.mark(True)
        self.assertNotIn('exam_finished', self.db.viewer('0201')['statuses'])
        self.assertEqual(self.rev, self.db.snapshot()['revision'])
        with self.db.read() as cx:
            self.assertEqual(cx.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)
        self.db.submit('0201', 'exam_finished', 'real_message_0201', self.sid)
        for checked in [False, True]:
            with self.assertRaises(DomainError):
                self.mark(checked)
        room = self.db.snapshot()['rooms'][0]
        self.assertTrue(room['statuses']['exam_finished']['occurred_at'])
        self.assertEqual(room['hq_marks'], [])

    def test_unavailable_or_stale(self):
        from ppe.db import DomainError
        for code in ['listening_finished', 'tech_spec', 'missing']:
            with self.assertRaises(DomainError):
                self.mark(True, code)
        with self.assertRaises(DomainError):
            self.db.set_hq_mark(self.sid, '0201', 'exam_finished', True, self.rev - 1)
        self.db.create_session('Другой день', '17.12.2026', clone=True, activate=True)
        with self.assertRaises(DomainError):
            self.mark(True)

    def test_lifetime(self):
        self.mark(True, 'materials_exported')
        self.db.save_rooms([self.room])
        self.assertEqual(self.db.snapshot()['rooms'][0]['hq_marks'], ['materials_exported'])
        other = self.db.create_session('Другой день', '17.12.2026', clone=True)
        self.assertEqual(self.db.snapshot(other['id'])['rooms'][0]['hq_marks'], [])
        self.db.save_rooms([dict(self.room, subject_id='preset_ege_01_standard')])
        self.assertEqual(self.db.snapshot()['rooms'][0]['hq_marks'], [])
        self.mark(True)
        self.db.session_action(self.sid, 'clear', self.db.snapshot()['revision'], 'admin')
        with self.db.read() as cx:
            self.assertEqual(cx.execute('SELECT COUNT(*) FROM hq_marks').fetchone()[0], 0)
            self.assertEqual(cx.execute('PRAGMA foreign_key_check').fetchall(), [])
