"""AutoProvision V4 — cloud dashboard (runs on Contabo VPS)."""
from __future__ import annotations

import json
import re
import socket
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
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

# ── Paths ──────────────────────────────────────────────────────────────────────
PROJECT = Path(__file__).parent
DB_PATH = PROJECT / "autoprovision.db"

# ── Database ───────────────────────────────────────────────────────────────────
def get_db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    con = get_db()
    con.executescript("""
        CREATE TABLE IF NOT EXISTS fabric_switches (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT NOT NULL,
            wg_ip       TEXT NOT NULL UNIQUE,
            ssh_user    TEXT NOT NULL DEFAULT 'admin',
            ssh_pass    TEXT NOT NULL DEFAULT '',
            location    TEXT DEFAULT '',
            added_at    TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS device_registry (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            fabric_id   INTEGER REFERENCES fabric_switches(id),
            node_id     TEXT NOT NULL,
            serial      TEXT NOT NULL DEFAULT '',
            added_at    TEXT DEFAULT (datetime('now')),
            UNIQUE(fabric_id, node_id)
        );

        CREATE TABLE IF NOT EXISTS orders (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            fabric_id       INTEGER REFERENCES fabric_switches(id),
            customer        TEXT DEFAULT '',
            customer_po     TEXT DEFAULT '',
            so              TEXT DEFAULT '',
            part_number     TEXT DEFAULT '',
            license_ac      TEXT DEFAULT '',
            qty             INTEGER DEFAULT 0,
            provision_date  TEXT DEFAULT '',
            activate_code   TEXT DEFAULT '',
            notes           TEXT DEFAULT '',
            created_at      TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS ledger (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id        INTEGER REFERENCES orders(id),
            node_id         TEXT NOT NULL,
            serial          TEXT DEFAULT '',
            ip              TEXT DEFAULT '',
            status          TEXT DEFAULT 'pending',
            errors          TEXT DEFAULT '',
            outputs         TEXT DEFAULT '{}',
            uptime_seconds  INTEGER,
            verified_at     TEXT,
            run_start       TEXT,
            UNIQUE(order_id, node_id)
        );
    """)
    con.commit()
    con.close()


init_db()

# ── SSH helpers ────────────────────────────────────────────────────────────────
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


def norm_id(s: str) -> str:
    return re.sub(r"[^0-9A-F]", "", str(s or "").upper())


# ── Sidebar ────────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## 🔌 AutoProvision V4")
    st.caption("Cloud provisioning dashboard")
    st.divider()
    page = st.radio(
        "nav",
        ["🏠  Overview", "➕  Register Switch", "🔀  Fabric Switch", "📦  Orders", "📋  Summary"],
        label_visibility="collapsed",
    )

# ══ PAGE: Overview ═════════════════════════════════════════════════════════════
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

    # Tailscale status
    st.divider()
    st.subheader("Tailscale network")
    ts_out = subprocess.run(["tailscale", "status"], capture_output=True, text=True).stdout
    if ts_out:
        st.code(ts_out, language="text")
    else:
        st.warning("Tailscale not running on this server.")

# ══ PAGE: Register Switch ══════════════════════════════════════════════════════
elif page == "➕  Register Switch":
    st.title("Register Fabric Switch")
    st.caption("Add an AS4630 or any fabric switch accessible via Tailscale.")

    with st.form("register_switch"):
        c1, c2 = st.columns(2)
        name     = c1.text_input("Switch name", placeholder="AS4630-Site-1")
        location = c2.text_input("Location", placeholder="Dublin DC, Rack 3")
        wg_ip    = c1.text_input("Tailscale IP", placeholder="100.x.x.x")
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
                    (name, wg_ip, ssh_user, ssh_pass, location)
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

    sw_map = {s["name"]: dict(s) for s in switches}
    sel_name = st.selectbox("Select fabric switch", list(sw_map.keys()))
    sw = sw_map[sel_name]

    reachable = ssh_port_open(sw["wg_ip"])
    st.caption(f"WireGuard IP: `{sw['wg_ip']}` — {'🟢 reachable' if reachable else '🔴 unreachable'}")

    if not reachable:
        st.error("Switch unreachable via WireGuard. Check the tunnel.")
        st.stop()

    if st.button("🔍 Scan fabric switch", type="primary"):
        with st.spinner(f"SSH → {sw['wg_ip']}…"):
            try:
                mac_out  = ssh_exec(sw["wg_ip"], sw["ssh_user"], sw["ssh_pass"], "show mac address-table")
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

# ══ PAGE: Orders ═══════════════════════════════════════════════════════════════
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
            notes    = st.text_area("Notes", height=60)
            if st.form_submit_button("Create order", type="primary"):
                con = get_db()
                con.execute(
                    """INSERT INTO orders
                       (fabric_id, customer, customer_po, so, part_number, license_ac, qty, notes)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (sw_map[sw_sel]["id"], customer, po, so, part_num, lic_ac, int(qty), notes),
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
    else:
        for o in orders:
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
                con = get_db()
                entries = con.execute(
                    "SELECT * FROM ledger WHERE order_id=?", (o["id"],)
                ).fetchall()
                con.close()
                n_ok = sum(1 for e in entries if e["status"] == "ok")
                st.caption(f"**{n_ok} / {o['qty'] or '?'} verified** · {len(entries)} in ledger")

# ══ PAGE: Summary ══════════════════════════════════════════════════════════════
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
            {"Node ID": e["node_id"], "Serial": e["serial"], "IP": e["ip"],
             "Status": e["status"], "Verified at": (e["verified_at"] or "")[:19]}
            for e in sorted(entries, key=lambda x: x["verified_at"] or "", reverse=True)[:20]
        ]
        st.dataframe(rows, hide_index=True, use_container_width=True)
