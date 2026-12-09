"""AutoProvision V4 — cloud dashboard (runs on Contabo VPS)."""
from __future__ import annotations

import csv
import io
import json
import re
import socket
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import paramiko
import streamlit as st

st.set_page_config(
    page_title="AutoProvision V4",
    page_icon="🔌",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── CSS ────────────────────────────────────────────────────────────────────────
GLOBAL_CSS = """
<style>
#MainMenu,footer,header,.stDeployButton{visibility:hidden;display:none}

/* ── Sidebar ── */
[data-testid="stSidebar"]{background:#111827!important;border-right:1px solid #1f2937!important}
[data-testid="stSidebar"] .stMarkdown p,[data-testid="stSidebar"] .stMarkdown span{color:#6b7280!important}
[data-testid="stSidebar"] .stDivider{border-color:#1f2937!important}
[data-testid="stSidebar"] .stButton{margin:1px 4px!important}
[data-testid="stSidebar"] [data-testid="baseButton-secondary"]{
  background:transparent!important;border:none!important;color:#9ca3af!important;
  padding:7px 12px!important;border-radius:6px!important;font-size:14px!important;
  font-weight:400!important;width:100%!important}
[data-testid="stSidebar"] [data-testid="baseButton-secondary"]:hover{
  background:rgba(255,255,255,0.07)!important;color:#d1d5db!important;border:none!important}
[data-testid="stSidebar"] [data-testid="baseButton-primary"]{
  background:rgba(59,130,246,0.15)!important;border:none!important;color:#93c5fd!important;
  padding:7px 12px!important;border-radius:6px!important;font-size:14px!important;
  font-weight:500!important;width:100%!important}
[data-testid="stSidebar"] [data-testid="baseButton-primary"]:hover{
  background:rgba(59,130,246,0.22)!important;border:none!important}
[data-testid="stSidebar"] [data-testid="baseButton-secondary"] p,
[data-testid="stSidebar"] [data-testid="baseButton-primary"] p{
  text-align:left!important;font-size:14px!important}

/* ── Badges ── */
.badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:999px;
  font-size:11px;font-weight:600;line-height:1.4;white-space:nowrap}
.bg{background:#dcfce7;color:#15803d}
.bb{background:#dbeafe;color:#1d4ed8}
.bo{background:#ffedd5;color:#c2410c}
.by{background:#fef9c3;color:#a16207}
.bgr{background:#f3f4f6;color:#374151}
.bi{background:#e0e7ff;color:#3730a3}
.br{background:#fee2e2;color:#b91c1c}

/* ── Stat cards ── */
.sc{background:white;border:1px solid #e5e7eb;border-radius:10px;padding:20px 24px}
.sc .lbl{font-size:11px;color:#6b7280;margin-bottom:6px;font-weight:600;text-transform:uppercase;letter-spacing:.06em}
.sc .val{font-size:2rem;font-weight:700;color:#111827;line-height:1}
.sc .sub{font-size:12px;color:#6b7280;margin-top:6px}
.sc .val-name{font-size:1.4rem;font-weight:800;color:#111827;line-height:1.2}
.sc .val-sub{font-size:11px;color:#6b7280;margin-top:4px}

/* ── Tables ── */
.apt{width:100%;border-collapse:collapse;font-size:14px}
.apt th{text-align:left;padding:8px 16px;font-size:12px;color:#6b7280;font-weight:500;
  border-bottom:1px solid #e5e7eb;background:#f9fafb}
.apt td{padding:10px 16px;border-bottom:1px solid #f3f4f6;color:#374151;vertical-align:middle}
.apt tr:last-child td{border-bottom:none}
.apt tr:hover td{background:#f9fafb}
.apt a{color:#2563eb;text-decoration:none;font-weight:500}
.apt .mono{font-family:monospace;font-size:12px}

/* Status dots */
.dg{display:inline-block;width:8px;height:8px;border-radius:50%;background:#22c55e;margin-right:5px}
.dy{display:inline-block;width:8px;height:8px;border-radius:50%;background:#eab308;margin-right:5px}
.dr{display:inline-block;width:8px;height:8px;border-radius:50%;background:#ef4444;margin-right:5px}
.db{display:inline-block;width:8px;height:8px;border-radius:50%;background:#3b82f6;margin-right:5px}
.dgr{display:inline-block;width:8px;height:8px;border-radius:50%;background:#9ca3af;margin-right:5px}

/* ── Terminal ── */
.term{background:#111827;color:#d1d5db;font-family:'JetBrains Mono','Courier New',monospace;
  font-size:12px;padding:16px;border-radius:8px;overflow-x:auto;white-space:pre;
  line-height:1.5;max-height:360px;overflow-y:auto}

/* ── Port panel ── */
.pp-wrap{background:#1f2937;border-radius:8px;padding:16px}
.pp-row{display:grid;grid-template-columns:repeat(24,1fr);gap:4px;margin-bottom:4px}
.pb{aspect-ratio:1;border-radius:4px;display:flex;align-items:center;justify-content:center;
  font-size:9px;font-weight:600;min-width:24px;min-height:24px}
.pu{background:#2563eb;color:white}
.pd{background:#374151;color:#6b7280}

/* ── Sidebar header ── */
.sb-logo{display:flex;align-items:center;gap:10px;padding:20px 16px 14px;border-bottom:1px solid #1f2937;margin-bottom:4px}
.sb-icon{width:34px;height:34px;background:#2563eb;border-radius:8px;display:flex;align-items:center;justify-content:center;font-size:17px;color:white;flex-shrink:0}
.sb-title{font-size:14px;font-weight:700;color:#f9fafb}
.sb-v4{background:#2563eb;color:white;font-size:9px;font-weight:700;padding:1px 5px;border-radius:3px;margin-left:4px}
.sb-sub{font-size:11px;color:#6b7280}
.sb-sec{font-size:10px;font-weight:600;letter-spacing:.1em;color:#4b5563;text-transform:uppercase;padding:10px 16px 2px;display:block}
.sb-bot{padding:10px 16px;border-top:1px solid #1f2937;margin-top:4px;font-size:12px;color:#9ca3af}
.sb-bot strong{color:#f9fafb;font-size:13px}

/* ── Step flow ── */
.flow{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;padding:20px;background:#f9fafb;border-radius:10px;margin-top:16px}
.step .sl{font-size:10px;font-weight:700;color:#2563eb;text-transform:uppercase;letter-spacing:.05em;margin-bottom:3px}
.step .st{font-size:13px;font-weight:600;color:#111827;margin-bottom:3px}
.step .sd{font-size:12px;color:#6b7280;line-height:1.4}

/* ── Progress bar ── */
.ob{display:flex;align-items:center;gap:8px}
.ob-bg{flex:1;height:5px;background:#e5e7eb;border-radius:3px;overflow:hidden}
.ob-fill{height:100%;background:#2563eb;border-radius:3px}
.ob-lbl{font-size:12px;color:#6b7280;white-space:nowrap;min-width:40px}

/* ── Code block ── */
.wg-cfg{background:#1f2937;color:#e5e7eb;font-family:monospace;font-size:12px;
  padding:16px;border-radius:8px;white-space:pre;overflow-x:auto;line-height:1.6}
.wg-hint{background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;padding:12px 14px;
  font-size:12px;color:#1e40af;line-height:1.5}

/* ── Page header ── */
.bc{font-size:12px;color:#6b7280;margin-bottom:2px}
.pt{font-size:1.8rem;font-weight:700;color:#111827;margin:0 0 20px}

/* ── Image card ── */
.img-card{border:2px solid transparent;border-radius:10px;padding:14px 16px;cursor:pointer;
  display:flex;align-items:center;gap:14px;margin-bottom:8px;background:white;
  border-color:#e5e7eb;transition:border-color .15s}
.img-card.live{border-color:#2563eb;background:#f0f9ff}
.img-badge{width:36px;height:36px;border-radius:8px;display:flex;align-items:center;
  justify-content:center;font-size:11px;font-weight:700;flex-shrink:0}
.img-sn{background:#dbeafe;color:#1d4ed8}
.img-oc{background:#ffedd5;color:#c2410c}
.img-name{font-size:14px;font-weight:600;color:#111827}
.img-file{font-size:12px;color:#6b7280;font-family:monospace}
.img-hw{font-size:12px;color:#9ca3af}

/* ── Section box ── */
.sbox{background:white;border:1px solid #e5e7eb;border-radius:10px;padding:20px;margin-bottom:16px}
.sbox h4{margin:0 0 4px;font-size:15px;font-weight:600;color:#111827}
.sbox .sub{font-size:12px;color:#6b7280;margin-bottom:16px}
</style>
"""

LOGIN_CSS = """
<style>
[data-testid="stSidebar"]{display:none!important}
[data-testid="collapsedControl"]{display:none!important}
.stApp{background:#0f172a}
.main .block-container{max-width:460px;margin:40px auto;padding:0!important}
</style>
"""


# ── Constants ──────────────────────────────────────────────────────────────────
PROJECT             = Path(__file__).parent
DB_PATH             = PROJECT / "autoprovision.db"
ZTP_DIR             = Path("/var/www/html/ztp")
DNSMASQ_CONF        = Path("/etc/dnsmasq.d/ztp.conf")
LEASES_FILE         = Path("/var/lib/misc/dnsmasq.leases")
ZTP_BASE_URL        = "http://192.168.50.254/ztp"
PROVISIONING_SUBNET = "192.168.50.0/24"
VPS_PUBLIC_IP       = "77.216.175.89"
VPS_WG_PORT         = "51820"
ADMIN_USER          = "admin"
ADMIN_PASS          = "admin"

FABRIC_PAGES = ["Overview", "Register switch", "Fabric switch"]
PROV_PAGES   = ["ZTP images", "Leases", "Orders", "Summary"]
ALL_PAGES    = FABRIC_PAGES + PROV_PAGES

PAGE_ICONS = {
    "Overview":        "⬜  Overview",
    "Register switch": "＋  Register switch",
    "Fabric switch":   "⬛  Fabric switch",
    "ZTP images":      "⬇  ZTP images",
    "Leases":          "≡  Leases",
    "Orders":          "☰  Orders",
    "Summary":         "↗  Summary",
}

SW_MODELS = ["AS4630-54PE", "AS4630-56PE", "AS9510-28DC", "S9502-12SM-8HON", "Other"]


# ── Database ───────────────────────────────────────────────────────────────────
def get_db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    con = get_db()
    con.executescript("""
        CREATE TABLE IF NOT EXISTS fabric_switches (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            name     TEXT NOT NULL,
            wg_ip    TEXT NOT NULL UNIQUE,
            ssh_user TEXT NOT NULL DEFAULT 'admin',
            ssh_pass TEXT NOT NULL DEFAULT '',
            location TEXT DEFAULT '',
            added_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS device_registry (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            fabric_id INTEGER REFERENCES fabric_switches(id),
            node_id   TEXT NOT NULL,
            serial    TEXT NOT NULL DEFAULT '',
            added_at  TEXT DEFAULT (datetime('now')),
            UNIQUE(fabric_id, node_id)
        );
        CREATE TABLE IF NOT EXISTS orders (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            fabric_id      INTEGER REFERENCES fabric_switches(id),
            customer       TEXT DEFAULT '',
            customer_po    TEXT DEFAULT '',
            so             TEXT DEFAULT '',
            part_number    TEXT DEFAULT '',
            license_ac     TEXT DEFAULT '',
            qty            INTEGER DEFAULT 0,
            nos_type       TEXT DEFAULT 'sonic',
            switch_user    TEXT DEFAULT 'admin',
            switch_pass    TEXT DEFAULT 'YourPaSsWoRd',
            hardware       TEXT DEFAULT 'S6301-56ST',
            provision_date TEXT DEFAULT '',
            activate_code  TEXT DEFAULT '',
            notes          TEXT DEFAULT '',
            created_at     TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS ledger (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id       INTEGER REFERENCES orders(id),
            node_id        TEXT NOT NULL,
            serial         TEXT DEFAULT '',
            ip             TEXT DEFAULT '',
            status         TEXT DEFAULT 'pending',
            errors         TEXT DEFAULT '',
            outputs        TEXT DEFAULT '{}',
            nos_version    TEXT DEFAULT '',
            part_number    TEXT DEFAULT '',
            uptime_seconds INTEGER,
            verified_at    TEXT,
            run_start      TEXT,
            UNIQUE(order_id, node_id)
        );
    """)
    for stmt in [
        "ALTER TABLE orders ADD COLUMN nos_type TEXT DEFAULT 'sonic'",
        "ALTER TABLE orders ADD COLUMN switch_user TEXT DEFAULT 'admin'",
        "ALTER TABLE orders ADD COLUMN switch_pass TEXT DEFAULT 'YourPaSsWoRd'",
        "ALTER TABLE orders ADD COLUMN hardware TEXT DEFAULT 'S6301-56ST'",
        "ALTER TABLE fabric_switches ADD COLUMN model TEXT DEFAULT 'AS4630-54PE'",
        "ALTER TABLE fabric_switches ADD COLUMN site TEXT DEFAULT ''",
        "ALTER TABLE fabric_switches ADD COLUMN provisioning_subnet TEXT DEFAULT '192.168.50.0/24'",
        "ALTER TABLE fabric_switches ADD COLUMN relay_addr TEXT DEFAULT '192.168.50.254'",
        "ALTER TABLE fabric_switches ADD COLUMN mgmt_ip TEXT DEFAULT ''",
        "ALTER TABLE ledger ADD COLUMN nos_version TEXT DEFAULT ''",
        "ALTER TABLE ledger ADD COLUMN part_number TEXT DEFAULT ''",
    ]:
        try:
            con.execute(stmt)
        except sqlite3.OperationalError:
            pass
    con.commit()
    con.close()


init_db()


# ── SSH / network helpers ──────────────────────────────────────────────────────
def ssh_port_open(ip: str, port: int = 22, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_cmd(client: paramiko.SSHClient, cmd: str, timeout: int = 30) -> str:
    chan = client.get_transport().open_session()
    chan.settimeout(timeout)
    chan.exec_command(cmd)
    chan.shutdown_write()
    buf = b""
    while True:
        if chan.recv_ready():
            buf += chan.recv(4096)
        elif chan.exit_status_ready():
            while chan.recv_ready():
                buf += chan.recv(4096)
            break
        else:
            time.sleep(0.05)
    chan.close()
    return buf.decode(errors="replace")


def ssh_exec(ip: str, user: str, password: str, command: str, timeout: int = 30) -> str:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(ip, username=user, password=password, timeout=timeout,
                   allow_agent=False, look_for_keys=False)
    try:
        return _run_cmd(client, command, timeout)
    finally:
        client.close()


def norm_id(s: str) -> str:
    return re.sub(r"[^0-9A-F]", "", str(s or "").upper())


def fmt_mac(node_id: str) -> str:
    h = node_id.upper().replace(":", "").replace("-", "")
    if len(h) == 12:
        return ":".join(h[i:i+2] for i in range(0, 12, 2))
    return node_id


# ── Verify helpers ─────────────────────────────────────────────────────────────
def _sonic_outputs(ip: str, user: str, password: str, timeout: int = 60) -> dict:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(ip, username=user, password=password, timeout=timeout,
                   allow_agent=False, look_for_keys=False)
    try:
        syseeprom = _run_cmd(client, "show platform syseeprom", timeout)
        version   = _run_cmd(client, "show version", timeout)
    finally:
        client.close()
    return {"syseeprom": syseeprom, "version": version}


def _ocnos_outputs(ip: str, user: str, password: str, timeout: int = 30) -> dict:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(ip, username=user, password=password, timeout=timeout,
                   allow_agent=False, look_for_keys=False)
    try:
        _, o1, _ = client.exec_command("show license", timeout=timeout)
        license_out = o1.read().decode(errors="replace")
        _, o2, _ = client.exec_command("show system-information all", timeout=timeout)
        sysinfo = o2.read().decode(errors="replace")
    finally:
        client.close()
    return {"license": license_out, "system_info": sysinfo}


def _parse_sonic(outputs: dict) -> tuple:
    node_id = serial = part_number = nos_version = ""
    uptime = 0
    for line in outputs.get("syseeprom", "").splitlines():
        if re.search(r"base.?mac", line, re.I):
            m = re.search(r"([0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}", line)
            if m:
                node_id = norm_id(m.group(0))
        if re.search(r"serial.?number", line, re.I):
            serial = line.split()[-1].strip()
        if re.search(r"part.?number", line, re.I):
            part_number = line.split()[-1].strip()
    ver_text = outputs.get("version", "")
    m = re.search(r"(\d+)\s+day.*?(\d+):(\d+):(\d+)", ver_text, re.I)
    if m:
        d, h, mi, s = map(int, m.groups())
        uptime = d * 86400 + h * 3600 + mi * 60 + s
    m2 = re.search(r"SONiC\s+Software\s+Version:\s*SONiC[\.-]([\w\.]+)", ver_text, re.I)
    if m2:
        nos_version = m2.group(1)
    elif re.search(r"4\.\d+\.\d+", ver_text):
        m3 = re.search(r"(4\.\d+\.\d+)", ver_text)
        if m3:
            nos_version = "SONiC " + m3.group(1)
    return node_id, serial, uptime, part_number, nos_version


def _parse_ocnos(outputs: dict) -> tuple:
    node_id = serial = part_number = nos_version = ""
    uptime = 0
    for line in outputs.get("system_info", "").splitlines():
        if re.search(r"node.?id", line, re.I):
            raw = line.replace(":", "").replace("-", "")
            m = re.search(r"[0-9A-Fa-f]{12}", raw)
            if not m:
                m = re.search(r"([0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}", line)
            if m:
                node_id = norm_id(m.group(0))
        if re.search(r"serial", line, re.I):
            parts = line.split(":")
            if len(parts) > 1:
                serial = parts[-1].strip()
        m2 = re.search(r"(\d+)\s+day.*?(\d+):(\d+):(\d+)", line, re.I)
        if m2:
            d, h, mi, s = map(int, m2.groups())
            uptime = d * 86400 + h * 3600 + mi * 60 + s
    m3 = re.search(r"OcNOS[- ]([\d\.]+)", outputs.get("license", ""), re.I)
    if m3:
        nos_version = "OcNOS " + m3.group(1)
    return node_id, serial, uptime, part_number, nos_version


def verify_switch(ip: str, nos_type: str, user: str, password: str) -> dict:
    run_start = datetime.now().isoformat()
    if not ssh_port_open(ip, timeout=5):
        return dict(ip=ip, status="failed", errors="SSH port closed",
                    outputs={}, node_id="", serial="", uptime_seconds=0,
                    nos_version="", part_number="",
                    verified_at=run_start, run_start=run_start)
    try:
        if nos_type == "sonic":
            outputs = _sonic_outputs(ip, user, password)
            node_id, serial, uptime, part_number, nos_version = _parse_sonic(outputs)
        else:
            outputs = _ocnos_outputs(ip, user, password)
            node_id, serial, uptime, part_number, nos_version = _parse_ocnos(outputs)
    except Exception as e:
        return dict(ip=ip, status="failed", errors=str(e),
                    outputs={}, node_id="", serial="", uptime_seconds=0,
                    nos_version="", part_number="",
                    verified_at=datetime.now().isoformat(), run_start=run_start)
    errors = []
    if not node_id:
        errors.append("Node ID not found")
    if not serial:
        errors.append("Serial not found")
    return dict(
        ip=ip,
        status="ok" if not errors else "incomplete",
        errors="; ".join(errors),
        outputs=outputs,
        node_id=node_id,
        serial=serial,
        uptime_seconds=uptime,
        nos_version=nos_version,
        part_number=part_number,
        verified_at=datetime.now().isoformat(),
        run_start=run_start,
    )


def scan_subnet(subnet: str = PROVISIONING_SUBNET) -> list:
    try:
        r = subprocess.run(
            ["nmap", "-p", "22", "--open", "-oG", "-", subnet],
            capture_output=True, text=True, timeout=120,
        )
        return re.findall(r"Host:\s+(\d+\.\d+\.\d+\.\d+)", r.stdout)
    except FileNotFoundError:
        raise RuntimeError("nmap not found — install with: apt install nmap")


def build_csv(entries: list, order: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["#", "Serial number", "Part number", "Base MAC", "NOS version",
                "IP address", "Status", "Verified at",
                "Customer", "PO", "SO"])
    for i, e in enumerate(entries, 1):
        w.writerow([
            i, e["serial"], e.get("part_number", ""), fmt_mac(e["node_id"]),
            e.get("nos_version", ""), e["ip"], e["status"],
            (e["verified_at"] or "")[:19],
            order.get("customer", ""), order.get("customer_po", ""),
            order.get("so", ""),
        ])
    return buf.getvalue()


# ── WireGuard helpers ──────────────────────────────────────────────────────────
@st.cache_data(ttl=60)
def get_wg_show() -> str:
    r = subprocess.run(["wg", "show"], capture_output=True, text=True)
    return r.stdout


@st.cache_data(ttl=60)
def get_vps_pubkey() -> str:
    r = subprocess.run(["wg", "show", "wg0", "public-key"], capture_output=True, text=True)
    return r.stdout.strip() or "BLPALlKaWOW3Qj7J6TGkpW0Eed0RjwVbBq3Pos51KXU="


def parse_wg_peers(wg_text: str) -> list:
    peers = []
    current = None
    for line in wg_text.splitlines():
        line = line.strip()
        if line.startswith("peer:"):
            if current:
                peers.append(current)
            current = {"pubkey": line.split(":", 1)[1].strip(),
                       "endpoint": "—", "allowed_ips": "—",
                       "handshake": "—", "transfer_rx": "—",
                       "transfer_tx": "—"}
        elif current:
            if line.startswith("endpoint:"):
                current["endpoint"] = line.split(":", 1)[1].strip()
            elif line.startswith("allowed ips:"):
                current["allowed_ips"] = line.split(":", 1)[1].strip()
            elif line.startswith("latest handshake:"):
                current["handshake"] = line.split(":", 1)[1].strip()
            elif line.startswith("transfer:"):
                parts = line.split(":", 1)[1].strip()
                m = re.search(r"([\d\.]+ \w+) received,\s*([\d\.]+ \w+) sent", parts)
                if m:
                    current["transfer_rx"] = "↓ " + m.group(1)
                    current["transfer_tx"] = "↑ " + m.group(2)
    if current:
        peers.append(current)
    return peers


def next_wg_ip() -> str:
    con = get_db()
    used = {r[0] for r in con.execute("SELECT wg_ip FROM fabric_switches").fetchall()}
    con.close()
    for i in range(4, 255):
        ip = f"10.10.0.{i}"
        if ip not in used:
            return ip
    return "10.10.0.?"


def next_prov_subnet() -> str:
    con = get_db()
    used = {r[0] for r in con.execute("SELECT provisioning_subnet FROM fabric_switches").fetchall()}
    con.close()
    for i in range(50, 100):
        sub = f"192.168.{i}.0/24"
        if sub not in used:
            return sub
    return "192.168.X.0/24"


# ── Fabric switch SSH helpers ──────────────────────────────────────────────────
def parse_interfaces(output: str) -> dict:
    """Return {port_number: 'up'|'down'} from show interfaces status."""
    ports = {}
    for line in output.splitlines():
        m = re.match(r"\s*Ethernet(\d+)\s+.*?\s+(up|down)\s+", line, re.I)
        if m:
            eth_num = int(m.group(1))
            ports[eth_num + 1] = m.group(2).lower()
    return ports


def parse_mac_table(output: str) -> dict:
    """Return {mac_normalized: port_name} from show mac."""
    result = {}
    for line in output.splitlines():
        m = re.match(r"\s*\d+\s+([0-9a-f:]{17})\s+(\S+)", line, re.I)
        if m:
            result[norm_id(m.group(1))] = m.group(2)
    return result


def parse_lldp(output: str) -> dict:
    """Return {port_name: neighbor_info} from show lldp table."""
    result = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.match(r"Ethernet\d+", parts[0]):
            result[parts[0]] = parts[1]
    return result


def render_port_panel(ports: dict, total: int = 48) -> str:
    top_ports = list(range(1, total + 1, 2))
    bot_ports = list(range(2, total + 1, 2))
    up_count = sum(1 for s in ports.values() if s == "up")

    def pb(p):
        cls = "pu" if ports.get(p) == "up" else "pd"
        return f'<div class="pb {cls}">{p}</div>'

    top_html = "".join(pb(p) for p in top_ports)
    bot_html = "".join(pb(p) for p in bot_ports)
    return f"""
<div class="pp-wrap">
  <div style="font-size:13px;color:#9ca3af;margin-bottom:10px;display:flex;align-items:center;gap:16px">
    <span><strong style="color:#f9fafb">Front panel</strong> &nbsp;·&nbsp; {up_count} of {total} copper ports up · Eth1/1–Eth1/{total}</span>
    <span style="display:flex;align-items:center;gap:8px;margin-left:auto">
      <span class="pb pu" style="width:14px;height:14px;min-width:14px;min-height:14px;font-size:0"></span> Up
      &nbsp;
      <span class="pb pd" style="width:14px;height:14px;min-width:14px;min-height:14px;font-size:0"></span> Down
    </span>
  </div>
  <div class="pp-row">{top_html}</div>
  <div class="pp-row">{bot_html}</div>
</div>
"""


# ── Leases helpers ─────────────────────────────────────────────────────────────
def read_leases() -> list:
    if not LEASES_FILE.exists():
        return []
    rows = []
    for line in LEASES_FILE.read_text().strip().splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        expiry_ts, mac, ip, hostname = parts[0], parts[1], parts[2], parts[3]
        try:
            expiry_dt = datetime.fromtimestamp(int(expiry_ts))
            mins_left = int((expiry_dt - datetime.now()).total_seconds() / 60)
            expires_in = f"{mins_left // 60}h {mins_left % 60}m" if mins_left > 60 else f"{mins_left}m"
            stale = mins_left < 60
        except Exception:
            expires_in = expiry_ts
            stale = False
        hostname = hostname if hostname != "*" else ""
        stage = "stale" if stale else ("onie" if not hostname else "nos")
        if hostname.lower().startswith("sonic"):
            stage = "sonic"
        elif hostname.lower().startswith("ocnos"):
            stage = "ocnos"
        elif not hostname:
            stage = "onie"
        rows.append({
            "ip": ip, "mac": mac.upper(), "hostname": hostname or "—",
            "expires_in": expires_in, "stage": stage,
        })
    return rows


def stage_badge(stage: str) -> str:
    if stage == "sonic":
        return '<span class="badge bb">SONiC</span>'
    if stage == "ocnos":
        return '<span class="badge bo">OcNOS</span>'
    if stage == "onie":
        return '<span class="badge by">ONIE</span>'
    return '<span class="badge bgr">Stale</span>'


def ssh_badge(open_: bool, stage: str) -> str:
    if stage == "onie":
        return '<span class="db"></span>Installing'
    if open_:
        return '<span class="dg"></span>Reachable'
    if stage == "stale":
        return '<span class="dgr"></span>No answer'
    return '<span class="dgr"></span>No answer'


# ── ZTP helpers ────────────────────────────────────────────────────────────────
def current_ztp_image() -> str:
    if not DNSMASQ_CONF.exists():
        return ""
    for line in DNSMASQ_CONF.read_text().splitlines():
        if "dhcp-option-force" in line and "114" in line:
            return line.split(",")[-1].strip().split("/")[-1]
    return ""


def current_ztp_url() -> str:
    if not DNSMASQ_CONF.exists():
        return ""
    for line in DNSMASQ_CONF.read_text().splitlines():
        if "dhcp-option-force" in line and "114" in line:
            return line.split(",", 2)[-1].strip()
    return ""


def dnsmasq_running() -> bool:
    r = subprocess.run(["systemctl", "is-active", "dnsmasq"], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def nginx_running() -> bool:
    r = subprocess.run(["systemctl", "is-active", "nginx"], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def list_ztp_images() -> list:
    if not ZTP_DIR.exists():
        return []
    imgs = []
    cur = current_ztp_image()
    for f in sorted(ZTP_DIR.iterdir()):
        if f.is_file() and not f.name.startswith("."):
            size_mb = f.stat().st_size / (1024 * 1024)
            nos = "oc" if "ocnos" in f.name.lower() else "sn"
            live = f.name == cur
            imgs.append({"name": f.name, "size_mb": size_mb, "nos": nos, "live": live})
    return imgs


def image_display_name(fname: str) -> str:
    name = fname.replace(".bin", "").replace("-", " ").replace("_", " ")
    if "sonic" in name.lower() and "enterprise" in name.lower():
        if "advanced" in name.lower():
            return "SONiC Enterprise Advanced"
        return "SONiC Enterprise Base"
    if "ocnos" in name.lower():
        return "OcNOS"
    return name.title()


def get_ztp_events(n: int = 60) -> str:
    lines = []
    r1 = subprocess.run(
        ["journalctl", "-u", "dnsmasq", "-n", str(n), "--no-pager", "-o", "short-iso"],
        capture_output=True, text=True
    )
    for line in r1.stdout.splitlines()[-30:]:
        m = re.search(r"(\d{2}:\d{2}:\d{2}).*?(dnsmasq-dhcp.*)", line)
        if m:
            lines.append(f"{m.group(1)}  {m.group(2)}")
    if Path("/var/log/nginx/access.log").exists():
        r2 = subprocess.run(
            ["tail", "-n", "30", "/var/log/nginx/access.log"],
            capture_output=True, text=True
        )
        for line in r2.stdout.splitlines():
            if "ztp" in line.lower():
                m2 = re.search(r'(\d+/\w+/\d{4}:\d+:\d+:\d+)', line)
                ip_m = re.search(r'^(\d+\.\d+\.\d+\.\d+)', line)
                path_m = re.search(r'"GET (\S+)', line)
                code_m = re.search(r'" (\d{3}) ', line)
                if ip_m and path_m and code_m:
                    ts = m2.group(1).split(":")[1] + ":" + ":".join(m2.group(1).split(":")[2:3]) if m2 else ""
                    lines.append(f"{ts}  nginx         {ip_m.group(1)} GET {path_m.group(1)} {code_m.group(1)}")
    return "\n".join(lines[-40:]) if lines else "(no events yet — waiting for DHCP activity)"


# ── Auth ───────────────────────────────────────────────────────────────────────
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
if "page" not in st.session_state:
    st.session_state.page = "Overview"
if "username" not in st.session_state:
    st.session_state.username = "admin"


def show_login():
    st.markdown(GLOBAL_CSS + LOGIN_CSS, unsafe_allow_html=True)

    st.markdown("""
    <div style="text-align:center;padding:48px 0 24px">
      <div style="display:inline-flex;align-items:center;gap:12px">
        <div style="width:46px;height:46px;background:#2563eb;border-radius:12px;
          display:flex;align-items:center;justify-content:center;font-size:22px">🔌</div>
        <span style="font-size:26px;font-weight:800;color:white">AutoProvision
          <span style="background:#2563eb;color:white;font-size:11px;font-weight:700;
            padding:2px 7px;border-radius:4px;vertical-align:middle;margin-left:4px">V4</span>
        </span>
      </div>
    </div>
    """, unsafe_allow_html=True)

    with st.container():
        st.markdown("""
        <div style="background:white;border-radius:16px;padding:36px 40px;
          box-shadow:0 20px 60px rgba(0,0,0,0.4)">
          <div style="font-size:26px;font-weight:700;color:#111827;margin-bottom:4px">Sign in</div>
          <div style="font-size:14px;color:#6b7280;margin-bottom:24px">
            Remote provisioning portal for your switch fabric</div>
        </div>
        """, unsafe_allow_html=True)

        username = st.text_input("Username", value="admin", label_visibility="visible")
        password = st.text_input("Password", type="password", label_visibility="visible")
        st.checkbox("Keep me signed in on this device")
        sign_in = st.button("Sign in", type="primary", use_container_width=True)

        if sign_in:
            if username == ADMIN_USER and password == ADMIN_PASS:
                st.session_state.authenticated = True
                st.session_state.username = username
                st.rerun()
            else:
                st.error("Invalid username or password.")

        st.markdown("""
        <div style="background:#1e293b;border-radius:10px;padding:12px 16px;
          display:flex;gap:10px;align-items:flex-start;margin-top:8px;
          font-size:13px;color:#94a3b8;line-height:1.5">
          🔒&nbsp; Reachable only over WireGuard at <code
            style="background:#0f172a;padding:1px 5px;border-radius:4px">10.10.0.1:8501</code>.
          Connect your VPN before signing in.
        </div>
        """, unsafe_allow_html=True)


if not st.session_state.authenticated:
    show_login()
    st.stop()

# ── Inject global CSS (authenticated pages) ────────────────────────────────────
st.markdown(GLOBAL_CSS, unsafe_allow_html=True)


# ── Sidebar ────────────────────────────────────────────────────────────────────
def nav_btn(label: str, page: str, key: str):
    active = st.session_state.page == page
    icon = PAGE_ICONS.get(page, page)
    if st.button(icon, key=key, type="primary" if active else "secondary",
                 use_container_width=True):
        if not active:
            st.session_state.page = page
            st.rerun()


with st.sidebar:
    # Header
    st.markdown("""
    <div class="sb-logo">
      <div class="sb-icon">🔌</div>
      <div>
        <div class="sb-title">AutoProvision <span class="sb-v4">V4</span></div>
        <div class="sb-sub">Remote ZTP portal</div>
      </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown('<span class="sb-sec">FABRIC</span>', unsafe_allow_html=True)
    nav_btn("Overview",        "Overview",        "nav_ov")
    nav_btn("Register switch", "Register switch", "nav_rs")
    nav_btn("Fabric switch",   "Fabric switch",   "nav_fs")

    st.markdown('<span class="sb-sec">PROVISIONING</span>', unsafe_allow_html=True)
    nav_btn("ZTP images", "ZTP images", "nav_ztp")
    nav_btn("Leases",     "Leases",     "nav_lse")
    nav_btn("Orders",     "Orders",     "nav_ord")
    nav_btn("Summary",    "Summary",    "nav_sum")

    # Hub status
    wg_raw  = get_wg_show()
    peers   = parse_wg_peers(wg_raw)
    n_online = sum(1 for p in peers if "second" in p["handshake"] or "minute" in p["handshake"])
    hub_ok  = bool(wg_raw.strip())
    dot     = "🟢" if hub_ok else "🔴"
    st.markdown(f"""
    <div class="sb-bot">
      <div>{dot} <strong>Hub {'online' if hub_ok else 'offline'}</strong></div>
      <small style="color:#6b7280">VPS {VPS_PUBLIC_IP}</small><br>
      <small style="color:#6b7280">wg0 10.10.0.1/24</small>
      <div style="margin-top:8px;font-size:12px;color:#6b7280">
        Signed in as <strong style="color:#9ca3af">{st.session_state.username}</strong>
      </div>
    </div>
    """, unsafe_allow_html=True)
    if st.button("Sign out", key="signout"):
        st.session_state.authenticated = False
        st.rerun()


# ── Helper to build top bar ────────────────────────────────────────────────────
def top_bar(breadcrumb: str, title: str, right_html: str = ""):
    cols = st.columns([6, 2])
    with cols[0]:
        st.markdown(f'<div class="bc">{breadcrumb}</div><div class="pt">{title}</div>',
                    unsafe_allow_html=True)
    if right_html:
        with cols[1]:
            st.markdown(f'<div style="text-align:right;padding-top:8px">{right_html}</div>',
                        unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Overview
# ══════════════════════════════════════════════════════════════════════════════
if st.session_state.page == "Overview":
    con = get_db()
    switches = [dict(s) for s in con.execute("SELECT * FROM fabric_switches").fetchall()]
    orders   = [dict(o) for o in con.execute("SELECT * FROM orders").fetchall()]
    ledger   = [dict(e) for e in con.execute("SELECT * FROM ledger").fetchall()]
    con.close()

    peers   = parse_wg_peers(get_wg_show())
    n_peers = len(peers)
    n_up    = sum(1 for p in peers if "second" in p["handshake"] or "minute" in p["handshake"])

    right = f"""
    <span style="display:inline-flex;align-items:center;gap:6px;background:white;
      border:1px solid #e5e7eb;border-radius:999px;padding:4px 12px;
      font-size:12px;color:#374151;margin-right:8px">
      <span class="dg"></span>wg0 · {n_up} of {n_peers} peers up
    </span>
    """
    top_bar("Provisioning site · " + (switches[0].get("site") or "Lab 1") if switches else "AutoProvision",
            "Overview", right)

    if st.button("🔄 Refresh", key="ov_refresh"):
        get_wg_show.clear()
        st.rerun()

    # ── Stat cards ────────────────────────────────────────────────────────────
    # probe switches in parallel
    def probe(sw):
        return ssh_port_open(sw["wg_ip"])

    with st.spinner("Checking fabric switches…"):
        with ThreadPoolExecutor(8) as ex:
            reachable = list(ex.map(probe, switches))

    n_sw_online = sum(reachable)
    n_sw_total  = len(switches)
    sw_label    = switches[0]["name"] + " · " + switches[0]["wg_ip"] if switches else "—"

    leases   = read_leases()
    n_leases = len(leases)

    today = datetime.now().date().isoformat()
    verified_today = [e for e in ledger if (e.get("verified_at") or "")[:10] == today and e["status"] == "ok"]
    open_orders = [o for o in orders if
                   sum(1 for e in ledger if e["order_id"] == o["id"] and e["status"] == "ok") < (o["qty"] or 0)]

    img_name = current_ztp_image()
    img_display = image_display_name(img_name) if img_name else "—"
    img_sub = "Enterprise Advanced · Broadcom" if "enterprise-advanced" in img_name else \
              "Enterprise Base · Broadcom" if "enterprise-base" in img_name else \
              "IP Infusion · Broadcom" if "ocnos" in img_name.lower() else ""

    c1, c2, c3, c4 = st.columns(4)
    c1.markdown(f"""
    <div class="sc">
      <div class="lbl">Fabric switches online</div>
      <div class="val">{n_sw_online} <span style="font-size:1rem;color:#9ca3af;font-weight:400">/ {n_sw_total}</span></div>
      <div class="sub">{sw_label if switches else "No switches registered"}</div>
    </div>""", unsafe_allow_html=True)
    c2.markdown(f"""
    <div class="sc">
      <div class="lbl">Active DHCP leases</div>
      <div class="val">{n_leases} <span style="font-size:1rem;color:#9ca3af;font-weight:400">/ 101</span></div>
      <div class="sub">192.168.50.100–200</div>
    </div>""", unsafe_allow_html=True)
    c3.markdown(f"""
    <div class="sc">
      <div class="lbl">Switches verified today</div>
      <div class="val">{len(verified_today)}</div>
      <div class="sub">Across {len(open_orders)} open order(s)</div>
    </div>""", unsafe_allow_html=True)
    c4.markdown(f"""
    <div class="sc">
      <div class="lbl">ZTP image (option 114)</div>
      <div class="val-name">{img_display}</div>
      <div class="val-sub">{img_sub}</div>
    </div>""", unsafe_allow_html=True)

    st.write("")

    # ── WireGuard peers table ─────────────────────────────────────────────────
    with st.container():
        hdr_cols = st.columns([3, 1])
        hdr_cols[0].markdown("""
        <div style="font-size:16px;font-weight:600;color:#111827;margin-bottom:2px">WireGuard peers</div>
        <div style="font-size:12px;color:#6b7280;margin-bottom:12px">Hub 10.10.0.1 · UDP 51820 · refreshed on page load</div>
        """, unsafe_allow_html=True)

        if peers:
            # Match peers to registered fabric switches
            sw_by_ip = {s["wg_ip"]: s for s in switches}
            rows_html = ""
            for p in peers:
                allowed = p["allowed_ips"]
                wg_ip_m = re.search(r"10\.10\.0\.\d+", allowed)
                wg_ip = wg_ip_m.group(0) if wg_ip_m else "—"
                sw = sw_by_ip.get(wg_ip)
                name = sw["name"] if sw else p["pubkey"][:12] + "…"
                role = sw.get("site", "Fabric switch · relay") if sw else "Unknown"
                handshake = p["handshake"]
                is_online = "second" in handshake or "minute" in handshake
                dot = '<span class="dg"></span>' if is_online else '<span class="dr"></span>'
                status = f'{dot}{"Online" if is_online else "Offline"}'
                rows_html += f"""
                <tr>
                  <td><strong>{name}</strong><br>
                    <span style="font-size:12px;color:#9ca3af">{role}</span></td>
                  <td class="mono">{wg_ip}</td>
                  <td class="mono" style="font-size:12px">{allowed}</td>
                  <td class="mono" style="font-size:12px">{p['endpoint']}</td>
                  <td style="font-size:12px;color:#6b7280">{handshake}</td>
                  <td style="font-size:12px;color:#6b7280">{p['transfer_rx']}<br>{p['transfer_tx']}</td>
                  <td>{status}</td>
                </tr>"""
            st.markdown(f"""
            <table class="apt">
              <thead><tr>
                <th>Peer</th><th>WireGuard IP</th><th>Allowed IPs (on hub)</th>
                <th>Endpoint</th><th>Last handshake</th><th>Transfer</th><th>Status</th>
              </tr></thead>
              <tbody>{rows_html}</tbody>
            </table>""", unsafe_allow_html=True)
        else:
            st.info("WireGuard not running or no peers configured.")

    st.write("")

    # ── Services + Recent activity ────────────────────────────────────────────
    col_svc, col_act = st.columns([1, 1])

    with col_svc:
        st.markdown("""
        <div style="font-size:16px;font-weight:600;color:#111827;margin-bottom:2px">Services</div>
        <div style="font-size:12px;color:#6b7280;margin-bottom:12px">Health of the hub and the fabric switch</div>
        """, unsafe_allow_html=True)

        dns_ok = dnsmasq_running()
        ngx_ok = nginx_running()
        r_portal = subprocess.run(["systemctl", "is-active", "autoprovision"],
                                  capture_output=True, text=True)
        portal_ok = r_portal.stdout.strip() == "active"

        def svc_badge(ok): return '<span class="badge bg">Running</span>' if ok else '<span class="badge br">Stopped</span>'

        sw_online = switches[0] if switches and reachable[0] else None
        relay_ok = bool(sw_online)

        svcs = [
            ("dnsmasq",      "VPS",    "wg0 · DHCP + option 114", dns_ok),
            ("nginx",        "VPS",    "10.10.0.1:80 /ztp/",      ngx_ok),
            ("portal",       "VPS",    "10.10.0.1:8501",           portal_ok),
            ("dhcp-relay.py",switches[0]["name"] if switches else "AS4630",
             "Vlan50 → 10.10.0.1", relay_ok),
            ("wg-quick@wg0", switches[0]["name"] if switches else "AS4630",
             switches[0]["wg_ip"] + "/24" if switches else "10.10.0.3/24", relay_ok),
        ]
        rows_html = "".join(
            f"<tr><td>{s}</td><td style='color:#6b7280'>{h}</td>"
            f"<td style='font-size:12px;color:#6b7280;font-family:monospace'>{l}</td>"
            f"<td>{svc_badge(ok)}</td></tr>"
            for s, h, l, ok in svcs
        )
        st.markdown(f"""
        <table class="apt">
          <thead><tr><th>Service</th><th>Host</th><th>Listens on</th><th>Status</th></tr></thead>
          <tbody>{rows_html}</tbody>
        </table>""", unsafe_allow_html=True)

    with col_act:
        st.markdown("""
        <div style="font-size:16px;font-weight:600;color:#111827;margin-bottom:2px">Recent activity</div>
        <div style="font-size:12px;color:#6b7280;margin-bottom:12px">Leases, image downloads and verifications</div>
        """, unsafe_allow_html=True)

        recent = sorted(ledger, key=lambda e: e.get("verified_at") or "", reverse=True)[:8]
        if recent:
            items_html = ""
            for e in recent:
                ts = (e.get("verified_at") or "")[-8:][:5]
                result = e["status"]
                mac = fmt_mac(e["node_id"]) if e["node_id"] else e["ip"]
                dot = "dg" if result == "ok" else "dr" if result == "failed" else "db"
                items_html += f"""
                <div style="display:flex;justify-content:space-between;padding:6px 0;
                  border-bottom:1px solid #f3f4f6;font-size:13px">
                  <div>
                    <span class="{dot}"></span>
                    <strong>{'Switch verified' if result == 'ok' else 'Verification ' + result}</strong><br>
                    <span style="font-size:12px;color:#6b7280;margin-left:14px">{mac} · {e.get('nos_version') or e['ip']}</span>
                  </div>
                  <div style="font-size:12px;color:#9ca3af;white-space:nowrap;padding-left:8px">{ts}</div>
                </div>"""
            st.markdown(f'<div>{items_html}</div>', unsafe_allow_html=True)
        else:
            st.markdown('<div style="color:#9ca3af;font-size:13px;padding:8px 0">No verifications yet.</div>',
                        unsafe_allow_html=True)

    # ── 5-step flow ───────────────────────────────────────────────────────────
    st.write("")
    st.markdown('<div style="font-size:16px;font-weight:600;color:#111827;margin-bottom:12px">How a switch gets provisioned</div>',
                unsafe_allow_html=True)
    st.markdown("""
    <div class="flow">
      <div class="step"><div class="sl">Step 1</div>
        <div class="st">Plug into the AS4630</div>
        <div class="sd">Any copper port Eth1/1–1/48, then power on</div></div>
      <div class="step"><div class="sl">Step 2</div>
        <div class="st">DHCP relayed</div>
        <div class="sd">Vlan50 broadcast forwarded over WireGuard to 10.10.0.1</div></div>
      <div class="step"><div class="sl">Step 3</div>
        <div class="st">Lease + option 114</div>
        <div class="sd">dnsmasq assigns .100–.200 and forces the image URL</div></div>
      <div class="step"><div class="sl">Step 4</div>
        <div class="st">ONIE installs</div>
        <div class="sd">Image pulled from nginx at 10.10.0.1/ztp/</div></div>
      <div class="step"><div class="sl">Step 5</div>
        <div class="st">Verify over SSH</div>
        <div class="sd">Serial, part number and base MAC saved to the order</div></div>
    </div>
    """, unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Register switch
# ══════════════════════════════════════════════════════════════════════════════
elif st.session_state.page == "Register switch":
    top_bar("Fabric · add a site's relay switch to the hub", "Register fabric switch")

    con = get_db()
    existing = [dict(s) for s in con.execute("SELECT * FROM fabric_switches ORDER BY added_at").fetchall()]
    con.close()

    col_form, col_cfg = st.columns([1, 1])

    with col_form:
        st.markdown('<div class="sbox"><h4>Switch details</h4><div class="sub">Saved to the fabric_switches table</div>',
                    unsafe_allow_html=True)

        sw_name   = st.text_input("Switch name", placeholder="AS4630-LAB1", key="rsw_name")
        sw_model  = st.selectbox("Model", SW_MODELS, key="rsw_model")
        wg_ip     = st.text_input("WireGuard IP", value=next_wg_ip(), key="rsw_wgip")
        sw_site   = st.text_input("Site", placeholder="Lab 1", key="rsw_site")
        prov_sub  = st.text_input("Provisioning subnet", value=next_prov_subnet(), key="rsw_sub",
                                  help="Must not overlap another site")
        relay_addr = st.text_input("Relay address (giaddr)",
                                   value=re.sub(r"\.0/24", ".254", next_prov_subnet()),
                                   key="rsw_relay",
                                   help="The switch's Vlan IP on that subnet")
        c1r, c2r = st.columns(2)
        ssh_user  = c1r.text_input("SSH username", value="admin", key="rsw_user")
        ssh_pass  = c2r.text_input("SSH password", type="password", key="rsw_pass")

        st.markdown("</div>", unsafe_allow_html=True)

        c_test, c_reg = st.columns(2)
        test_clicked = c_test.button("Test SSH over tunnel", key="rsw_test")
        reg_clicked  = c_reg.button("Register switch", type="primary", key="rsw_reg")

        if test_clicked:
            if not wg_ip:
                st.error("Enter a WireGuard IP first.")
            else:
                with st.spinner(f"SSH test → {wg_ip}…"):
                    ok = ssh_port_open(wg_ip, timeout=5)
                if ok:
                    try:
                        out = ssh_exec(wg_ip, ssh_user, ssh_pass, "echo ok", timeout=10)
                        st.success(f"SSH reachable at {wg_ip} and credentials valid.")
                    except Exception as e:
                        st.warning(f"Port open but SSH auth failed: {e}")
                else:
                    st.error(f"Cannot reach {wg_ip}:22 — check WireGuard tunnel.")

        if reg_clicked:
            if not sw_name or not wg_ip:
                st.error("Switch name and WireGuard IP are required.")
            else:
                try:
                    con = get_db()
                    con.execute(
                        """INSERT INTO fabric_switches
                           (name, wg_ip, ssh_user, ssh_pass, location, model, site,
                            provisioning_subnet, relay_addr)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (sw_name, wg_ip, ssh_user, ssh_pass, sw_site, sw_model, sw_site,
                         prov_sub, relay_addr),
                    )
                    con.commit()
                    con.close()
                    st.success(f"Registered **{sw_name}** at `{wg_ip}`.")
                    st.rerun()
                except sqlite3.IntegrityError:
                    st.error(f"WireGuard IP {wg_ip} is already registered.")

    with col_cfg:
        vps_pk = get_vps_pubkey()
        wg_conf_text = f"""[Interface]
Address    = {wg_ip}/24
PrivateKey = <generated on the switch>

[Peer]
PublicKey        = {vps_pk}
Endpoint         = {VPS_PUBLIC_IP}:{VPS_WG_PORT}
AllowedIPs       = 10.10.0.0/24
PersistentKeepalive = 25"""

        st.markdown('<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">'
                    '<div><div style="font-size:15px;font-weight:600;color:#111827">WireGuard config for the switch</div>'
                    '<div style="font-size:12px;color:#6b7280">Generated from the details on the left</div></div>'
                    '</div>', unsafe_allow_html=True)
        st.code(wg_conf_text, language="ini")

        st.markdown(f"""
        <div class="wg-hint">
          <div style="font-weight:600;margin-bottom:4px">Hub side gets</div>
          <code style="display:block;margin-bottom:4px">AllowedIPs = {wg_ip}/32, {prov_sub}</code>
          The switch's own subnet stays off its AllowedIPs.
        </div>
        """, unsafe_allow_html=True)

        st.markdown("""
        <ol style="font-size:13px;color:#374151;line-height:2;margin-top:12px;padding-left:20px">
          <li>Install WireGuard: <code>sudo apt-get install -y wireguard</code></li>
          <li>Save as <code>/etc/wireguard/wg0.conf</code></li>
          <li>Start on boot: <code>sudo systemctl enable --now wg-quick@wg0</code></li>
          <li>Click <strong>Test SSH over tunnel</strong></li>
        </ol>
        """, unsafe_allow_html=True)

    # ── Registered switches table ─────────────────────────────────────────────
    if existing:
        st.write("")
        st.markdown('<div style="font-size:16px;font-weight:600;color:#111827;margin-bottom:4px">Registered fabric switches</div>'
                    '<div style="font-size:12px;color:#6b7280;margin-bottom:12px">One per provisioning site</div>',
                    unsafe_allow_html=True)

        rows_html = ""
        for sw in existing:
            ok = ssh_port_open(sw["wg_ip"], timeout=3)
            dot = '<span class="dg"></span>' if ok else '<span class="dgr"></span>'
            status = f'{dot}{"Online" if ok else "No handshake"}'
            handshake = "—"
            for p in peers:
                if sw["wg_ip"] in p["allowed_ips"]:
                    handshake = p["handshake"]
                    break
            rows_html += f"""
            <tr>
              <td><strong>{sw['name']}</strong></td>
              <td>{sw.get('model') or '—'}</td>
              <td class="mono">{sw['wg_ip']}</td>
              <td class="mono" style="font-size:12px">{sw.get('mgmt_ip') or '—'}</td>
              <td class="mono" style="font-size:12px">{sw.get('provisioning_subnet') or '—'}</td>
              <td style="font-size:12px;color:#6b7280">{handshake}</td>
              <td>{status}</td>
            </tr>"""
        st.markdown(f"""
        <table class="apt">
          <thead><tr>
            <th>Name</th><th>Model</th><th>WireGuard IP</th>
            <th>Mgmt (eth0)</th><th>Provisioning subnet</th><th>Last seen</th><th>Status</th>
          </tr></thead>
          <tbody>{rows_html}</tbody>
        </table>""", unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Fabric switch
# ══════════════════════════════════════════════════════════════════════════════
elif st.session_state.page == "Fabric switch":
    con = get_db()
    switches = [dict(s) for s in con.execute("SELECT * FROM fabric_switches").fetchall()]
    con.close()

    if not switches:
        st.info("Register a fabric switch first.")
        st.stop()

    sw_map   = {f"{s['name']} · {s['wg_ip']}": s for s in switches}
    hdr_col, sel_col = st.columns([3, 2])
    with hdr_col:
        top_bar("Fabric · live over SSH through the tunnel", "Fabric switch")
    with sel_col:
        sel_key  = st.selectbox("", list(sw_map.keys()), label_visibility="collapsed", key="fsw_sel")

    sw = sw_map[sel_key]
    reachable = ssh_port_open(sw["wg_ip"])

    col_ref, col_ssh = st.columns([1, 1])
    if col_ref.button("🔄 Refresh", key="fsw_refresh"):
        st.session_state.pop("fsw_scan", None)
        st.rerun()
    if col_ssh.button("Open SSH terminal →", type="primary", key="fsw_ssh_btn", disabled=True):
        pass  # placeholder

    # Info cards
    relay_addr = sw.get("relay_addr") or "192.168.50.254"
    prov_subnet = sw.get("provisioning_subnet") or "192.168.50.0/24"
    model = sw.get("model") or "AS4630-54PE"
    ci1, ci2, ci3, ci4, ci5 = st.columns(5)
    ci1.markdown(f'<div class="sc"><div class="lbl">Model</div><div style="font-size:14px;font-weight:600;color:#111827">{model}</div></div>', unsafe_allow_html=True)
    ci2.markdown('<div class="sc"><div class="lbl">NOS</div><div style="font-size:14px;font-weight:600;color:#111827">SONiC Enterprise Base</div></div>', unsafe_allow_html=True)
    ci3.markdown(f'<div class="sc"><div class="lbl">Mgmt eth0</div><div style="font-size:14px;font-weight:600;color:#111827">{sw.get("mgmt_ip") or "—"}</div></div>', unsafe_allow_html=True)
    ci4.markdown(f'<div class="sc"><div class="lbl">Vlan50 (giaddr)</div><div style="font-size:14px;font-weight:600;color:#111827">{relay_addr}/24</div></div>', unsafe_allow_html=True)
    relay_running = reachable
    ci5.markdown(f'<div class="sc"><div class="lbl">DHCP relay</div><div style="font-size:14px;font-weight:600;color:{"#15803d" if relay_running else "#b91c1c"}">{"Running" if relay_running else "Unknown"}</div></div>', unsafe_allow_html=True)

    st.write("")

    if not reachable:
        st.error(f"Cannot reach {sw['wg_ip']}:22 — check WireGuard tunnel.")
        st.stop()

    # Auto-scan on first load or on refresh
    if "fsw_scan" not in st.session_state or st.session_state.get("fsw_scan_sw") != sw["wg_ip"]:
        with st.spinner(f"SSH → {sw['wg_ip']} …"):
            try:
                intf_out = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"],
                                    "show interfaces status", timeout=20)
                mac_out  = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"],
                                    "show mac", timeout=15)
                lldp_out = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"],
                                    "show lldp table", timeout=15)
                st.session_state["fsw_scan"] = {
                    "intf": intf_out, "mac": mac_out, "lldp": lldp_out,
                }
                st.session_state["fsw_scan_sw"] = sw["wg_ip"]
            except Exception as e:
                st.error(f"SSH failed: {e}")
                st.stop()

    scan = st.session_state.get("fsw_scan", {})
    ports = parse_interfaces(scan.get("intf", ""))
    mac_map  = parse_mac_table(scan.get("mac", ""))
    lldp_map = parse_lldp(scan.get("lldp", ""))

    # Port panel
    st.markdown(render_port_panel(ports), unsafe_allow_html=True)
    st.write("")

    # Ports in use table
    up_ports = {p: s for p, s in ports.items() if s == "up"}
    if up_ports:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">Ports in use</div>'
                    '<div style="font-size:12px;color:#6b7280;margin-bottom:12px">Interface status, learned MAC and LLDP neighbour per port</div>',
                    unsafe_allow_html=True)
        rows_html = ""
        for p_num in sorted(up_ports.keys()):
            eth = f"Ethernet{p_num - 1}"
            eth_label = f"Eth1/{p_num}"
            learned_mac = next((mac for mac, port in mac_map.items() if port == eth), "—")
            if learned_mac != "—":
                learned_mac = fmt_mac(learned_mac)
            lldp_neighbor = lldp_map.get(eth, "—")
            # check if VLAN tagged (parse from intf output)
            vlan_tagged = False
            for line in scan.get("intf", "").splitlines():
                if eth in line and "tagged" in line.lower():
                    vlan_tagged = True
            vlan_cell = ('<span class="badge bo">Tagged · DHCP will fail</span>'
                         if vlan_tagged else "Untagged")
            rows_html += f"""
            <tr>
              <td><strong>{eth_label}</strong></td>
              <td style="color:#22c55e;font-weight:500">Up</td>
              <td>1G</td>
              <td>{vlan_cell}</td>
              <td class="mono" style="font-size:12px">{learned_mac}</td>
              <td style="font-size:13px;color:#6b7280">{lldp_neighbor}</td>
            </tr>"""
        st.markdown(f"""
        <table class="apt">
          <thead><tr>
            <th>Port</th><th>Link</th><th>Speed</th><th>VLAN 50</th>
            <th>Learned MAC</th><th>LLDP neighbour</th>
          </tr></thead>
          <tbody>{rows_html}</tbody>
        </table>""", unsafe_allow_html=True)
        st.write("")

    # Run a show command
    st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">Run a show command</div>'
                f'<div style="font-size:12px;color:#6b7280;margin-bottom:12px">Read-only commands, sent over SSH to {sw["wg_ip"]}</div>',
                unsafe_allow_html=True)
    preset_cmds = ["show vlan brief", "show interfaces status", "show mac", "show lldp table", "sudo wg show"]
    pc1, pc2, pc3, pc4, pc5 = st.columns(5)
    btn_map = {
        "show vlan brief": pc1.button("show vlan brief", key="cmd1"),
        "show interfaces status": pc2.button("show interfaces status", key="cmd2"),
        "show mac": pc3.button("show mac", key="cmd3"),
        "show lldp table": pc4.button("show lldp table", key="cmd4"),
        "sudo wg show": pc5.button("sudo wg show", key="cmd5"),
    }
    for cmd, clicked in btn_map.items():
        if clicked:
            with st.spinner(f"Running: {cmd}…"):
                try:
                    out = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"], cmd)
                    st.session_state["fsw_cmd_out"] = (cmd, out)
                except Exception as e:
                    st.session_state["fsw_cmd_out"] = (cmd, str(e))

    if "fsw_cmd_out" in st.session_state:
        cmd_name, cmd_out = st.session_state["fsw_cmd_out"]
        st.markdown(f'<div class="term">admin@sonic:~$ {cmd_name}\n{cmd_out}</div>',
                    unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: ZTP images
# ══════════════════════════════════════════════════════════════════════════════
elif st.session_state.page == "ZTP images":
    top_bar("Provisioning · what ONIE installs next", "ZTP images")

    cur_url   = current_ztp_url()
    cur_image = current_ztp_image()
    dns_ok    = dnsmasq_running()

    # Header stats strip
    c1, c2, c3 = st.columns(3)
    c1.markdown(f"""
    <div class="sc">
      <div class="lbl">Live option 114 URL</div>
      <div style="font-size:13px;font-weight:600;color:#111827;word-break:break-all;line-height:1.4">{cur_url or "—"}</div>
      <div class="sub" style="margin-top:6px">Sent with dhcp-option-force=114, so ONIE gets it even when it doesn't ask</div>
    </div>""", unsafe_allow_html=True)
    c2.markdown(f"""
    <div class="sc">
      <div class="lbl">dnsmasq</div>
      <div style="font-size:14px;font-weight:600;color:{'#15803d' if dns_ok else '#b91c1c'}">
        {'● Running on wg0' if dns_ok else '● Stopped'}</div>
    </div>""", unsafe_allow_html=True)
    c3.markdown("""
    <div class="sc">
      <div class="lbl">Lease pool</div>
      <div style="font-size:14px;font-weight:600;color:#111827">192.168.50.100–200</div>
    </div>""", unsafe_allow_html=True)

    st.write("")

    images = list_ztp_images()
    col_lib, col_set = st.columns([3, 2])

    with col_lib:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">Image library</div>'
                    f'<div style="font-size:12px;color:#6b7280;margin-bottom:12px">{len(images)} images on the hub · /var/www/html/ztp/</div>',
                    unsafe_allow_html=True)

        selected_image = st.session_state.get("ztp_selected", cur_image)

        for img in images:
            border = "#2563eb" if img["name"] == selected_image else "#e5e7eb"
            bg     = "#f0f9ff" if img["name"] == selected_image else "white"
            nos_cls = "img-sn" if img["nos"] == "sn" else "img-oc"
            nos_txt = "SN" if img["nos"] == "sn" else "OC"
            live_badge = ' <span class="badge bg" style="font-size:10px">● Live</span>' if img["live"] else ""
            hw = "Broadcom · UfiSpace S6301-56ST" if "broadcom" in img["name"].lower() else "UfiSpace"
            st.markdown(f"""
            <div class="img-card {'live' if img['live'] else ''}"
                 style="border-color:{border};background:{bg}">
              <div class="img-badge {nos_cls}">{nos_txt}</div>
              <div style="flex:1;min-width:0">
                <div class="img-name">{image_display_name(img['name'])}{live_badge}</div>
                <div class="img-file">{img['name']}</div>
                <div class="img-hw">{hw}</div>
              </div>
              <div style="font-size:12px;color:#9ca3af;white-space:nowrap">{img['size_mb']:.0f} MB</div>
            </div>""", unsafe_allow_html=True)
            if st.button(f"Select", key=f"sel_{img['name']}", use_container_width=False):
                st.session_state["ztp_selected"] = img["name"]
                st.rerun()

    with col_set:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">Set the next install</div>',
                    unsafe_allow_html=True)
        sel_name = st.session_state.get("ztp_selected", cur_image)
        if sel_name:
            st.caption(f"SELECTED")
            st.markdown(f'<div style="font-size:14px;font-weight:600;color:#111827;margin-bottom:12px">{image_display_name(sel_name)}</div>',
                        unsafe_allow_html=True)
            new_url = f"{ZTP_BASE_URL}/{sel_name}"
            st.markdown(f'<div class="term" style="max-height:60px;padding:10px 14px">{new_url}</div>',
                        unsafe_allow_html=True)
            st.markdown('<div style="font-size:12px;color:#6b7280;margin:10px 0">Rewrites /etc/dnsmasq.d/ztp.conf and restarts dnsmasq. Switches already downloading keep their current image.</div>',
                        unsafe_allow_html=True)

            if st.button("Update option 114", type="primary", use_container_width=True, key="ztp_apply"):
                if DNSMASQ_CONF.exists():
                    conf = DNSMASQ_CONF.read_text()
                    conf = re.sub(r"dhcp-option-force=tag:onie,114,.*",
                                  f"dhcp-option-force=tag:onie,114,{new_url}", conf)
                    if "114" not in conf:
                        conf += f"\ndhcp-option-force=tag:onie,114,{new_url}\n"
                else:
                    conf = (
                        "interface=wg0\n"
                        "dhcp-range=192.168.50.100,192.168.50.200,12h\n"
                        "dhcp-option=3,192.168.50.254\n"
                        "dhcp-userclass=set:onie,onie_dhcp_user_class\n"
                        f"dhcp-option-force=tag:onie,114,{new_url}\n"
                        "log-dhcp\nport=0\nbind-interfaces\n"
                    )
                DNSMASQ_CONF.write_text(conf)
                r = subprocess.run(["systemctl", "restart", "dnsmasq"], capture_output=True, text=True)
                if r.returncode == 0:
                    get_wg_show.clear()
                    st.success(f"dnsmasq restarted — now provisioning **{sel_name}**")
                    st.rerun()
                else:
                    st.error(f"systemctl restart failed: {r.stderr}")
        else:
            st.info("Select an image from the library.")

        st.write("")
        if st.button("🔄 Restart dnsmasq", key="dns_restart"):
            r = subprocess.run(["systemctl", "restart", "dnsmasq"], capture_output=True, text=True)
            st.success("Restarted.") if r.returncode == 0 else st.error(r.stderr)
            st.rerun()

    # ZTP events log
    st.write("")
    col_hdr, col_follow = st.columns([3, 1])
    col_hdr.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:2px">ZTP events</div>'
                     '<div style="font-size:12px;color:#6b7280;margin-bottom:10px">dnsmasq and nginx logs on the hub, newest last</div>',
                     unsafe_allow_html=True)
    if col_follow.button("🔄 Refresh log", key="ztp_log_refresh"):
        pass
    events = get_ztp_events()
    st.markdown(f'<div class="term">{events}</div>', unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Leases
# ══════════════════════════════════════════════════════════════════════════════
elif st.session_state.page == "Leases":
    hcol, rcol = st.columns([4, 1])
    with hcol:
        top_bar("Provisioning · live from dnsmasq on the hub", "DHCP leases")
    with rcol:
        st.write("")
        if st.button("🔄 Refresh", key="lse_refresh"):
            st.rerun()

    leases = read_leases()

    n_total  = len(leases)
    n_nos    = sum(1 for l in leases if l["stage"] in ("sonic", "ocnos", "nos"))
    n_onie   = sum(1 for l in leases if l["stage"] == "onie")
    n_stale  = sum(1 for l in leases if l["stage"] == "stale")

    # Summary bar
    pct_nos   = (n_nos   / 101 * 100) if 101 > 0 else 0
    pct_onie  = (n_onie  / 101 * 100) if 101 > 0 else 0

    st.markdown(f"""
    <div style="margin-bottom:16px">
      <div style="font-size:2rem;font-weight:700;color:#111827;display:inline">
        {n_total}
      </div>
      <span style="font-size:14px;color:#6b7280;margin-left:4px">
        of 101 addresses in use · 192.168.50.100–200
      </span>
      <span style="float:right;font-size:12px;color:#6b7280;line-height:2">
        <span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:#2563eb;margin-right:4px"></span>NOS running · {n_nos}
        &nbsp;
        <span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:#f59e0b;margin-right:4px"></span>ONIE installing · {n_onie}
        &nbsp;
        <span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:#d1d5db;margin-right:4px"></span>Stale · {n_stale}
      </span>
      <div style="clear:both;height:8px;background:#f3f4f6;border-radius:4px;overflow:hidden;margin-top:8px">
        <div style="display:flex;height:100%">
          <div style="width:{pct_nos:.1f}%;background:#2563eb;border-radius:4px 0 0 4px"></div>
          <div style="width:{pct_onie:.1f}%;background:#f59e0b"></div>
        </div>
      </div>
    </div>
    """, unsafe_allow_html=True)

    # Filter tabs
    filter_tab = st.radio("", ["All", "NOS", "ONIE"], horizontal=True,
                          key="lse_filter", label_visibility="collapsed")

    # SSH check + optional fabric switch MAC table correlation
    con = get_db()
    switches = [dict(s) for s in con.execute("SELECT * FROM fabric_switches").fetchall()]
    ledger   = [dict(e) for e in con.execute("SELECT * FROM ledger WHERE status='ok'").fetchall()]
    con.close()

    ledger_by_mac = {norm_id(e["node_id"]): e for e in ledger}

    # Filter leases
    filtered = leases
    if filter_tab == "NOS":
        filtered = [l for l in leases if l["stage"] in ("sonic", "ocnos", "nos")]
    elif filter_tab == "ONIE":
        filtered = [l for l in leases if l["stage"] == "onie"]

    if not filtered:
        st.info("No leases match this filter." if leases else
                "No active leases. Connect a switch to the fabric switch and power it on.")
    else:
        # Check SSH reachability in parallel
        def check_ssh(lease):
            return lease["ip"], ssh_port_open(lease["ip"], timeout=2)

        with st.spinner("Checking SSH reachability…"):
            with ThreadPoolExecutor(16) as ex:
                ssh_results = dict(ex.map(lambda l: check_ssh(l), filtered))

        # Verify-all button
        col_srch, col_vrf = st.columns([3, 1])
        with col_vrf:
            verify_all = st.button("Verify all reachable", type="primary", key="lse_verify_all")

        if verify_all and switches:
            sw = switches[0]
            nos = "sonic"
            user = sw.get("ssh_user", "admin")
            pwd  = sw.get("ssh_pass", "")
            reachable_ips = [ip for ip, ok in ssh_results.items() if ok]
            if reachable_ips:
                prog = st.progress(0, text="Verifying…")
                results = []
                with ThreadPoolExecutor(8) as ex:
                    futs = {ex.submit(verify_switch, ip, nos, user, pwd): ip for ip in reachable_ips}
                    for i, fut in enumerate(as_completed(futs), 1):
                        results.append(fut.result())
                        prog.progress(i / len(futs), text=f"Verified {i}/{len(futs)}…")
                prog.empty()
                st.success(f"Verified {len(results)} switches. Check Orders to save results to an order.")

        # Leases table
        rows_html = ""
        for lease in filtered:
            ip = lease["ip"]
            ssh_ok = ssh_results.get(ip, False)
            stage_b = stage_badge(lease["stage"])
            ssh_b   = ssh_badge(ssh_ok, lease["stage"])
            hostname = lease["hostname"]
            # Port lookup (from session state if available)
            port_cell = "—"
            verify_btn = ""
            if ssh_ok:
                verify_btn = f'<button style="font-size:12px;padding:4px 10px;border:1px solid #d1d5db;border-radius:5px;background:white;color:#374151;cursor:pointer">Verify</button>'
            rows_html += f"""
            <tr>
              <td class="mono">{ip}</td>
              <td class="mono" style="font-size:12px">{lease['mac']}</td>
              <td>{stage_b}</td>
              <td style="font-size:13px">{hostname}</td>
              <td style="font-size:12px;color:#6b7280">{port_cell}</td>
              <td style="font-size:12px;color:#6b7280">{lease['expires_in']}</td>
              <td style="font-size:13px">{ssh_b}</td>
            </tr>"""

        st.markdown(f"""
        <table class="apt">
          <thead><tr>
            <th>IP address</th><th>MAC</th><th>Stage</th>
            <th>Hostname</th><th>Port</th><th>Expires in</th><th>SSH</th>
          </tr></thead>
          <tbody>{rows_html}</tbody>
        </table>""", unsafe_allow_html=True)

        st.markdown("""
        <div style="font-size:12px;color:#9ca3af;padding:12px 0">
          Verify runs <code>show platform syseeprom</code> before <code>show version</code>
          and saves serial, part number and base MAC to the open order.
        </div>""", unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Orders
# ══════════════════════════════════════════════════════════════════════════════
elif st.session_state.page == "Orders":
    top_bar("Provisioning · customer orders and verified switches", "Orders")

    con = get_db()
    switches = [dict(s) for s in con.execute("SELECT * FROM fabric_switches").fetchall()]
    all_orders = [dict(o) for o in con.execute(
        "SELECT o.*, f.name AS fab_name FROM orders o JOIN fabric_switches f ON f.id=o.fabric_id ORDER BY o.created_at DESC"
    ).fetchall()]
    all_ledger = [dict(e) for e in con.execute("SELECT * FROM ledger").fetchall()]
    con.close()

    # Split: left = order list, right = new order form
    col_list, col_new = st.columns([3, 2])

    with col_new:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:12px">New order</div>',
                    unsafe_allow_html=True)
        if not switches:
            st.info("Register a fabric switch first.")
        else:
            sw_map = {s["name"]: s for s in switches}
            customer = st.text_input("Customer", placeholder="Customer name", key="ord_cust")
            qty      = st.number_input("Quantity", min_value=0, step=1, key="ord_qty")
            po       = st.text_input("PO number", placeholder="PO-", key="ord_po")
            so       = st.text_input("SO number", placeholder="SO-", key="ord_so")
            nos_type = st.selectbox("NOS", ["SONIC", "OcNOS"], key="ord_nos")
            hardware = st.selectbox("Hardware", ["S6301-56ST", "S9510-28DC", "S9502-12SM-8HON"],
                                    key="ord_hw")
            if st.button("Create order", type="primary", use_container_width=True, key="ord_create"):
                if not customer:
                    st.error("Customer name required.")
                else:
                    con = get_db()
                    con.execute(
                        """INSERT INTO orders
                           (fabric_id, customer, customer_po, so, qty, nos_type,
                            switch_user, switch_pass, hardware)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (switches[0]["id"], customer, po, so, int(qty),
                         nos_type.lower(), "admin", "YourPaSsWoRd", hardware),
                    )
                    con.commit()
                    con.close()
                    st.success("Order created.")
                    st.rerun()

    with col_list:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">All orders</div>'
                    '<div style="font-size:12px;color:#6b7280;margin-bottom:12px">Select an order to see its switches</div>',
                    unsafe_allow_html=True)

        if not all_orders:
            st.info("No orders yet.")
        else:
            # Build order list table
            rows_html = ""
            for o in all_orders:
                entries = [e for e in all_ledger if e["order_id"] == o["id"]]
                n_ok = sum(1 for e in entries if e["status"] == "ok")
                qty  = o["qty"] or 0
                pct  = (n_ok / qty * 100) if qty > 0 else 0
                so_lbl = o.get("so") or "—"
                po_lbl = o.get("customer_po") or "—"
                nos_lbl = (o.get("nos_type") or "sonic").upper()
                if n_ok >= qty and qty > 0:
                    status_b = '<span class="badge bg">Complete</span>'
                elif n_ok > 0:
                    status_b = '<span class="badge bb">In progress</span>'
                else:
                    status_b = '<span class="badge bgr">Not started</span>'
                bar = f'<div class="ob"><div class="ob-bg"><div class="ob-fill" style="width:{pct:.0f}%"></div></div><div class="ob-lbl">{n_ok} / {qty}</div></div>'
                is_sel = st.session_state.get("sel_order") == o["id"]
                row_bg = "background:#eff6ff;" if is_sel else ""
                rows_html += f"""
                <tr style="{row_bg}cursor:pointer">
                  <td><strong style="color:#2563eb">{so_lbl}</strong></td>
                  <td style="font-size:13px">{o['customer'] or '—'}</td>
                  <td class="mono" style="font-size:12px">{po_lbl}</td>
                  <td><span class="badge bi" style="font-size:11px">{nos_lbl}</span></td>
                  <td style="min-width:120px">{bar}</td>
                  <td>{status_b}</td>
                </tr>"""

            st.markdown(f"""
            <table class="apt">
              <thead><tr>
                <th>Order</th><th>Customer</th><th>PO</th>
                <th>NOS</th><th>Verified</th><th>Status</th>
              </tr></thead>
              <tbody>{rows_html}</tbody>
            </table>""", unsafe_allow_html=True)

            # Order selector
            order_opts = {f"{o.get('so') or 'SO-'+str(o['id'])} · {o['customer']}": o for o in all_orders}
            sel_label = st.selectbox("View order details", list(order_opts.keys()),
                                     key="ord_detail_sel", label_visibility="collapsed")
            sel_order = order_opts[sel_label]
            st.session_state["sel_order"] = sel_order["id"]

    # ── Selected order detail ─────────────────────────────────────────────────
    if "sel_order" in st.session_state:
        st.divider()
        o = next((x for x in all_orders if x["id"] == st.session_state["sel_order"]), None)
        if o:
            entries = [e for e in all_ledger if e["order_id"] == o["id"]]
            n_ok  = sum(1 for e in entries if e["status"] == "ok")
            qty   = o["qty"] or 0
            nos   = o.get("nos_type", "sonic")
            user  = o.get("switch_user", "admin")
            pwd   = o.get("switch_pass", "YourPaSsWoRd")

            st.markdown(f"""
            <div style="font-size:12px;color:#6b7280;margin-bottom:2px">
              {o['customer']} · {o.get('customer_po') or '—'} · {nos.upper()} on {o.get('hardware') or 'S6301-56ST'}
            </div>
            <div style="font-size:1.3rem;font-weight:700;color:#111827;margin-bottom:4px">
              {o.get('so') or 'SO-'+str(o['id'])}
              <span style="font-size:14px;font-weight:400;color:#6b7280">
                · {n_ok} of {qty} verified
              </span>
            </div>
            """, unsafe_allow_html=True)

            scan_key = f"scan_{o['id']}"
            bc1, bc2, bc3 = st.columns([2, 2, 4])

            if bc1.button("⬇ Download CSV", key=f"dl_{o['id']}"):
                csv_data = build_csv(entries, o)
                fname = f"provision_{o.get('customer_po') or o['id']}_{datetime.now().strftime('%Y%m%d')}.csv"
                st.download_button("Download", data=csv_data, file_name=fname,
                                   mime="text/csv", key=f"dl2_{o['id']}")

            if bc2.button(f"Scan {PROVISIONING_SUBNET} and verify", type="primary", key=f"scan_btn_{o['id']}"):
                with st.spinner(f"Scanning {PROVISIONING_SUBNET}…"):
                    try:
                        found = scan_subnet()
                        st.session_state[scan_key] = found
                    except Exception as e:
                        st.error(f"Scan failed: {e}")

            if scan_key in st.session_state:
                found = st.session_state[scan_key]
                if found:
                    bc3.write(f"Found **{len(found)}** host(s): " + ", ".join(f"`{ip}`" for ip in found))
                    if st.button("✅ Verify all", type="primary", key=f"verify_btn_{o['id']}"):
                        prog = st.progress(0, text="Verifying…")
                        results = []
                        with ThreadPoolExecutor(8) as ex:
                            futs = {ex.submit(verify_switch, ip, nos, user, pwd): ip for ip in found}
                            for i, fut in enumerate(as_completed(futs), 1):
                                results.append(fut.result())
                                prog.progress(i / len(futs), text=f"Verified {i}/{len(futs)}…")
                        prog.empty()
                        con = get_db()
                        for r in results:
                            con.execute("""
                                INSERT INTO ledger
                                  (order_id, node_id, serial, ip, status, errors,
                                   outputs, nos_version, part_number, uptime_seconds,
                                   verified_at, run_start)
                                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                                ON CONFLICT(order_id, node_id) DO UPDATE SET
                                  serial=excluded.serial, ip=excluded.ip,
                                  status=excluded.status, errors=excluded.errors,
                                  outputs=excluded.outputs,
                                  nos_version=excluded.nos_version,
                                  part_number=excluded.part_number,
                                  uptime_seconds=excluded.uptime_seconds,
                                  verified_at=excluded.verified_at,
                                  run_start=excluded.run_start
                            """, (
                                o["id"], r["node_id"] or r["ip"],
                                r["serial"], r["ip"], r["status"], r["errors"],
                                json.dumps(r["outputs"]),
                                r.get("nos_version", ""), r.get("part_number", ""),
                                r["uptime_seconds"], r["verified_at"], r["run_start"],
                            ))
                        con.commit()
                        con.close()
                        st.rerun()
                else:
                    bc3.warning("No SSH-open hosts found.")

            # Switches table
            if entries:
                rows_html = ""
                for i, e in enumerate(sorted(entries, key=lambda x: x["ip"]), 1):
                    result_b = ('<span class="badge bg">Passed</span>' if e["status"] == "ok"
                                else '<span class="badge br">Failed</span>' if e["status"] == "failed"
                                else '<span class="badge by">Incomplete</span>')
                    rows_html += f"""
                    <tr>
                      <td style="color:#9ca3af">{i}</td>
                      <td style="font-size:13px">{e['serial'] or '—'}</td>
                      <td style="font-size:13px">{e.get('part_number') or '—'}</td>
                      <td class="mono" style="font-size:12px">{fmt_mac(e['node_id']) if e['node_id'] else '—'}</td>
                      <td style="font-size:13px">{e.get('nos_version') or '—'}</td>
                      <td class="mono" style="font-size:12px">{e['ip']}</td>
                      <td>{(e.get('verified_at') or '')[-8:][:5]}</td>
                      <td>{result_b}</td>
                    </tr>"""
                st.markdown(f"""
                <table class="apt">
                  <thead><tr>
                    <th>#</th><th>Serial number</th><th>Part number</th>
                    <th>Base MAC</th><th>NOS version</th><th>IP address</th>
                    <th>Verified</th><th>Result</th>
                  </tr></thead>
                  <tbody>{rows_html}</tbody>
                </table>""", unsafe_allow_html=True)

                note = f"{qty - n_ok} switches still to verify. Scan checks every lease in the pool, skips ones already in an order, and adds the rest here."
                st.markdown(f'<div style="font-size:12px;color:#6b7280;padding:10px 0">{note}</div>',
                            unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Summary
# ══════════════════════════════════════════════════════════════════════════════
elif st.session_state.page == "Summary":
    top_bar("Provisioning · results across all orders", "Summary")

    hcol, ecol = st.columns([4, 1])
    with ecol:
        st.write("")

    con = get_db()
    switches = [dict(s) for s in con.execute("SELECT * FROM fabric_switches").fetchall()]
    orders   = [dict(o) for o in con.execute("SELECT * FROM orders").fetchall()]
    ledger   = [dict(e) for e in con.execute("SELECT * FROM ledger ORDER BY verified_at DESC").fetchall()]
    con.close()

    n_verified = sum(1 for e in ledger if e["status"] == "ok")
    n_orders_open = sum(1 for o in orders if
                        sum(1 for e in ledger if e["order_id"] == o["id"] and e["status"] == "ok")
                        < (o["qty"] or 0))
    n_failed = sum(1 for e in ledger if e["status"] == "failed")

    # Stat cards
    c1, c2, c3, c4 = st.columns(4)
    c1.markdown(f"""
    <div class="sc">
      <div class="lbl">Switches verified</div>
      <div class="val">{n_verified}</div>
      <div class="sub">{sum(1 for e in ledger if e["status"]=="ok" and "sonic" in (e.get("nos_version") or "").lower())} SONiC · {sum(1 for e in ledger if e["status"]=="ok" and "ocnos" in (e.get("nos_version") or "").lower())} OcNOS</div>
    </div>""", unsafe_allow_html=True)
    c2.markdown(f"""
    <div class="sc">
      <div class="lbl">Orders</div>
      <div class="val">{n_orders_open} <span style="font-size:1rem;color:#9ca3af;font-weight:400">open</span></div>
      <div class="sub">{len(orders) - n_orders_open} completed</div>
    </div>""", unsafe_allow_html=True)
    # Avg time (run_start → verified_at)
    times = []
    for e in ledger:
        if e["status"] == "ok" and e.get("run_start") and e.get("verified_at"):
            try:
                t1 = datetime.fromisoformat(e["run_start"])
                t2 = datetime.fromisoformat(e["verified_at"])
                times.append((t2 - t1).total_seconds())
            except Exception:
                pass
    avg_min = int(sum(times) / len(times) / 60) if times else 0
    c3.markdown(f"""
    <div class="sc">
      <div class="lbl">Verify time</div>
      <div class="val">{avg_min} <span style="font-size:1rem;color:#9ca3af;font-weight:400">min</span></div>
      <div class="sub">Average per switch (SSH verify only)</div>
    </div>""", unsafe_allow_html=True)
    c4.markdown(f"""
    <div class="sc">
      <div class="lbl">Failed verifications</div>
      <div class="val">{n_failed}</div>
      <div class="sub">{sum(1 for e in ledger if e["status"]=="ok") - n_failed} passed overall</div>
    </div>""", unsafe_allow_html=True)

    st.write("")

    col_nos, col_recent = st.columns([1, 2])

    with col_nos:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">By NOS</div>'
                    '<div style="font-size:12px;color:#6b7280;margin-bottom:12px">Verified switches and average verify time</div>',
                    unsafe_allow_html=True)

        sonic_ok  = [e for e in ledger if e["status"] == "ok" and "sonic" in (e.get("nos_version") or "").lower()]
        ocnos_ok  = [e for e in ledger if e["status"] == "ok" and "ocnos" in (e.get("nos_version") or "").lower()]
        other_ok  = [e for e in ledger if e["status"] == "ok" and e not in sonic_ok and e not in ocnos_ok]

        def avg_t(lst):
            ts = []
            for e in lst:
                if e.get("run_start") and e.get("verified_at"):
                    try:
                        ts.append((datetime.fromisoformat(e["verified_at"]) -
                                   datetime.fromisoformat(e["run_start"])).total_seconds())
                    except Exception:
                        pass
            return f"{int(sum(ts)/len(ts)/60)} min" if ts else "—"

        def order_count(lst):
            return len({e["order_id"] for e in lst})

        rows = [
            ("SONiC", len(sonic_ok), order_count(sonic_ok), avg_t(sonic_ok)),
            ("OcNOS", len(ocnos_ok), order_count(ocnos_ok), avg_t(ocnos_ok)),
        ]
        if other_ok:
            rows.append(("Other", len(other_ok), order_count(other_ok), avg_t(other_ok)))

        total_ok = n_verified
        rows_html = "".join(
            f"<tr><td>{r[0]}</td><td style='text-align:right'>{r[1]}</td>"
            f"<td style='text-align:right'>{r[2]}</td>"
            f"<td style='text-align:right'>{r[3]}</td></tr>"
            for r in rows
        )
        rows_html += f"<tr style='font-weight:600;border-top:2px solid #e5e7eb'><td>Total</td><td style='text-align:right'>{total_ok}</td><td style='text-align:right'>{len(orders)}</td><td style='text-align:right'>{avg_min} min</td></tr>"
        st.markdown(f"""
        <table class="apt">
          <thead><tr><th>NOS</th><th style="text-align:right">Switches</th>
            <th style="text-align:right">Orders</th><th style="text-align:right">Avg time</th>
          </tr></thead>
          <tbody>{rows_html}</tbody>
        </table>""", unsafe_allow_html=True)

    with col_recent:
        st.markdown('<div style="font-size:15px;font-weight:600;color:#111827;margin-bottom:4px">Recent verifications</div>'
                    '<div style="font-size:12px;color:#6b7280;margin-bottom:12px">Every run, newest first, from the ledger table</div>',
                    unsafe_allow_html=True)

        order_map = {o["id"]: o for o in orders}
        recent = ledger[:20]

        if recent:
            rows_html = ""
            for e in recent:
                o  = order_map.get(e["order_id"], {})
                ts = (e.get("verified_at") or "")[-8:][:5]
                result_b = ('<span class="badge bg">Passed</span>' if e["status"] == "ok"
                            else '<span class="badge br">Failed · ' + (e.get("errors") or "")[:30] + '</span>'
                            if e["status"] == "failed"
                            else '<span class="badge by">Incomplete</span>')
                rows_html += f"""
                <tr>
                  <td style="font-size:13px;color:#6b7280">{ts}</td>
                  <td style="font-size:12px">{o.get('so') or 'SO-'+str(e['order_id'])}</td>
                  <td style="font-size:12px">{e['serial'] or '—'}</td>
                  <td class="mono" style="font-size:11px">{fmt_mac(e['node_id']) if e['node_id'] else '—'}</td>
                  <td style="font-size:12px">{e.get('nos_version') or '—'}</td>
                  <td>{result_b}</td>
                </tr>"""
            st.markdown(f"""
            <table class="apt">
              <thead><tr>
                <th>Time</th><th>Order</th><th>Serial</th>
                <th>Base MAC</th><th>NOS</th><th>Result</th>
              </tr></thead>
              <tbody>{rows_html}</tbody>
            </table>""", unsafe_allow_html=True)

            # Export button
            if st.button("Export ledger CSV", key="sum_export"):
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["Time", "Order", "Serial", "Base MAC", "NOS", "IP", "Status", "Errors"])
                for e in ledger:
                    o = order_map.get(e["order_id"], {})
                    w.writerow([
                        (e.get("verified_at") or "")[:19],
                        o.get("so") or str(e["order_id"]),
                        e["serial"], fmt_mac(e["node_id"]) if e["node_id"] else "",
                        e.get("nos_version", ""), e["ip"], e["status"],
                        e.get("errors", ""),
                    ])
                st.download_button("⬇ Download ledger.csv", data=buf.getvalue(),
                                   file_name=f"ledger_{datetime.now().strftime('%Y%m%d')}.csv",
                                   mime="text/csv", key="sum_dl")
        else:
            st.info("No verifications yet.")
