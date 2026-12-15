"""Offline test of library/ctrlx_interface.py against a mock ctrlX OS API.

Runs without Ansible installed (stubs AnsibleModule/open_url), so it also works
on Windows:  python tests/mock_test.py
"""
import importlib.util
import json
import os
import sys
import threading
import types
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_PATH = os.path.join(HERE, '..', 'library', 'ctrlx_interface.py')

# ---------------------------------------------------------------- mock device
STATE = {}
CALLS = []


def reset_state():
    STATE.clear()
    STATE['staged'] = None
    STATE['config'] = {'XF11': {'kind': 'ethernet', 'dhcp4': True, 'dhcp6': True,
                                'ipv4Address': [], 'mtu': 1500, 'managed': True},
                       'XF10': {'kind': 'ethernet', 'dhcp4': False,
                                'ipv4Address': ['127.0.0.1/8'], 'mtu': 1500}}
    STATE['addresses'] = {'XF10': [{'kind': 'static', 'address': '127.0.0.1/8'}],
                          'XF11': []}
    del CALLS[:]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=None):
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n)) if n else None

    def _authed(self):
        return self.headers.get('Authorization') == 'Bearer test-token'

    def do_POST(self):
        CALLS.append(('POST', self.path))
        if self.path == '/identity-manager/api/v2/auth/token':
            b = self._body()
            if b == {'name': 'boschrexroth', 'password': 'pw'}:
                return self._send(201, {'access_token': 'test-token', 'token_type': 'Bearer'})
            return self._send(401, {'title': 'bad credentials'})
        self._send(404)

    def do_GET(self):
        CALLS.append(('GET', self.path))
        if not self._authed():
            return self._send(401)
        parts = self.path.split('/')  # ['', 'network-manager','api','v1','interfaces',name,leaf]
        if len(parts) == 7 and parts[4] == 'interfaces':
            name, leaf = parts[5], parts[6]
            if leaf == 'configuration' and name in STATE['config']:
                return self._send(200, STATE['config'][name])
            if leaf == 'addresses' and name in STATE['addresses']:
                return self._send(200, STATE['addresses'][name])
        self._send(404, {'title': 'not found'})

    def do_PUT(self):
        CALLS.append(('PUT', self.path))
        if not self._authed():
            return self._send(401)
        b = self._body()
        parts = self.path.split('/')
        if self.path == '/network-manager/api/v1/changes':
            if b == {'applied': True, 'discarded': False} and STATE['staged']:
                name, cfg = STATE['staged']
                STATE['config'][name] = cfg
                STATE['staged'] = None
            return self._send(204)
        if len(parts) == 7 and parts[6] == 'configuration' and parts[5] in STATE['config']:
            if b.get('kind') != 'ethernet':
                return self._send(400, {'title': 'kind missing'})
            STATE['staged'] = (parts[5], b)
            return self._send(204)
        self._send(404)


# ------------------------------------------------------------ ansible stubs
class ExitJson(Exception):
    pass


class FailJson(Exception):
    pass


class FakeModule(object):
    params_in = {}
    check_mode_in = False

    def __init__(self, argument_spec, supports_check_mode=False):
        self.params = {}
        for k, spec in argument_spec.items():
            self.params[k] = FakeModule.params_in.get(k, spec.get('default'))
        self.check_mode = FakeModule.check_mode_in

    def exit_json(self, **kw):
        raise ExitJson(kw)

    def fail_json(self, **kw):
        raise FailJson(kw)


