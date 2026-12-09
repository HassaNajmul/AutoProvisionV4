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

# ── Paths / constants ──────────────────────────────────────────────────────────
PROJECT             = Path(__file__).parent
DB_PATH             = PROJECT / "autoprovision.db"
ZTP_DIR             = Path("/var/www/html/ztp")
DNSMASQ_CONF        = Path("/etc/dnsmasq.d/ztp.conf")
LEASES_FILE         = Path("/var/lib/misc/dnsmasq.leases")
ZTP_BASE_URL        = "http://10.10.0.1/ztp"
PROVISIONING_SUBNET = "192.168.50.0/24"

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


def ssh_exec(ip: str, user: str, password: str, command: str, timeout: int = 30) -> str:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(ip, username=user, password=password, timeout=timeout,
                   allow_agent=False, look_for_keys=False)
    try:
        _, stdout, stderr = client.exec_command(command, timeout=timeout)
        return stdout.read().decode(errors="replace") + stderr.read().decode(errors="replace")
    finally:
        client.close()


def _run_cmd(client: paramiko.SSHClient, cmd: str, timeout: int = 30) -> str:
    """Run one command on an open connection with shutdown_write + idle-poll (SONiC safe)."""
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


def norm_id(s: str) -> str:
    return re.sub(r"[^0-9A-F]", "", str(s or "").upper())


# ── Verify helpers ─────────────────────────────────────────────────────────────
def _sonic_outputs(ip: str, user: str, password: str, timeout: int = 60) -> dict:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(ip, username=user, password=password, timeout=timeout,
                   allow_agent=False, look_for_keys=False)
    try:
        # syseeprom MUST come before show version — show version leaves DB state that silences it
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


def _parse_sonic(outputs: dict) -> tuple[str, str, int]:
    """Return (node_id, serial, uptime_seconds)."""
    node_id = serial = ""
    uptime = 0
    for line in outputs.get("syseeprom", "").splitlines():
        if re.search(r"base.?mac", line, re.I):
            m = re.search(r"([0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}", line)
            if m:
                node_id = norm_id(m.group(0))
        if "Serial Number" in line:
            serial = line.split()[-1].strip()
    m = re.search(r"(\d+)\s+day.*?(\d+):(\d+):(\d+)", outputs.get("version", ""), re.I)
    if m:
        d, h, mi, s = map(int, m.groups())
        uptime = d * 86400 + h * 3600 + mi * 60 + s
    return node_id, serial, uptime


def _parse_ocnos(outputs: dict) -> tuple[str, str, int]:
    node_id = serial = ""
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
    return node_id, serial, uptime


def verify_switch(ip: str, nos_type: str, user: str, password: str) -> dict:
    run_start = datetime.now().isoformat()
    if not ssh_port_open(ip, timeout=5):
        return dict(ip=ip, status="failed", errors="SSH port closed",
                    outputs={}, node_id="", serial="", uptime_seconds=0,
                    verified_at=run_start, run_start=run_start)
    try:
        if nos_type == "sonic":
            outputs = _sonic_outputs(ip, user, password)
            node_id, serial, uptime = _parse_sonic(outputs)
        else:
            outputs = _ocnos_outputs(ip, user, password)
            node_id, serial, uptime = _parse_ocnos(outputs)
    except Exception as e:
        return dict(ip=ip, status="failed", errors=str(e),
                    outputs={}, node_id="", serial="", uptime_seconds=0,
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
        verified_at=datetime.now().isoformat(),
        run_start=run_start,
    )


def scan_subnet(subnet: str = PROVISIONING_SUBNET) -> list[str]:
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
    w.writerow(["Device #", "Node ID", "Serial", "IP", "Status",
                "Output 1", "Output 2", "Verified at",
                "Customer", "PO", "SO", "Part #", "License A/C"])
    for i, e in enumerate(entries, 1):
        out = json.loads(e["outputs"] or "{}")
        vals = list(out.values())
        o1 = vals[0][:300] if vals else ""
        o2 = vals[1][:300] if len(vals) > 1 else ""
        w.writerow([
            i, e["node_id"], e["serial"], e["ip"], e["status"],
            o1, o2, (e["verified_at"] or "")[:19],
            order.get("customer", ""), order.get("customer_po", ""),
            order.get("so", ""), order.get("part_number", ""),
            order.get("license_ac", ""),
        ])
    return buf.getvalue()


# ── Sidebar ────────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## 🔌 AutoProvision V4")
    st.caption("Cloud provisioning dashboard")
    st.divider()
    page = st.radio(
        "nav",
        ["🏠  Overview", "➕  Register Switch", "🔀  Fabric Switch",
         "🖥️  ZTP", "📡  Leases", "📦  Orders", "📋  Summary"],
        label_visibility="collapsed",
    )

