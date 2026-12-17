"""Regression checks for independent installations and live display settings."""
import contextlib
import io
import itertools
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ppe.db import Database, DomainError
from scripts import install
import update


class InstallerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.enterContext(patch.object(install, 'INSTANCES', self.folder))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_defaults(self):
        with patch('builtins.input', side_effect=['', '']), patch.object(install, 'docker', return_value=''), \
                patch.object(install, 'port_error', return_value=''):
            self.assertEqual(install.ask_name(), 'ppe-panel')
            self.assertEqual(install.ask_port(), 8000)

    def test_both_names_project_network_and_directory(self):
        def docker(*args):
            if args[0] == 'network':
                return 'ppeip-stale_default'
            self.assertIn('-a', args)
            return 'busy\tx\nsite-update\ty\nother\tppeip-old\n'
        (self.folder / 'existing').mkdir()
        with patch.object(install, 'docker', docker), patch('builtins.input', side_effect=[
                '../a', 'busy', 'site', 'old', 'existing', 'stale', 'ok-1']):
            self.assertEqual(install.ask_name(), 'ok-1')

    def test_port_retry_and_password(self):
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            busy = server.getsockname()[1]
            with socket.socket() as free:
                free.bind(('0.0.0.0', 0))
                port = free.getsockname()[1]
            published = f'0.0.0.0:8000->80/tcp, [::]:8002-8005->81-84/tcp, {port}/tcp, 127.0.0.1:{port}->44/udp'
            with patch.object(install, 'docker', return_value=published), patch('builtins.input', side_effect=[
                    '0', 'abc', '65536', '', '8004', str(busy), str(port)]):
                self.assertEqual(install.ask_port(), port)
        with patch('getpass.getpass', side_effect=['', '   ', 'x', ' $a# "']):
            self.assertEqual(install.ask_password(), 'x')
            self.assertEqual(install.ask_password(), ' $a# "')

    def test_recheck_after_dialog(self):
        with patch.object(install, 'name_error', side_effect=['busy', '', '', '']), \
                patch.object(install, 'port_error', side_effect=['busy', '', '']), \
                patch('builtins.input', side_effect=['other', '8001']):
            self.assertEqual(install.check_choices('first', 8000), ('other', 8001))

    def test_password_permissions_and_atomic_replace(self):
        with patch.object(install, 'verify_config'):
            install.prepare(self.folder, 'school', 8011, 'x', None)
        file = self.folder / '.env'
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        content = file.read_text()
        self.assertIn('PPE_UPDATER_NAME=school-update', content)
        self.assertIn('PPE_PORT=8011', content)
        with patch.object(install, 'verify_config', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            install.write_env(self.folder, content, 'other', 'school', 8011)
        self.assertEqual(file.read_text(), content)

    def test_pair_guard(self):
        def info(service, target, project='ppeip-first', source='/one'):
            return {'Config': {'Labels': {update.SERVICE: service, update.PROJ: project}},
                    'Mounts': [{'Destination': target, 'Source': source, 'Type': 'bind', 'RW': True}]}
        agent = info('ppe-updater', '/data')
        with patch.object(update, 'inspect', return_value=agent), patch.object(update, 'EXPECTED_PROJECT', 'ppeip-first'):
            self.assertIs(update.verify_pair(info('ppe-panel', '/app/data')), agent)
            for error in [dict(project='other'), dict(source='/two'), dict(service='other')]:
                with self.assertRaises(update.Failure):
                    update.verify_pair(info(**{'service': 'ppe-panel', 'target': '/app/data', **error}))


class DisplayTest(unittest.TestCase):
    def test_global_live_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp), Path('static'))
            db.initialize()
            db.save_room_registry([{'number': n} for n in ['0201', '0202']])
            db.save_rooms([{'room': n, 'subject_id': db.snapshot()['subjects'][0]['id']} for n in ['0201', '0202']])
            keys = ('audio', 'statuses', 'calls')
            snap = db.snapshot()
            self.assertEqual(snap['display'], dict(seq=0, audio=True, statuses=True, calls=True, auto_time=True))
            for flags in itertools.product((True, False), repeat=3):
                for key, value in zip(keys, flags):
                    config = db.set_display(key, value)
                for room in ('0201', '0202'):
                    data = db.viewer(room)
                    self.assertEqual(data['revision'], snap['revision'])
                    self.assertEqual(tuple(data['display'][k] for k in keys), flags)
            for key, value in [('poster', False), ('left', False), ('audio', 1), ('calls', 'false')]:
                with self.assertRaises(DomainError):
                    db.set_display(key, value)
            db.create_session('Новый день', '17.12.2026', clone=True, activate=True)
            again = Database(Path(tmp), Path('static'))
            again.initialize()
            self.assertEqual(again.snapshot()['display'], config)


class ExamTimeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name), Path('static'))
        self.db.initialize()
        self.subjects = self.db.subjects()
        self.subjects[0]['duration_minutes'] = 210  # synthetic fixture
        self.db.save_subjects(self.subjects)
        self.subject = self.subjects[0]['id']
        self.rooms = [dict(number='0201',subject_id=self.subject,extra_minutes=0),
                      dict(number='0202',subject_id=self.subject,extra_minutes=90)]
        self.db.save_room_registry(self.rooms)
        self.db.save_rooms(self.rooms)
        self.sid = self.db.snapshot()['session']['id']
        self.enterContext(patch('ppe.db.now', return_value='2026-06-02T07:17:59.999+00:00'))

    def act(self, number='0201', action='start', seq=0, text=None):
        return self.db.exam_time(self.sid,number,0,self.subject,action,seq,text)

    def test_moscow_minutes_room_isolation_and_restart(self):
        rev = self.db.snapshot()['revision']
        one = self.act()['timing']
        self.assertEqual(one['start'], '2026-06-02T10:17:00+03:00')
        self.assertEqual(one['end'], '2026-06-02T13:47:00+03:00')
        self.assertEqual(self.db.viewer('0202')['timing'], {})
        two = self.act('0202')['timing']
        self.assertEqual(two['end'], '2026-06-02T15:17:00+03:00')
        self.assertEqual(self.db.snapshot()['revision'], rev)
        again = Database(self.db.data_dir, Path('static'))
        again.initialize()
        self.assertEqual(again.viewer('0201')['timing'], one)
        self.assertEqual(again.viewer('0202')['timing'], two)

    def test_correction_reset_and_duplicate(self):
        first = self.act()['timing']
        for seq in (0,first['seq']):
            with self.assertRaises(DomainError):
                self.act(seq=seq)
        with self.assertRaises(DomainError):
            self.act(action='correct',seq=first['seq'],text='24:15')
        fixed = self.act(action='correct',seq=first['seq'],text='23:17')['timing']
        self.assertEqual(fixed['end'],'2026-06-03T02:47:00+03:00')
        with self.assertRaises(DomainError):
            self.act(action='reset',seq=first['seq'])
        reset = self.act(action='reset',seq=fixed['seq'])['timing']
        self.assertNotIn('start',reset)
        with self.assertRaises(DomainError):
            self.act()
        self.assertIn('start',self.act(seq=reset['seq'])['timing'])

    def test_preserve_active_duration_and_reset_on_reassignment(self):
        first = self.act('0202')['timing']
        self.subjects[0]['duration_minutes'] = 150
        self.db.save_subjects(self.subjects)
        self.db.save_rooms(self.rooms)
        self.assertEqual(self.db.viewer('0202')['timing'],first)
        self.assertEqual(self.act()['timing']['duration_minutes'],150)
        self.rooms[1]['extra_minutes']=15
        with self.assertRaises(DomainError):
            self.db.save_rooms(self.rooms)
        self.rooms[1]['subject_id']=self.subjects[1]['id']
        self.rooms[1].pop('extra_minutes')
        self.db.save_rooms(self.rooms)
        self.assertEqual(self.db.viewer('0202')['timing'],{})
        self.assertEqual(self.db.viewer('0202')['extra_minutes'],0)
        with self.assertRaises(DomainError):
            self.act('0202')

    def test_manual_mode_and_validation(self):
        self.db.set_display('auto_time',False)
        with self.assertRaises(DomainError):
            self.act()
        self.db.set_display('auto_time',True)
        for invalid in (-1, False, '2.7', 1440):
            self.rooms[0]['extra_minutes']=invalid
            with self.assertRaises(DomainError):
                self.db.save_rooms(self.rooms)
            self.subjects[0]['duration_minutes']=invalid
            with self.assertRaises(DomainError):
                self.db.save_subjects(self.subjects)
        self.subjects[0]['duration_minutes']=None
        self.db.save_subjects(self.subjects)
        with self.assertRaises(DomainError):
            self.act()

    def test_new_day_and_clear(self):
        self.act('0202')
        self.db.create_session('Тест','03.06.2026',clone=True,activate=True)
        self.assertEqual(self.db.viewer('0202')['timing'],{})
        self.assertEqual(self.db.viewer('0202')['extra_minutes'],0)
        with self.assertRaises(DomainError):
            self.act()
        self.db.activate_session(self.sid)
        self.assertIn('start',self.db.viewer('0202')['timing'])
        self.db.session_action(self.sid,'clear',self.db.snapshot()['revision'],'admin')
        self.db.save_rooms(self.rooms)
        with self.assertRaises(DomainError):
            self.act()
        self.assertEqual(self.db.viewer('0201')['timing'],{})

    def test_status_preserves_manual_event(self):
        with self.db.write() as cx:
            cx.execute("UPDATE event_types SET enabled=1 WHERE code='exam_started'")
        auto = self.act()
        self.assertEqual(auto['event']['type_code'],'exam_started')
        self.act(action='reset',seq=auto['timing']['seq'])
        self.assertNotIn('exam_started',self.db.viewer('0201')['statuses'])
        manual = self.db.submit('0201','exam_started','test-message-123456',self.sid)
        started = self.act(seq=self.db.viewer('0201')['timing']['seq'])
        self.assertIsNone(started['event'])
        self.act(action='reset',seq=started['timing']['seq'])
        self.assertEqual(self.db.viewer('0201')['statuses']['exam_started']['id'],manual['event']['id'])

    def reset_from_hq(self, seq):
        return self.db.exam_time(self.sid, '0201', 0, self.subject, 'reset', seq, reset_by='admin')

    def test_hq_reset_only_selected_room_and_automatic_status(self):
        with self.db.write() as cx:
            cx.execute("UPDATE event_types SET enabled=1 WHERE code='exam_started'")
        start = self.act()
        other = self.act('0202')['timing']
        result = self.reset_from_hq(start['timing']['seq'])
        self.assertEqual(result['reset_event'], start['event']['id'])
        self.db.initialize()
        self.assertNotIn('start', self.db.viewer('0201')['timing'])
        self.assertNotIn('exam_started', self.db.viewer('0201')['statuses'])
        self.assertEqual(self.db.viewer('0202')['timing'], other)
        self.assertIn('exam_started', self.db.viewer('0202')['statuses'])
        with self.db.read() as cx:
            actor = cx.execute("SELECT actor FROM audit WHERE action='time.reset'").fetchone()[0]
            self.assertEqual(actor, 'admin')
        restart = self.act(seq=result['timing']['seq'])
        self.assertNotEqual(restart['event']['id'], start['event']['id'])

    def test_hq_cannot_clear_changed_or_archived_start(self):
        first = self.act()['timing']
        fixed = self.act(action='correct', seq=first['seq'], text='10:20')['timing']
        with self.assertRaises(DomainError):
            self.reset_from_hq(first['seq'])
        self.assertEqual(self.db.viewer('0201')['timing'], fixed)
        self.db.create_session('Другой день','03.06.2026',clone=True,activate=True)
        with self.assertRaises(DomainError):
            self.reset_from_hq(fixed['seq'])
        self.db.activate_session(self.sid)
        self.assertEqual(self.db.viewer('0201')['timing'], fixed)

    def test_hq_can_clear_hidden_time_without_removing_manual_status(self):
        with self.db.write() as cx:
            cx.execute("UPDATE event_types SET enabled=1 WHERE code='exam_started'")
        event = self.db.submit('0201','exam_started','manual-hq-reset-217',self.sid)['event']
        seq = self.act()['timing']['seq']
        self.db.set_display('auto_time', False)
        with self.assertRaises(DomainError):
            self.act(action='reset',seq=seq)
        self.reset_from_hq(seq)
        self.db.set_display('auto_time', True)
        room = self.db.viewer('0201')
        self.assertNotIn('start', room['timing'])
        self.assertEqual(room['statuses']['exam_started']['id'], event['id'])

    def test_late_defaults_keep_operator_values(self):
        defaults = [dict(preset_key=r["preset_key"],duration_minutes=123) for r in self.subjects[:2]]
        with self.db.write() as cx:
            self.db.set_setting(cx, "duration_defaults_applied", False)
            cx.execute("UPDATE subjects SET duration_minutes=NULL WHERE id=?", (self.subjects[1]["id"],))
        with patch("ppe.db.BUILTIN", {"items": defaults}):
            self.db.initialize()
            self.assertEqual([s["duration_minutes"] for s in self.db.subjects()[:2]], [210,123])
            subjects = self.db.subjects()
            subjects[1]["duration_minutes"] = None
            self.db.save_subjects(subjects)
            self.db.initialize()
            self.assertIsNone(self.db.subjects()[1]["duration_minutes"])

    def test_2026_orders(self):
        subjects = {s['preset_key']:s for s in self.db.subjects()}
        expected = {
            'ege': {235:'02 03 06 18 25', 210:'01 04 07 12', 190:'09 10 11 13',
                    180:'08 14 22', 17:'29 30 31 33', 14:'34'},
            'oge': {235:'01 02 18', 180:'03 04 07 12', 150:'05 06 08', 135:'09 10 11 13'}}
        for name, subject in subjects.items():
            kind,code,role = name.split('_')
            if role == 'preparation':
                self.assertIsNone(subject['duration_minutes'])
                continue
            duration = subject['duration_minutes']
            self.assertIn(code,expected[kind][duration].split(),name)

    def test_oge_languages_need_only_subject(self):
        for code in ('09','10','11','13'):
            self.subject = f'preset_oge_{code}_computer'
            self.db.save_rooms([dict(number='0201',subject_id=self.subject)])
            self.assertEqual(self.db.viewer('0201')['duration_minutes'],135)
            self.assertEqual(self.act()['timing']['end'],'2026-06-02T12:32:00+03:00')

    def test_oge_language_extra_applied_once(self):
        self.subject = 'preset_oge_09_computer'
        self.db.save_rooms([dict(number='0201',subject_id=self.subject,extra_minutes=20),
                            dict(number='0202',subject_id=self.subject)])
        started = self.act()['timing']
        self.assertEqual(started['end'],'2026-06-02T12:52:00+03:00')
        self.assertEqual(self.act('0202')['timing']['end'],'2026-06-02T12:32:00+03:00')
        self.db.initialize()
        self.assertEqual(self.db.viewer('0201')['timing'],started)

    def test_oge_language_single_catalog_duration(self):
        self.subject = 'preset_oge_09_computer'
        room = dict(number='0201', subject_id=self.subject)
        self.db.save_rooms([room])
        subjects = self.db.subjects()
        language = next(s for s in subjects if s['id']==self.subject)
        language['duration_minutes'] = 130
        self.db.save_subjects(subjects)
        self.db.initialize()
        self.assertEqual(self.db.viewer('0201')['duration_minutes'],130)
        with self.assertRaises(DomainError):
            self.db.save_rooms([dict(room, extra_minutes=1310)])
        language['duration_minutes'] = None
        self.db.save_subjects(subjects)
        self.assertIsNone(self.db.viewer('0201')['duration_minutes'])
        with self.assertRaises(DomainError):
            self.act()

    def test_ege_oral_and_preparation(self):
        self.subject='preset_ege_34_conduct'
        self.db.save_rooms([dict(number='0201',subject_id=self.subject,extra_minutes=30),
                            dict(number='0202',subject_id='preset_ege_34_preparation')])
        self.assertIsNone(self.db.viewer('0202')['duration_minutes'])
        self.assertEqual(self.act()['timing']['end'],'2026-06-02T11:01:00+03:00')
