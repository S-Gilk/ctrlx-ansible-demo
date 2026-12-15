# ctrlX OS network automation demo (Ansible)

Network-as-code for ctrlX CORE devices: desired interface state lives in
`host_vars/`, Ansible pushes it through the ctrlX OS REST API
(`/network-manager/api/v1`), and a read-only compliance run detects drift.

## Layout

| File | Purpose |
|---|---|
| `library/ctrlx_interface.py` | Custom module: idempotent, check mode + diff, refuses to re-IP the management port |
| `inventory.yml` | The two COREs (set `ctrlx_host` to their management IPs) |
| `host_vars/core_a.yml`, `core_b.yml` | **Source of truth**: desired interface config per device |
| `discover.yml` | Lists interface names + addresses per device (run first) |
| `configure.yml` | Apply desired state / remediate drift |
| `compliance.yml` | Read-only drift check, writes `reports/compliance-report.html` |
| `make_drift.yml` | Demo helper: changes MTU on CORE A behind Ansible's back |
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

# 5. Drift: change the MTU/IP in the ctrlX web UI (or: ansible-playbook make_drift.yml)
ansible-playbook compliance.yml        # CORE A turns red, shows actual vs desired

# 6. Remediate
ansible-playbook configure.yml --diff
ansible-playbook compliance.yml        # green again
```

Serve the report so the audience can watch it (auto-refreshes every 15 s):
`python3 -m http.server 8080 -d reports` then open `http://<pi>:8080/compliance-report.html`.

For a CI or cron check, use `ansible-playbook compliance.yml -e fail_on_drift=true`
(non-zero exit code on drift).

## Extension: Pi gateway + Windows engineering PC

One repo, three kinds of device: ctrlX OS (REST API), Linux (the Pi) and Windows (WinRM).

```
Windows PC ──(office network)── Raspberry Pi ──(cell 10.10.1.0/24)── CORE A cell port
  route + hosts file              gateway + firewall                  10.10.1.11
```

| File | Purpose |
|---|---|
| `inventory_devices.yml` | The Pi (`gateway`) and the Windows PC (`windows`) |
| `group_vars/all.yml` | Cell subnet, Pi addresses, device names: **set `pi_mgmt_ip`** |
| `tasks/pi_gateway.yml` + `pi_gateway.yml` | Pi: second IP `10.10.1.1/24`, IP forwarding, no ICMP redirects, `/etc/hosts`, nftables firewall (only the Windows PC may enter the cell) |
| `tasks/windows_client.yml` + `windows_client.yml` | Windows: route to the cell via the Pi, hosts entry `core-a.cell1`, desktop shortcut, reachability test |
| `windows/Enable-AnsibleWinRM.ps1` | One-time WinRM setup on the Windows PC |
| `site.yml` | Runs everything in order |

### One-time setup

1. **Windows PC** (elevated PowerShell): `.\Enable-AnsibleWinRM.ps1`. It creates the local
   admin user `ansible` and prints the PC's IP.
2. **Ansible machine**: `sudo apt install -y python3-winrm`. If you have plain ansible-core,
   also run `ansible-galaxy collection install -r requirements.yml`.
3. `inventory_devices.yml`: set the Windows PC IP. `group_vars/all.yml`: set `pi_mgmt_ip`.
4. Windows password: `export ENG_PC_PASSWORD='...'`, or put a vault string in `host_vars/eng_pc.yml`.
5. Test the connection: `ansible windows -m ansible.windows.win_ping`.
6. Make sure the CORE's cell port is cabled to the same switch as the Pi's `eth0`.

### Demo additions

```bash
ansible-playbook site.yml --check --diff     # dry run across all device types
ansible-playbook site.yml --diff             # apply; the last task shows "core-a.cell1: reachable"
ansible-playbook compliance.yml              # report now lists Pi + Windows checks too
```

On the Windows PC, double-click the new **core-a.cell1** desktop shortcut. The ctrlX web UI
opens through the Pi gateway.

Drift ideas for the audience:
- **Pi:** `sudo nft delete table inet cell_gateway` turns off the firewall, and compliance flags "Firewall table loaded".
- **Windows:** `route delete 10.10.1.0` removes the route, and compliance flags "Route ...".
- Then run `ansible-playbook site.yml` and everything is green again.

This is a logical segmentation on one flat switch. The CORE answers the PC directly over
its management port, and that's fine for the demo. In production the cell would be a
separate physical network or VLAN.

## How the module talks to ctrlX OS

1. `POST /identity-manager/api/v2/auth/token` with `{name, password}` returns a bearer token.
2. `GET /network-manager/api/v1/interfaces/{name}/configuration` reads the current config.
3. It compares `dhcp4`, `ipv4Address`, `gateway4` and `mtu` with the desired state.
4. If they differ (and the run is not in check mode), it writes the new config with
   `PUT .../configuration` (the full object; only managed keys change), then commits
   it with `PUT /network-manager/api/v1/changes {"applied": true, "discarded": false}`.

The paths come from the public OpenAPI spec networkmanager v1.14.0. Older ctrlX OS
releases may differ, so check the API reference on the device itself if a call returns 404.
