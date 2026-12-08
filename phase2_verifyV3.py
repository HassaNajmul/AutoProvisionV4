#!/usr/bin/env python3
"""
=============================================================
  Phase 2 v3 — Multi-NOS Device Info Collector
  Supports OcNOS and SONiC automatically

  OcNOS: login ocnos/ocnos
         run: sh lic + sh system-information al

  SONiC: login admin/YourPaSsWoRd
         change password to rootsonic
         run: show platform syseeprom + show version
=============================================================
"""

import paramiko
import threading
import subprocess
import socket
import time
import os
import csv
from datetime import datetime

# ─────────────────────────────────────────
#  CONFIGURATION
# ─────────────────────────────────────────
SSH_TIMEOUT = 15
RETRY_WAIT  = 30
MAX_RETRIES = 10


def _load_ansible_cfg():
    try:
        import yaml
        from pathlib import Path
        cfg_path = Path(__file__).resolve().parent / "group_vars" / "all.yml"
        return yaml.safe_load(cfg_path.read_text()) or {}
    except Exception:
        return {}

_cfg = _load_ansible_cfg()

OCNOS_USER         = str(_cfg.get("switch_user",        "ocnos"))
OCNOS_PASS         = str(_cfg.get("switch_pass",        "ocnos"))
SONIC_USER         = str(_cfg.get("sonic_user",         "admin"))
SONIC_PASS_DEFAULT = str(_cfg.get("sonic_pass_default", "YourPaSsWoRd"))
SONIC_PASS_NEW     = str(_cfg.get("sonic_pass",         "rootsonic"))

EXCLUDE_IPS = set(_cfg.get("exclude_ips", [
    "192.168.2.1", "192.168.2.161", "192.168.2.167",
    "192.168.2.168", "192.168.2.249", "192.168.50.1",
])) | {str(_cfg.get("ztp_server_ip", "192.168.50.1"))}

SSH_PORT = int(_cfg.get("ssh_port",       22))
LOG_DIR  = str(_cfg.get("phase2_log_dir", "logs/phase2"))
# ─────────────────────────────────────────

os.makedirs(LOG_DIR, exist_ok=True)
results      = {}
results_lock = threading.Lock()


def log(ip, message):
    timestamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{timestamp}] [{ip}] {message}"
    print(line)
    with open(f"{LOG_DIR}/{ip}.log", "a") as f:
        f.write(line + "\n")


def scan_once(network):
    try:
        result = subprocess.run(
            ["nmap", "-p", "22", "--open", "-T4",
             "--min-rate", "100", "-oG", "-", network],
            capture_output=True, text=True, timeout=120
        )
        switches = []
        for line in result.stdout.splitlines():
            if "22/open" in line:
                for part in line.split():
                    try:
                        socket.inet_aton(part)
                        if part not in EXCLUDE_IPS:
                            switches.append(part)
                        break
                    except socket.error:
                        continue
        return sorted(switches)
    except Exception as e:
        print(f"[ERROR] Scan failed: {e}")
        return []


def scan_network(network, expected_count):
    print(f"\n[*] Scanning {network} for switches...")
    print(f"[*] Expected: {expected_count} switches\n")

    for attempt in range(1, MAX_RETRIES + 1):
        print(f"[*] Scan attempt {attempt}/{MAX_RETRIES}...")
        switches = scan_once(network)
        found = len(switches)
        print(f"[*] Found {found} switch(es)")
        for ip in switches:
            print(f"    → {ip}")

        if found == expected_count:
            print(f"\n✅ All {expected_count} switches found!\n")
            return switches
        elif found > expected_count:
            confirm = input(f"\n⚠️  Found {found} but expected {expected_count}. Continue? (y/n): ").strip().lower()
            if confirm == "y":
                return switches
        else:
            print(f"\n⚠️  Missing {expected_count - found} switch(es)")
            if attempt < MAX_RETRIES:
                print(f"[*] Retrying in {RETRY_WAIT}s (press Enter to wait, 'skip' to proceed, 'quit' to exit): ", end="")
                import select, sys
                ready = select.select([sys.stdin], [], [], RETRY_WAIT)[0]
                if ready:
                    user_input = sys.stdin.readline().strip().lower()
                    if user_input == "skip":
                        return switches
                    elif user_input == "quit":
                        exit(0)
                print()

    return scan_once(network)


def try_connect(ip, username, password):
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(
        hostname=ip, port=SSH_PORT,
        username=username, password=password,
        timeout=SSH_TIMEOUT,
        look_for_keys=False, allow_agent=False
    )
    return ssh


