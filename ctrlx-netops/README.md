# ctrlX OS network automation demo (Ansible)

Network-as-code for ctrlX CORE devices: desired interface state lives in
`host_vars/`, Ansible pushes it through the ctrlX OS REST API
(`/network-manager/api/v1`), and a read-only compliance run detects drift.

## Layout

| File | Purpose |
|---|---|
| `library/ctrlx_interface.py` | Custom module: idempotent, check mode + diff, refuses to re-IP the management port |
| `inventory.yml` | All devices, grouped by platform: `ctrlx`, `gateway` (Pi), `windows` |
| `host_vars/core_a.yml`, `core_b.yml` | **Source of truth**: desired interface config per device |
| `discover.yml` | Lists interface names + addresses per device (run first) |
| `configure.yml` | Apply desired state / remediate drift |
| `compliance.yml` | Read-only drift check, writes `reports/compliance-report.html` |
| `make_drift.yml` | Demo helper: changes the cell port IP on CORE A behind Ansible's back |
| `tests/mock_test.py` | Offline test against a mock ctrlX API (`python tests/mock_test.py`) |

## Setup (Raspberry Pi = Ansible controller)

Ansible does not run natively on Windows, so use the Pi (or any Linux/WSL box)
on the same network as the COREs.

```bash
sudo apt install -y python3-venv
python3 -m venv ~/ansible && source ~/ansible/bin/activate
pip install ansible-core
# copy this folder to the Pi, then:
cd ctrlx-netops
export CTRLX_USER=boschrexroth
export CTRLX_PASSWORD='<device password>'
```

1. Edit `inventory.yml`: set `ctrlx_host` for `core_a` and `core_b`.
2. `ansible-playbook discover.yml` and note the interface names.
   The interface holding `ctrlx_host` is your management port: leave it out.
3. Edit `host_vars/*.yml`: set the real interface `name` and the IPs you want.

## Demo script

```bash
# 1. Dry run: show what WOULD change (nothing is written)
ansible-playbook configure.yml --check --diff

# 2. Apply to both COREs
ansible-playbook configure.yml --diff

# 3. Run again: everything "ok", changed=0  -> idempotent
ansible-playbook configure.yml

# 4. Compliance: all green
ansible-playbook compliance.yml        # open reports/compliance-report.html

# 5. Drift: change the cell port IP in the ctrlX web UI (or: ansible-playbook make_drift.yml)
#    (not the MTU: on ctrlX OS an MTU change only takes effect after a restart)
ansible-playbook compliance.yml        # CORE A turns red, shows actual vs desired

# 6. Remediate
ansible-playbook configure.yml --diff
ansible-playbook compliance.yml        # green again
```

Serve the report so the audience can watch it (auto-refreshes every 15 s):
`python3 -m http.server 8080 -d reports` then open `http://<pi>:8080/compliance-report.html`.

For a CI or cron check, use `ansible-playbook compliance.yml -e fail_on_drift=true`
(non-zero exit code on drift).

## Windows engineering PC

One repo, two kinds of device: ctrlX OS (REST API) and Windows (WinRM). Everything
uses the management network; the PC reaches each CORE on its management IP.

On the PC, Ansible sets up:
- hosts file entries for every CORE in the `ctrlx` group (`core_a` → `core-a` → management IP)
- a firewall rule that lets the COREs ping the PC
- the IIS web server with a **status page** generated from the repo, plus a firewall rule for it

**The status page is the visible part of the demo:** open `http://<eng-pc-ip>/` in a browser
on any PC in the network. It shows the COREs (with links to their web UI), the applied settings
and the Git version of the desired state, and it refreshes itself every 10 s.

At the end of every run, Ansible also prints the PC's live state: hosts entries, ping to each
CORE, firewall rules and web server status.

| File | Purpose |
|---|---|
| `tasks/windows_client.yml` + `windows_client.yml` | The Windows configuration above |
| `templates/eng_pc_status.html.j2` | The status page |
| `group_vars/windows.yml` | WinRM settings + **status page title, colour and note** |
| `host_vars/eng_pc.yml` | Login for the PC (user `ansible`, vault-encrypted password) |
| `windows/Enable-AnsibleWinRM.ps1` | One-time WinRM setup on the Windows PC |
| `site.yml` | Runs ctrlX, then Windows |

### One-time setup

1. **Windows PC** (elevated PowerShell): `.\Enable-AnsibleWinRM.ps1`. It creates the local
   admin user `ansible` and prints the PC's IP.
2. **Ansible machine**: `sudo apt install -y python3-winrm`. If you have plain ansible-core,
   also run `ansible-galaxy collection install -r requirements.yml`.
3. `inventory.yml`: set the Windows PC IP (`eng_pc`).
4. Windows password: `ansible-vault encrypt_string --prompt --name ansible_password`, then paste
   the output into `host_vars/eng_pc.yml`.
5. Test the connection: `ansible windows -m ansible.windows.win_ping --ask-vault-pass`.
6. **Run `site.yml` once before the demo.** Installing IIS the first time takes a few minutes.

### Demo

Have the status page open in the browser.

```bash
ansible-playbook site.yml --check --diff --ask-vault-pass   # dry run on ctrlX + Windows
ansible-playbook site.yml --diff --ask-vault-pass           # apply; ends with the PC's live state
ansible-playbook site.yml --ask-vault-pass                  # run again: changed=0 everywhere
```

**Change as code:** in `group_vars/windows.yml`, change `status_page_color` (for example to
`"#00884a"`) and `status_page_title`. Commit, then run
`ansible-playbook windows_client.yml --diff --ask-vault-pass`. Within 10 seconds the page in
the browser changes.

**Drift and compliance:**

```bash
ansible-playbook make_drift.yml --ask-vault-pass       # CORE A cell port IP 10.10.1.99, PC web server stopped
                                                       # -> status page in the browser goes down
ansible-playbook compliance.yml --ask-vault-pass       # report: CORE A + PC red
ansible-playbook site.yml --ask-vault-pass             # fixes both, status page comes back
ansible-playbook compliance.yml --ask-vault-pass       # all green
```

Use `--tags ctrlx` or `--tags windows` with `make_drift.yml` to break just one device.

### Optional: Raspberry Pi as cell gateway

`pi_gateway.yml` (with `tasks/pi_gateway.yml`, `group_vars/all.yml`) turns the Pi into a gateway
into a separate cell network `10.10.1.0/24`, with nftables firewall rules. It isn't part of
`site.yml` or `compliance.yml`. Run it on its own if you want a Linux device in the demo.

## How the module talks to ctrlX OS

1. `POST /identity-manager/api/v2/auth/token` with `{name, password}` returns a bearer token.
2. `GET /network-manager/api/v1/interfaces/{name}/configuration` reads the current config.
3. It compares `dhcp4`, `ipv4Address`, `gateway4` and `mtu` with the desired state.
4. If they differ (and the run is not in check mode), it writes the new config with
   `PUT .../configuration` (the full object; only managed keys change), then commits
   it with `PUT /network-manager/api/v1/changes {"applied": true, "discarded": false}`.

The paths come from the public OpenAPI spec networkmanager v1.14.0. Older ctrlX OS
releases may differ, so check the API reference on the device itself if a call returns 404.