def fake_open_url(url, method=None, data=None, headers=None, validate_certs=True, timeout=10,
                  use_proxy=True):
    assert use_proxy is False, 'module should bypass proxies by default'
    req = urllib.request.Request(url, data=data.encode() if data else None,
                                 headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


ansible = types.ModuleType('ansible')
mu = types.ModuleType('ansible.module_utils')
basic = types.ModuleType('ansible.module_utils.basic')
basic.AnsibleModule = FakeModule
urls = types.ModuleType('ansible.module_utils.urls')
urls.open_url = fake_open_url
sys.modules.update({'ansible': ansible, 'ansible.module_utils': mu,
                    'ansible.module_utils.basic': basic, 'ansible.module_utils.urls': urls})

spec = importlib.util.spec_from_file_location('ctrlx_interface', MODULE_PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def run(check=False, **params):
    base = dict(host='127.0.0.1:%d' % PORT, protocol='http', username='boschrexroth', password='pw')
    base.update(params)
    FakeModule.params_in = base
    FakeModule.check_mode_in = check
    global LAST
    try:
        mod.main()
    except ExitJson as e:
        LAST = ('ok', e.args[0])
        return LAST
    except FailJson as e:
        LAST = ('failed', e.args[0])
        return LAST
    raise AssertionError('module did not exit')


LAST = None


def puts():
    return [c for c in CALLS if c[0] == 'PUT']


# ------------------------------------------------------------------- tests
server = HTTPServer(('127.0.0.1', 0), Handler)
PORT = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()

DESIRED = dict(name='XF11', dhcp4=False, ipv4_address=['10.10.1.11/24'], gateway4='', mtu=1500)
failures = 0


def check(label, cond):
    global failures
    print('%-58s %s' % (label, 'PASS' if cond else 'FAIL'))
    if not cond:
        failures += 1
        print('    last result:', LAST)


reset_state()
s, r = run(check=True, **DESIRED)
check('check mode reports drift', s == 'ok' and r['changed'] and set(r['drift']) == {'dhcp4', 'ipv4Address'})
check('check mode writes nothing', puts() == [])

reset_state()
s, r = run(**DESIRED)
check('apply: changed=true', s == 'ok' and r['changed'])
check('apply: PUT configuration then PUT /changes',
      puts() == [('PUT', '/network-manager/api/v1/interfaces/XF11/configuration'),
                 ('PUT', '/network-manager/api/v1/changes')])
cfg = STATE['config']['XF11']
check('apply: device has new config, other fields kept',
      cfg['ipv4Address'] == ['10.10.1.11/24'] and cfg['dhcp4'] is False
      and cfg['dhcp6'] is True and 'gateway4' not in cfg)

del CALLS[:]
s, r = run(**DESIRED)
check('second run is idempotent (changed=false, no PUT)', s == 'ok' and not r['changed'] and puts() == [])

# Real ctrlX OS drops dhcp4=false and an empty gateway from the stored config
cfg = STATE['config']['XF11']
cfg.pop('dhcp4', None)
cfg.pop('gateway4', None)
del CALLS[:]
s, r = run(**DESIRED)
check('omitted dhcp4/gateway4 on device = false/"" (no drift)', s == 'ok' and not r['changed'] and puts() == [])

STATE['config']['XF11']['mtu'] = 1400  # manual change on the device
s, r = run(check=True, **DESIRED)
check('drift detected after manual MTU change', r['changed'] and r['drift'] == {'mtu': {'actual': 1400, 'desired': 1500}})
s, r = run(**DESIRED)
check('remediation restores MTU', STATE['config']['XF11']['mtu'] == 1500)

STATE['config']['XF11']['ipv4Address'] = ['10.10.1.99/24']  # make_drift.yml
s, r = run(check=True, **DESIRED)
check('drift detected after IP change',
      r['changed'] and r['drift'] == {'ipv4Address': {'actual': ['10.10.1.99/24'], 'desired': ['10.10.1.11/24']}})
s, r = run(**DESIRED)
check('remediation restores IP', STATE['config']['XF11']['ipv4Address'] == ['10.10.1.11/24'])

reset_state()
s, r = run(name='XF10', ipv4_address=['10.0.0.5/24'])
check('refuses to re-IP the management interface', s == 'failed' and 'management' in r['msg'] and puts() == [])

reset_state()
s, r = run(check=True, password='wrong', **DESIRED)
check('bad credentials -> clear failure', s == 'failed' and 'HTTP 401' in r['msg'])

reset_state()
s, r = run(check=True, name='nope', mtu=1500)
check('unknown interface -> clear failure', s == 'failed' and 'HTTP 404' in r['msg'])

server.shutdown()
print('\n%s' % ('ALL TESTS PASSED' if not failures else '%d TEST(S) FAILED' % failures))
sys.exit(1 if failures else 0)