def detect_nos(ip):
    """Try credentials to detect NOS type."""
    # Try OcNOS
    try:
        ssh = try_connect(ip, OCNOS_USER, OCNOS_PASS)
        log(ip, "OcNOS credentials matched")
        return ssh, "ocnos"
    except paramiko.AuthenticationException:
        pass
    except Exception as e:
        log(ip, f"Connection error: {e}")
        return None, "unknown"

    # Try SONiC default password
    try:
        ssh = try_connect(ip, SONIC_USER, SONIC_PASS_DEFAULT)
        log(ip, "SONiC credentials matched (default password)")
        return ssh, "sonic_default"
    except paramiko.AuthenticationException:
        pass

    # Try SONiC new password (already changed)
    try:
        ssh = try_connect(ip, SONIC_USER, SONIC_PASS_NEW)
        log(ip, "SONiC credentials matched (password already changed)")
        return ssh, "sonic"
    except paramiko.AuthenticationException:
        pass

    return None, "unknown"


def wait_for(shell, pattern, timeout=30):
    output = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if shell.recv_ready():
            chunk = shell.recv(4096).decode("utf-8", errors="ignore")
            output += chunk
            if pattern in output:
                return output
        time.sleep(0.2)
    return output


def send_cmd(shell, cmd, prompt, timeout=30):
    shell.send(cmd + "\n")
    return wait_for(shell, prompt, timeout)


def extract_field(output, field_name):
    for line in output.splitlines():
        if field_name.lower() in line.lower():
            parts = line.split(":")
            if len(parts) >= 2:
                if "mac" in field_name.lower():
                    return ":".join(parts[1:]).strip()
                return parts[-1].strip()
    return "N/A"


def collect_ocnos(shell, ip):
    """Collect info from OcNOS switch."""
    # Wait for prompt
    out = wait_for(shell, "OcNOS>", timeout=15)
    if "OcNOS>" not in out:
        shell.send("\n")
        wait_for(shell, "OcNOS>", timeout=10)

    log(ip, "Running: sh lic")
    lic = send_cmd(shell, "sh lic", "OcNOS>")
    node_id = extract_field(lic, "Node Identifier")
    log(ip, f"Node ID: {node_id}")

    log(ip, "Running: sh system-information al")
    sys = send_cmd(shell, "sh system-information al", "OcNOS>", timeout=30)

    serial  = extract_field(sys, "Serial Number")
    mac     = extract_field(sys, "Base MAC Address")
    part    = extract_field(sys, "Part Number")

    log(ip, f"Serial: {serial} | MAC: {mac} | Part: {part}")

    return {
        "nos": "OcNOS", "node_id": node_id,
        "serial_num": serial, "base_mac": mac,
        "part_number": part, "raw": lic + "\n" + sys
    }


def collect_sonic(shell, ip, change_password=False):
    """Collect info from SONiC switch."""
    prompt = "$ "

    if change_password:
        log(ip, "Checking if password change is required...")
        out = wait_for(shell, "Current password:", timeout=15)

        if "Current password:" in out:
            log(ip, "Forced password change — entering current password...")
            shell.send(SONIC_PASS_DEFAULT + "\n")
            wait_for(shell, "New password:", timeout=10)
            shell.send(SONIC_PASS_NEW + "\n")
            wait_for(shell, "Retype new password:", timeout=10)
            shell.send(SONIC_PASS_NEW + "\n")
            time.sleep(2)
            log(ip, "✅ Password changed to rootsonic")
            # Need to reconnect with new password
            return None, True  # Signal to reconnect

        # Not forced — change manually
        log(ip, "Changing password manually...")
        send_cmd(shell, f"sudo usermod --password $(echo '{SONIC_PASS_NEW}' | openssl passwd -1 -stdin) admin", prompt, timeout=15)
        log(ip, "✅ Password changed to rootsonic")

    # Wait for shell prompt
    out = wait_for(shell, prompt, timeout=15)

    log(ip, "Running: show platform syseeprom")
    eeprom = send_cmd(shell, "show platform syseeprom", prompt, timeout=30)
    log(ip, f"\n{eeprom}")

    log(ip, "Running: show version")
    version = send_cmd(shell, "show version", prompt, timeout=30)

    serial = extract_field(eeprom, "Serial Number")
    mac    = extract_field(eeprom, "Base MAC Address")
    part   = extract_field(eeprom, "Part Number")

    log(ip, f"Serial: {serial} | MAC: {mac} | Part: {part}")

    return {
        "nos": "SONiC", "node_id": "N/A",
        "serial_num": serial, "base_mac": mac,
        "part_number": part, "raw": eeprom + "\n" + version
    }, False


