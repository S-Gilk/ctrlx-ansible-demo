#!/usr/bin/python
# -*- coding: utf-8 -*-
# Demo module: configure a ctrlX OS network interface through the REST API.

from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
---
module: ctrlx_interface
short_description: Configure IPv4 settings of a ctrlX OS network interface
description:
  - Reads the interface configuration from the ctrlX OS network manager
    (C(GET /network-manager/api/v1/interfaces/{name}/configuration)),
    compares it with the desired state and only writes it when it differs.
  - Changes are staged with C(PUT .../configuration) and committed with
    C(PUT /network-manager/api/v1/changes).
  - Supports check mode and diff mode, so the same module is used for
    drift / compliance checks.
  - Runs on the Ansible controller (connection local); nothing is installed
    on the ctrlX device.
options:
  host:
    description: IP or hostname of the ctrlX OS device (optionally host:port).
    type: str
    required: true
  protocol:
    description: URL scheme. Only change this for testing against a mock.
    type: str
    default: https
    choices: [https, http]
  username:
    description: ctrlX OS user.
    type: str
    required: true
  password:
    description: Password of the ctrlX OS user.
    type: str
    required: true
  validate_certs:
    description: Validate the device TLS certificate (devices ship self-signed).
    type: bool
    default: false
  timeout:
    description: HTTP timeout in seconds.
    type: int
    default: 30
  use_proxy:
    description: Honour http(s)_proxy environment variables. Off by default,
      because ctrlX devices sit on the local OT network.
    type: bool
    default: false
  name:
    description: Interface name as listed by C(GET /interfaces).
    type: str
    required: true
  dhcp4:
    description: Enable DHCPv4.
    type: bool
  ipv4_address:
    description: Static IPv4 addresses in CIDR notation, e.g. C(192.168.10.11/24).
    type: list
    elements: str
  gateway4:
    description: IPv4 default gateway. Use an empty string for "no gateway".
    type: str
  mtu:
    description: MTU of the interface.
    type: int
  apply:
    description: Commit staged changes (C(PUT /changes applied=true)) after writing.
    type: bool
    default: true
  allow_mgmt_change:
    description:
      - By default the module refuses to change the IP settings of the
        interface that currently carries I(host), because Ansible would
        lose its connection to the device. Set to C(true) to override.
    type: bool
    default: false
'''

EXAMPLES = r'''
- name: Static IP on a ctrlX CORE port
  ctrlx_interface:
    host: 192.168.1.1
    username: boschrexroth
    password: "{{ ctrlx_password }}"
    name: XF11
    dhcp4: false
    ipv4_address: [10.20.1.11/24]
    gateway4: ""
    mtu: 1500
'''

RETURN = r'''
drift:
  description: Settings that differ between device and desired state.
  returned: always
  type: dict
  sample: {"mtu": {"actual": 1400, "desired": 1500}}
before:
  description: Managed settings on the device before the run.
  returned: always
  type: dict
after:
  description: Managed settings after the run (desired state if changed).
  returned: always
  type: dict
