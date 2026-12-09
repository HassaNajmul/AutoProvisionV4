# AutoProvision V4 — Development Summary

This document describes what was built in AutoProvision V4, the challenges faced, and how they were solved. Feed this to Claude at the start of any future conversation to give it full context.

---

## What is V4?

AutoProvision V4 is a **cloud-based network switch provisioning platform** built on top of the V3 local pipeline. Where V3 required a technician to be physically present at a laptop (provision5) connected to the provisioning network, V4 enables fully **remote, online provisioning** — switches can be provisioned from anywhere in the world through a web dashboard running on a Contabo VPS.

---

## Architecture

**Hub-and-spoke WireGuard VPN:**
- **VPS** (`77.216.175.89`, WireGuard IP `10.10.0.1`) — the cloud hub. Runs dnsmasq (DHCP), nginx (ZTP image server), and the Streamlit dashboard on port 8501.
- **provision5** (`10.10.0.2`) — the laptop/Ansible control node, connects to VPS as a peer.
- **AS4630 fabric switch** (`10.10.0.3`) — a SONiC-based 48-port copper switch at the provisioning site. Switches being provisioned plug into its copper ports (Eth1/1–Eth1/48).

**Provisioning flow:**
1. Switch (ONIE) plugs into AS4630 copper port → powers on
2. ONIE sends DHCP broadcast on AS4630's Vlan50 (192.168.50.0/24)
3. AS4630 runs a custom Python DHCP relay: forwards request over WireGuard to VPS
4. VPS dnsmasq assigns IP from `192.168.50.100–200`, sends DHCP option 114 URL pointing to the ZTP image
5. ONIE downloads image from VPS nginx (`http://10.10.0.1/ztp/<image>`) and installs
6. After reboot, provisioned switch gets another IP from same pool — VPS SSHes in for verification

---

## What Was Built

**V4 Streamlit Dashboard** (`dashboard.py`) — 7-page sidebar navigation:

| Page | Function |
|---|---|
| Overview | Fabric switch online/offline status, WireGuard tunnel live view |
| Register Switch | Add fabric switches (name, WireGuard IP, SSH credentials) |
| Fabric Switch | SSH into fabric switch — show MAC table, LLDP neighbors, interface status |
| ZTP | Select OS image from library, one-click update dnsmasq option 114 + restart |
| Leases | Live DHCP leases from VPS dnsmasq — IP, MAC, expiry, SSH reachability |
| Orders | Create orders (customer/PO/SO/qty/NOS type), scan subnet, verify switches, download CSV |
| Summary | Metrics and recent verifications across all orders |

**SQLite database** (`autoprovision.db`) with 4 tables: `fabric_switches`, `device_registry`, `orders`, `ledger`.

**ZTP image server:** nginx on VPS serving `/var/www/html/ztp/` at `http://10.10.0.1/ztp/` — 8 images (OcNOS and SONiC variants, ~16 GB total) rsynced from provision5.

---

## Challenges Faced and Solved

**1. SONiC config_db — WireGuard persistence across reboots**

SONiC Enterprise Base on AS4630 does not expose the `config mgmt_ip` CLI command. After configuring the management IP interactively, it was lost on reboot. Solved by writing directly to Redis config_db via `redis-cli` to populate the `MGMT_INTERFACE` table, then `config save -y`. On boot, `hostcfgd` reads this table and applies the IP and default gateway automatically.

**2. No DHCP relay binary on SONiC**

AS4630 needed to relay DHCP from connected switches (Vlan50, 192.168.50.0/24) to the VPS dnsmasq. SONiC's `dhcprelaymgrd` only does snooping — it cannot relay to an external server. `isc-dhcp-relay` package is not available on SONiC. Solved by writing a **custom Python DHCP relay** (`/usr/local/bin/dhcp-relay.py`) using raw sockets:
- One socket bound to Vlan50 via `SO_BINDTODEVICE` to receive client broadcasts
- One socket bound to `192.168.50.254:67` (GIADDR) to receive server replies
- A third forwarding socket bound to `10.10.0.3` to send over WireGuard
- Runs as a systemd service, starts after `wg-quick@wg0`

**3. VPS iptables blocking WireGuard forwarding**

The VPS iptables `FORWARD` chain defaulted to `DROP`. WireGuard peer-to-peer traffic (provision5 ↔ AS4630, VPS ↔ 192.168.50.0/24) was silently dropped. Solved by inserting `ACCEPT` rules for `wg0` in/out, persisted to `/etc/iptables/rules.v4`.

**4. WireGuard AllowedIPs vs kernel routes**

