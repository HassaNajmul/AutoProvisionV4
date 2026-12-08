"""
AutoProvisionV3 — all-in-one provisioning dashboard.

One window: status tiles + order details on top, then three tabs:
  🚀 ZTP provisioning   — pick image, run 05b, live dnsmasq log
  🖧 Switches           — find switches, details, terminal, reinstall, wipe, baseline
  🔀 Connected switches — scan the AS4630: every connected switch, its port and stage

Run from ~/Documents/AutoProvision/AutoProvisionV3:
    .venv/bin/streamlit run dashboard.py
Needs: streamlit, paramiko      Optional: ttyd (live terminal)
"""
import base64
import csv
import html
import json
import re
import shlex
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import paramiko
import streamlit as st
import streamlit.components.v1 as components
import ledger as L

st.set_page_config(page_title="AutoProvision V3", page_icon="🔌", layout="wide",
                   initial_sidebar_state="expanded")

# ══ Settings — read from group_vars/all.yml (single source of truth) ══════════
def _load_ansible_cfg():
    """Parse group_vars/all.yml so the dashboard always matches Ansible config."""
    try:
        import yaml
        cfg_path = Path(__file__).resolve().parent / "group_vars" / "all.yml"
        return yaml.safe_load(cfg_path.read_text()) or {}
    except Exception:
        return {}

_cfg = _load_ansible_cfg()

PROJECT   = Path(__file__).resolve().parent
IFACE     = str(_cfg.get("ztp_interface",        "enxc8a362cc408d"))
ZTP_IP    = str(_cfg.get("ztp_server_ip",        "192.168.50.1"))
SUBNET    = ZTP_IP.rsplit(".", 1)[0]             # e.g. "192.168.50" — derived, never hardcoded

_start    = str(_cfg.get("ztp_dhcp_range_start", "192.168.50.100"))
_end      = str(_cfg.get("ztp_dhcp_range_end",   "192.168.50.200"))
SCAN_RANGE = range(int(_start.rsplit(".", 1)[1]), int(_end.rsplit(".", 1)[1]) + 1)

ZTP_DIR      = Path(str(_cfg.get("ztp_web_root",       "/var/www/html/ztp")))
LEASES       = Path(str(_cfg.get("dnsmasq_leases_file", "/var/lib/misc/dnsmasq.leases")))
PLAYBOOK     = "playbooks/05b_select_ztp_image.yml"
URL_VAR      = "image_url"                       # vars_prompt name in 05b
BASELINE_CMD = "ansible-playbook playbooks/07_baseline.yml -l {ip}"
INVENTORY_CSV      = PROJECT / "switch_inventory.csv"
ORDER_DETAILS_JSON = PROJECT / "order_details.json"
DEVICE_REGISTRY    = PROJECT / "device_registry.json"
LICENSE_HISTORY    = PROJECT / "logs" / "license_history.csv"
IMAGE_EXT    = (".bin", ".img", ".swi", ".tar", ".gz")
TTYD_PORT    = int(_cfg.get("ttyd_port",  7681))

_PORT_PANEL_DIR = Path(__file__).resolve().parent / "components" / "port_panel"
_port_panel_cmp = components.declare_component("port_panel", path=str(_PORT_PANEL_DIR))

FABRIC_IP        = str(_cfg.get("fabric_ip",         "192.168.50.113"))
UPLINK_PORT      = int(_cfg.get("uplink_port",        45))
FABRIC_MGMT_PORT = int(_cfg.get("fabric_mgmt_port",  48))
PROVISION_HOST   = str(_cfg.get("provision_hostname", "provision5"))
SKIP_PORTS = {UPLINK_PORT, FABRIC_MGMT_PORT}

WIPE_CHECK = r"""
mkdir -p /mnt/onie-boot
mountpoint -q /mnt/onie-boot || mount LABEL=ONIE-BOOT /mnt/onie-boot
echo '--- ONIE tool:'; ls -l /mnt/onie-boot/onie/tools/bin/onie-boot-mode
echo '--- GRUB entries:'; grep -E '^\s*menuentry' /host/grub/grub.cfg | cut -c1-90
"""
WIPE_CMD = r"""
set -e
mkdir -p /mnt/onie-boot
mountpoint -q /mnt/onie-boot || mount LABEL=ONIE-BOOT /mnt/onie-boot
/mnt/onie-boot/onie/tools/bin/onie-boot-mode -o uninstall
grub-reboot --boot-directory=/host ONIE
echo 'Next boot: ONIE uninstall. Rebooting in 3 s...'
nohup sh -c 'sleep 3; reboot' >/dev/null 2>&1 &
"""
REBOOT_CMD = "nohup sh -c 'sleep 3; reboot' >/dev/null 2>&1 &"

# Per-NOS defaults: default_user, first-login old/new password, whether pw change is typical,
# and quick-command buttons shown in the Terminal tab.
NOS_CONFIG = {
    "SONiC": {
        "user": str(_cfg.get("sonic_user",         "admin")),
        "old_pw": str(_cfg.get("sonic_pass_default", "YourPaSsWoRd")),
        "new_pw": str(_cfg.get("sonic_pass",         "rootsonic")),
        "pw_typical": True,
        "pw_detect": "Password change required",
        "quick": ("show version", "show interfaces status", "show vlan brief", "show ip interfaces"),
    },
    "OcNOS": {
        "user": str(_cfg.get("switch_user", "ocnos")),
        "old_pw": str(_cfg.get("switch_pass", "ocnos")),
        "new_pw": "",
        "pw_typical": False,
        "pw_detect": None,
        "quick": ("show version", "show interfaces", "show running-config", "show ip route"),
    },
    "PiCOS": {
        "user": "admin",
        "old_pw": "pica8",
        "new_pw": str(_cfg.get("sonic_pass", "rootsonic")),
        "pw_typical": True,
        "pw_detect": "Password change required",
        "quick": ("show version", "show interface status", "show vlan", "show ip route"),
    },
    "Other": {
        "user": "admin",
        "old_pw": "",
        "new_pw": "",
        "pw_typical": False,
        "pw_detect": None,
        "quick": ("show version", "show interfaces status", "show vlan brief", "show ip interfaces"),
    },
}


# ══ Local helpers ══════════════════════════════════════════════════════════════
def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timed out"


def stream_local(cmd, box):
    proc = subprocess.Popen(cmd, cwd=PROJECT, text=True, shell=isinstance(cmd, str),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines = []
    for line in proc.stdout:
        lines.append(line.rstrip())
        box.code("\n".join(lines[-60:]), language="text", wrap_lines=True)
    return proc.wait()


def list_images():
    return sorted(p for p in ZTP_DIR.glob("*") if p.is_file() and p.name.endswith(IMAGE_EXT))


def fmt_image(p):
    return f"{p.name}  ({p.stat().st_size / 1e9:.2f} GB)"


def _read_dnsmasq_url():
    """Return the image URL currently set in dnsmasq option 114, or empty string."""
    try:
        text = Path("/etc/dnsmasq.d/ztp.conf").read_text()
        m = re.search(r'dhcp-option-force=.*?114,\s*"([^"]+)"', text)
        return m.group(1).strip() if m else ""
    except OSError:
        return ""


def read_leases():
    """Return one entry per MAC — the one with the highest (latest) expiry timestamp."""
    best: dict[str, tuple[int, str, str]] = {}  # mac -> (expiry, ip, hostname)
    try:
        for line in LEASES.read_text().splitlines():
            p = line.split()
            if len(p) >= 4:
                mac = p[1].lower()
                try:
                    expiry = int(p[0])
                except ValueError:
                    expiry = 0
                ip, hostname = p[2], ("" if p[3] == "*" else p[3])
                if mac not in best or expiry > best[mac][0]:
                    best[mac] = (expiry, ip, hostname)
    except OSError:
        pass
    return [{"ip": v[1], "mac": k, "hostname": v[2]} for k, v in best.items()]


def checks():
    _, link = run(f"ip -br link show {IFACE}")
    _, addr = run(f"ip -br addr show {IFACE}")
    _, dns = run("systemctl is-active dnsmasq")
    _, web = run("systemctl is-active apache2")
    return {
        "USB link": ("UP" in link and ZTP_IP in addr, link or "interface not found"),
        f"IP {ZTP_IP}": (ZTP_IP in addr, addr or "no address"),
        "dnsmasq": (dns == "active", dns),
        "Apache": (web == "active", web),
    }


# ══ SSH helpers ════════════════════════════════════════════════════════════════
def connect(ip, user, pw):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())  # lab only
    c.connect(ip, username=user, password=pw, timeout=8, look_for_keys=False, allow_agent=False)
    return c


def wrap_sudo(cmd):
    return f"sudo -S -p '' bash -c {shlex.quote(cmd)}"


def _run_on_conn(c, cmd, sudo=False, pw="", timeout=60):
    """Run one command on an already-open paramiko SSHClient; return (rc, text)."""
    chan = c.get_transport().open_session()
    chan.set_combine_stderr(True)
    chan.exec_command(wrap_sudo(cmd) if sudo else cmd)
    if sudo:
        chan.sendall((pw + "\n").encode())
    chan.shutdown_write()  # close stdin so commands that read until EOF don't hang
    # Some SONiC builds never send EOF on exec channels; read until idle.
    buf, idle_deadline = b"", time.time() + timeout
    while time.time() < idle_deadline:
        if chan.recv_ready():
            chunk = chan.recv(65536)
            if not chunk:
                break
            buf += chunk
            idle_deadline = time.time() + 5  # reset idle window on each chunk
        elif chan.exit_status_ready():
            break
        time.sleep(0.05)
    chan.close()
    rc = chan.recv_exit_status() if chan.exit_status_ready() else -1
    return rc, buf.decode(errors="replace").strip()


def run_cmd(ip, user, pw, cmd, sudo=False, timeout=60):
    c = connect(ip, user, pw)
    try:
        return _run_on_conn(c, cmd, sudo=sudo, pw=pw, timeout=timeout)
    finally:
        c.close()


def stream_cmd(ip, user, pw, cmd, box, sudo=False, timeout=3600):
    c = connect(ip, user, pw)
    lines, buf, rc = [], "", -1
    try:
        chan = c.get_transport().open_session()
        chan.set_combine_stderr(True)
        chan.settimeout(timeout)
        chan.exec_command(wrap_sudo(cmd) if sudo else cmd)
        if sudo:
            chan.sendall((pw + "\n").encode())
        while True:
            data = chan.recv(4096)
            if not data:
                break
            buf += data.decode(errors="replace").replace("\r", "\n")
            *done, buf = buf.split("\n")
            lines += [l for l in done if l.strip()]
            box.code("\n".join(lines[-60:] + [buf]), language="text", wrap_lines=True)
        rc = chan.recv_exit_status()
    except (socket.timeout, EOFError, paramiko.SSHException) as e:
        lines.append(f"[connection ended: {e}]")
    finally:
        c.close()
    return rc, "\n".join(lines + [buf])


def change_sonic_pw(ip, user, old_pw, new_pw):
    """Change an expired SONiC first-login password via a PTY shell.
    Returns (success: bool, transcript: str).
    PAM forces the change before any command can run; we must allocate a PTY
    so the interactive prompts are available.
    """
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    transcript = ""
    try:
        c.connect(ip, username=user, password=old_pw, timeout=8,
                  look_for_keys=False, allow_agent=False)
        shell = c.invoke_shell(width=200, height=50)

        def recv_until(patterns, secs=12):
            buf, deadline = "", time.time() + secs
            while time.time() < deadline:
                if shell.recv_ready():
                    buf += shell.recv(4096).decode(errors="replace")
                    if any(p.lower() in buf.lower() for p in patterns):
                        return buf
                time.sleep(0.1)
            return buf

        out = recv_until(["unix password", "current password:", "new password:", "$ ", "# "])
        transcript += out
        if any(p.lower() in out.lower() for p in ["unix password", "current password:"]):
            shell.send(old_pw + "\n")
            out = recv_until(["new password:", "bad password", "authentication failure"])
            transcript += out
        if "new password:" in out.lower():
            shell.send(new_pw + "\n")
            out = recv_until(["retype", "new password:", "bad password", "error"])
            transcript += out
            shell.send(new_pw + "\n")
            out = recv_until(["updated", "successfully", "bad password", "error", "$ ", "# "])
            transcript += out
        success = any(w in transcript.lower() for w in ["updated successfully", "password updated"])
        return success, transcript
    except Exception as e:
        return False, transcript + f"\n[error: {e}]"
    finally:
        try:
            c.close()
        except Exception:
            pass