def collect_switch_info(ip):
    log(ip, "Connecting...")

    ssh, nos_type = detect_nos(ip)

    if ssh is None:
        with results_lock:
            results[ip] = {"status": "FAILED", "reason": "All credentials failed"}
        return

    try:
        shell = ssh.invoke_shell()
        time.sleep(2)

        if nos_type == "ocnos":
            info = collect_ocnos(shell, ip)

        elif nos_type == "sonic_default":
            # May need password change
            info, need_reconnect = collect_sonic(shell, ip, change_password=True)

            if need_reconnect:
                # Reconnect with new password
                ssh.close()
                time.sleep(2)
                log(ip, "Reconnecting with new password...")
                try:
                    ssh = try_connect(ip, SONIC_USER, SONIC_PASS_NEW)
                    shell = ssh.invoke_shell()
                    time.sleep(2)
                    info, _ = collect_sonic(shell, ip, change_password=False)
                except Exception as e:
                    log(ip, f"Reconnect failed: {e}")
                    with results_lock:
                        results[ip] = {"status": "FAILED", "reason": f"Reconnect failed: {e}"}
                    return

        elif nos_type == "sonic":
            # Password already changed
            info, _ = collect_sonic(shell, ip, change_password=False)

        else:
            with results_lock:
                results[ip] = {"status": "FAILED", "reason": "Unknown NOS"}
            return

        with results_lock:
            results[ip] = {"status": "SUCCESS", "ip": ip, **info}

    except Exception as e:
        log(ip, f"ERROR: {e}")
        with results_lock:
            results[ip] = {"status": "FAILED", "reason": str(e)}
    finally:
        try:
            ssh.close()
        except:
            pass
        log(ip, "Done")


def print_table():
    passed = {ip: r for ip, r in results.items() if r["status"] == "SUCCESS"}
    failed = {ip: r for ip, r in results.items() if r["status"] == "FAILED"}

    print()
    print("=" * 100)
    print("  DEVICE INFORMATION SUMMARY")
    print("=" * 100)
    print(f"  {'IP':<18} {'NOS':<8} {'Serial Number':<22} {'Base MAC':<22} {'Part Number'}")
    print("-" * 100)

    for ip in sorted(passed.keys()):
        r = passed[ip]
        print(f"  {ip:<18} {r['nos']:<8} {r['serial_num']:<22} {r['base_mac']:<22} {r['part_number']}")

    if failed:
        print()
        for ip, r in failed.items():
            print(f"  ❌ {ip} — FAILED: {r.get('reason','unknown')}")

    print("=" * 100)
    print(f"\n  Total  : {len(results)}")
    print(f"  ✅ Pass : {len(passed)}")
    print(f"  ❌ Fail : {len(failed)}")


def save_csv():
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path  = f"{LOG_DIR}/device_info_{timestamp}.csv"
    passed    = {ip: r for ip, r in results.items() if r["status"] == "SUCCESS"}

    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "IP Address", "NOS", "Node Identifier",
            "Part Number", "Serial Number",
            "Base MAC Address", "License Status"
        ])
        for ip in sorted(passed.keys()):
            r = passed[ip]
            writer.writerow([
                ip, r["nos"], r.get("node_id", "N/A"),
                r["part_number"], r["serial_num"], r["base_mac"],
                "N/A" if r["nos"] == "SONiC" else "PENDING"
            ])
    return csv_path


def main():
    print("=" * 65)
    print("  Multi-NOS Phase 2 v3 — Device Info Collector")
    print("  Auto-detects OcNOS and SONiC")
    print(f"  Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 65)
    print()
    print("  OcNOS → ocnos/ocnos")
    print("  SONiC → admin/YourPaSsWoRd → changes to rootsonic")
    print()

    _default_network = str(_cfg.get("scan_network", "192.168.50.0/24"))
    network = input(f"  Enter network to scan [{_default_network}]: ").strip()
    if not network:
        network = _default_network

    while True:
        try:
            expected = int(input("  How many switches? → "))
            if expected > 0:
                break
        except ValueError:
            print("  Please enter a valid number")

    switches = scan_network(network, expected)
    if not switches:
        print("\n❌ No switches found!")
        return

    print(f"[*] Collecting info from {len(switches)} switches in parallel...\n")
    threads = []
    for ip in switches:
        t = threading.Thread(target=collect_switch_info, args=(ip,), daemon=True)
        threads.append(t)
        t.start()
        time.sleep(0.3)

    for t in threads:
        t.join()

    print_table()
    csv_path = save_csv()

    print(f"\n  📊 CSV : {csv_path}")
    print(f"  📁 Logs: {LOG_DIR}/\n")


if __name__ == "__main__":
    main()
