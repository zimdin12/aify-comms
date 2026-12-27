"""Old forms can neither restore nor remove defaults; only an explicit operator action removes one."""
import json
import sqlite3
from contextlib import closing

from service.tests._base import FastApiTestCase


class TheSettingsAreTheOperators(FastApiTestCase):
    def seed(self, **values):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.executemany('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                           [(k, json.dumps(v)) for k, v in values.items()])

    def offers(self):
        schema = self.client.get('/api/v1/settings/schema').json()
        self.assertIn('movedDefaults', schema)
        return schema['movedDefaults']

    def test_only_stored_nonempty_defaults_are_offered_until_explicitly_removed(self):
        self.assertEqual(self.offers(), {})
        old = {'managed_hermes_model': 'provider/model', 'managed_codex_effort': 'low'}
        self.seed(**old, managed_claude_model='', managed_pi_model='retired')
        self.assertEqual(self.offers(), old)
        self.assertEqual(self.client.put('/api/v1/settings', json={'managed_codex_effort': 'high'}).status_code, 200)
        self.assertEqual(self.offers(), old)
        self.assertEqual(len(self.client.get('/api/v1/settings').json()), 18)
        remove = {'removeMovedDefault': {'key': 'managed_codex_effort', 'value': 'low'}}
        self.seed(managed_codex_effort='medium')
        conflict = self.client.put('/api/v1/settings', json=remove)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()['detail'], 'That default changed or was removed. Reload Settings and check it again.')
        self.assertEqual(self.offers(), {**old, 'managed_codex_effort': 'medium'})
        remove['removeMovedDefault']['value'] = 'medium'
        result = self.client.put('/api/v1/settings', json=remove)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['removedDefault'], 'managed_codex_effort')
        self.assertEqual(self.offers(), {'managed_hermes_model': 'provider/model'})
        with closing(sqlite3.connect(self._db_path)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM settings WHERE key='managed_codex_effort'").fetchone())

    def test_removal_cannot_target_another_setting_or_mix_with_a_save(self):
        self.seed(dashboard_title='kept', managed_claude_model='old')

        def refused(body):
            answer = self.client.put('/api/v1/settings', json=body)
            self.assertEqual(answer.status_code, 400)
            return answer.json()['detail']

        self.assertEqual(refused({'removeMovedDefault': None}), 'Name the old default and the value you moved.')
        self.assertEqual(refused({'removeMovedDefault': {'key': 'dashboard_title', 'value': 'kept'}}),
                         'Only a stored model or effort default can be removed here.')
        self.assertIn('removeMovedDefault', refused({'removeMovedDefault': {'key': 'managed_claude_model', 'value': 'old'},
                                                    'dashboard_title': 'changed'}))
        self.assertEqual(self.client.get('/api/v1/settings').json()['dashboard_title'], 'kept')
        self.assertEqual(self.offers(), {'managed_claude_model': 'old'})

    def test_the_operator_alone_can_save_or_remove(self):
        self.seed(managed_claude_model='old')
        config = self.client.app.state.config
        self.addCleanup(setattr, config, 'operator_key', getattr(config, 'operator_key', ''))
        config.operator_key = 'operator-fixture'
        remove = {'removeMovedDefault': {'key': 'managed_claude_model', 'value': 'old'}}
        save = {'dashboard_title': 'changed'}
        before = self.client.get('/api/v1/settings').json()
        for headers in ({}, {'X-Aify-Operator-Key': 'wrong'}):
            for body in (save, remove):
                self.assertEqual(self.client.put('/api/v1/settings', json=body, headers=headers).status_code, 403)
        self.assertEqual(self.client.put('/api/v1/settings', content=b'{not json').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/settings').json(), before)
        self.assertEqual(self.offers(), {'managed_claude_model': 'old'})
        for body in (save, remove):
            result = self.client.put('/api/v1/settings', json=body, headers={'X-Aify-Operator-Key': config.operator_key})
            self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.client.get('/api/v1/settings').json()['dashboard_title'], 'changed')
        self.assertEqual(self.offers(), {})
