# AutoProvisionV3 — Project Context

This document describes the current state of AutoProvisionV3 so an AI assistant
can understand the project and help with it.

---

## What this project is

AutoProvisionV3 is an Ansible-based network switch provisioning pipeline with a
Streamlit web dashboard. It provisions UfiSpace S6301-56ST switches with either
OcNOS or SONiC. It replaced a previous bash + paramiko script workflow.

There are two versions:
- **AutoProvisionV2** — pure Ansible pipeline, no dashboard, command-line only
- **AutoProvisionV3** — same Ansible pipeline plus a full Streamlit dashboard (this repo)

---

## Hardware and network topology

```
[Laptop — provision5]
  IP: 192.168.50.1
  USB ethernet: enxc8a362cc408d  →  [Isolated provisioning switch (4630)]  →  [Switch MGMT port]
  USB-RJ45 console cable         →  [Switch CONSOLE port]
  Runs: Ansible, dnsmasq (DHCP), apache2 (ZTP file server)

[provision1]
  IP: 192.168.2.168
  Runs: apache2 — stores all NOS installer files
  All images live under: http://192.168.2.168/provision/
```

**Two cables per switch:**
1. Console cable: Laptop USB → Switch CONSOLE port (RJ45) — watch install progress
2. Ethernet: Isolated provisioning switch → Switch MGMT port — ONIE gets DHCP + image

**ZTP flow:**
1. Image already downloaded to `/var/www/html/ztp/` on provision5
2. dnsmasq sends DHCP option 114 (URL) to the switch
3. Switch boots ONIE → gets DHCP lease → downloads and installs image automatically

---

## Project folder structure

```
AutoProvisionV3/
├── ztp_dashboard.py              # Main Streamlit dashboard (Page 1)
├── pages/
│   └── 2_Pre-loaded_switches.py  # Streamlit Page 2 — manage existing switches
├── playbooks/
│   ├── 01_preflight.yml          # Tool + image check
│   ├── 02_install_console.yml    # Install via console cable
│   ├── 03_discover.yml           # nmap → add discovered switches to groups
│   ├── 04_verify.yml             # Verify OcNOS switches
│   ├── 04_verify_sonic.yml       # Verify SONiC switches (password change + info)
│   ├── 05_ztp_setup.yml          # One-time ZTP server setup
│   ├── 05b_select_ztp_image.yml  # KEY: set image URL, update dnsmasq, restart
│   ├── 06_export_csv.yml         # Export device_info CSV
│   └── 07_baseline.yml           # Push hostname/NTP/syslog to switches
├── group_vars/
│   ├── all.yml                   # All config lives here (IPs, creds, image catalog)
│   ├── discovered_ocnos.yml      # Connection vars for OcNOS switches
│   └── discovered_sonic.yml      # Connection vars for SONiC switches
├── files/
│   └── install_onie.expect       # Expect script for console-based install
├── templates/
│   ├── baseline_ocnos.j2         # OcNOS baseline config template
│   ├── device_info.csv.j2        # CSV export template
│   └── dnsmasq-ztp.conf.j2       # dnsmasq config template
├── site.yml                      # Full pipeline: preflight→discover→verify→CSV→baseline
├── ansible.cfg
├── inventory.ini
└── DEVLOG.md                     # Session-by-session change log
```

---

## Key configuration — group_vars/all.yml

All settings are in one file. Key values:

| Variable | Value | Purpose |
|---|---|---|
| `ztp_interface` | `enxc8a362cc408d` | Laptop USB ethernet NIC |
| `ztp_server_ip` | `192.168.50.1` | Laptop ZTP IP |
| `ztp_dhcp_range_start/end` | `192.168.50.100–200` | DHCP pool |
| `image_server` | `http://192.168.2.168` | provision1 file server |
| `scan_network` | `192.168.50.0/24` | Discovery scan range |
| `switch_user` | `ocnos` | OcNOS SSH user |
| `switch_pass` | `ocnos` | OcNOS SSH password (plaintext — move to Vault) |
| `sonic_user` | `admin` | SONiC SSH user |
| `sonic_pass_default` | `YourPaSsWoRd` | Fresh SONiC image default password |
| `sonic_pass` | `rootsonic` | Password set on first login |
| `hostname_prefix` | `sw` | Baseline hostname prefix (e.g. sw-144) |
| `ntp_servers` | `192.168.2.1` | NTP server |
| `syslog_server` | `192.168.2.161` | Syslog server |
| `console_dev` | `/dev/ttyUSB0` | Console cable device |

### NOS image catalog (group_vars/all.yml → `images:`)

