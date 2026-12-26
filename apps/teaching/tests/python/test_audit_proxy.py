"""全方位审计 P0-3：代理展示、回填、测试及日志出口。"""
import asyncio
import json
import logging
import io
import unittest
from unittest import mock

from _helpers import TempDirMixin
from backend.api import compat
from backend.services import siteconfig


class ProxyAuditTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.url = 'http://audit-user:audit-pass@127.0.0.1:7890'
        self.cfg = {'url': self.url, 'no_proxy': 'localhost'}
        self.db = mock.Mock()
        self.db.get_setting.side_effect = lambda key: self.cfg if key == 'proxy' else {}
        self.db.set_setting.side_effect = self.save
        self.enterContext(mock.patch.object(siteconfig, '_db', return_value=self.db))

    def save(self, key, value):
        if key == 'proxy':
            self.cfg = value

    def assert_public(self, response):
        text = json.dumps(response)
        self.assertNotIn('audit-pass', text)
        self.assertNotIn('audit-user', text)

    def test_proxy_get_and_post_are_redacted_but_storage_is_not(self):
        self.assert_public(asyncio.run(compat.api_get_proxy()))
        response = asyncio.run(compat.api_set_proxy({'url': self.url}))
        self.assert_public(response)
        self.assertEqual(siteconfig.global_proxy()['url'], self.url)
        asyncio.run(compat.api_set_proxy(response['data']))
        self.assertEqual(siteconfig.global_proxy()['url'], self.url)

    def test_site_and_javdb_settings_never_return_credentials(self):
        self.assert_public(compat._site_out({'proxy_url': self.url}))
        from backend import runtime
        with mock.patch.object(runtime, 'db', self.db), mock.patch.object(compat.javdb, 'reset_client'):
            self.assert_public(asyncio.run(compat.api_javdb_settings()))
            self.assert_public(asyncio.run(compat.api_javdb_save_settings({'proxy': True})))

    def test_site_masked_update_preserves_original_credentials(self):
        self.db.get_site.return_value = {'id': 1, 'proxy_url': self.url}
        from backend import runtime
        with mock.patch.object(runtime, 'db', self.db):
            response = asyncio.run(compat.api_site_update(1, {'proxy_url': 'http://***:***@127.0.0.1:7890'}))
        self.assert_public(response)
        self.assertEqual(self.db.upsert_site.call_args.args[0]['proxy_url'], self.url)

    def test_proxy_test_redacts_errors_and_resolves_masked_input(self):
        opener = mock.Mock()
        opener.open.side_effect = OSError('failed via ' + self.url)
        with mock.patch('urllib.request.build_opener', return_value=opener), mock.patch('urllib.request.ProxyHandler') as handler:
            response = asyncio.run(compat.api_test_proxy({'url': 'http://***:***@127.0.0.1:7890'}))
        self.assert_public(response)
        self.assertFalse(response['data']['ok'])
        self.assertEqual(handler.call_args.args[0]['http'], self.url)

    def test_url_and_exception_logging_redacts_credentials(self):
        previous = logging.getLogRecordFactory()
        self.addCleanup(logging.setLogRecordFactory, previous)
        siteconfig.install_proxy_log_redaction()
        stream = io.StringIO()
        logger = logging.getLogger('audit.proxy')
        handler = logging.StreamHandler(stream)
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        try:
            raise OSError('failed via ' + self.url)
        except OSError:
            logger.error('proxy %s', self.url, exc_info=True)
        self.assert_public(stream.getvalue())

    def test_invalid_proxy_userinfo_never_leaks(self):
        for value in ('http://audit-user:audit-pass@[broken', 'audit-user:audit-pass@host'):
            self.assert_public(siteconfig.redact_proxy_url(value))


if __name__ == '__main__':
    unittest.main()