def ssh_port_open(ip, timeout=0.6):
    try:
        with socket.create_connection((ip, 22), timeout=timeout):
            return True
    except OSError:
        return False


def scan_subnet():
    ips = [f"{SUBNET}.{i}" for i in SCAN_RANGE]
    with ThreadPoolExecutor(64) as ex:
        alive = list(ex.map(ssh_port_open, ips))
    return [ip for ip, ok in zip(ips, alive) if ok]


# ══ Switch details + inventory ═════════════════════════════════════════════════
def grab(pattern, text):
    m = re.search(pattern, text, re.M)
    return m.group(1).strip() if m else ""


def get_details(ip, user, pw):
    # syseeprom must run before show version on Enterprise Advanced —
    # show version leaves SONiC DB state that silences syseeprom output.
    _, eep = run_cmd(ip, user, pw, "show platform syseeprom", sudo=True)
    _, ver = run_cmd(ip, user, pw, "show version")
    uptime = grab(r"^Uptime:\s*(.+)$", ver)
    if not uptime:
        # Enterprise Advanced omits Uptime from show version — fall back to uptime cmd
        _, up_raw = run_cmd(ip, user, pw, "uptime")
        uptime = up_raw.strip()
    d = {
        "ip": ip,
        "nos_version": grab(r"Software Version:\s*(.+)$", ver),
        "platform": grab(r"^Platform:\s*(.+)$", ver),
        "hwsku": grab(r"^HwSKU:\s*(.+)$", ver),
        "serial": grab(r"Serial Number\s+0x23\s+\d+\s+(\S+)", eep) or grab(r"^Serial Number:\s*(.+)$", ver),
        "part_number": grab(r"Part Number\s+0x22\s+\d+\s+(\S+)", eep),
        "base_mac": grab(r"Base MAC Address\s+0x24\s+\d+\s+(\S+)", eep),
        "uptime": uptime,
        "node_id": "", "license_type": "", "license_days": "",
    }
    return d, ver, eep


def _run_ocnos_shell(ip, user, pw, *cmds, timeout=15):
    """OcNOS ignores exec_command — send CLI commands via interactive shell stdin."""
    c = connect(ip, user, pw)
    try:
        shell = c.invoke_shell(width=220, height=50)

        def recv_until(pattern, secs):
            buf, deadline = "", time.time() + secs
            while time.time() < deadline:
                if shell.recv_ready():
                    buf += shell.recv(4096).decode(errors="replace")
                    if re.search(pattern, buf):
                        return buf
                time.sleep(0.05)
            return buf

        def drain(secs=0.3):
            """Read any remaining bytes after prompt is found."""
            deadline = time.time() + secs
            while time.time() < deadline:
                if shell.recv_ready():
                    shell.recv(4096)
                time.sleep(0.05)

        recv_until(r"OcNOS[>#]", secs=5)  # drain banner / initial prompt
        drain()
        results = []
        for cmd in cmds:
            shell.send(cmd + "\n")
            results.append(recv_until(r"OcNOS[>#]", secs=timeout))
            drain()
        return results
    finally:
        c.close()


def _run_ocnos_steps(ip, user, pw, steps, timeout=20):
    """Run OcNOS interactive steps: list of (send, wait_pattern) tuples."""
    c = connect(ip, user, pw)
    try:
        shell = c.invoke_shell(width=220, height=50)

        def recv_until(pattern, secs):
            buf, deadline = "", time.time() + secs
            while time.time() < deadline:
                if shell.recv_ready():
                    buf += shell.recv(4096).decode(errors="replace")
                    if re.search(pattern, buf):
                        return buf
                time.sleep(0.05)
            return buf

        recv_until(r"OcNOS[>#]", secs=5)
        results = []
        for send, wait_pat in steps:
            shell.send(send + "\n")
            results.append(recv_until(wait_pat, secs=timeout))
        return results
    finally:
        c.close()


def get_ocnos_details(ip, user, pw):
    lic, sysinfo = _run_ocnos_shell(ip, user, pw, "show lic", "sh system-information all")
    d = {
        "ip": ip,
        "nos_version": grab(r"OcNOS version\s+(\S+)", lic),
        "platform": grab(r"Product Name\s*:\s*(.+)$", sysinfo),
        "hwsku": grab(r"Product Name\s*:\s*(.+)$", sysinfo),
        "serial": grab(r"Serial Number\s*:\s*(\S+)", sysinfo),
        "part_number": grab(r"Part Number\s*:\s*(\S+)", sysinfo),
        "base_mac": "",
        "uptime": "",
        "node_id": grab(r"Node Identifier:\s*(\S+)", lic),
        "license_type": grab(r"License Type:\s*(.+)$", lic),
        "license_days": grab(r"Remaining days to expire\s*:\s*(.+)$", lic),
    }
    return d, lic, sysinfo


ORDER_FIELDS = ["customer", "customer_po", "so", "order_part_number", "license_ac",
                "qty", "license_order_details", "provision_date", "activate_code"]


def _save_order_details():
    data = {k: st.session_state.get(f"ord_{k}", "") for k in ORDER_FIELDS}
    try:
        ORDER_DETAILS_JSON.write_text(json.dumps(data, default=str))
    except Exception:
        pass


def _order_key():
    return L.order_key({k: st.session_state.get(f"ord_{k}", "") for k in ORDER_FIELDS})


def _ledger_path():
    return L.ledger_path(PROJECT, _order_key())


def _load_order_details():
    if st.session_state.get("_ord_loaded"):
        return
    st.session_state["_ord_loaded"] = True
    try:
        data = json.loads(ORDER_DETAILS_JSON.read_text())
    except Exception:
        return
    for k, v in data.items():
        key = f"ord_{k}"
        if key in st.session_state:
            continue
        if k == "provision_date" and isinstance(v, str):
            try:
                v = date.fromisoformat(v)
            except ValueError:
                v = date.today()
        elif k == "qty":
            try:
                v = int(v)
            except (TypeError, ValueError):
                v = 0
        st.session_state[key] = v


def _load_device_registry():
    try:
        return json.loads(DEVICE_REGISTRY.read_text())
    except Exception:
        return []


def _save_device_registry(entries):
    try:
        DEVICE_REGISTRY.write_text(json.dumps(entries, indent=2))
    except Exception:
        pass


def _merge_into_registry(new_rows):
    registry = _load_device_registry()
    existing_ids = {e["node_id"] for e in registry}
    for r in new_rows:
        node_id = r["mac"].replace(":", "").upper()
        if node_id not in existing_ids:
            registry.append({"node_id": node_id, "serial": r["serial"]})
            existing_ids.add(node_id)
    _save_device_registry(registry)
    return registry


def save_inventory(d):
    order = {k: st.session_state.get(f"ord_{k}", "") for k in ORDER_FIELDS}
    row = {"timestamp": datetime.now().isoformat(timespec="seconds"), **d, **order}
    new = not INVENTORY_CSV.exists()
    with INVENTORY_CSV.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if new:
            w.writeheader()
        w.writerow(row)


# ══ Licensing helpers ══════════════════════════════════════════════════════════
LICENSE_FIELDS = ["timestamp", "device_no", "serial", "node_id", "license_file", "ip", "fabric_port",
                  "result", "customer", "so", "customer_po", "output"]


def norm_id(s):
    """'34:2c:8e:5d:d8:e9' / '342c.8e5d.d8e9' → '342C8E5DD8E9'."""
    return re.sub(r"[^0-9A-F]", "", str(s or "").upper())


def device_number_map():
    """Summary list → {NODE_ID: (device #, serial)} — position in registry."""
    start = st.session_state.get("device_start_num", 1) or 1
    return {norm_id(e["node_id"]): (i, e.get("serial", ""))
            for i, e in enumerate(_load_device_registry(), start) if e.get("node_id")}


def connected_switches():
    """SSH-reachable switches from live DHCP leases; enriches with port info from last fab scan."""
    fab = st.session_state.get("fab")
    all_leases = {r["ip"]: r for r in read_leases() if r["ip"] not in (ZTP_IP, FABRIC_IP)}
    cached = st.session_state.get("step3_live_ips")
    if cached:
        # Use IPs already confirmed live by Step 3 — no need to re-probe
        live = {ip: all_leases.get(ip, {"ip": ip, "mac": ""}) for ip in cached if ip in all_leases}
    else:
        # Probe all leases; cache result 10 s to avoid blocking every rerun
        _now = time.time()
        _pc = st.session_state.get("_conn_sw_probe_cache", {})
        _lease_ips = sorted(all_leases)
        if _pc.get("ips") == _lease_ips and _now - _pc.get("ts", 0) < 10:
            live = _pc["live"]
        else:
            leases = list(all_leases.values())
            with ThreadPoolExecutor(32) as ex:
                up = list(ex.map(lambda r: ssh_port_open(r["ip"]), leases))
            live = {r["ip"]: r for r, ok in zip(leases, up) if ok}
            st.session_state["_conn_sw_probe_cache"] = {"ips": _lease_ips, "live": live, "ts": _now}
    if not live:
        return [], bool(fab and fab.get("table"))
    if fab and fab.get("table"):
        fab_port = {r["Lease IP"]: r["Port"] for r in fab["table"] if r.get("Lease IP")}
        return [{"ip": ip, "port": fab_port.get(ip, ""), "mac": r["mac"]}
                for ip, r in live.items()], True
    return [{"ip": ip, "port": "", "mac": r["mac"]} for ip, r in live.items()], False


def load_license_history():
    if not LICENSE_HISTORY.exists():
        return []
    with LICENSE_HISTORY.open(newline="") as f:
        return list(csv.DictReader(f))


def add_license_history(row):
    LICENSE_HISTORY.parent.mkdir(parents=True, exist_ok=True)
    new = not LICENSE_HISTORY.exists()
    with LICENSE_HISTORY.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LICENSE_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in LICENSE_FIELDS})


def _dev_sort(no):
    return (0, no) if isinstance(no, int) else (1, 0)


def render_license_history(history):
    if not history:
        st.info("No licenses recorded yet.")
        return
    q = st.text_input("Search (device #, Node ID, serial, IP, customer, SO…)", key="lic_hist_q").strip().lower()
    rows = [h for h in reversed(history) if not q or q in " ".join(str(v) for v in h.values()).lower()]
    label = {"applied": "✅ applied", "already_licensed": "✅ found licensed", "failed": "❌ failed"}
    st.caption(f"{len(rows)} of {len(history)} records · {LICENSE_HISTORY}")
    st.dataframe([{"Time": h["timestamp"].replace("T", " "), "Device #": h["device_no"],
                   "Result": label.get(h["result"], h["result"]), "Serial": h["serial"],
                   "Node ID": h["node_id"], "License file": h["license_file"], "IP": h["ip"],
                   "Port": h["fabric_port"], "Customer": h["customer"], "SO": h["so"]} for h in rows],
                 hide_index=True, use_container_width=True)
    st.download_button("Download license history", LICENSE_HISTORY.read_bytes(),
                       file_name="license_history.csv", mime="text/csv", key="dl_lic_hist")


# ══ Live terminal (ttyd) ═══════════════════════════════════════════════════════
@st.cache_resource
def ttyd_state():
    return {"proc": None, "target": None}


def stop_ttyd():
    s = ttyd_state()
    if s["proc"] and s["proc"].poll() is None:
        s["proc"].terminate()
    s["proc"], s["target"] = None, None
    # Kill any orphaned ttyd holding the port (e.g. from a previous Streamlit run)
    subprocess.run(["sudo", "-n", "pkill", "-f", f"ttyd.*{TTYD_PORT}"], capture_output=True)


def start_ttyd(ip, user):
    stop_ttyd()
    time.sleep(0.3)  # let the port free up
    h = subprocess.run(["ttyd", "--help"], capture_output=True, text=True)
    args = ["ttyd", "-p", str(TTYD_PORT), "-i", "lo"]
    if "--writable" in h.stdout + h.stderr:
        args.append("-W")
    args += ["ssh",
             "-o", "StrictHostKeyChecking=no",
             "-o", "UserKnownHostsFile=/dev/null",
             "-o", "IdentitiesOnly=yes",
             "-o", "IdentityFile=/dev/null",
             "-o", "PreferredAuthentications=password",
             f"{user}@{ip}"]
    s = ttyd_state()
    s["proc"] = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    s["target"] = f"{user}@{ip}"