'''

import json
import socket
from urllib.error import HTTPError, URLError

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url

TOKEN_PATH = '/identity-manager/api/v2/auth/token'
NM_BASE = '/network-manager/api/v1'

# module option -> ctrlX API property
OPTION_TO_API = (
    ('dhcp4', 'dhcp4'),
    ('ipv4_address', 'ipv4Address'),
    ('gateway4', 'gateway4'),
    ('mtu', 'mtu'),
)
IP_KEYS = ('dhcp4', 'ipv4Address', 'gateway4')


class CtrlxClient(object):
    def __init__(self, module):
        p = module.params
        self.module = module
        self.base = '%s://%s' % (p['protocol'], p['host'])
        self.validate_certs = p['validate_certs']
        self.timeout = p['timeout']
        self.use_proxy = p['use_proxy']
        self.token = None
        tok = self.request('POST', TOKEN_PATH,
                           {'name': p['username'], 'password': p['password']},
                           auth=False)
        if not tok or 'access_token' not in tok:
            module.fail_json(msg='Login to %s succeeded but returned no access_token' % self.base)
        self.token = tok['access_token']

    def request(self, method, path, body=None, auth=True):
        headers = {'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body)
            headers['Content-Type'] = 'application/json'
        if auth:
            headers['Authorization'] = 'Bearer %s' % self.token
        url = self.base + path
        try:
            resp = open_url(url, method=method, data=data, headers=headers,
                            validate_certs=self.validate_certs, timeout=self.timeout,
                            use_proxy=self.use_proxy)
            raw = resp.read()
        except HTTPError as e:
            try:
                detail = e.read().decode('utf-8', 'replace')[:300]
            except Exception:
                detail = ''
            self.module.fail_json(msg='%s %s failed: HTTP %s %s' % (method, url, e.code, detail),
                                  status=e.code)
        except (URLError, socket.error, socket.timeout) as e:
            self.module.fail_json(msg='%s %s failed: %s' % (method, url, e))
        if not raw:
            return None
        return json.loads(raw)


def normalize(key, value):
    # ctrlX OS leaves unset keys out of the configuration it returns (they come
    # back as null): "dhcp4 not set" means DHCP off, "no gateway4" means no gateway.
    if key == 'ipv4Address':
        return sorted(value or [])
    if key == 'gateway4':
        return value or ''
    if key == 'dhcp4':
        return bool(value)
    return value


def strip_prefix(addr):
    return str(addr).split('/')[0]


def interface_carries_host(client, iface, host):
    """Best effort: does the interface currently own the IP we talk to?"""
    hostname = host.rsplit(':', 1)[0] if host.count(':') == 1 else host
    hostname = hostname.strip('[]')
    try:
        target = socket.gethostbyname(hostname)
    except Exception:
        target = hostname
    addrs = client.request('GET', '%s/interfaces/%s/addresses' % (NM_BASE, iface)) or []
    for a in addrs:
        value = a.get('address') if isinstance(a, dict) else a
        if value and strip_prefix(value) == target:
            return True
    return False


def main():
    module = AnsibleModule(
        argument_spec=dict(
            host=dict(type='str', required=True),
            protocol=dict(type='str', default='https', choices=['https', 'http']),
            username=dict(type='str', required=True),
            password=dict(type='str', required=True, no_log=True),
            validate_certs=dict(type='bool', default=False),
            timeout=dict(type='int', default=30),
            use_proxy=dict(type='bool', default=False),
            name=dict(type='str', required=True),
            dhcp4=dict(type='bool'),
            ipv4_address=dict(type='list', elements='str'),
            gateway4=dict(type='str'),
            mtu=dict(type='int'),
            apply=dict(type='bool', default=True),
            allow_mgmt_change=dict(type='bool', default=False),
        ),
        supports_check_mode=True,
    )
    p = module.params
    iface = p['name']

    desired = {}
    for opt, key in OPTION_TO_API:
        if p[opt] is not None:
            desired[key] = list(p[opt]) if opt == 'ipv4_address' else p[opt]

    client = CtrlxClient(module)
    cfg_path = '%s/interfaces/%s/configuration' % (NM_BASE, iface)
    current = client.request('GET', cfg_path) or {}

    # normalized, so the diff only shows real differences (not null vs false)
    before = dict((k, normalize(k, current.get(k))) for k in desired)
    drift = {}
    for key, want in desired.items():
        have = current.get(key)
        if normalize(key, have) != normalize(key, want):
            drift[key] = {'actual': have, 'desired': want}

    changed = bool(drift)
    after = dict(before)
    after.update(desired)

    result = dict(changed=changed, interface=iface, drift=drift,
                  before=before, after=after,
                  diff=dict(before=before, after=after,
                            before_header='%s %s (device)' % (p['host'], iface),
                            after_header='%s %s (desired)' % (p['host'], iface)))

    if not changed or module.check_mode:
        module.exit_json(**result)

    if not p['allow_mgmt_change'] and any(k in drift for k in IP_KEYS):
        if interface_carries_host(client, iface, p['host']):
            module.fail_json(msg='Refusing to change IP settings of %s: it carries the management '
                                 'address %s. Set allow_mgmt_change=true to override.'
                                 % (iface, p['host']), **result)

    new_cfg = dict(current)
    new_cfg.update(desired)
    new_cfg.setdefault('kind', 'ethernet')
    if new_cfg.get('gateway4') == '':
        new_cfg.pop('gateway4')

    client.request('PUT', cfg_path, new_cfg)
    if p['apply']:
        client.request('PUT', '%s/changes' % NM_BASE, {'applied': True, 'discarded': False})
    result['applied'] = p['apply']
    module.exit_json(**result)


if __name__ == '__main__':
    main()