# ══ PAGE: Overview ════════════════════════════════════════════════════════════
if page == "🏠  Overview":
    st.title("AutoProvision V4")
    st.caption("Online provisioning — all fabric switches in one place.")

    con = get_db()
    switches = con.execute("SELECT * FROM fabric_switches ORDER BY added_at DESC").fetchall()
    con.close()

    if not switches:
        st.info("No fabric switches registered yet. Use **➕ Register Switch** in the sidebar.")
    else:
        st.subheader(f"{len(switches)} registered fabric switch(es)")

        def probe_switch(sw):
            return dict(sw), ssh_port_open(sw["wg_ip"])

        with st.spinner("Probing switches…"):
            with ThreadPoolExecutor(16) as ex:
                results = list(ex.map(probe_switch, switches))

        cols = st.columns(min(len(results), 3))
        for idx, (sw, reachable) in enumerate(results):
            with cols[idx % 3]:
                with st.container(border=True):
                    st.markdown(f"**{sw['name']}**")
                    st.caption(f"`{sw['wg_ip']}` · {sw['location'] or '—'}")
                    st.markdown("🟢 Online" if reachable else "🔴 Offline")

    st.divider()
    st.subheader("WireGuard tunnel")
    wg_out = subprocess.run(["wg", "show"], capture_output=True, text=True).stdout
    if wg_out:
        st.code(wg_out, language="text")
    else:
        st.warning("WireGuard not running on this server.")

# ══ PAGE: Register Switch ═════════════════════════════════════════════════════
elif page == "➕  Register Switch":
    st.title("Register Fabric Switch")
    st.caption("Add an AS4630 or any fabric switch accessible via WireGuard.")

    with st.form("register_switch"):
        c1, c2 = st.columns(2)
        name     = c1.text_input("Switch name", placeholder="AS4630-Site-1")
        location = c2.text_input("Location", placeholder="Dublin DC, Rack 3")
        wg_ip    = c1.text_input("WireGuard IP", placeholder="10.10.0.x")
        ssh_user = c2.text_input("SSH username", value="admin")
        ssh_pass = c1.text_input("SSH password", type="password")
        submitted = st.form_submit_button("Register", type="primary", use_container_width=True)

    if submitted:
        if not name or not wg_ip:
            st.error("Name and WireGuard IP are required.")
        else:
            try:
                con = get_db()
                con.execute(
                    "INSERT INTO fabric_switches (name, wg_ip, ssh_user, ssh_pass, location) VALUES (?,?,?,?,?)",
                    (name, wg_ip, ssh_user, ssh_pass, location),
                )
                con.commit()
                con.close()
                st.success(f"✅ Registered **{name}** at `{wg_ip}`")
                st.rerun()
            except sqlite3.IntegrityError:
                st.error(f"WireGuard IP {wg_ip} is already registered.")

    con = get_db()
    switches = con.execute("SELECT * FROM fabric_switches ORDER BY added_at DESC").fetchall()
    con.close()
    if switches:
        st.divider()
        st.subheader("Registered switches")
        st.dataframe(
            [{"Name": s["name"], "WireGuard IP": s["wg_ip"], "Location": s["location"],
              "SSH User": s["ssh_user"], "Added": s["added_at"][:10]}
             for s in switches],
            hide_index=True, use_container_width=True,
        )
        if st.button("🗑 Delete selected switch", key="del_sw"):
            st.info("Select a switch row above, then confirm deletion here (coming soon).")