# ══ Fabric switch (AS4630) ═════════════════════════════════════════════════════
PORT_RE = re.compile(r"\b(Eth1/\d+|Ethernet\d+)\b")
MAC_RE = re.compile(r"\b([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})\b")
SFP28, QSFP28 = range(49, 53), range(53, 55)
COLORS = {"uplink":    ("#4835B0", "#9B8EF0", "#FFFFFF"),   # purple  — provision5 uplink
          "booted":    ("#065F3A", "#15C76E", "#BEFCE8"),   # emerald — NOS booted (LLDP)
          "installing":("#8B4E00", "#F5A623", "#FFE5A0"),   # amber   — ONIE installing
          "target":    ("#0A5078", "#1DB4D8", "#A8ECFF"),   # teal    — SSH reachable
          "up":        ("#12399A", "#3A88E0", "#B8D8FF"),   # blue    — up, no lease
          "down":      ("#1C1B19", "#3A3835", "#555250")}

# Each check tries the plain SONiC shell first, then the Klish CLI.
FABRIC_CMDS = {
    "status": ["show interfaces status", "sonic-cli -c 'show interface status'"],
    "macs": ["show mac", "show mac address-table", "sonic-cli -c 'show mac address-table'"],
    "lldp": ["show lldp table", "sonic-cli -c 'show lldp neighbor'"],
}


def port_no(name, alias):
    """Eth1/5 -> 5, Ethernet4 -> 5 (via alias column, else 0-based fallback)."""
    if name in alias:
        return alias[name]
    m = re.fullmatch(r"Eth1/(\d+)", name)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"Ethernet(\d+)", name)
    return int(m.group(1)) + 1 if m else None


def parse_status(text):
    state, alias = {}, {}
    for line in text.splitlines():
        names = PORT_RE.findall(line)
        if not names:
            continue
        std = [int(n.split("/")[1]) for n in names if n.startswith("Eth1/")]
        no = std[0] if std else port_no(names[0], {})
        for n in names:
            alias[n] = no
        oper = next((t for t in line.split() if t.lower() in ("up", "down")), None)
        if oper and no:
            state[no] = oper.lower()
    return state, alias


def parse_macs(text, alias):
    out = {}
    for line in text.splitlines():
        mm = MAC_RE.search(line)
        pm = PORT_RE.search(line[mm.end():]) if mm else None
        if pm:
            no = port_no(pm.group(1), alias)
            if no:
                out.setdefault(no, []).append(mm.group(1).lower())
    return out


def parse_lldp(text, alias):
    """Return {port_no: (remote hostname, remote port)} from table or block output."""
    out, cur = {}, None
    for line in text.splitlines():
        blk = re.match(r"\s*Interface:\s*(\S+?),", line)
        if blk:
            cur = port_no(blk.group(1), alias)
            if cur:
                out[cur] = ["", ""]
            continue
        if cur and cur in out:
            m = re.match(r"\s*SysName:\s*(\S+)", line)
            if m:
                out[cur][0] = m.group(1)
            m = re.match(r"\s*PortID:\s*(?:ifname\s+|local\s+)?(\S+)", line)
            if m:
                out[cur][1] = m.group(1)
            continue
        tok = line.split()
        if len(tok) >= 3 and PORT_RE.fullmatch(tok[0]):
            no = port_no(tok[0], alias)
            if no:
                out[no] = [tok[1], tok[2]]
    return {k: tuple(v) for k, v in out.items()}


def fabric_exec(client, key):
    """Run the first command variant that returns port lines."""
    last = ""
    for cmd in FABRIC_CMDS[key]:
        _, out, err = client.exec_command(cmd, timeout=15)
        txt = out.read().decode(errors="replace") + err.read().decode(errors="replace")
        last = txt
        if PORT_RE.search(txt):
            return txt
    return last


def scan_fabric(ip, user, pw):
    """Read the 4630 and classify every connected port. Returns a dict for session_state."""
    c = connect(ip, user, pw)
    try:
        with ThreadPoolExecutor(len(FABRIC_CMDS)) as ex:
            futures = {k: ex.submit(fabric_exec, c, k) for k in FABRIC_CMDS}
            raw = {k: futures[k].result() for k in FABRIC_CMDS}
    finally:
        c.close()
    state, alias = parse_status(raw["status"])
    macs = parse_macs(raw["macs"], alias)
    lldp = parse_lldp(raw["lldp"], alias)
    leases = {r["mac"]: (r["ip"], r["hostname"]) for r in read_leases()}

    rows = []
    for no in sorted(set(macs) | set(lldp) | {n for n, s in state.items() if s == "up"}):
        if no in SKIP_PORTS:
            continue
        for mac in macs.get(no) or [""]:
            lip, host = leases.get(mac, ("", ""))
            rows.append({"port": no, "mac": mac, "ip": lip, "host": host})
    with ThreadPoolExecutor(32) as ex:
        ssh_ok = list(ex.map(lambda r: bool(r["ip"]) and ssh_port_open(r["ip"], 2.0), rows))

    table = []
    for r, ok in zip(rows, ssh_ok):
        nb = lldp.get(r["port"])
        if nb:
            stage = "5 · NOS booted"
        elif r["ip"] and ok:
            stage = "4 · SSH reachable"
        elif r["ip"]:
            stage = "3 · DHCP lease (ONIE / installing)"
        elif r["mac"]:
            stage = "2 · MAC learned, no lease"
        else:
            stage = "1 · Link up only"
        table.append({"Port": f"Eth1/{r['port']}", "Stage": stage, "MAC": r["mac"], "Lease IP": r["ip"],
                      "LLDP hostname": nb[0] if nb else "", "Remote port": nb[1] if nb else "",
                      "Lease hostname": r["host"]})

    # ONIE uses a different MAC than the installed NOS, so a port can have two
    # rows: a stale ONIE row (stage 3, SSH closed) and a live NOS row (stage 4/5,
    # SSH open).  Drop the ONIE row when any row on the same port is SSH-reachable.
    live_ports = {r["Port"] for r in table if r["Stage"] in ("4 · SSH reachable", "5 · NOS booted")}
    table = [r for r in table if not (r["Stage"] == "3 · DHCP lease (ONIE / installing)"
                                      and r["Port"] in live_ports)]

    return {"state": state, "macs": macs, "lldp": lldp, "leases": leases, "table": table, "raw": raw,
            "time": datetime.now().strftime("%H:%M:%S")}


def panel_html(state, macs, leases, lldp, title, stages=None):
    stages = stages or {}

    def role(no):
        if no == UPLINK_PORT:
            return "uplink"
        if no == FABRIC_MGMT_PORT:
            return "uplink"
        if no in lldp:
            return "booted"
        s = stages.get(no, "")
        if s.startswith("3"):
            return "installing"
        if state.get(no) != "up":
            return "down"
        return "target" if any(m in leases for m in macs.get(no, [])) else "up"

    def port(no):
        r = role(no)
        fill, border, text = COLORS[r]
        tip = [f"Eth1/{no} — {state.get(no, 'unknown')}"]
        s = stages.get(no)
        if s:
            tip.append(s)
        if no in lldp:
            tip.append(f"LLDP: {lldp[no][0]} ({lldp[no][1]})")
        for m in macs.get(no, []):
            ip, host = leases.get(m, ("", ""))
            tip.append(f"{m}  {ip} {host}".strip())
        if no == UPLINK_PORT:
            tip.append(f"{PROVISION_HOST} ({IFACE})")
        if no == FABRIC_MGMT_PORT:
            tip.append(f"AS4630 MGMT ({FABRIC_IP})")
        w = 30 if no <= 48 else 38
        clickable = r in ("target", "booted", "installing")
        data_attr = f'data-port="{no}" ' if clickable else ""
        cursor = "pointer" if clickable else "default"
        return (f'<div {data_attr}title="{html.escape(chr(10).join(tip))}" '
                f'style="cursor:{cursor};width:{w}px;height:28px;background:{fill};'
                f'border:1.5px solid {border};color:{text};border-radius:4px;display:flex;align-items:center;'
                f'justify-content:center;font:500 11px sans-serif">{no}</div>')

    def block(nums, label):
        top = "".join(port(n) for n in nums if n % 2)
        bot = "".join(port(n) for n in nums if not n % 2)
        return (f'<div style="display:flex;flex-direction:column;gap:4px;margin-right:12px">'
                f'<div style="display:flex;gap:3px">{top}</div><div style="display:flex;gap:3px">{bot}</div>'
                f'<div style="color:#B4B2A9;font:11px sans-serif;margin-top:2px">{label}</div></div>')

    body = ("".join(block(range(s, s + 12), f"RJ45 {s}–{s + 11}") for s in (1, 13, 25, 37))
            + block(SFP28, "SFP28") + block(QSFP28, "QSFP28"))
    legend = "".join(
        f'<span style="display:inline-flex;align-items:center;gap:5px;margin-right:16px"><span style="width:12px;'
        f'height:12px;border-radius:3px;background:{c[0]};border:1.5px solid {c[1]}"></span>{label}</span>'
        for label, c in [(f"{PROVISION_HOST} uplink", COLORS["uplink"]), ("NOS booted (LLDP)", COLORS["booted"]),
                         ("Installing (ONIE)", COLORS["installing"]), ("SSH reachable", COLORS["target"]),
                         ("up, no lease", COLORS["up"]), ("down / empty", COLORS["down"])])
    return (f'<div style="background:#2C2C2A;border-radius:10px;padding:14px 16px;display:inline-block">'
            f'<div style="color:#D3D1C7;font:500 12px sans-serif;margin-bottom:8px">{html.escape(title)}</div>'
            f'<div style="display:flex;align-items:flex-start">{body}</div></div>'
            f'<div style="font:12px sans-serif;margin-top:10px;color:#B0AEA8">{legend}</div>')


def show_html(body, height):
    """Inline HTML on any Streamlit version (st.html is 1.33+)."""
    if hasattr(st, "html"):
        st.html(f'<div style="overflow-x:auto">{body}</div>')
    else:
        components.html(body, height=height, scrolling=True)


def show_url(url, height):
    """Embed a web page (ttyd) — st.iframe on new Streamlit, components.iframe on old."""
    if hasattr(st, "iframe"):
        st.iframe(url, height=height)
    else:
        components.iframe(url, height=height, scrolling=True)


def ip_confirm(key, ip):
    return st.text_input(f"Type **{ip}** to confirm", key=key).strip() == ip


# ══ Sidebar ════════════════════════════════════════════════════════════════════
with st.sidebar:
    st.header("🔌 AutoProvision V3")
    with st.expander("Fabric switch (AS4630)"):
        fab_ip = st.text_input("Management IP", value=FABRIC_IP)
        fab_user = st.text_input("Username", value="admin", key="fab_user")
        fab_pw = st.text_input("Password", type="password", key="fab_pw")
        fab_auto = st.toggle("Auto-scan every 15 s", value=False)
    with st.expander("dnsmasq log"):
        log_lines = st.slider("Lines", 20, 500, 100, step=20)
        live = st.toggle("Auto-refresh every 3 s", value=True)
        dhcp_only = st.toggle("DHCP events only", value=False)
    with st.expander("Quick fixes"):
        st.caption("Uses passwordless sudo.")
        if st.button("Add ZTP IP to adapter", use_container_width=True):
            rc, out = run(f"sudo -n ip addr add {ZTP_IP}/24 dev {IFACE}")
            st.toast("IP added" if rc == 0 else out)
        if st.button("Bring up ztp-provision (nmcli)", use_container_width=True):
            rc, out = run("nmcli con up ztp-provision")
            st.toast("Connection up" if rc == 0 else out)
        if st.button("Restart dnsmasq", use_container_width=True):
            rc, out = run("sudo -n systemctl restart dnsmasq")
            st.toast("dnsmasq restarted" if rc == 0 else out)

# ══ Top: status + order details ════════════════════════════════════════════════
st.title("🔌 AutoProvision V3")


@st.fragment(run_every=5)
def status_row():
    leases = read_leases()
    cols = st.columns(5)
    for col, (name, (ok, detail)) in zip(cols, checks().items()):
        col.metric(name, "OK" if ok else "FAIL", help=detail)
    cols[4].metric("DHCP leases", len(leases))


status_row()

_load_order_details()
with st.expander("📝 Order details", expanded=False):
    a, b, c = st.columns(3)
    a.text_input("Customer", key="ord_customer", on_change=_save_order_details)
    b.text_input("Customer PO", key="ord_customer_po", on_change=_save_order_details)
    c.text_input("SO", key="ord_so", on_change=_save_order_details)
    a.text_input("Part number", key="ord_order_part_number", on_change=_save_order_details)
    b.text_input("License A/C", key="ord_license_ac", on_change=_save_order_details)
    c.number_input("Qty", min_value=0, step=1, key="ord_qty", on_change=_save_order_details)
    st.text_area("License order details", height=80, key="ord_license_order_details",
                 on_change=_save_order_details)
    d1, d2 = st.columns(2)
    d1.date_input("Provision date", key="ord_provision_date", on_change=_save_order_details)
    d2.text_input("Activate Code", key="ord_activate_code", on_change=_save_order_details)
    st.caption("Auto-saved — fields reload automatically after a dashboard restart.")