Adding `192.168.50.0/24` to AS4630's peer `AllowedIPs` on the VPS allows WireGuard to accept packets from that subnet, but does **not** add a kernel route. The VPS had no route to `192.168.50.0/24` so packets were dropped at the routing level even though WireGuard accepted them. Solved by adding `PostUp = ip route add 192.168.50.0/24 dev wg0` to the VPS `wg0.conf`.

**5. DHCP relay socket architecture — server reply routing**

Initial relay used a single socket bound to Vlan50. DHCP server replies from VPS arrived on `wg0` and were silently dropped — the Vlan50 socket never received them. Solved by splitting into two receive sockets: Vlan50 socket for client traffic only, and a separate socket bound to `192.168.50.254:67` (the GIADDR) specifically to receive server replies, which are then broadcast back to Vlan50 clients.

**6. dnsmasq option 114 silently omitted**

ONIE's Phase 1 DHCPDISCOVER does not include option 114 in its Parameter Request List. Using `dhcp-option=114` caused dnsmasq to silently omit it from the DHCPACK — ONIE received a lease with no URL and fell back to IPv6 discovery. Solved by using `dhcp-option-force=114` which sends the option regardless of what the client requests.

**7. SONiC paramiko — syseeprom reads stdin until EOF**

When SSHing into SONiC Enterprise Advanced switches to run `show platform syseeprom`, the command hangs indefinitely waiting for stdin to close. Standard `exec_command` with `stdout.read()` never returns. Solved by using a low-level channel with `chan.shutdown_write()` immediately after `exec_command`, plus an idle-poll loop checking `chan.recv_ready()` and `chan.exit_status_ready()`. Additionally, `show platform syseeprom` **must run before** `show version` — running `show version` first leaves database state that silences syseeprom output entirely.

**8. ZTP image transfer — 16 GB rsync to VPS**

Images could not be pulled directly from provision1 (192.168.2.168) to VPS as provision1 is on a local LAN behind NAT with no public access. Solved by rsyncing from provision5 (which has both LAN access and WireGuard tunnel to VPS) using `sshpass` for password authentication since the VPS did not have provision5's SSH key. Transfer: 105 files, 16.48 GB, ~45 minutes at 5–7 MB/s.

---

## Infrastructure Files (VPS)

| File | Purpose |
|---|---|
| `/etc/wireguard/wg0.conf` | WireGuard hub config — peers for provision5 and AS4630, PostUp route for 192.168.50.0/24 |
| `/etc/dnsmasq.d/ztp.conf` | DHCP on wg0, range 192.168.50.100-200, option 114 ZTP URL |
| `/etc/nginx/sites-available/ztp` | Serves `/var/www/html/ztp/` on `10.10.0.1:80` |
| `/etc/iptables/rules.v4` | FORWARD ACCEPT for wg0 |
| `/opt/autoprovision/v4/dashboard.py` | Streamlit dashboard |
| `/opt/autoprovision/v4/autoprovision.db` | SQLite database |
| `/var/www/html/ztp/` | ZTP image library (16 GB) |

## Infrastructure Files (AS4630)

| File | Purpose |
|---|---|
| `/etc/wireguard/wg0.conf` | WireGuard spoke — peer VPS, AllowedIPs 10.10.0.0/24, 192.168.50.0/24 |
| `/etc/sonic/config_db.json` | MGMT_INTERFACE entries for static IP — applied by hostcfgd on boot |
| `/usr/local/bin/dhcp-relay.py` | Custom Python DHCP relay — Vlan50 → VPS |
| `/etc/systemd/system/dhcp-relay.service` | Systemd unit for relay, starts after wg-quick@wg0 |

---

## Key Config Values

| Item | Value |
|---|---|
| VPS public IP | 77.216.175.89 |
| VPS WireGuard IP | 10.10.0.1 |
| provision5 WireGuard IP | 10.10.0.2 |
| AS4630 WireGuard IP | 10.10.0.3 |
| AS4630 Vlan50 IP (GIADDR) | 192.168.50.254/24 |
| Provisioning DHCP range | 192.168.50.100–200 |
| Dashboard URL | http://77.216.175.89:8501 |
| ZTP image URL base | http://10.10.0.1/ztp/ |
| AS4630 SSH | admin / rootsonic |
| VPS SSH | root / 17072005 |

---

## What V4 Does Not Have Yet (Future Work)

- Console cable install (not needed — all remote)
- ONIE IPv6 fallback symlinks on VPS nginx (option 114 is the primary path)
- Vault/encrypted credentials (switch passwords stored in SQLite plaintext)
- DNS config push to SONiC in baseline
- Multi-site support: multiple AS4630s at different locations with different subnets