# ══ PAGE: Fabric Switch ════════════════════════════════════════════════════════
elif page == "🔀  Fabric Switch":
    st.title("Fabric Switch")

    con = get_db()
    switches = con.execute("SELECT * FROM fabric_switches").fetchall()
    con.close()

    if not switches:
        st.info("Register a fabric switch first.")
        st.stop()

    sw_map   = {s["name"]: dict(s) for s in switches}
    sel_name = st.selectbox("Select fabric switch", list(sw_map.keys()))
    sw       = sw_map[sel_name]

    reachable = ssh_port_open(sw["wg_ip"])
    st.caption(f"WireGuard IP: `{sw['wg_ip']}` — {'🟢 reachable' if reachable else '🔴 unreachable'}")

    if not reachable:
        st.error("Switch unreachable via WireGuard. Check the tunnel.")
        st.stop()

    if st.button("🔍 Scan fabric switch", type="primary"):
        with st.spinner(f"SSH → {sw['wg_ip']}…"):
            try:
                mac_out  = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"], "show mac")
                lldp_out = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"], "show lldp neighbors")
                intf_out = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"], "show interfaces status")
                st.session_state["fab_scan"] = {
                    "mac": mac_out, "lldp": lldp_out, "intf": intf_out,
                    "time": datetime.now().strftime("%H:%M:%S"), "sw": sel_name,
                }
            except Exception as e:
                st.error(f"SSH failed: {e}")

    if "fab_scan" in st.session_state and st.session_state["fab_scan"]["sw"] == sel_name:
        scan = st.session_state["fab_scan"]
        st.caption(f"Last scan: {scan['time']}")
        t1, t2, t3 = st.tabs(["MAC table", "LLDP neighbors", "Interface status"])
        with t1:
            st.code(scan["mac"], language="text")
        with t2:
            st.code(scan["lldp"], language="text")
        with t3:
            st.code(scan["intf"], language="text")

# ══ PAGE: ZTP ════════════════════════════════════════════════════════════════
elif page == "🖥️  ZTP":
    st.title("ZTP Control")
    st.caption("Select the OS image to provision. Updates dnsmasq option 114 and restarts the service.")

    # dnsmasq status
    svc = subprocess.run(["systemctl", "is-active", "dnsmasq"], capture_output=True, text=True)
    is_active = svc.stdout.strip() == "active"
    col_s1, col_s2, _ = st.columns([1, 1, 4])
    col_s1.markdown(f"**dnsmasq:** {'🟢 running' if is_active else '🔴 stopped'}")
    if col_s2.button("Restart dnsmasq"):
        r = subprocess.run(["systemctl", "restart", "dnsmasq"], capture_output=True, text=True)
        st.success("Restarted.") if r.returncode == 0 else st.error(r.stderr)
        st.rerun()

    # Current image from option 114
    current_image = ""
    if DNSMASQ_CONF.exists():
        for line in DNSMASQ_CONF.read_text().splitlines():
            if "dhcp-option-force" in line and "114" in line:
                current_image = line.split(",")[-1].strip().split("/")[-1]
    if current_image:
        st.info(f"Currently provisioning: **{current_image}**")
    else:
        st.warning("No image set in dnsmasq (option 114 missing).")

    # Image selector
    if not ZTP_DIR.exists():
        st.error(f"ZTP directory not found: {ZTP_DIR}")
        st.stop()

    images = sorted([
        f.name for f in ZTP_DIR.iterdir()
        if f.is_file() and not f.name.startswith(".")
    ])

    if not images:
        st.warning("No images found in ZTP directory.")
    else:
        default_idx = images.index(current_image) if current_image in images else 0
        selected = st.selectbox("Select image", images, index=default_idx)
        if st.button("✅ Apply & Restart dnsmasq", type="primary"):
            new_url = f"{ZTP_BASE_URL}/{selected}"
            if DNSMASQ_CONF.exists():
                conf = DNSMASQ_CONF.read_text()
                conf = re.sub(
                    r"dhcp-option-force=tag:onie,114,.*",
                    f"dhcp-option-force=tag:onie,114,{new_url}",
                    conf,
                )
                if "114" not in conf:
                    conf += f"\ndhcp-option-force=tag:onie,114,{new_url}\n"
            else:
                conf = (
                    "interface=wg0\n"
                    "dhcp-range=192.168.50.100,192.168.50.200,12h\n"
                    "dhcp-userclass=set:onie,onie_dhcp_user_class\n"
                    f"dhcp-option-force=tag:onie,114,{new_url}\n"
                    "log-dhcp\nport=0\nbind-interfaces\n"
                )
            DNSMASQ_CONF.write_text(conf)
            r = subprocess.run(["systemctl", "restart", "dnsmasq"], capture_output=True, text=True)
            if r.returncode == 0:
                st.success(f"✅ dnsmasq restarted — now provisioning **{selected}**")
                st.rerun()
            else:
                st.error(f"systemctl restart failed:\n{r.stderr}")

    # Image library
    st.divider()
    st.subheader("Image library")
    rows = []
    for f in sorted(ZTP_DIR.iterdir()):
        if f.is_file() and not f.name.startswith("."):
            size_mb = f.stat().st_size / (1024 * 1024)
            rows.append({
                "File": f.name,
                "Size (MB)": f"{size_mb:.0f}",
                "Active": "✅" if f.name == current_image else "",
            })
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)

