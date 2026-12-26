"""审计认证回归：运行真实 ASGI HTTP 请求，不访问 NAS 或外部站点。"""

import concurrent.futures
import os
from pathlib import Path
import stat
import threading
import time
import unittest
from unittest import mock

from _helpers import TempDirMixin
from fastapi import APIRouter, Depends, HTTPException
from fastapi.testclient import TestClient

import main


class UnixGateway:
    """复现 uvicorn UDS scope；TCP TestClient 不会自动获得可信身份。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            scope = dict(scope, client=None, server=('/tmp/teaching-audit.sock', None))
        await self.app(scope, receive, send)


class AuditAuthHttpTests(TempDirMixin):
    def setUp(self):
        super().setUp()
        self.app = main.create_app(self.tmp)
        self.client = TestClient(self.app)
        self.gateway = TestClient(UnixGateway(self.app))
        self.token = (Path(self.tmp) / 'auth_token').read_text().strip()
        self.bearer = {'Authorization': f'Bearer {self.token}'}
        self.user = {'x-trim-userid': '1000', 'Origin': 'http://testserver'}
        self.admin = {**self.user, 'x-trim-isadmin': 'true'}
        self.hotfix = mock.patch.object(main.hotfix, 'apply_hotfix', return_value={'success': True})
        self.hotfix.start()
        self.addCleanup(self.hotfix.stop)
        from backend.runtime import downloader
        self.pause = mock.patch.object(downloader, 'pause_task',
            return_value={'ok': True, 'key': 'audit-task'})
        self.pause.start()
        self.addCleanup(self.pause.stop)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertIs(response.json().get('ok'), False)
        self.assertEqual(response.json()['error']['code'], code)
        self.assertTrue(response.json()['error']['message'])

    def test_ui_header_cannot_write_privileged_or_daily_routes(self):
        for path in ('update/apply', 'javdb/settings', 'cache/purge', 'downloads/pause', 'subs/add'):
            with self.subTest(path=path):
                self.assert_error(self.client.post('/app/teaching/api/' + path,
                    headers={'X-Teaching-UI': '1', 'Origin': 'http://testserver'}, json={}),
                    401, 'unauthorized')

    def test_webview_read_only_still_works(self):
        for path in ('config', 'sites'):
            response = self.client.get('/api/' + path,
                headers={'X-Teaching-UI': '1', 'Sec-Fetch-Site': 'cross-site'})
            self.assertEqual(response.status_code, 200, response.text)

    def test_tcp_cannot_self_report_gateway_identity(self):
        self.assert_error(self.client.get('/api/sites', headers=self.admin), 401, 'unauthorized')
        self.assert_error(self.client.post('/api/update/apply', headers=self.admin, json={}),
                          401, 'unauthorized')

    def test_invalid_gateway_uid_rejected(self):
        for uid in ('tester', '0', '-1', '+1000', '01000', '1.0', '4294967296', '1000,1001', ' 1000 '):
            with self.subTest(uid=uid):
                self.assert_error(self.gateway.get('/api/sites', headers={'x-trim-userid': uid}),
                                  401, 'unauthorized')

    def test_bearer_can_write_native_and_compat_routes(self):
        for path, payload in (('update/apply', {}), ('javdb/settings', {'risk_mode': 'balanced'}),
                              ('cache/purge', {}), ('downloads/pause', {'key': 'audit-task'}),
                              ('subs/add', {'keyword': 'audit-sub'})):
            with self.subTest(path=path):
                response = self.client.post('/api/' + path, headers=self.bearer, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIs(response.json().get('ok', response.json().get('success')), True)

    def test_gateway_admin_can_write_management_routes(self):
        for path in ('update/apply', 'javdb/settings', 'cache/purge'):
            with self.subTest(path=path):
                self.assertEqual(self.gateway.post('/api/' + path, headers=self.admin, json={}).status_code, 200)

    def test_normal_gateway_user_daily_writes_not_admin_only(self):
        for path, payload in (('downloads/pause', {'key': 'audit-task'}), ('subs/add', {'keyword': 'user-sub'})):
            response = self.gateway.post('/api/' + path, headers=self.user, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIs(response.json().get('ok', response.json().get('success')), True)
        self.assert_error(self.gateway.post('/api/update/apply', headers=self.user, json={}),
                          403, 'admin_required')

    def test_socket_webview_with_no_origin_keeps_gateway_identity(self):
        response = self.gateway.post('/api/subs/add',
            headers={'x-trim-userid': '1000', 'X-Teaching-UI': '1'}, json={'keyword': 'native-sub'})
        self.assertEqual(response.status_code, 200, response.text)

    def test_ui_header_never_waives_cross_site_check(self):
        for headers, client in ((self.bearer, self.client), (self.admin, self.gateway)):
            response = client.post('/api/update/apply', json={},
                headers={**headers, 'X-Teaching-UI': '1', 'Origin': 'https://evil.example'})
            self.assert_error(response, 403, 'cross_site_forbidden')

    def test_invalid_origin_is_not_replaced_by_good_referer(self):
        for origin in ('null', 'testserver', 'http://testserver:8080', 'http://testserver.evil'):
            response = self.gateway.post('/api/subs/add', json={},
                headers={**self.user, 'Origin': origin, 'Referer': 'http://testserver/app/teaching/'})
            self.assert_error(response, 403, 'cross_site_forbidden')

    def test_same_origin_referer_works(self):
        response = self.gateway.post('/api/subs/add', json={'keyword': 'referer-sub'},
            headers={'x-trim-userid': '1000', 'Referer': 'http://testserver/app/teaching/'})
        self.assertEqual(response.status_code, 200, response.text)

    def test_same_origin_port_and_origin_referer_consistency(self):
        # 同主机同端口正常放行
        r = self.gateway.post('/api/subs/add', json={'keyword': 'port-ok'},
            headers={'x-trim-userid': '1000', 'Host': 'office.example:53892',
                     'Origin': 'https://office.example:53892'})
        self.assertEqual(r.status_code, 200, r.text)
        # 端口不同按跨站拒绝
        self.assert_error(self.gateway.post('/api/subs/add', json={},
            headers={'x-trim-userid': '1000', 'Host': 'office.example:53892',
                     'Origin': 'https://office.example:38201'}),
            403, 'cross_site_forbidden')
        # Host 丢端口时，Origin 与 Referer 端口必须一致
        self.assert_error(self.gateway.post('/api/subs/add', json={},
            headers={'x-trim-userid': '1000', 'Host': 'office.example',
                     'Origin': 'https://office.example:38201',
                     'Referer': 'https://office.example:11111/app/teaching'}),
            403, 'cross_site_forbidden')
        ok = self.gateway.post('/api/subs/add', json={'keyword': 'port-consistent'},
            headers={'x-trim-userid': '1000', 'Host': 'office.example',
                     'Origin': 'https://office.example:38201',
                     'Referer': 'https://office.example:38201/app/teaching'})
        self.assertEqual(ok.status_code, 200, ok.text)

    def test_admin_write_paths_cover_global_routes(self):
        from backend import auth
        paths = ('/api/javdb/clear-ban', '/api/javdb/login', '/api/javdb/web-login',
                 '/api/javdb/cli-login', '/api/javdb/logout', '/api/javdb/models/install',
                 '/api/models/install', '/api/cache/clean')
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue(auth.is_admin_write('/app/teaching' + path))
                self.assert_error(self.gateway.post(path, headers=self.user, json={}),
                                  403, 'admin_required')
        admin = self.gateway.post('/api/javdb/clear-ban', headers=self.admin, json={})
        self.assertEqual(admin.status_code, 200, admin.text)

    def test_fnos_remote_gateway_drops_host_port(self):
        # fnOS 远程访问：nginx /app/ 用 Host $host 丢端口，Origin/Referer 带随机端口
        headers = {'x-trim-userid': '1000', 'x-trim-isadmin': 'true',
                   'Host': 'office.example', 'Origin': 'https://office.example:38201'}
        r = self.gateway.post('/api/javdb/settings', headers=headers, json={})
        self.assertEqual(r.status_code, 200, r.text)
        r2 = self.gateway.post('/api/javdb/settings', headers={
            **{k: v for k, v in headers.items() if k != 'Origin'},
            'Referer': 'https://office.example:38201/app/teaching'}, json={})
        self.assertEqual(r2.status_code, 200, r2.text)
        # 局域网 http 访问同样可能丢 Host 端口（http://10.10.10.3:53892）
        lan = {'x-trim-userid': '1000', 'x-trim-isadmin': 'true',
               'Host': '10.10.10.3', 'Origin': 'http://10.10.10.3:53892',
               'Referer': 'http://10.10.10.3:53892/app/teaching'}
        self.assertEqual(self.gateway.post('/api/javdb/settings', headers=lan, json={}).status_code, 200)
        # 不同主机名仍按跨站拒绝
        self.assert_error(self.gateway.post('/api/javdb/settings', headers={
            **headers, 'Origin': 'https://evil.example:38201'}, json={}),
            403, 'cross_site_forbidden')
        # TCP 直连不享受网关端口放宽
        self.assert_error(self.client.post('/api/subs/add', headers={
            **self.bearer, 'Host': 'office.example', 'Origin': 'https://office.example:38201'},
            json={'keyword': 'tcp-cross-port'}), 403, 'cross_site_forbidden')

    def test_fnos_tunnel_origin_allowed_for_writes(self):
        # 远程访问隧道会把 Host 改写为内网 IP，Origin 仍是官方隧道域名
        for origin in ('https://office.app.5ddd.com:45485', 'https://abc.fnconnect.net:12345'):
            with self.subTest(origin=origin):
                r = self.gateway.post('/api/subs/add', json={'keyword': 'tunnel-sub'},
                    headers={'x-trim-userid': '1000', 'Host': '10.10.10.99', 'Origin': origin})
                self.assertEqual(r.status_code, 200, r.text)
        # 仿冒隧道域名仍按跨站拒绝
        self.assert_error(self.gateway.post('/api/subs/add', json={},
            headers={'x-trim-userid': '1000', 'Host': '10.10.10.99',
                     'Origin': 'https://evil.5ddd.com.evil.example'}), 403, 'cross_site_forbidden')
        # Origin 带路径仍拒绝（origin 校验先于域名白名单）
        self.assert_error(self.gateway.post('/api/subs/add', json={},
            headers={'x-trim-userid': '1000', 'Host': '10.10.10.99',
                     'Origin': 'https://office.app.5ddd.com:45485/evil'}), 403, 'cross_site_forbidden')
        # 隧道域名 + 仅 UI 头（无网关身份）不能写
        self.assert_error(self.client.post('/app/teaching/api/subs/add',
            headers={'X-Teaching-UI': '1', 'Origin': 'https://office.app.5ddd.com:45485'}, json={}),
            401, 'unauthorized')

    def test_auth_verify_never_uses_ui_or_gateway_exemptions(self):
        self.assert_error(self.gateway.get('/api/auth/verify', headers={**self.admin, 'X-Teaching-UI': '1'}),
                          401, 'unauthorized')

    def test_validation_and_http_exceptions_have_error_envelope(self):
        self.assert_error(self.client.post('/api/javdb/settings', headers=self.bearer),
                          422, 'validation_error')
        router = APIRouter(prefix='/api/audit', dependencies=[Depends(__import__('backend.auth', fromlist=['require_auth']).require_auth)])

        @router.get('/missing')
        def missing():
            from starlette.exceptions import HTTPException as StarletteHTTPException
            raise StarletteHTTPException(404, 'missing')

        @router.get('/unauthorized')
        def unauthorized():
            raise HTTPException(401, 'invalid credentials', headers={'WWW-Authenticate': 'Bearer'})

        @router.get('/limited')
        def limited():
            raise HTTPException(429, {'reason': 'banned', 'budget': {'blocked': True},
                'message': 'blocked'}, headers={'Retry-After': '23'})

        self.app.router.routes[0:0] = router.routes
        self.assert_error(self.client.get('/api/audit/missing', headers=self.bearer), 404, 'not_found')
        response = self.client.get('/api/audit/unauthorized', headers=self.bearer)
        self.assert_error(response, 401, 'unauthorized')
        self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')
        response = self.client.get('/api/audit/limited', headers=self.bearer)
        self.assert_error(response, 429, 'rate_limited')
        self.assertEqual(response.headers['Retry-After'], '23')
        self.assertEqual(response.json()['reason'], 'banned')
        self.assertEqual(response.json()['budget'], {'blocked': True})

    def test_existing_budget_route_preserves_retry_and_budget_fields(self):
        from backend.api.compat import BudgetRoute
        from backend.core.site_budget import BudgetBlocked
        router = APIRouter(prefix='/api/audit', route_class=BudgetRoute)

        @router.get('/budget')
        def budget():
            raise BudgetBlocked('banned', 23)

        self.app.router.routes[0:0] = router.routes
        response = self.client.get('/api/audit/budget', headers=self.bearer)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], '23')
        self.assertIs(response.json()['success'], False)
        self.assertEqual(response.json()['data']['reason'], 'banned')
        self.assertEqual(response.json()['data']['budget']['site'], 'javdb')


class AuditAuthTokenTests(TempDirMixin):
    def test_all_token_consumers_use_legacy_stripped_value(self):
        from backend import auth, config
        (Path(self.tmp) / 'auth_token.txt').write_text('legacy-value\n')
        with mock.patch.object(config, 'DATA_DIR', Path(self.tmp)), mock.patch.object(config, 'AUTH_TOKEN', ''), mock.patch.dict(os.environ, {'AUTH_TOKEN': ''}):
            self.assertEqual(main._load_auth_token(Path(self.tmp)), 'legacy-value')
            self.assertEqual(auth.get_token(), 'legacy-value')
            self.assertEqual(config.ensure_auth_token(), 'legacy-value')
        self.assertFalse((Path(self.tmp) / 'auth_token').exists())

    def test_environment_token_is_stripped_without_creating_file(self):
        from backend import config
        with mock.patch.dict(os.environ, {'AUTH_TOKEN': ' env-value\n'}), mock.patch.object(config, 'AUTH_TOKEN', ' env-value\n'):
            self.assertEqual(main._load_auth_token(Path(self.tmp)), 'env-value')
            self.assertEqual(config.ensure_auth_token(), 'env-value')
        self.assertFalse((Path(self.tmp) / 'auth_token').exists())

    def test_concurrent_first_use_has_no_partial_token_or_permission_window(self):
        from backend import config
        entered = threading.Event()
        release = threading.Event()
        real_fdopen = os.fdopen

        def delayed_fdopen(fd, *args, **kwargs):
            entered.set()
            release.wait(2)
            return real_fdopen(fd, *args, **kwargs)

        with mock.patch.dict(os.environ, {'AUTH_TOKEN': ''}), mock.patch.object(config, 'AUTH_TOKEN', ''), mock.patch.object(os, 'fdopen', delayed_fdopen):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                first = pool.submit(main._load_auth_token, Path(self.tmp))
                self.assertTrue(entered.wait(2))
                others = [pool.submit(main._load_auth_token, Path(self.tmp)) for _ in range(7)]
                time.sleep(0.02)
                mode = stat.S_IMODE((Path(self.tmp) / 'auth_token').stat().st_mode)
                release.set()
                values = [first.result()] + [future.result() for future in others]
        self.assertEqual(mode, 0o600)
        self.assertEqual(len(set(values)), 1, '并发首次读取不得产生不同令牌')
        self.assertTrue(values[0])
        self.assertEqual((Path(self.tmp) / 'auth_token').read_text().strip(), values[0])


if __name__ == '__main__':
    unittest.main()