| Key | Image |
|---|---|
| `sonic-adv` | SONiC Enterprise Advanced 4.5.0 |
| `sonic-base` | SONiC Enterprise Base 4.5.0 |
| `ocnos_sp_plus_654` | OcNOS SP-PLUS 6.5.4-49 |
| `ocnos_dc_653` | OcNOS DC IPBASE 6.5.3-96 |
| `ocnos_dc_653_115` | OcNOS DC IPBASE 6.5.3-115 |
| `DC-Plus-2000` | OcNOS DC-PLUS 6.6.1-162 |
| `sp-plus-800` | OcNOS SP-PLUS 6.6.1-162 |
| `csr-300` | OcNOS CSR 6.6.1-162 |
| `tk_nos_nov25` | TK NOS November 2025 |

---

## Streamlit dashboard — ztp_dashboard.py (Page 1)

### How to run
```bash
cd ~/Documents/AutoProvision/AutoProvisionV3
.venv/bin/streamlit run ztp_dashboard.py
# App mode (no browser bars):
google-chrome --app=http://localhost:8501
```

### Page layout

**Sidebar**
- Quick-fix buttons: Add ZTP IP to adapter, Make IP permanent (nmcli), Restart dnsmasq
- Log view controls: line count slider, auto-refresh toggle (3 s), DHCP-only filter

**Status tiles (auto-refresh every 5 s)**
Four tiles across the top — green = OK, red = FAIL:
- USB link — checks `ip -br link show enxc8a362cc408d` for `LOWER_UP`
- IP 192.168.50.1 — checks `ip -br addr show enxc8a362cc408d` for the IP
- dnsmasq — `systemctl is-active dnsmasq`
- Apache — `systemctl is-active apache2`

**Order Details (collapsible expander)**
Fields to fill in before provisioning:
- Customer, Customer PO, SO, Part Number, License A/C, Qty
- License Order Details (text area)
- Provision Date (date picker, defaults to today)

**Left panel — provisioning workflow**
1. Image picker — lists files in `/var/www/html/ztp/` with sizes; builds option 114 URL automatically using `192.168.50.1`; blocks the run button if URL points at localhost
2. Run 05b button — runs `ansible-playbook playbooks/05b_select_ztp_image.yml -e image_url=<url>`; streams output live; shows "Playbook finished" or "Playbook FAILED" status
3. Power on instruction — reminder about 10.42.0.x lease warning (wrong DHCP server)

**Right panel — dnsmasq log (auto-refresh every 3 s)**
- DHCP event indicators: 🟢/⚪ for DHCPDISCOVER, DHCPOFFER, DHCPACK, option:114
- Warning if "no address range available" appears (means adapter lost its IP)
- Scrollable log with `wrap_lines=True`

### Key constant
```python
URL_VAR = "image_url"  # must match vars_prompt name in 05b_select_ztp_image.yml
```

---

## Streamlit dashboard — pages/2_Pre-loaded_switches.py (Page 2)

Manages switches that already have a NOS installed. Requires `paramiko` (`pip install paramiko`). Optional: `ttyd` for live terminal (`sudo apt install ttyd`).

### Sidebar
- Username and password fields (kept in browser session only, never written to disk)

### Switch discovery (top of page)
- **DHCP leases** table — reads `/var/lib/misc/dnsmasq.leases`
- **Scan for SSH** — parallel port-22 scan of 192.168.50.100–200
- **Add by IP** — manual IP entry
- All sources merged into a selectbox to pick the target switch

### Tabs per switch

| Tab | What it does |
|---|---|
| 📋 Details | SSH in → `show version` + `show platform syseeprom`; displays NOS version, platform, HwSKU, serial, part number, base MAC, uptime; saves to `switch_inventory.csv` |
| 💻 Terminal | Run arbitrary commands via SSH with optional sudo; quick buttons for common show commands; live terminal via ttyd iframe if installed |
| ⬆️ Reinstall OS | Install a new image from running SONiC using `sonic-installer install -y <url>`; picks image from `/var/www/html/ztp/`; optional reboot after install; requires typing the switch IP to confirm |
| 🧹 Wipe to ONIE | Sets ONIE uninstall boot mode and reboots; switch boots into ONIE and ZTP flow re-installs it; requires typing the switch IP to confirm |
| ⚙️ Baseline config | Runs `ansible-playbook playbooks/07_baseline.yml -l <ip>`; streams output live |

---

## Ansible playbooks — key details

### 05b_select_ztp_image.yml — ZTP image selector
The most commonly used standalone playbook.

```bash
ansible-playbook playbooks/05b_select_ztp_image.yml
# Prompts for: image URL (e.g. http://192.168.50.1/ztp/sonic-broadcom-enterprise-base.bin)
# Or from dashboard: run button passes -e image_url=<url> to skip the prompt
```