# ══ PAGE: Leases ═════════════════════════════════════════════════════════════
elif page == "📡  Leases":
    st.title("DHCP Leases")
    st.caption(f"Active leases from dnsmasq on this VPS ({PROVISIONING_SUBNET}).")

    if st.button("🔄 Refresh"):
        st.rerun()

    if not LEASES_FILE.exists():
        st.warning(f"Leases file not found: {LEASES_FILE}")
        st.stop()

    raw = LEASES_FILE.read_text().strip()
    if not raw:
        st.info("No active leases yet. Connect a switch to the fabric switch and power it on.")
    else:
        rows = []
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            expiry_ts, mac, ip, hostname = parts[0], parts[1], parts[2], parts[3]
            try:
                expiry_dt = datetime.fromtimestamp(int(expiry_ts))
                mins_left = int((expiry_dt - datetime.now()).total_seconds() / 60)
                expiry_str = f"{expiry_dt.strftime('%H:%M:%S')} ({mins_left}m left)"
            except Exception:
                expiry_str = expiry_ts
            rows.append({
                "IP":       ip,
                "MAC":      mac.upper(),
                "Hostname": hostname if hostname != "*" else "—",
                "Expires":  expiry_str,
                "SSH":      "🟢" if ssh_port_open(ip) else "🔴",
            })
        st.dataframe(rows, hide_index=True, use_container_width=True)
        st.caption(f"{len(rows)} active lease(s)")