tab_ztp, tab_sw, tab_fab, tab_sum = st.tabs(["🚀 ZTP provisioning", "🖧 Switches", "🔀 Connected switches", "📋 Summary"])

# ══ Tab 1 · ZTP provisioning ═══════════════════════════════════════════════════
with tab_ztp:
    left, right = st.columns([2, 3], gap="large")
    with left:
        if "ztp_url" not in st.session_state:
            st.session_state["ztp_url"] = _read_dnsmasq_url()

        st.subheader("1 · Push to dnsmasq")
        url = st.text_input("Image URL (option 114)", key="ztp_url")
        bad_url = any(h in url for h in ("localhost", "127.0.0.1"))
        if bad_url:
            st.error(f"URL points at localhost — the switch can't reach that. Use {ZTP_IP}.")
        if st.button("Run 05b_select_ztp_image", type="primary", disabled=bad_url or not url,
                     use_container_width=True):
            box = st.empty()
            with st.status("Running playbook…", expanded=True) as s:
                rc = stream_local(["ansible-playbook", PLAYBOOK, "-e", f"{URL_VAR}={url}"], box)
                s.update(label="Playbook finished" if rc == 0 else "Playbook FAILED",
                         state="complete" if rc == 0 else "error")

        st.subheader("2 · Power on the switch")
        st.caption("MGMT port → AS4630 Eth1/2–48. A 10.42.0.x lease means another DHCP server answered first.")

        _step3_ips = [r["ip"] for r in read_leases() if r["ip"] not in (ZTP_IP, FABRIC_IP)]
        if _step3_ips:
            _now2 = time.time()
            _s2c = st.session_state.get("_step2_probe_cache", {})
            if _s2c.get("ips") == _step3_ips and _now2 - _s2c.get("ts", 0) < 10:
                _step3_live = _s2c["live"]
            else:
                with ThreadPoolExecutor(32) as _ex3:
                    _step3_live = list(_ex3.map(ssh_port_open, _step3_ips))
                st.session_state["_step2_probe_cache"] = {"ips": _step3_ips, "live": _step3_live, "ts": _now2}
            _live_count = sum(_step3_live)
            _total_count = len(_step3_ips)
            if _live_count:
                st.success(f"**{_live_count} switch(es) have OS installed** (SSH reachable) · {_total_count} total lease(s)")
            else:
                st.info(f"{_total_count} lease(s) in dnsmasq — waiting for switches to finish OS install…")

        st.subheader("3 · Collect OcNOS details")
        st.caption("After switches finish installing and reboot, click to collect node ID, serial and part number from switches connected to the fabric switch (stage 4/5 only).")
        ocnos_u = NOS_CONFIG["OcNOS"]["user"]
        ocnos_p = NOS_CONFIG["OcNOS"]["old_pw"]
        if st.button("Collect from fabric-connected switches", use_container_width=True, key="collect_ocnos"):
            _fab = st.session_state.get("fab")
            if _fab:
                lease_ips = [r["Lease IP"] for r in _fab["table"]
                             if r.get("Lease IP") and r["Lease IP"] not in (ZTP_IP, FABRIC_IP)
                             and r.get("Stage", "").startswith(("4", "5"))]
            else:
                # Fallback: scan all DHCP leases if no fabric scan available
                all_lease_ips = [r["ip"] for r in read_leases() if r["ip"] not in (ZTP_IP, FABRIC_IP)]
                with st.spinner(f"Probing {len(all_lease_ips)} lease(s) for live switches…"):
                    with ThreadPoolExecutor(32) as _probe_ex:
                        _live_flags = list(_probe_ex.map(ssh_port_open, all_lease_ips))
                lease_ips = [ip for ip, ok in zip(all_lease_ips, _live_flags) if ok]
            if not lease_ips:
                st.warning("No live switches found. Run **Scan connected switches** first, or ensure switches are at stage 4/5.")
            else:
                st.session_state["step3_live_ips"] = lease_ips  # Step 4 uses these immediately
                def _collect(ip):
                    try:
                        d, _, _ = get_ocnos_details(ip, ocnos_u, ocnos_p)
                        return d
                    except Exception as e:
                        return {"ip": ip, "serial": "—", "part_number": "—",
                                "node_id": "—", "nos_version": "—", "_err": str(e)}
                with st.spinner(f"Connecting to {len(lease_ips)} switch(es)…"):
                    with ThreadPoolExecutor(8) as ex:
                        results = list(ex.map(_collect, lease_ips))
                st.session_state["ocnos_results"] = results
        if "ocnos_results" in st.session_state:
            rows = st.session_state["ocnos_results"]
            display = [{"IP": r["ip"], "Node ID": r["node_id"], "Serial": r["serial"],
                        "Part Number": r["part_number"], "Version": r["nos_version"],
                        "Status": r.get("_err", "OK")} for r in rows]
            st.dataframe(display, hide_index=True, use_container_width=True)

        st.divider()
        st.subheader("4 · Apply licenses")
        _apply_lic = st.radio(
            "Apply licenses for this batch?",
            ["Yes — check and apply", "No — skip"],
            index=1,
            horizontal=True,
            key="apply_lic_choice",
        )
        if _apply_lic.startswith("No"):
            st.info("License step skipped. Continue to step 5.")
        _lic_dir = ZTP_DIR / "licenses"
        _lic_files = ({norm_id(p.stem[4:]): p.name for p in _lic_dir.glob("IPI-*.bin")}
                      if _lic_dir.exists() else {})
        _lic_hist = load_license_history()
        _lic_done = {h["node_id"]: h for h in _lic_hist if h.get("result") in ("applied", "already_licensed")}
        _dmap = device_number_map()
        ocnos_u2 = NOS_CONFIG["OcNOS"]["user"]
        ocnos_p2 = NOS_CONFIG["OcNOS"]["old_pw"]

        if _apply_lic.startswith("Yes"):
            _h1, _h2 = st.columns([3, 2])
            _h1.caption(f"{len(_lic_files)} license file(s) in folder")
            _show_hist = _h2.toggle(f"📜 History ({len(_lic_done)})", key="lic_show_hist")
            if not _lic_files:
                st.warning(f"No `IPI-*.bin` files found in `{_lic_dir}`. Copy license files there first.")

            if _show_hist:
                render_license_history(_lic_hist)
            else:
                _conn, _from_scan = connected_switches()
                if not _from_scan:
                    st.info("No fabric scan yet — showing live DHCP leases. Use **Scan fabric** on the Summary tab "
                            "to list only switches connected to the AS4630.")
                if not _conn:
                    st.warning("No connected switches with SSH up.")
                    st.session_state["step4_state"] = (False, 0, 0)
                else:
                    _chk = st.session_state.setdefault("lic_check", {})
                    if st.button(f"🔎 Check licenses on {len(_conn)} connected switch(es)",
                                 use_container_width=True, key="lic_check_btn"):
                        def _check(sw):
                            # Derive node ID from MAC — no SSH needed for history hits
                            node_from_mac = norm_id(sw.get("mac", ""))
                            if node_from_mac and node_from_mac in _lic_done:
                                h = _lic_done[node_from_mac]
                                return sw["ip"], {"node": node_from_mac,
                                                  "serial": h.get("serial", ""),
                                                  "permanent": True, "err": ""}
                            try:
                                out_lic, out_sys = _run_ocnos_shell(
                                    sw["ip"], ocnos_u2, ocnos_p2,
                                    "show lic", "show system-information all")
                                node = norm_id(grab(r"Node Identifier:\s*(\S+)", out_lic))
                                serial_m = re.search(r"Serial Number\s*:\s*(\S+)", out_sys, re.IGNORECASE)
                                serial = serial_m.group(1) if serial_m else ""
                                return sw["ip"], {"node": node, "serial": serial,
                                                  "permanent": "permanent" in out_lic.lower(),
                                                  "err": "" if node else "could not read Node ID"}
                            except Exception as e:
                                return sw["ip"], {"node": "", "serial": "", "permanent": False,
                                                  "err": f"SSH failed: {e}"}
                        _hist_hits = sum(1 for sw in _conn if norm_id(sw.get("mac", "")) in _lic_done)
                        _ssh_needed = len(_conn) - _hist_hits
                        _spinner_msg = (f"Checking {_ssh_needed} new switch(es) via SSH "
                                        f"({_hist_hits} resolved from history)…") if _hist_hits else \
                                       f"Reading `show lic` + serial on {len(_conn)} switch(es)…"
                        with st.spinner(_spinner_msg):
                            with ThreadPoolExecutor(max(1, _ssh_needed)) as ex:
                                _chk.update(dict(ex.map(_check, _conn)))
                        # auto-add any new node IDs to registry so device_no is assigned
                        _reg = _load_device_registry()
                        _reg_ids = {norm_id(e["node_id"]) for e in _reg}
                        _new_nodes = [{"node_id": c["node"], "serial": c.get("serial", "")}
                                      for c in _chk.values()
                                      if c.get("node") and norm_id(c["node"]) not in _reg_ids]
                        if _new_nodes:
                            for n in _new_nodes:
                                _reg.append({"node_id": n["node_id"], "serial": n["serial"]})
                            _save_device_registry(_reg)
                        # refresh dmap so device_no is populated for history entries below
                        _dmap = device_number_map()
                        # switches already licensed before this dashboard tracked them → record once
                        for sw in _conn:
                            c = _chk.get(sw["ip"], {})
                            if c.get("permanent") and c["node"] and c["node"] not in _lic_done:
                                no, serial = _dmap.get(c["node"], ("", c.get("serial", "")))
                                add_license_history({"timestamp": datetime.now().isoformat(timespec="seconds"),
                                                     "device_no": no, "serial": serial, "node_id": c["node"],
                                                     "license_file": _lic_files.get(c["node"], ""), "ip": sw["ip"],
                                                     "fabric_port": sw["port"], "result": "already_licensed",
                                                     "customer": st.session_state.get("ord_customer", ""),
                                                     "so": st.session_state.get("ord_so", ""),
                                                     "customer_po": st.session_state.get("ord_customer_po", "")})
                        st.rerun()

                    _pending, _licensed = [], []
                    for sw in _conn:
                        c = _chk.get(sw["ip"])
                        node = c["node"] if c else ""
                        no, serial = _dmap.get(node, ("", c.get("serial", "") if c else ""))
                        row = {"#": no, "Serial": serial, "Port": sw["port"], "IP": sw["ip"], "Node ID": node,
                               "License file": _lic_files.get(node, ""), "_sw": sw}
                        if c and (c["permanent"] or node in _lic_done):
                            _licensed.append(row)
                            continue
                        if not c:
                            row["Status"] = "⏳ Not checked"
                        elif c["err"]:
                            row["Status"] = f"⚠️ {c['err']}"
                        elif node in _lic_files:
                            row["Status"] = "🟢 Ready"
                        else:
                            row["Status"] = "❌ No license file"
                        _pending.append(row)
                    _pending.sort(key=lambda r: (_dev_sort(r["#"]), r["IP"]))
                    _ready = [r for r in _pending if r["Status"] == "🟢 Ready"]

                    _all_checked = all(sw["ip"] in _chk for sw in _conn)
                    st.session_state["step4_state"] = (_all_checked and not _pending, len(_licensed), len(_conn))

                    _m = st.columns(4)
                    _m[0].metric("Connected", len(_conn))
                    _m[1].metric("Ready", len(_ready))
                    _m[2].metric("No license file", sum(r["Status"].startswith("❌") for r in _pending))
                    _m[3].metric("Licensed", len(_licensed))

                    if _pending:
                        st.dataframe([{k: v for k, v in r.items() if k != "_sw"} for r in _pending],
                                     hide_index=True, use_container_width=True)
                        if _dmap and any(r["Node ID"] and r["#"] == "" for r in _pending):
                            st.caption("Blank # = switch not in the Summary list yet — run **Fetch Node ID & Serial** there.")
                    elif _chk:
                        st.success("Every connected switch is licensed.")
                    if _licensed:
                        _licensed.sort(key=lambda r: (_dev_sort(r["#"]), r["IP"]))
                        st.caption("✅ Licensed: " + ", ".join(
                            (f"Device-{r['#']}" if r["#"] != "" else r["IP"]) for r in _licensed)
                            + " — details in 📜 History.")

                    if _ready and st.button(f"Apply licenses to {len(_ready)} ready switch(es)", type="primary",
                                            use_container_width=True, key="apply_licenses"):
                        def _apply(r):
                            url = f"http://{ZTP_IP}/ztp/licenses/{r['License file']}"
                            steps = [
                                ("license release",    r"\(y/n\)"),
                                ("y",                  r"OcNOS[>#]"),
                                (f"license get {url}", r"OcNOS[>#]"),
                                ("show lic",           r"OcNOS[>#]"),
                            ]
                            try:
                                res = _run_ocnos_steps(r["IP"], ocnos_u2, ocnos_p2, steps)
                                return r, "permanent" in (res[-1] if res else "").lower(), "\n---\n".join(res)
                            except Exception as e:
                                return r, False, f"ERROR: {e}"
                        with st.spinner(f"Applying licenses to {len(_ready)} switch(es)…"):
                            with ThreadPoolExecutor(8) as ex:
                                _done = list(ex.map(_apply, _ready))
                        _results = []
                        for r, ok, out in _done:
                            add_license_history({"timestamp": datetime.now().isoformat(timespec="seconds"),
                                                 "device_no": r["#"], "serial": r["Serial"], "node_id": r["Node ID"],
                                                 "license_file": r["License file"], "ip": r["IP"],
                                                 "fabric_port": r["Port"], "result": "applied" if ok else "failed",
                                                 "customer": st.session_state.get("ord_customer", ""),
                                                 "so": st.session_state.get("ord_so", ""),
                                                 "customer_po": st.session_state.get("ord_customer_po", ""),
                                                 "output": out[-800:]})
                            if ok:
                                _chk[r["IP"]]["permanent"] = True
                            _results.append({"name": f"Device-{r['#']}" if r["#"] != "" else r["IP"],
                                             "ip": r["IP"], "ok": ok, "output": out})
                        st.session_state["lic_results"] = _results
                        st.rerun()

                    for r in st.session_state.get("lic_results", []):
                        icon = "✅" if r["ok"] else "🔴"
                        with st.expander(f"{icon} {r['name']} · {r['ip']} — {'Permanent' if r['ok'] else 'NOT PERMANENT'}",
                                         expanded=not r["ok"]):
                            st.code(r["output"], language="text")

        st.divider()
        st.subheader("5 · Verify switches")
        st.caption("Select the NOS, then click Verify to run the appropriate commands on every live switch.")

        _NOS_LOGOS = [
            ("OcNOS", None),
            ("SONiC", PROJECT / "screenshots" / "Pasted image (2).png"),
            ("PiCOS", PROJECT / "screenshots" / "Pasted image.png"),
        ]
        if "verify_nos_choice" not in st.session_state:
            st.session_state["verify_nos_choice"] = "OcNOS"
        _nos_sel_cols = st.columns(3)
        for _nc, (_nos_name, _logo) in zip(_nos_sel_cols, _NOS_LOGOS):
            with _nc:
                _is_sel = st.session_state.get("verify_nos_choice") == _nos_name
                if _logo and _logo.exists():
                    _b64 = base64.b64encode(_logo.read_bytes()).decode()
                    st.markdown(
                        f'<div style="height:64px;display:flex;align-items:center;'
                        f'justify-content:center;padding:4px 0">'
                        f'<img src="data:image/png;base64,{_b64}" '
                        f'style="max-height:56px;max-width:100%;object-fit:contain">'
                        f'</div>',
                        unsafe_allow_html=True,
                    )
                else:
                    st.markdown(
                        f'<div style="height:64px;display:flex;align-items:center;'
                        f'justify-content:center;padding:4px 0">'
                        f'<span style="color:#FFD700;font-size:1.6rem;font-weight:800;'
                        f'font-style:italic;letter-spacing:1px">{_nos_name}</span>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )
                if st.button(_nos_name, use_container_width=True,
                             type="primary" if _is_sel else "secondary",
                             key=f"verify_nos_btn_{_nos_name}"):
                    st.session_state["verify_nos_choice"] = _nos_name
                    st.rerun()
        _VERIFY_NOS = st.session_state.get("verify_nos_choice", "OcNOS")

        _VERIFY_CMDS_MAP = {
            "OcNOS": [
                ("show license",                  "License"),
                ("show version",                  "Version"),
                ("show hardware-information all", "Hardware"),
                ("show system-information all",   "System info"),
            ],
            "SONiC": [
                ("show platform summary",   "Platform Summary"),
                ("show platform syseeprom", "EEPROM"),
                ("show version",            "Version"),
                ("show system status",      "System Status"),
                ("show services",           "Services"),
            ],
            "PiCOS": [
                ("show version",      "Version"),
                ("show system hwinfo","Hardware Info"),
                ("license show",      "License"),
            ],
        }
        _default_cmds = _VERIFY_CMDS_MAP[_VERIFY_NOS]

        with st.expander("Additional commands (optional)", expanded=False):
            _extra_raw = st.text_area(
                "One command per line — appended after the default commands above",
                value=st.session_state.get(f"verify_extra_{_VERIFY_NOS}", ""),
                key=f"verify_extra_input_{_VERIFY_NOS}",
                height=100,
                label_visibility="collapsed",
                placeholder="e.g.\nshow ip bgp summary\nshow interfaces",
            )
            st.session_state[f"verify_extra_{_VERIFY_NOS}"] = _extra_raw

        _extra_cmds = [(c.strip(), c.strip()) for c in _extra_raw.splitlines() if c.strip()]
        _VERIFY_CMDS = _default_cmds + _extra_cmds
        _vcfg = NOS_CONFIG.get(_VERIFY_NOS, NOS_CONFIG["OcNOS"])

        _s4_done, _s4_lic, _s4_total = st.session_state.get("step4_state", (False, 0, 0))
        if _s4_done:
            st.success(f"Step 4 complete — {_s4_lic} / {_s4_total} connected switch(es) licensed.")
            _skip4 = False
        else:
            st.info(f"Finish **4 · Apply licenses** first — {_s4_lic} / {_s4_total} connected switch(es) licensed."
                    if _s4_total else "Finish **4 · Apply licenses** first (or skip below).")
            _skip4 = st.checkbox("Verify anyway (skip the license step)", key="verify_skip4",
                                 help="Use when a switch has no license file or you only need the outputs.")

        # ── Order progress panel ──────────────────────────────────────────────
        _oledger = L.load_ledger(_ledger_path())
        _oreg = _load_device_registry()
        _n_listed = len(_oreg)
        _n_ok = sum(1 for e in _oledger.values() if e.get("status") == "ok")
        _n_incomplete = sum(1 for e in _oledger.values() if e.get("status") == "incomplete")
        _qty = int(st.session_state.get("ord_qty", 0) or 0)
        _prog_label = (f"**{_n_ok} / {_n_listed} verified** · "
                       f"{_n_incomplete} incomplete · "
                       f"order qty {_qty if _qty else '—'}")
        st.markdown(_prog_label)
        if _oreg:
            with st.expander("Device status", expanded=False):
                _prog_rows = []
                for _pi, _pe in enumerate(_oreg, 1):
                    _pnid = norm_id(_pe["node_id"])
                    _ple = _oledger.get(_pnid)
                    if _ple:
                        _pst = _ple.get("status", "?")
                        _perrs = "; ".join(_ple.get("errors", []))
                        _pat = (_ple.get("verified_at", "") or "")[:19]
                        _picon = "✅" if _pst == "ok" else "⚠️"
                        _prog_rows.append({"#": _pi, "Node ID": _pnid,
                                           "Status": f"{_picon} {_pst}" + (f" — {_perrs}" if _perrs else ""),
                                           "Verified at": _pat})
                    else:
                        _prog_rows.append({"#": _pi, "Node ID": _pnid,
                                           "Status": "❌ not verified", "Verified at": ""})
                _missing_devs = [r["#"] for r in _prog_rows if r["Status"].startswith("❌")]
                if _missing_devs:
                    st.caption(f"Missing device numbers: {', '.join(str(x) for x in _missing_devs)}")
                st.dataframe(_prog_rows, hide_index=True, use_container_width=True)
        # ─────────────────────────────────────────────────────────────────────

        if st.button("Verify live switches", use_container_width=True, key="verify_ocnos",
                     disabled=not (_s4_done or _skip4)):
            _run_start = datetime.now().isoformat(timespec="seconds")
            st.session_state["verify_run_start"] = _run_start
            st.session_state.pop("verify_results", None)  # clear stale results
            _vusr = _vcfg["user"]
            _vpw  = _vcfg["old_pw"]
            _fab = st.session_state.get("fab")
            if _fab:
                all_ips_v = [r["Lease IP"] for r in _fab["table"]
                             if r.get("Lease IP") and r["Lease IP"] not in (ZTP_IP, FABRIC_IP)
                             and r.get("Stage", "").startswith(("4", "5"))]
            else:
                all_ips_v = [r["ip"] for r in read_leases() if r["ip"] not in (ZTP_IP, FABRIC_IP)]
            if not all_ips_v:
                st.warning("No live switches found. Run **Scan connected switches** first.")
            else:
                _vdmap_now = device_number_map()
                _oreg_map_v = {norm_id(e["node_id"]): e.get("serial", "")
                               for e in _load_device_registry()}

                def _verify(ip):
                    try:
                        if _VERIFY_NOS == "SONiC":
                            conn = connect(ip, _vusr, _vpw)
                            try:
                                raw_outputs = [_run_on_conn(conn, c)[1] for c, _ in _VERIFY_CMDS]
                            finally:
                                conn.close()
                        else:
                            cmds = ["terminal length 0"] + [c for c, _ in _VERIFY_CMDS]
                            all_out = _run_ocnos_shell(ip, _vusr, _vpw, *cmds)
                            raw_outputs = all_out[1:]
                        outputs = {label: L.strip_ocnos_console(out)
                                   for (_, label), out in zip(_VERIFY_CMDS, raw_outputs)}
                        return {"ip": ip, "ok": True, "results": outputs}
                    except Exception as e:
                        return {"ip": ip, "ok": False, "error": str(e), "results": {}}

                with st.spinner(f"Verifying {len(all_ips_v)} switch(es) via {_VERIFY_NOS}…"):
                    workers = 1 if _VERIFY_NOS == "OcNOS" else 8
                    with ThreadPoolExecutor(workers) as ex:
                        verify_results = list(ex.map(_verify, all_ips_v))

                # Build ledger entries and upsert
                _oledger_w = L.load_ledger(_ledger_path())
                _uptime_warnings = []
                for r in verify_results:
                    if not r["ok"]:
                        r["_node_id"] = ""
                        r["_devno"] = None
                        continue
                    outputs = r["results"]
                    _lic_out = outputs.get("License", "")
                    _sys_out = outputs.get("System info", "")
                    node_id = norm_id(grab(r"Node Identifier:\s*(\S+)", _lic_out))
                    serial_m = re.search(r"Serial Number\s*:\s*(\S+)", _sys_out, re.IGNORECASE)
                    serial = serial_m.group(1) if serial_m else ""
                    _ver_out = outputs.get("Version", "")
                    uptime_s = L.parse_uptime_seconds(_ver_out)
                    if uptime_s is not None and uptime_s < 600:
                        _uptime_warnings.append((r["ip"], uptime_s))
                    _entry = {
                        "node_id": node_id or norm_id(r["ip"]),
                        "serial": serial,
                        "ip": r["ip"],
                        "outputs": outputs,
                        "uptime_seconds": uptime_s,
                        "verified_at": datetime.now().isoformat(timespec="seconds"),
                        "run_start": _run_start,
                    }
                    _status, _errs = L.validate_device(_entry, _oreg_map_v)
                    # Auto-retry once if incomplete
                    if _status == "incomplete" and node_id:
                        try:
                            _r2 = _verify(r["ip"])
                            if _r2["ok"]:
                                _out2 = _r2["results"]
                                _lic2 = _out2.get("License", "")
                                _sys2 = _out2.get("System info", "")
                                _nid2 = norm_id(grab(r"Node Identifier:\s*(\S+)", _lic2))
                                _sm2 = re.search(r"Serial Number\s*:\s*(\S+)", _sys2, re.IGNORECASE)
                                _ser2 = _sm2.group(1) if _sm2 else serial
                                _entry2 = {**_entry, "node_id": _nid2 or node_id,
                                           "serial": _ser2, "outputs": _out2,
                                           "verified_at": datetime.now().isoformat(timespec="seconds")}
                                _s2, _e2 = L.validate_device(_entry2, _oreg_map_v)
                                if _s2 != "incomplete":
                                    _entry, _status, _errs = _entry2, _s2, _e2
                                    r["results"] = _out2
                        except Exception:
                            pass
                    _entry["status"] = _status
                    _entry["errors"] = _errs
                    if node_id:
                        L.upsert(_oledger_w, _entry)
                    r["_node_id"] = node_id
                    r["_devno"] = _vdmap_now.get(node_id, (None,))[0]

                L.save_ledger(_ledger_path(), _oledger_w)

                if _uptime_warnings:
                    st.warning("⚠️ Uptime < 10 min (may still be running ZTP): "
                               + ", ".join(f"{ip} ({s}s)" for ip, s in _uptime_warnings))
                _listed_nids = {norm_id(e["node_id"]) for e in _load_device_registry()}
                _got_nids = {r.get("_node_id") for r in verify_results if r.get("_node_id")}
                _not_in_list = _got_nids - _listed_nids
                if _not_in_list:
                    st.info(f"Not in order list (kept out of numbered log): {', '.join(_not_in_list)}")

                st.session_state["verify_results"] = verify_results

        if "verify_results" in st.session_state:
            vr = st.session_state["verify_results"]
            # _devno set during verify run; re-derive for display if missing (e.g. page reload)
            _vdmap = device_number_map()
            for r in vr:
                if "_devno" not in r:
                    _node = norm_id(grab(r"Node Identifier:\s*(\S+)", r.get("results", {}).get("License", "")))
                    r["_devno"] = _vdmap.get(_node, (None,))[0]
            sorted_vr = sorted(vr, key=lambda r: (_dev_sort(r.get("_devno")),
                                                  tuple(int(x) for x in r["ip"].split("."))))
            for r in sorted_vr:
                icon = "✅" if r["ok"] else "❌"
                err = f" — ERROR: {r['error']}" if not r["ok"] else ""
                _dname = f"Device-{r['_devno']}" if r.get("_devno") is not None else f"Device-? ({r['ip']}, not in Summary)"
                with st.expander(f"{icon} {_dname}{err}", expanded=r["ok"]):
                    if r["ok"]:
                        for label, out in r["results"].items():
                            st.markdown(f"**{label}**")
                            st.code(out, language="text")
                    else:
                        st.error(r.get("error", "Unknown error"))

            # ── Download log (from ledger) ───────────────────────────────────
            _dl_ledger = L.load_ledger(_ledger_path())
            _dl_registry = _load_device_registry()
            _dl_order = {k: st.session_state.get(f"ord_{k}", "") for k in ORDER_FIELDS}
            _inc_order = st.checkbox("Include order details", value=True, key="dl_include_order")
            _dl_text = L.build_export(_dl_ledger, _dl_order, _dl_registry,
                                      start=st.session_state.get("device_start_num", 1) or 1,
                                      include_order_details=_inc_order)
            _n_missing_dl = sum(1 for e in _dl_registry
                                if norm_id(e["node_id"]) not in _dl_ledger)
            _n_inc_dl = sum(1 for e in _dl_ledger.values() if e.get("status") != "ok")
            if _n_missing_dl or _n_inc_dl:
                st.warning(f"Log incomplete: {_n_missing_dl} device(s) not yet verified, "
                           f"{_n_inc_dl} incomplete. Download anyway?")
            _po = re.sub(r'[^\w\-]', '', st.session_state.get("ord_customer_po", "").replace(" ", "_")) or "noPO"
            st.download_button(
                label="Download log file",
                data=_dl_text,
                file_name=f"PO#{_po}.txt",
                mime="text/plain",
                use_container_width=True,
                key="dl_log",
            )

            # ── Import existing log ──────────────────────────────────────────
            with st.expander("📥 Import existing log file(s)", expanded=False):
                st.caption("Load old per-batch log files into the ledger. Deduplicates by Node ID.")
                _imp_files = st.file_uploader("Select log file(s)", type=["txt"],
                                              accept_multiple_files=True, key="import_log_files")
                if _imp_files and st.button("Import", key="do_import_logs"):
                    _imp_ledger = L.load_ledger(_ledger_path())
                    _imp_reg_map = {norm_id(e["node_id"]): e.get("serial", "")
                                    for e in _load_device_registry()}
                    _total_added = _total_skipped = _total_rejected = 0
                    for _uf in _imp_files:
                        _utext = _uf.read().decode(errors="replace")
                        _a, _s, _rj = L.import_log_file(_utext, _imp_ledger, _imp_reg_map)
                        _total_added += _a
                        _total_skipped += _s
                        _total_rejected += _rj
                    L.save_ledger(_ledger_path(), _imp_ledger)
                    st.success(f"Imported: {_total_added} added, {_total_skipped} skipped (duplicate), "
                               f"{_total_rejected} rejected (no Node ID).")
                    st.rerun()

        st.subheader("6 · Uninstall OS")
        st.caption(
            "Boots the selected switch back into ONIE uninstall mode so it is ready for a new image. "
            "Uses OcNOS `start-shell` to reach the Linux layer, then calls `onie-boot-mode -o uninstall`."
        )
        st.warning("Destructive — the switch will reboot and lose its current OS.", icon="⚠️")

        _all_lease_ips = [r["ip"] for r in read_leases() if r["ip"] not in (ZTP_IP, FABRIC_IP)]
        with ThreadPoolExecutor(32) as _ex:
            _live_flags = list(_ex.map(ssh_port_open, _all_lease_ips))
        _wipe_lease_ips = [ip for ip, up in zip(_all_lease_ips, _live_flags) if up]
        if not _wipe_lease_ips:
            st.info("No live switches found — waiting for SSH to come up.")
        else:
            wipe_target_ip = st.selectbox(
                "Switch to uninstall",
                _wipe_lease_ips,
                key="wipe_target_ip",
            )
            if st.button("Uninstall OS", type="primary",
                         use_container_width=True, key="uninstall_os"):
                ocnos_uw = NOS_CONFIG["OcNOS"]["user"]
                ocnos_pw = NOS_CONFIG["OcNOS"]["old_pw"]
                _ONIE_STEPS = [
                    ("start-shell",
                     r"[#$]\s*$"),
                    ("mkdir -p /mnt/onie-boot && "
                     "(mountpoint -q /mnt/onie-boot || "
                     "mount LABEL=ONIE-BOOT /mnt/onie-boot) && "
                     "/mnt/onie-boot/onie/tools/bin/onie-boot-mode -o uninstall && "
                     "echo ONIE_SET",
                     r"ONIE_SET|[#$]\s*$"),
                    ("nohup sh -c 'sleep 3; reboot' >/dev/null 2>&1 & echo REBOOT_SENT",
                     r"REBOOT_SENT|[#$]\s*$"),
                ]
                with st.spinner(f"Uninstalling OS on {wipe_target_ip}..."):
                    try:
                        results = _run_ocnos_steps(wipe_target_ip, ocnos_uw, ocnos_pw, _ONIE_STEPS, timeout=20)
                        combined = "\n---\n".join(results)
                        ok = "ONIE_SET" in combined
                        wipe_result = {"ip": wipe_target_ip, "ok": ok, "output": combined}
                    except Exception as e:
                        wipe_result = {"ip": wipe_target_ip, "ok": False, "output": str(e)}
                st.session_state["wipe_results"] = [wipe_result]

        if "wipe_results" in st.session_state:
            for r in st.session_state["wipe_results"]:
                icon = "✅" if r["ok"] else "❌"
                label = f"{icon} {r['ip']} — {'rebooting into ONIE' if r['ok'] else 'FAILED'}"
                with st.expander(label, expanded=not r["ok"]):
                    st.code(r["output"], language="text")

    with right:
        st.subheader("dnsmasq log")

        def show_log():
            rc, out = run(f"journalctl -u dnsmasq -n {log_lines} --no-pager")
            if rc != 0 or "No journal files" in out or "not seeing messages" in out:
                st.warning("Can't read the journal — add yourself to the systemd-journal group.")
            rows = out.splitlines()
            if dhcp_only:
                rows = [r for r in rows if "DHCP" in r or "option:" in r]
            seen = {k: any(k in r for r in rows) for k in ("DHCPDISCOVER", "DHCPOFFER", "DHCPACK", "option:114")}
            st.write("  ".join(f"{'🟢' if v else '⚪'} `{k}`" for k, v in seen.items()))
            if any("no address range" in r for r in rows[-20:]):
                st.error("dnsmasq says 'no address range available' — the adapter lost its IP.")
            st.code("\n".join(rows[-log_lines:]) or "(empty)", language="log", height=480, wrap_lines=True)

        st.fragment(run_every=3 if live else None)(show_log)()

# ══ Tab 2 · Switches ═══════════════════════════════════════════════════════════
with tab_sw:
    st.session_state.setdefault("scanned", [])
    leases = read_leases()
    c1, c2, c3 = st.columns([3, 2, 2], gap="large")
    with c1:
        st.markdown("**DHCP leases**")
        leases_display = [r for r in leases if r["ip"] != FABRIC_IP]
        if leases_display:
            st.dataframe(leases_display, hide_index=True, use_container_width=True, height=170)
        else:
            st.info(f"No leases in {LEASES}")
    with c2:
        st.markdown("**Scan for SSH**")
        if st.button(f"Scan {SUBNET}.{SCAN_RANGE.start}–{SCAN_RANGE.stop - 1}", use_container_width=True):
            with st.spinner("Scanning…"):
                st.session_state.scanned = scan_subnet()
        st.write(", ".join(st.session_state.scanned) or "Not scanned yet")
    with c3:
        st.markdown("**Add by IP**")
        manual = st.text_input("IP address", placeholder=f"{SUBNET}.150", label_visibility="collapsed")

    # IPs that appear in the raw leases file but are superseded by a newer entry for the same MAC
    try:
        all_raw_ips = {line.split()[2] for line in LEASES.read_text().splitlines()
                      if len(line.split()) >= 4}
    except OSError:
        all_raw_ips = set()
    stale_ips = all_raw_ips - {r["ip"] for r in leases}

    candidates = sorted(
        ({r["ip"] for r in leases}
         | {ip for ip in st.session_state.scanned if ip not in stale_ips}
         | ({manual.strip()} if manual.strip() else set()))
        - {FABRIC_IP},
        key=lambda x: [int(p) if p.isdigit() else 0 for p in x.split(".")])

    if not candidates:
        st.warning("No switches yet — wait for a DHCP lease, run a scan, or add one by IP.")
    else:
        ip = st.selectbox("**Switch**", candidates)
        mac_of = {r["ip"]: r["mac"] for r in leases}
        port_of = st.session_state.get("fabric_mac_port", {})
        if mac_of.get(ip) in port_of:
            st.caption(f"Plugged into AS4630 **Eth1/{port_of[mac_of[ip]]}** · MAC {mac_of[ip]}")

        col_nos, col_u, col_p = st.columns([2, 2, 2])
        nos = col_nos.selectbox("NOS", list(NOS_CONFIG.keys()), key=f"nos_{ip}")
        ncfg = NOS_CONFIG[nos]
        sw_user = col_u.text_input("Username", value=ncfg["user"], key=f"sw_user_{nos}")
        sw_pw = col_p.text_input("Password", type="password", key=f"sw_pw_{nos}",
                                  help="Session only — never written to disk.")
        login_key = f"login_{ip}_{nos}"
        if not sw_pw:
            st.info("Enter the switch password above.")
        else:
            lcol, _ = st.columns([1, 3])
            if lcol.button("Login / Test connection", use_container_width=True, key=f"loginbtn_{ip}"):
                try:
                    with st.spinner(f"Connecting to {ip}…"):
                        c_test = connect(ip, sw_user, sw_pw)
                        c_test.close()
                    st.session_state[login_key] = "ok"
                    st.success(f"Connected to {ip} as {sw_user}")
                except Exception as e:
                    st.session_state[login_key] = "fail"
                    st.error(f"Login failed: {e}")
            elif login_key in st.session_state:
                if st.session_state[login_key] == "ok":
                    st.success(f"Connected to {ip} as {sw_user}")
                else:
                    st.error("Login failed — check credentials")

            t_info, t_term, t_inst, t_wipe, t_base = st.tabs(
                ["📋 Details", "💻 Terminal", "⬆️ Reinstall OS", "🧹 Wipe to ONIE", "⚙️ Baseline config"])

            with t_info:
                if st.button("Get details", type="primary"):
                    try:
                        with st.spinner(f"Logging in to {ip}…"):
                            if nos == "OcNOS":
                                st.session_state[f"details_{ip}"] = get_ocnos_details(ip, sw_user, sw_pw)
                            else:
                                st.session_state[f"details_{ip}"] = get_details(ip, sw_user, sw_pw)
                    except Exception as e:
                        st.error(f"Could not log in to {ip}: {e if str(e) else type(e).__name__}")

                # Detect PAM expiry from details output if available
                pw_expired = False
                d = ver = eep = None
                if f"details_{ip}" in st.session_state:
                    d, ver, eep = st.session_state[f"details_{ip}"]
                    detect_str = ncfg["pw_detect"]
                    pw_expired = bool(detect_str and detect_str in (ver + eep))
                    if pw_expired:
                        st.warning(f"{nos} first-login: password change required before any commands can run.")

                # Show password change for pw_typical NOS (SONiC, PicOS) always,
                # even when Get details failed — so the user can change the default
                # password that PAM demands before any command can run.
                if ncfg["pw_typical"] or pw_expired:
                    label = "🔑 Change default password (required)" if pw_expired else "🔑 Change default password"
                    with st.expander(label, expanded=pw_expired):
                        ca, cb = st.columns(2)
                        old_pw = ca.text_input("Current password", value=ncfg["old_pw"],
                                               type="password", key=f"old_pw_{ip}")
                        new_pw = cb.text_input("New password", value=ncfg["new_pw"],
                                               type="password", key=f"new_pw_{ip}")
                        if st.button("Change password", type="primary",
                                     use_container_width=True, key=f"chpw_{ip}"):
                            with st.spinner("Connecting via PTY…"):
                                ok, transcript = change_sonic_pw(ip, sw_user, old_pw, new_pw)
                            if ok:
                                st.success("Password changed. Update the password field above to the new one, then click Get details again.")
                                st.session_state.pop(f"details_{ip}", None)
                            else:
                                st.error("Password change failed — check the transcript below.")
                            st.code(transcript, language="text", wrap_lines=True)

                if d is not None and not pw_expired:
                    if nos == "OcNOS":
                        detail_fields = ["nos_version", "node_id", "serial", "part_number",
                                         "platform", "license_type", "license_days", "ip"]
                    else:
                        detail_fields = ["nos_version", "hwsku", "serial", "base_mac",
                                         "platform", "part_number", "uptime", "ip"]
                    cols = st.columns(4)
                    for col, key in zip(cols * 2, detail_fields):
                        col.metric(key.replace("_", " ").title(), d[key] or "—")
                    if st.button("Save to inventory (with order details)"):
                        save_inventory(d)
                        st.success(f"Saved to {INVENTORY_CSV.name}")
                    with st.expander("Raw output"):
                        st.code(ver, language="text", wrap_lines=True)
                        st.code(eep, language="text", wrap_lines=True)

            with t_term:
                with st.form("cmd_form"):
                    cmd = st.text_input("Command", placeholder="show interfaces status")
                    use_sudo = st.checkbox("Run with sudo")
                    go = st.form_submit_button("Run")
                quick = None
                st.caption("Quick commands")
                for col, qc in zip(st.columns(4), ncfg["quick"]):
                    if col.button(qc, use_container_width=True):
                        quick = qc

                # ── My commands ──────────────────────────────────────────────
                my_cmds_key = f"my_cmds_{nos}"
                st.session_state.setdefault(my_cmds_key, [])
                my_cmds = st.session_state[my_cmds_key]
                with st.expander("My commands", expanded=bool(my_cmds)):
                    with st.form(f"add_cmd_form_{nos}", clear_on_submit=True):
                        nc1, nc2 = st.columns([4, 1])
                        new_cmd = nc1.text_input("Add command", placeholder="show ip bgp summary",
                                                 label_visibility="collapsed")
                        if nc2.form_submit_button("Add", use_container_width=True) and new_cmd.strip():
                            if new_cmd.strip() not in my_cmds:
                                my_cmds.append(new_cmd.strip())
                    if my_cmds:
                        btn_cols = st.columns(4)
                        for i, mc in enumerate(list(my_cmds)):
                            col_btn, col_del = btn_cols[i % 4].columns([4, 1])
                            if col_btn.button(mc, key=f"myc_{nos}_{i}", use_container_width=True):
                                quick = mc
                            if col_del.button("✕", key=f"del_{nos}_{i}"):
                                my_cmds.pop(i)
                                st.rerun()

                to_run = quick or (cmd if go else None)
                hist = st.session_state.setdefault(f"hist_{ip}", [])
                if to_run:
                    try:
                        if nos == "OcNOS":
                            out = _run_ocnos_shell(ip, sw_user, sw_pw, to_run)[0]
                            rc = 0
                        else:
                            rc, out = run_cmd(ip, sw_user, sw_pw, to_run, sudo=use_sudo and not quick)
                        hist.append((to_run, rc, out))
                    except Exception as e:
                        st.error(f"SSH failed: {e}")
                for c_, rc, out in reversed(hist[-10:]):
                    st.markdown(f"`$ {c_}`  {'✅' if rc == 0 else f'❌ rc={rc}'}")
                    st.code(out or "(no output)", language="text", wrap_lines=True)

                st.divider()
                if not shutil.which("ttyd"):
                    st.info("For a live interactive terminal here: `sudo apt install ttyd`")
                else:
                    s = ttyd_state()
                    running = s["proc"] is not None and s["proc"].poll() is None
                    b1, b2 = st.columns(2)
                    if b1.button(f"Open live terminal to {ip}", use_container_width=True):
                        start_ttyd(ip, sw_user)
                        running = True
                    if b2.button("Close terminal", use_container_width=True, disabled=not running):
                        stop_ttyd()
                        running = False
                    if running:
                        st.caption(f"Connected as {ttyd_state()['target']} — type the switch password when asked.")
                        show_url(f"http://localhost:{TTYD_PORT}", 520)

            with t_inst:
                st.caption("Installs a new image from the running SONiC with sonic-installer — no console, no ONIE.")
                images = list_images()
                if not images:
                    st.warning(f"No images in {ZTP_DIR}")
                else:
                    img = st.selectbox("Image", images, format_func=fmt_image, key="inst_img")
                    iurl = f"http://{ZTP_IP}/ztp/{img.name}"
                    st.code(f"sudo sonic-installer install -y {iurl}", language="bash")
                    reboot_after = st.checkbox("Reboot when the install finishes", value=True)
                    if st.button("Show installed images"):
                        try:
                            st.code(run_cmd(ip, sw_user, sw_pw, "sonic-installer list", sudo=True)[1], language="text")
                        except Exception as e:
                            st.error(f"SSH failed: {e}")
                    if st.button("Install image", type="primary", disabled=not ip_confirm("confirm_install", ip)):
                        box = st.empty()
                        try:
                            with st.status("Installing — the download takes a few minutes…", expanded=True) as s:
                                rc, _ = stream_cmd(ip, sw_user, sw_pw, f"sonic-installer install -y {shlex.quote(iurl)}",
                                                   box, sudo=True)
                                if rc == 0 and reboot_after:
                                    run_cmd(ip, sw_user, sw_pw, REBOOT_CMD, sudo=True)
                                    s.update(label="Installed — switch is rebooting", state="complete")
                                elif rc == 0:
                                    s.update(label="Installed — reboot to activate", state="complete")
                                else:
                                    s.update(label=f"Install failed (rc={rc})", state="error")
                        except Exception as e:
                            st.error(f"SSH failed: {e}")

            with t_wipe:
                st.caption("Removes the NOS and reboots into ONIE; the ZTP tab's selected image then reinstalls it.")
                st.warning("Destructive: the switch's OS and config are erased.")

                w_single, w_batch = st.tabs(["Single switch", "Batch wipe"])

                with w_single:
                    if st.button("Check prerequisites (safe)"):
                        try:
                            st.code(run_cmd(ip, sw_user, sw_pw, WIPE_CHECK, sudo=True)[1], language="text", wrap_lines=True)
                            st.caption("You want to see the onie-boot-mode file and a GRUB entry named ONIE.")
                        except Exception as e:
                            st.error(f"SSH failed: {e}")
                    if st.button("Wipe and reboot into ONIE", type="primary", disabled=not ip_confirm("confirm_wipe", ip)):
                        box = st.empty()
                        try:
                            rc, _ = stream_cmd(ip, sw_user, sw_pw, WIPE_CMD, box, sudo=True, timeout=120)
                            (st.success if rc == 0 else st.error)(
                                "Rebooting into ONIE — watch the dnsmasq log in the ZTP tab." if rc == 0
                                else f"Wipe failed (rc={rc}) — nothing was rebooted.")
                        except Exception as e:
                            st.error(f"SSH failed: {e}")

                with w_batch:
                    st.caption("Select multiple switches and wipe them one after another.")
                    batch_ips = st.multiselect("Switches to wipe", candidates, key="batch_wipe_ips")
                    confirm_batch = st.text_input(
                        "Type **WIPE ALL** to confirm", key="batch_wipe_confirm",
                        placeholder="WIPE ALL")
                    ready = bool(batch_ips) and confirm_batch.strip() == "WIPE ALL"
                    if st.button("Wipe all selected", type="primary", disabled=not ready):
                        results = {}
                        progress = st.progress(0, text="Starting…")
                        for idx, target in enumerate(batch_ips):
                            progress.progress((idx) / len(batch_ips),
                                              text=f"Wiping {target} ({idx + 1}/{len(batch_ips)})…")
                            try:
                                rc, _ = run_cmd(target, sw_user, sw_pw, WIPE_CMD, sudo=True, timeout=30)
                                results[target] = "✅ Rebooting into ONIE" if rc == 0 else f"❌ rc={rc}"
                            except Exception as e:
                                results[target] = f"❌ SSH failed: {e}"
                        progress.progress(1.0, text="Done.")
                        for target, status in results.items():
                            st.markdown(f"`{target}` — {status}")

            with t_base:
                base_cmd = BASELINE_CMD.format(ip=ip)
                st.caption("Keeps the OS and applies 07_baseline (hostname, NTP, syslog).")
                st.code(base_cmd, language="bash")
                if st.button("Run baseline", type="primary"):
                    box = st.empty()
                    with st.status("Running playbook…", expanded=True) as s:
                        rc = stream_local(base_cmd, box)
                        s.update(label="Baseline applied" if rc == 0 else f"Playbook failed (rc={rc})",
                                 state="complete" if rc == 0 else "error")

# ══ Tab 3 · Connected switches (fabric port map) ═══════════════════════════════
with tab_fab:
    st.session_state.pop("fab_pw_expired", None)
    if not fab_pw:
        st.info("Enter the AS4630 password in the sidebar (Fabric switch).")
    else:
        def do_scan():
            try:
                res = scan_fabric(fab_ip, fab_user, fab_pw)
            except Exception as e:
                st.error(f"Could not scan AS4630 ({fab_ip}): {e if str(e) else type(e).__name__}")
                return
            st.session_state["fab"] = res
            st.session_state["fabric_mac_port"] = {m: no for no, ms in res["macs"].items() for m in ms}
            found = {r["Lease IP"] for r in res["table"] if r["Lease IP"] and r["Lease IP"] != FABRIC_IP}
            st.session_state["scanned"] = sorted(set(st.session_state.get("scanned", [])) | found)

        def fabric_view():
            res = st.session_state.get("fab")
            if not res:
                st.caption("Press **Scan connected switches** to read the AS4630.")
                return
            t = res["table"]
            booted = sum(r["Stage"].startswith("5") for r in t)
            leased = sum(bool(r["Lease IP"]) for r in t)
            m = st.columns(4)
            m[0].metric("Ports in use", len({r["Port"] for r in t}))
            m[1].metric("With DHCP lease", leased)
            m[2].metric("NOS booted", booted)
            m[3].metric("Last scan", res["time"])
            if not res["state"]:
                st.warning("Couldn't read port states — check the raw output below.")
            _stages = {int(r["Port"].replace("Eth1/", "")): r["Stage"]
                       for r in t if r.get("Port", "").startswith("Eth1/")}
            _panel_html = panel_html(res["state"], res["macs"], res["leases"], res["lldp"],
                                     f"Accton AS4630-54 · {fab_ip}", stages=_stages)
            _clicked_port = _port_panel_cmp(html=_panel_html, key="port_panel_click", default=None)
            if _clicked_port is not None:
                _port_str = f"Eth1/{_clicked_port}"
                _match = next((r for r in t if r.get("Port") == _port_str and r.get("Lease IP")), None)
                if _match:
                    st.session_state["fab_sel_ip"] = _match["Lease IP"]
            st.subheader("Connected switches")
            all_leased = [r for r in t if r.get("Lease IP")]
            if not all_leased:
                if t:
                    st.info("Switches visible on fabric but none have a DHCP lease yet — still connecting?")
                else:
                    st.info(f"Nothing connected apart from the {PROVISION_HOST} uplink.")
            else:
                live_cnt = sum(r["Stage"][:1] in ("4", "5") for r in all_leased)
                inst_cnt = len(all_leased) - live_cnt
                st.caption(f"{live_cnt} SSH-reachable · {inst_cnt} installing — click a row to open terminal or view install log.")
                _fab_df = [{"Port": r["Port"], "Lease IP": r["Lease IP"], "Stage": r["Stage"],
                            "MAC": r["MAC"], "LLDP hostname": r["LLDP hostname"]}
                           for r in all_leased]
                _fab_sel = st.dataframe(_fab_df, hide_index=True, use_container_width=True,
                                        selection_mode="single-row", on_select="rerun", key="conn_sel")
                if _fab_sel.selection.rows:
                    st.session_state["fab_sel_ip"] = all_leased[_fab_sel.selection.rows[0]]["Lease IP"]
                _sel_ip = st.session_state.get("fab_sel_ip")
                _row = next((r for r in all_leased if r.get("Lease IP") == _sel_ip), None) if _sel_ip else None
                if _row:
                    _ip, _stage, _port = _row["Lease IP"], _row["Stage"], _row["Port"]
                    st.markdown(f"---\n#### {_port} · {_ip}")
                    if _stage[:1] in ("4", "5"):
                        if not shutil.which("ttyd"):
                            st.info("Install ttyd for a live terminal: `sudo apt install ttyd`")
                        else:
                            _ts = ttyd_state()
                            _running = (_ts["proc"] and _ts["proc"].poll() is None
                                        and _ts["target"] and _ip in _ts["target"])
                            _nos_key = f"conn_nos_{_ip}"
                            _nos_choice = st.selectbox(
                                "NOS", list(NOS_CONFIG.keys()), key=_nos_key,
                                index=list(NOS_CONFIG.keys()).index("OcNOS"),
                                label_visibility="collapsed",
                                help="Select the NOS running on this switch",
                            )
                            _tb1, _tb2 = st.columns(2)
                            if _tb1.button(f"Open terminal → {_ip}", use_container_width=True, key="conn_term_open"):
                                start_ttyd(_ip, NOS_CONFIG[_nos_choice]["user"])
                                st.rerun()
                            if _tb2.button("Close terminal", use_container_width=True,
                                           disabled=not _running, key="conn_term_close"):
                                stop_ttyd()
                                st.rerun()
                            if _running:
                                st.caption(f"Terminal ready — connects as {_ts['target']}. Type the switch password when prompted.")
                                st.link_button(
                                    f"Open terminal tab → {_ip}",
                                    f"http://localhost:{TTYD_PORT}/",
                                    type="primary",
                                    use_container_width=True,
                                )
                    elif _stage[:1] == "3":
                        st.info(f"**{_ip}** is in ONIE — installation in progress.")
                        if shutil.which("ttyd"):
                            _ts3 = ttyd_state()
                            _run3 = (_ts3["proc"] and _ts3["proc"].poll() is None
                                     and _ts3["target"] and _ip in _ts3["target"])
                            _o3a, _o3b = st.columns(2)
                            if _o3a.button(f"Open ONIE terminal → {_ip}", use_container_width=True, key="onie_term_open"):
                                start_ttyd(_ip, "root")
                                st.rerun()
                            if _o3b.button("Close terminal", use_container_width=True,
                                           disabled=not _run3, key="onie_term_close"):
                                stop_ttyd()
                                st.rerun()
                            if _run3:
                                st.caption("ONIE terminal — press Enter when prompted for password (root has no password).")
                                st.link_button(
                                    f"Open terminal tab → {_ip}",
                                    f"http://localhost:{TTYD_PORT}/",
                                    type="primary",
                                    use_container_width=True,
                                )
                        try:
                            _ap = subprocess.run(
                                ["sudo", "-n", "grep", _ip, "/var/log/apache2/access.log"],
                                capture_output=True, text=True, timeout=5).stdout.strip()
                            _dm_raw = subprocess.run(
                                ["sudo", "-n", "journalctl", "-u", "dnsmasq", "--since", "2 hours ago", "--no-pager"],
                                capture_output=True, text=True, timeout=10).stdout
                            _dm = "\n".join(l for l in _dm_raw.splitlines() if _ip in l)
                        except Exception as _le:
                            st.error(f"Could not read logs: {_le}")
                            _ap = _dm = ""
                        if _ap:
                            _errors = [l for l in _ap.splitlines() if '" 4' in l or '" 5' in l]
                            if _errors:
                                st.error("Errors detected:\n" + "\n".join(_errors[-5:]))
                            st.markdown("**Apache log — image downloads**")
                            st.code("\n".join(_ap.splitlines()[-30:]), language="text")
                        if _dm:
                            st.markdown("**dnsmasq log — DHCP**")
                            st.code("\n".join(_dm.splitlines()[-20:]), language="text")
                        if not _ap and not _dm:
                            st.warning("No log entries for this IP yet — waiting for ONIE to start downloading.")
                    else:
                        st.info(f"Stage **{_stage}** — switch is not yet reachable.")
            with st.expander("Raw output from the AS4630"):
                for k, v in res["raw"].items():
                    st.markdown(f"**{k}**")
                    st.code(v or "(empty)", language="text", wrap_lines=True)

        if fab_auto:
            def auto_view():
                if st.button("🔍 Scan connected switches", type="primary"):
                    with st.spinner(f"Reading {fab_ip} — ports, MAC table, LLDP, leases, SSH…"):
                        do_scan()
                else:
                    do_scan()
                fabric_view()
            st.fragment(run_every=15)(auto_view)()
        else:
            if st.button("🔍 Scan connected switches", type="primary"):
                with st.spinner(f"Reading {fab_ip} — ports, MAC table, LLDP, leases, SSH…"):
                    do_scan()
            fabric_view()

# ══ Tab 4 · Summary ════════════════════════════════════════════════════════════
with tab_sum:
    st.subheader("Order summary")

    order = {k: st.session_state.get(f"ord_{k}", "") for k in ORDER_FIELDS}
    with st.container(border=True):
        c1, c2, c3 = st.columns(3)
        c1.markdown(f"**Customer**  \n{order.get('customer', '') or '—'}")
        c2.markdown(f"**Customer PO**  \n{order.get('customer_po', '') or '—'}")
        c3.markdown(f"**SO**  \n{order.get('so', '') or '—'}")
        c1.markdown(f"**Part Number**  \n{order.get('order_part_number', '') or '—'}")
        c2.markdown(f"**License A/C**  \n{order.get('license_ac', '') or '—'}")
        c3.markdown(f"**Qty**  \n{order.get('qty', '') or '—'}")
        st.markdown(f"**License Details**  \n{order.get('license_order_details', '') or '—'}")
        d1, d2 = st.columns(2)
        d1.markdown(f"**Provision Date**  \n{order.get('provision_date', '') or '—'}")
        d2.markdown(f"**Activate Code**  \n{order.get('activate_code', '') or '—'}")

    st.divider()
    st.subheader("Live connected switches")
    _fab_res = st.session_state.get("fab")
    _sum_live_cols = st.columns([2, 1])
    if _sum_live_cols[1].button("🔍 Scan fabric", use_container_width=True, key="sum_scan_fab"):
        with st.spinner(f"Scanning {fab_ip}…"):
            try:
                _fab_scan = scan_fabric(fab_ip, fab_user, fab_pw)
                st.session_state["fab"] = _fab_scan
                st.session_state["fabric_mac_port"] = {m: no for no, ms in _fab_scan["macs"].items() for m in ms}
                _fab_res = _fab_scan
            except Exception as _e:
                st.error(f"Could not scan AS4630: {_e}")
    if not fab_pw:
        _sum_live_cols[0].info("Enter the AS4630 password in the sidebar to scan.")
    elif not _fab_res:
        _sum_live_cols[0].info("Click **Scan fabric** to see live connected switches.")
    else:
        _sum_live = [r for r in _fab_res["table"]
                     if r["Stage"].startswith("4") or r["Stage"].startswith("5")]
        if _sum_live:
            _sum_live_cols[0].caption(f"**{len(_sum_live)} live switch(es)** — last scan {_fab_res['time']}")
            st.dataframe(
                [{"Port": r["Port"], "Lease IP": r["Lease IP"], "Stage": r["Stage"],
                  "LLDP hostname": r["LLDP hostname"]} for r in _sum_live],
                hide_index=True, use_container_width=True
            )
        else:
            _sum_live_cols[0].info(f"No SSH-reachable switches found — last scan {_fab_res['time']}")

    st.divider()
    st.subheader("Device Node ID & Serial")

    fc1, fc2 = st.columns([3, 1])
    if fc1.button("Fetch Node ID & Serial", type="primary", use_container_width=True, key="fetch_sum"):
        all_leases = [r for r in read_leases() if r["ip"] not in (ZTP_IP, FABRIC_IP)]
        with st.spinner(f"Probing {len(all_leases)} lease(s) for live switches…"):
            with ThreadPoolExecutor(32) as _ex_probe:
                _live_flags = list(_ex_probe.map(lambda r: ssh_port_open(r["ip"]), all_leases))
        leases = [r for r, up in zip(all_leases, _live_flags) if up]
        if not leases:
            st.warning("No live switches found — make sure switches are on and SSH is up.")
        else:
            ocnos_us = NOS_CONFIG["OcNOS"]["user"]
            ocnos_ps = NOS_CONFIG["OcNOS"]["old_pw"]

            def _fetch_device_info(lease):
                ip, mac_mgmt = lease["ip"], lease["mac"]
                try:
                    out = _run_ocnos_shell(ip, ocnos_us, ocnos_ps, "show system-information all")[0]
                    serial_m = re.search(r"Serial Number\s*:\s*(\S+)", out, re.IGNORECASE)
                    mac_m = re.search(r"Base MAC[^:]*:\s*([0-9a-fA-F:]{17})", out, re.IGNORECASE)
                    serial = serial_m.group(1) if serial_m else "—"
                    mac = mac_m.group(1) if mac_m else mac_mgmt
                    return {"ip": ip, "mac": mac, "serial": serial, "ok": True}
                except Exception as e:
                    return {"ip": ip, "mac": mac_mgmt, "serial": "—", "ok": False, "error": str(e)}

            with st.spinner(f"Fetching from {len(leases)} live switch(es)…"):
                with ThreadPoolExecutor(8) as ex:
                    rows = list(ex.map(_fetch_device_info, leases))
            st.session_state["summary_rows"] = rows
            ok_rows = [r for r in rows if r["ok"]]
            _merge_into_registry(ok_rows)
            failed = [r for r in rows if not r["ok"]]
            if failed:
                st.session_state["summary_failed"] = failed

    if fc2.button("Clear list", use_container_width=True, key="clear_registry"):
        _save_device_registry([])
        st.session_state.pop("summary_rows", None)
        st.session_state.pop("summary_failed", None)
        st.rerun()

    _dstart = st.number_input("Device # starts at", min_value=1, step=1, key="device_start_num")
    registry = _load_device_registry()
    if registry:
        table_data = [
            {"#": i, "Node ID": e["node_id"], "Serial Number": e["serial"]}
            for i, e in enumerate(registry, _dstart)
        ]
        st.dataframe(table_data, hide_index=True, use_container_width=True)
        if st.session_state.get("summary_failed"):
            with st.expander(f"{len(st.session_state['summary_failed'])} switch(es) failed to fetch", expanded=False):
                for r in st.session_state["summary_failed"]:
                    st.caption(f"{r['ip']}: {r.get('error', 'unknown error')}")

    if registry:
        dl_lines = [f"{'Node ID':<20}{'Serial Number'}"]
        for e in registry:
            dl_lines.append(f"{e['node_id']:<20}{e['serial']}")

        _po2 = re.sub(r'[^\w\-]', '', st.session_state.get("ord_customer_po", "").replace(" ", "_")) or "noPO"
        st.download_button(
            label="Download summary",
            data="\n".join(dl_lines),
            file_name=f"PO#{_po2}.txt",
            mime="text/plain",
            use_container_width=True,
            key="dl_sum",
        )
