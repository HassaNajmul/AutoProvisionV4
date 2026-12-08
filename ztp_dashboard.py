"""
ZTP Provisioning Dashboard — Streamlit front-end for provision5.

Run from ~/Documents/AutoProvision/AutoProvisionV2:
    .venv/bin/streamlit run ztp_dashboard.py
"""
import subprocess
from datetime import date
from pathlib import Path

import streamlit as st

# ── Full-window layout (must be the first Streamlit call) ──────────────────────
st.set_page_config(
    page_title="ZTP Provisioning",
    page_icon="🔌",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Settings — read from group_vars/all.yml ────────────────────────────────────
def _load_ansible_cfg():
    try:
        import yaml
        cfg_path = Path(__file__).resolve().parent / "group_vars" / "all.yml"
        return yaml.safe_load(cfg_path.read_text()) or {}
    except Exception:
        return {}

_cfg = _load_ansible_cfg()

IFACE          = str(_cfg.get("ztp_interface",    "enxc8a362cc408d"))
ZTP_IP         = str(_cfg.get("ztp_server_ip",    "192.168.50.1"))
ZTP_DIR        = Path(str(_cfg.get("ztp_web_root", "/var/www/html/ztp")))
PROVISION_HOST = str(_cfg.get("provision_hostname", "provision5"))
PROJECT        = Path(__file__).resolve().parent
PLAYBOOK       = "playbooks/05b_select_ztp_image.yml"
URL_VAR        = "image_url"  # must match the vars_prompt name in 05b_select_ztp_image.yml
IMAGE_EXT      = (".bin", ".img", ".swi", ".tar", ".gz")


def run(cmd: str, timeout: int = 30):
    """Run a shell command, return (rc, combined output)."""
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timed out"


# ── Pre-flight checks ──────────────────────────────────────────────────────────
def checks():
    _, link = run(f"ip -br link show {IFACE}")
    _, addr = run(f"ip -br addr show {IFACE}")
    _, dns = run("systemctl is-active dnsmasq")
    _, web = run("systemctl is-active apache2")
    return {
        "USB link": ("LOWER_UP" in link, link or "interface not found"),
        f"IP {ZTP_IP}": (ZTP_IP in addr, addr or "no address"),
        "dnsmasq": (dns == "active", dns),
        "Apache": (web == "active", web),
    }


# ── Sidebar: settings + quick fixes ────────────────────────────────────────────
with st.sidebar:
    st.header("Quick fixes")
    st.caption("Need passwordless sudo for these commands (see notes).")
    if st.button("Add ZTP IP to adapter", use_container_width=True):
        rc, out = run(f"sudo -n ip addr add {ZTP_IP}/24 dev {IFACE}")
        st.toast("IP added" if rc == 0 else out)
    if st.button("Make IP permanent (nmcli)", use_container_width=True):
        rc, out = run(
            f"nmcli connection modify {IFACE} ipv4.addresses {ZTP_IP}/24 ipv4.method manual"
            f" && nmcli connection up {IFACE}"
        )
        st.toast("Saved to NetworkManager" if rc == 0 else out)
    if st.button("Restart dnsmasq", use_container_width=True):
        rc, out = run("sudo -n systemctl restart dnsmasq")
        st.toast("dnsmasq restarted" if rc == 0 else out)

    st.divider()
    st.header("Log view")
    log_lines = st.slider("Lines", 20, 500, 100, step=20)
    live = st.toggle("Auto-refresh every 3 s", value=True)
    dhcp_only = st.toggle("DHCP events only", value=False)

st.title("🔌 ZTP Provisioning")

# ── Status row ─────────────────────────────────────────────────────────────────
@st.fragment(run_every=5)
def status_row():
    cols = st.columns(4)
    for col, (name, (ok, detail)) in zip(cols, checks().items()):
        with col:
            st.metric(name, "OK" if ok else "FAIL")
            (st.success if ok else st.error)(detail, icon="✅" if ok else "❌")

status_row()
st.divider()

# ── Order details ──────────────────────────────────────────────────────────────
with st.expander("Order Details", expanded=True):
    r1a, r1b, r1c = st.columns(3)
    customer     = r1a.text_input("Customer")
    customer_po  = r1b.text_input("Customer PO")
    so           = r1c.text_input("SO")

    r2a, r2b, r2c = st.columns(3)
    part_number  = r2a.text_input("Part Number")
    license_ac   = r2b.text_input("License A/C")
    qty          = r2c.number_input("Qty", min_value=0, step=1)

    license_details = st.text_area("License Order Details", height=80)
    provision_date  = st.date_input("Provision Date", value=date.today())

st.divider()

left, right = st.columns([2, 3], gap="large")

# ── Left: image selection + playbook ───────────────────────────────────────────
with left:
    st.subheader("1 · Select image")
    images = sorted(p for p in ZTP_DIR.glob("*") if p.is_file() and p.name.endswith(IMAGE_EXT))
    if not images:
        st.warning(f"No images found in {ZTP_DIR}")
        url = st.text_input("Image URL", placeholder=f"http://{ZTP_IP}/ztp/<file>")
    else:
        choice = st.selectbox(
            "Image on Apache",
            images,
            format_func=lambda p: f"{p.name}  ({p.stat().st_size / 1e9:.2f} GB)",
        )
        # Always built with the ZTP IP — never localhost
        url = st.text_input("Image URL (option 114)", value=f"http://{ZTP_IP}/ztp/{choice.name}")

    bad_url = any(h in url for h in ("localhost", "127.0.0.1"))
    if bad_url:
        st.error(f"URL points at localhost — the switch can't reach that. Use {ZTP_IP}.")

    st.subheader("2 · Push to dnsmasq")
    if st.button("Run 05b_select_ztp_image", type="primary", disabled=bad_url or not url,
                 use_container_width=True):
        cmd = ["ansible-playbook", PLAYBOOK, "-e", f"{URL_VAR}={url}"]
        box = st.empty()
        lines = []
        with st.status("Running playbook…", expanded=True) as s:
            proc = subprocess.Popen(cmd, cwd=PROJECT, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            for line in proc.stdout:
                lines.append(line.rstrip())
                box.code("\n".join(lines[-40:]), language="text", wrap_lines=True)
            proc.wait()
            s.update(label="Playbook finished" if proc.returncode == 0 else "Playbook FAILED",
                     state="complete" if proc.returncode == 0 else "error")

    st.subheader("3 · Power on the target switch")
    st.caption(f"Make sure its mgmt port reaches {PROVISION_HOST} only through the 4630 — "
               "a 10.42.0.x lease means another DHCP server answered first.")

# ── Right: live dnsmasq log ────────────────────────────────────────────────────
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
        st.code("\n".join(rows[-log_lines:]) or "(empty)", language="log", height=520, wrap_lines=True)

    st.fragment(run_every=3 if live else None)(show_log)()
