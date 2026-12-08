# OcNOS Provisioning with Ansible
Conversion of the phase1/phase2 bash+expect+paramiko workflow to Ansible.
Target hardware: UfiSpace S6301-56ST (and previous Edgecore/other ONIE switches).

```
ocnos-provision/
├── ansible.cfg                    # project settings
├── inventory.ini                  # static hosts (discovery fills the rest)
├── site.yml                       # full pipeline: preflight -> discover -> verify
├── group_vars/
│   ├── all.yml                    # ALL settings live here (images, IPs, creds)
│   └── discovered.yml             # OcNOS connection settings (network_cli)
├── playbooks/
│   ├── 01_preflight.yml           # image URLs alive? tools installed? console plugged?
│   ├── 02_install_console.yml     # Phase 1: wraps install_onie.expect
│   ├── 03_discover.yml            # Phase 2a: nmap scan -> add_host (with rescan-wait)
│   └── 04_verify.yml              # Phase 2b: sh lic + system-info -> CSV
├── files/install_onie.expect      # your original expect script, unchanged
├── templates/device_info.csv.j2   # CSV layout (same columns as before)
└── logs/                          # created at runtime
```

## One-time setup (control machine)

```bash
sudo apt install -y ansible expect picocom nmap sshpass
ansible-galaxy collection install ipinfusion.ocnos     # pulls ansible.netcommon too
pip3 install paramiko
```

## Daily usage

```bash
# A. Sanity check before a provisioning session
ansible-playbook playbooks/01_preflight.yml

# B. Install NOS per switch over console (repeat per switch, moving the cable)
ansible-playbook playbooks/02_install_console.yml -e switch_name=switch-01
ansible-playbook playbooks/02_install_console.yml -e switch_name=switch-02 -e default_image=sonic

# C. After installs: wait for boot, discover, verify, export CSV - one command
ansible-playbook site.yml -e expected_switches=11
```

`site.yml` keeps rescanning every 30s until `expected_switches` respond on SSH,
so you can start it right after the last console install and walk away.

## Old -> New mapping (for learning)

| Old code | New home | Ansible concept |
|---|---|---|
| IMAGES array, CONSOLE_DEV, NETWORK, EXCLUDE_IPS | group_vars/all.yml | variables in one place |
| bash menu + read prompts | -e vars on the command line | runtime extra-vars |
| scan_network() + socket parsing | 03_discover.yml | command + regex filters + add_host |
| "wait for switches to reboot" (manual) | retries/until on the scan | polling built into a task |
| paramiko connect + shell-state machine | ansible_connection: network_cli | connection plugin does prompts/paging |
| ocnos/ocnos constants | group_vars + (later) Vault | credential management |
| run_command / wait_for_prompt | ansible.netcommon.cli_command | persistent CLI session |
| extract_field() string splitting | regex_search filters | parsing in Jinja |
| threading.Thread per switch | (nothing) | Ansible forks per host automatically |
| csv.writer | templates/device_info.csv.j2 | template module |
| print_table | debug + assert | per-host output & health checks |

## First-run notes / troubleshooting

- Test connectivity to ONE switch first:
  `ansible discovered -m ansible.netcommon.cli_command -a "command='sh lic'" -i 192.168.2.201, -e ansible_connection=ansible.netcommon.network_cli -e ansible_network_os=ipinfusion.ocnos.ocnos -e ansible_user=ocnos -e ansible_password=ocnos`
- If network_cli fails to detect the prompt on your OcNOS build, add
  `-e ansible_command_timeout=90` first; if it still fails, tell Claude the
  error - fallback is a raw-SSH variant of 04_verify.yml.
- Field names in 04_verify.yml regexes ("Node Identifier", "Part Number",
  "Serial Number", "Base MAC Address") must match your `sh` outputs exactly -
  same strings your Python extract_field() searched for.
- The assert in 04 flags switches where parsing failed instead of writing
  N/A silently into the CSV.

## Next steps (in order)

1. **Vault the credentials**: `ansible-vault create group_vars/all/vault.yml`,
   move switch_user/switch_pass there, run with `--ask-vault-pass`.
2. **Baseline config playbook (05)**: after verify, push hostname/NTP/users
   from a Jinja2 template - ask Claude when ready, the OSPF lab's Phase 2-3
   is exactly this pattern.
3. **ONIE ZTP - retire the console cable**: ONIE can fetch the installer
   automatically at boot via DHCP. With DHCP on the ignitenet router and
   HTTP on provision1 you already own all the parts. To design it we need
   two facts from a UfiSpace switch in ONIE (run on the ONIE console):
   `onie-sysinfo -p` (platform string) and `onie-sysinfo -v`. ONIE looks for
   installer filenames derived from that platform string on the ZTP server -
   name the file right and racking + power = installed, zero cables.
   The console flow (02) then remains as the recovery path only.

## SONiC vs OcNOS batches (target_nos)

Set once in group_vars/all.yml or per run:
  ansible-playbook site.yml -e target_nos=sonic -e expected_switches=5 -e scan_network=192.168.50.0/24
  ansible-playbook site.yml -e target_nos=ocnos -e expected_switches=5 -e scan_network=192.168.50.0/24

How it works: discovery tags found switches into discovered_<target_nos>;
group_vars/discovered_sonic.yml (plain SSH) or discovered_ocnos.yml
(network_cli) auto-applies the right connection; site.yml carries both
verify playbooks and the one matching a non-empty group runs. SONiC rows
in the CSV show N/A for Node Identifier / License Status (no license
concept in SONiC); serial + MAC come from "show platform syseeprom".
Make sure sonic_user / sonic_pass in group_vars/all.yml match your image.

## ZTP mode (playbook 05) - no router, no console cable

Your laptop becomes the entire provisioning infrastructure on an ISOLATED
network (never connect it to the office LAN - rogue DHCP breaks LANs):

1. Pick the laptop NIC for provisioning, give it a static IP:
   `sudo nmcli con mod "Wired connection 1" ipv4.method manual ipv4.addresses 192.168.50.1/24`
   `sudo nmcli con up "Wired connection 1"`
2. Set `ztp_interface` in group_vars/all.yml (find name with `ip -br addr`)
3. `ansible-playbook playbooks/05_ztp_setup.yml`
4. Cable switch mgmt ports to the isolated provisioning switch, power on.
   ONIE gets DHCP + option 114 -> downloads installer -> installs -> reboots.
   Watch: `sudo tail -f /var/log/syslog | grep dnsmasq`
5. `ansible-playbook site.yml -e expected_switches=N -e scan_network=192.168.50.0/24`

Console playbook 02 stays as the recovery path for misbehaving units.