# ══ PAGE: Orders ══════════════════════════════════════════════════════════════
elif page == "📦  Orders":
    st.title("Orders")

    con = get_db()
    switches = con.execute("SELECT * FROM fabric_switches").fetchall()
    con.close()

    if not switches:
        st.info("Register a fabric switch first.")
        st.stop()

    sw_map = {s["name"]: dict(s) for s in switches}

    with st.expander("➕ New order", expanded=False):
        with st.form("new_order"):
            sw_sel   = st.selectbox("Fabric switch", list(sw_map.keys()))
            c1, c2, c3 = st.columns(3)
            customer = c1.text_input("Customer")
            po       = c2.text_input("Customer PO")
            so       = c3.text_input("SO")
            part_num = c1.text_input("Part number")
            lic_ac   = c2.text_input("License A/C")
            qty      = c3.number_input("Qty", min_value=0, step=1)
            nos_type = st.selectbox("NOS type", ["sonic", "ocnos"],
                                    help="SONiC (Enterprise Base/Advanced) or OcNOS")
            cu, cp = st.columns(2)
            sw_user = cu.text_input("Switch SSH user", value="admin")
            sw_pass = cp.text_input("Switch SSH password", type="password",
                                    value="YourPaSsWoRd")
            notes = st.text_area("Notes", height=60)
            if st.form_submit_button("Create order", type="primary"):
                con = get_db()
                con.execute(
                    """INSERT INTO orders
                       (fabric_id, customer, customer_po, so, part_number, license_ac,
                        qty, nos_type, switch_user, switch_pass, notes)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (sw_map[sw_sel]["id"], customer, po, so, part_num, lic_ac,
                     int(qty), nos_type, sw_user, sw_pass, notes),
                )
                con.commit()
                con.close()
                st.success("Order created.")
                st.rerun()

    con = get_db()
    orders = con.execute("""
        SELECT o.*, f.name AS fab_name FROM orders o
        JOIN fabric_switches f ON f.id = o.fabric_id
        ORDER BY o.created_at DESC
    """).fetchall()
    con.close()

    if not orders:
        st.info("No orders yet.")
        st.stop()

    for o in orders:
        o = dict(o)
        with st.expander(
            f"PO#{o['customer_po'] or '—'} · {o['customer'] or '—'} · {o['fab_name']}",
            expanded=False,
        ):
            c1, c2, c3 = st.columns(3)
            c1.metric("Customer", o["customer"] or "—")
            c2.metric("PO", o["customer_po"] or "—")
            c3.metric("SO", o["so"] or "—")
            c1.metric("Part #", o["part_number"] or "—")
            c2.metric("License A/C", o["license_ac"] or "—")
            c3.metric("Qty", o["qty"] or "—")
            st.caption(
                f"NOS: **{o.get('nos_type', 'sonic').upper()}** · "
                f"SSH user: `{o.get('switch_user', 'admin')}`"
            )

            con = get_db()
            entries = [dict(e) for e in con.execute(
                "SELECT * FROM ledger WHERE order_id=? ORDER BY ip", (o["id"],)
            ).fetchall()]
            con.close()

            n_ok = sum(1 for e in entries if e["status"] == "ok")
            st.caption(f"**{n_ok} / {o['qty'] or '?'} verified** · {len(entries)} in ledger")

            # ── Scan & Verify ───────────────────────────────────────────────
            st.divider()
            scan_key = f"scan_{o['id']}"
            col_a, col_b = st.columns(2)

            if col_a.button("🔍 Scan for switches", key=f"scan_btn_{o['id']}"):
                with st.spinner(f"Scanning {PROVISIONING_SUBNET}…"):
                    try:
                        found = scan_subnet()
                        st.session_state[scan_key] = found
                    except Exception as e:
                        st.error(f"Scan failed: {e}")

            if scan_key in st.session_state:
                found = st.session_state[scan_key]
                if found:
                    st.write(
                        f"Found **{len(found)}** host(s): "
                        + ", ".join(f"`{ip}`" for ip in found)
                    )
                else:
                    st.warning("No hosts found with SSH open in provisioning subnet.")

                if found and col_b.button("✅ Verify all", key=f"verify_btn_{o['id']}",
                                          type="primary"):
                    nos  = o.get("nos_type", "sonic")
                    user = o.get("switch_user", "admin")
                    pwd  = o.get("switch_pass", "YourPaSsWoRd")

                    progress = st.progress(0, text="Verifying…")
                    results = []
                    with ThreadPoolExecutor(8) as ex:
                        futs = {ex.submit(verify_switch, ip, nos, user, pwd): ip
                                for ip in found}
                        for i, fut in enumerate(as_completed(futs), 1):
                            results.append(fut.result())
                            progress.progress(i / len(futs),
                                              text=f"Verified {i}/{len(futs)}…")
                    progress.empty()

                    con = get_db()
                    for r in results:
                        con.execute("""
                            INSERT INTO ledger
                              (order_id, node_id, serial, ip, status, errors,
                               outputs, uptime_seconds, verified_at, run_start)
                            VALUES (?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(order_id, node_id) DO UPDATE SET
                              serial=excluded.serial, ip=excluded.ip,
                              status=excluded.status, errors=excluded.errors,
                              outputs=excluded.outputs,
                              uptime_seconds=excluded.uptime_seconds,
                              verified_at=excluded.verified_at,
                              run_start=excluded.run_start
                        """, (
                            o["id"],
                            r["node_id"] or r["ip"],
                            r["serial"], r["ip"], r["status"], r["errors"],
                            json.dumps(r["outputs"]), r["uptime_seconds"],
                            r["verified_at"], r["run_start"],
                        ))
                    con.commit()
                    con.close()
                    st.rerun()

            # ── Results table ───────────────────────────────────────────────
            if entries:
                status_icon = {"ok": "✅", "incomplete": "⚠️",
                               "failed": "❌", "pending": "⏳"}
                rows = [{
                    "IP":       e["ip"],
                    "Node ID":  e["node_id"] or "—",
                    "Serial":   e["serial"] or "—",
                    "Status":   f"{status_icon.get(e['status'], '')} {e['status']}",
                    "Errors":   e["errors"] or "",
                    "Verified": (e["verified_at"] or "")[:19],
                } for e in entries]
                st.dataframe(rows, hide_index=True, use_container_width=True)

                csv_data = build_csv(entries, o)
                fname = (
                    f"provision_{o['customer_po'] or o['id']}_"
                    f"{datetime.now().strftime('%Y%m%d')}.csv"
                )
                st.download_button(
                    "⬇️ Download CSV",
                    data=csv_data,
                    file_name=fname,
                    mime="text/csv",
                    key=f"dl_{o['id']}",
                )

# ══ PAGE: Summary ════════════════════════════════════════════════════════════
elif page == "📋  Summary":
    st.title("Summary")

    con = get_db()
    switches = con.execute("SELECT * FROM fabric_switches").fetchall()
    orders   = con.execute("SELECT * FROM orders").fetchall()
    devices  = con.execute("SELECT * FROM device_registry").fetchall()
    entries  = con.execute("SELECT * FROM ledger").fetchall()
    con.close()

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Fabric switches", len(switches))
    c2.metric("Orders", len(orders))
    c3.metric("Registered devices", len(devices))
    c4.metric("Verified", sum(1 for e in entries if e["status"] == "ok"))

    if entries:
        st.divider()
        st.subheader("Recent verifications")
        rows = [
            {"Node ID":     e["node_id"],
             "Serial":      e["serial"],
             "IP":          e["ip"],
             "Status":      e["status"],
             "Verified at": (e["verified_at"] or "")[:19]}
            for e in sorted(entries, key=lambda x: x["verified_at"] or "", reverse=True)[:20]
        ]
        st.dataframe(rows, hide_index=True, use_container_width=True)
