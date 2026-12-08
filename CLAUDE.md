# AutoProvisionV2 — Project Context for Claude

## What this project is

Ansible-based network switch provisioning pipeline (replaces old bash+paramiko scripts).
Target hardware: UfiSpace S6301-56ST.
Supported NOS: OcNOS and SONiC.
Project folder: /home/hassanajmul/Documents/Auto Provision/AutoProvisionV2

## Network topology

- **provision1** (192.168.2.168) — image/file server; stores all NOS installer files (apache2)
- **provision5** (this Linux laptop, 192.168.50.1) — where Ansible runs, dnsmasq DHCP + apache2 ZTP server; switches pull OS from HERE in ZTP mode
- **isolated provisioning switch** — provision5 ethernet (enxc8a362cc408d) → port1 → switches being provisioned (management ports)
- ZTP flow: 05b_select_ztp_image.yml downloads image from provision1 → stores in laptop /var/www/html/ztp/ → dnsmasq sends DHCP option 114 → switch auto-installs on boot

## Cable connections (do this every time)

```
[Laptop USB]  ----console cable (USB-RJ45)---->  [Switch CONSOLE port]   <- watch install progress
[Laptop enxc8a362cc408d] --> [Isolated provisioning switch port] --> [Switch MGMT port]  <- ONIE gets DHCP + image
```

TWO cables per switch:
1. Console cable:  Laptop USB  →  Switch CONSOLE port (RJ45, labeled CON or CONSOLE)
2. Ethernet:       Isolated provisioning switch  →  Switch MGMT port

The laptop ethernet (enxc8a362cc408d) stays plugged into the isolated provisioning switch permanently.
You only move the CONSOLE cable between switches.

## Pipeline playbooks

| Playbook | Role |
|---|---|
| 01_preflight.yml | Check tools (expect/picocom/nmap), image URL, console cable. ZTP image check is a WARNING not a failure. |
| 02_install_console.yml | Console install via expect script. Has add_new option to register new images on the fly. |
| 03_discover.yml | nmap scan → adds switches to in-memory groups discovered_ocnos / discovered_sonic |
| 04_verify.yml | OcNOS: sh lic + sh system-information al via network_cli |
| 04_verify_sonic.yml | SONiC: password change, show platform syseeprom + show version via plain SSH |
| 05_ztp_setup.yml | Full ZTP server setup (dnsmasq + apache2). Run once to set up provision5 as ZTP server. |
| 05b_select_ztp_image.yml | **KEY WORKFLOW PLAYBOOK** — pick NOS image before powering on switch. Downloads image, updates dnsmasq option 114, restarts dnsmasq. |
| 06_export_csv.yml | Render device_info CSV from collected hostvars |
| 07_baseline.yml | Push hostname/NTP/DNS/syslog to OcNOS and SONiC switches |

## Daily workflow (start here every morning)

### Step 1 — Open terminal and go to project folder
```bash
cd "/home/hassanajmul/Documents/Auto Provision/AutoProvisionV2"
```

### Step 2 — Start dnsmasq (DHCP server)
```bash
sudo systemctl start dnsmasq
```

### Step 3 — Run preflight check
```bash
ansible-playbook playbooks/01_preflight.yml
```

### Step 4 — Select the OS image (before powering on the switch)
```bash
ansible-playbook playbooks/05b_select_ztp_image.yml
```
Pick image from menu. dnsmasq option 114 is updated automatically.

### Step 5 — Power on the switch
- Connect switch management port to the isolated provisioning switch
- Power it on
- ONIE boots → gets DHCP from dnsmasq → auto-downloads and installs selected OS

Watch the switch get its IP:
```bash
watch cat /var/lib/misc/dnsmasq.leases
```

### Step 6 — Wait for the switch to finish installing and reboot
Give it 5-10 minutes to install and reboot into the new OS.

### Step 7 — Discover, verify, export CSV, apply baseline
```bash
ansible-playbook site.yml -e expected_switches=1 -e target_nos=sonic
```
Change `expected_switches` to total number of switches provisioned.
Change `target_nos=ocnos` if installing OcNOS.

### Step 8 — Check the CSV output
```bash
ls logs/phase2/
cat logs/phase2/device_info_*.csv
```

---

## For multiple switches
Repeat Steps 4-6 for each switch (select image → power on → wait), then run Step 7 once with the total count:
```bash
ansible-playbook site.yml -e expected_switches=5 -e target_nos=sonic
```

---

## Quick reference

| Task | Command |
|---|---|
| Start dnsmasq | `sudo systemctl start dnsmasq` |
| Preflight check | `ansible-playbook playbooks/01_preflight.yml` |
| Select OS image | `ansible-playbook playbooks/05b_select_ztp_image.yml` |
| Watch DHCP leases | `watch cat /var/lib/misc/dnsmasq.leases` |
| Discover + verify | `ansible-playbook site.yml -e expected_switches=N -e target_nos=sonic` |
| Check CSV output | `ls logs/phase2/` |

## Key configuration (group_vars/all.yml)

- Scan network: 192.168.50.0/24
- Image server (provision1): http://192.168.2.170
- Images catalog: ocnos_sp_plus_654, ocnos_dc_653, ocnos_dc_653_115, tk_nos_nov25, sonic, sonic-base
- ZTP interface: enxc8a362cc408d (192.168.50.1)
- ZTP DHCP range: 192.168.50.100-200
- OcNOS creds: ocnos/ocnos
- SONiC creds: admin / YourPaSsWoRd (default) → rootsonic (after first login)