What it does:
1. Validates URL format
2. Checks image file exists in `/var/www/html/ztp/`
3. Updates ONIE fallback symlinks at `/var/www/html/onie-installer*` (IPv6 fallback)
4. Rewrites `/etc/dnsmasq.d/ztp.conf` in full using `copy` module (no lineinfile — prevents duplicate option 114)
5. Notifies `restart dnsmasq` handler
6. HTTP reachability check with `retries: 2`, `delay: 1`, `until: http_check.status is defined and http_check.status == 200`

Handler chain (on dnsmasq restart):
1. Ensure ZTP IP on interface (`ip addr add 192.168.50.1/24`) — uses `ip addr add` not `nmcli` (nmcli removes IP when cable unplugged)
2. Restart dnsmasq (`ignore_errors: true`)
3. Warn if restart failed (USB adapter unplugged)
4. Grep journal for duplicate/error lines
5. Show journal snippet

**Critical:** `dhcp-option-force=114` not `dhcp-option=114` — ONIE's DISCOVER doesn't include option 114 in its parameter request list; without `-force` dnsmasq silently omits it.

### site.yml — full pipeline
```bash
ansible-playbook site.yml -e expected_switches=N -e target_nos=sonic
```
Runs in order: 01_preflight → 03_discover → 04_verify → 04_verify_sonic → 06_export_csv → 07_baseline

### 02_install_console.yml — console-based install
```bash
ansible-playbook playbooks/02_install_console.yml
ansible-playbook playbooks/02_install_console.yml -e switch_name=switch-02
# Prompts for: full installer URL
```
Runs `files/install_onie.expect` over `/dev/ttyUSB0`. Exit codes: 0 = download started, 2 = already installed, other = failed.

### 07_baseline.yml — baseline config
Pushes to both OcNOS (via `ansible.netcommon.cli_config` + `baseline_ocnos.j2`) and SONiC (via SSH commands). Sets hostname (prefix + last IP octet), NTP, syslog. **Note: DNS is not pushed to SONiC** (open item).

---

## Daily workflow

```bash
cd ~/Documents/AutoProvision/AutoProvisionV3

# 1. Start services
sudo systemctl start dnsmasq

# 2. Launch dashboard
.venv/bin/streamlit run ztp_dashboard.py
# or: google-chrome --app=http://localhost:8501

# 3. Fill in Order Details in the dashboard

# 4. Select image on dashboard (or CLI):
ansible-playbook playbooks/05b_select_ztp_image.yml

# 5. Power on switch — ONIE installs automatically
watch cat /var/lib/misc/dnsmasq.leases

# 6. After switch boots into NOS, run full pipeline:
ansible-playbook site.yml -e expected_switches=1 -e target_nos=sonic

# 7. Check CSV output
ls logs/phase2/
```

---

## System setup on provision5 (this laptop)

- **Passwordless sudo:** `/etc/sudoers.d/hassanajmul`
- **ZTP NIC profile:** NetworkManager connection `ztp-provision` on `enxc8a362cc408d`, static `192.168.50.1/24`, autoconnect yes. If IP missing: `nmcli con up ztp-provision`
- **apache2:** serves ZTP images from `/var/www/html/ztp/`; ONIE symlinks at `/var/www/html/onie-installer*`
- **dnsmasq config:** `/etc/dnsmasq.d/ztp.conf` (rewritten by 05b each run)
- **Journal access:** user must be in `systemd-journal` group for dashboard log panel (`sudo usermod -aG systemd-journal hassanajmul`)
- **`bind-dynamic` must NOT be added** to dnsmasq — conflicts with libvirt-daemon's `bind-interfaces`

---

## Open items

| # | Item |
|---|---|
| 1 | DNS not pushed to SONiC — `07_baseline.yml` pushes hostname/NTP/syslog but no `config dns` tasks |
| 2 | Vault credentials — `switch_pass`, `sonic_pass_default`, `sonic_pass` plaintext in `group_vars/all.yml` |
| 3 | Retire `phase2_verifyV3.py` — legacy Python script in project root, superseded by Ansible pipeline |
| 4 | Live switch test — confirm dnsmasq/ZTP changes work end-to-end with a real switch |
| 5 | Order details persistence — dashboard fields are in-memory only; not written to CSV or log |

---

## Git

- **V2 remote:** `git@github.com:HassaNajmul/AutoProvisionV2.git` — pure Ansible, no dashboard
- **V3 remote:** to be set up (local repo initialised, initial commit `d7d62ea`)