## System configuration on provision5

- Passwordless sudo configured at /etc/sudoers.d/hassanajmul
- dnsmasq: start with `sudo systemctl start dnsmasq`
- apache2: serves ZTP images from /var/www/html/ztp/
- dnsmasq ZTP config: /etc/dnsmasq.d/ztp.conf

## ONIE installer discovery — two paths (important)

ONIE tries option 114 (IPv4 DHCP) first, then falls back to **IPv6 link-local waterfall discovery** looking for `/onie-installer*` at the Apache **web root** (`/var/www/html/`), NOT under `/ztp/`.

Both paths must be covered. After running `05b_select_ztp_image.yml` or `05_ztp_setup.yml`, symlinks exist at:
- `/var/www/html/onie-installer` → image (IPv6 fallback)
- `/var/www/html/onie-installer-x86_64` → image
- `/var/www/html/onie-installer-x86_64-ufispace_s6301_56st-r0` → image (most specific, tried first)
- `/var/www/html/ztp/<image>.bin` → actual file (option 114 path)

If a switch keeps cycling with 404s in Apache log (check with `sudo grep "onie" /var/log/apache2/access.log | tail -20`), the web root symlinks are missing. Fix:
```bash
sudo ln -sf /var/www/html/ztp/<image>.bin /var/www/html/onie-installer
sudo ln -sf /var/www/html/ztp/<image>.bin /var/www/html/onie-installer-x86_64
sudo ln -sf /var/www/html/ztp/<image>.bin /var/www/html/onie-installer-x86_64-ufispace_s6301_56st-r0
sudo ln -sf /var/www/html/ztp/<image>.bin /var/www/html/onie-installer.bin
sudo ln -sf /var/www/html/ztp/<image>.bin /var/www/html/onie-installer-x86_64.bin
sudo ln -sf /var/www/html/ztp/<image>.bin /var/www/html/onie-installer-x86_64-ufispace_s6301_56st-r0.bin
```

## Key ZTP lessons learned (Oct 2026)

**Always use `dhcp-option-force=114`, never `dhcp-option=114`**
ONIE's Phase 1 DISCOVER does not include option 114 in its parameter request list. Without `-force`, dnsmasq silently omits it from the ACK and ONIE gets a lease with no URL, falling back to IPv6 discovery.

**Check for duplicate option 114 lines after any config change**
dnsmasq silently drops an option when it sees a duplicate entry. After any edit to `/etc/dnsmasq.d/ztp.conf`, run:
```bash
sudo grep "114" /etc/dnsmasq.d/ztp.conf
sudo journalctl -u dnsmasq | grep -i "duplicate\|ignoring"
```
Never use `sed /dhcp-option=114/d` — the pattern matches `dhcp-option-force=114` as a substring and deletes both lines. Always rewrite the whole file (e.g. via Ansible template).

**MAC address table is ground truth for cabling**
If a switch gets no DHCP at all, check the fabric switch first:
```
show mac address-table
```
If the switch MAC is absent from the table, it is a cabling problem — the MGMT port is not plugged into one of the 4630's copper ports (Eth1/1–Eth1/48).

**NetworkManager resets the ZTP interface IP**
NetworkManager can grab `enxc8a362cc408d` and remove the static 192.168.50.1/24 address after a reboot or reconnect. A persistent NM connection profile (`ztp-provision`) was created to prevent this. If the IP is missing after a reboot:
```bash
nmcli con up ztp-provision
```

## Useful commands

```bash
# Preflight check
ansible-playbook playbooks/01_preflight.yml

# Start dnsmasq if not running
sudo systemctl start dnsmasq

# Watch for switch DHCP leases
watch cat /var/lib/misc/dnsmasq.leases

# Check dnsmasq status
sudo systemctl status dnsmasq
```

## Remaining open items

1. Vault credentials — switch_pass, sonic_pass_default, sonic_pass are plaintext in group_vars/all.yml
2. DNS config for SONiC in baseline — 07_baseline.yml doesn't push DNS to SONiC
3. Retire phase2_verifyV3.py — legacy Python script, superseded by Ansible pipeline

## Order ledger (ledger.py)

All provisioning log logic lives in `ledger.py` — importable without Streamlit.

### Order key
Built from Customer + PO + SO (filesystem-safe). Stored at `logs/orders/<key>/devices.json`.

### How to use
1. Fill in Order Details (Customer, PO, SO, Qty)
2. Summary tab → **Fetch Node ID & Serial** to build the device list (this sets device numbers, 1-indexed, immutable)
3. ZTP tab → Steps 1–4 as before
4. Step 5 → **Verify live switches** — results upsert into the ledger; stale results never leak between runs
5. **Download log file** builds ONE complete log from the ledger across all batches
6. **Import existing log** loads old per-batch files, deduplicates by Node ID

### Ledger entry schema
```json
{
  "node_id": "5C0758288DFF",
  "serial": "WNW1G9VL00068",
  "ip": "192.168.50.101",
  "outputs": {"License": "...", "Version": "...", "Hardware": "...", "System info": "..."},
  "uptime_seconds": 1234,
  "verified_at": "2026-11-30T14:23:45",
  "run_start": "2026-11-30T14:20:00",
  "status": "ok",
  "errors": []
}
```

### Status values
- `ok` — all outputs non-empty, Node ID found, serial matches registry, license permanent
- `incomplete` — one or more checks failed (see `errors` list)
- `failed` — SSH failed or no data at all
