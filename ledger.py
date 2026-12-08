"""
Order ledger — persistent, duplicate-free provisioning record.
One JSON file per order: logs/orders/<order_key>/devices.json
Keyed by Node ID (uppercase hex, no separators).
"""
import json
import os
import re
from datetime import datetime
from pathlib import Path

# OcNOS syslog line pattern emitted during ZTP boot
_CONSOLE_RE = re.compile(
    r"^\d{4} \w{3} +\d+ \d\d:\d\d:\d\d\.\d+ : OcNOS : .*$", re.MULTILINE
)
# OcNOS prompt echo at start of a captured output block, e.g. "OcNOS# show license"
_PROMPT_ECHO_RE = re.compile(r"^OcNOS[>#]\s*\S.*\n?", re.MULTILINE)


def order_key(order: dict) -> str:
    """Build a filesystem-safe key from customer + PO + SO."""
    parts = [
        str(order.get("customer", "") or ""),
        str(order.get("customer_po", "") or ""),
        str(order.get("so", "") or ""),
    ]
    raw = "_".join(p for p in parts if p)
    if not raw.strip():
        return "NO_ORDER"
    safe = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").upper()
    safe = re.sub(r"_+", "_", safe)
    return safe[:80] or "NO_ORDER"


def ledger_path(project_root: Path, key: str) -> Path:
    return project_root / "logs" / "orders" / key / "devices.json"


def load_ledger(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def save_ledger(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str))
    os.replace(tmp, path)


def upsert(ledger: dict, entry: dict) -> None:
    node_id = entry.get("node_id", "")
    if node_id:
        ledger[node_id] = entry


def strip_ocnos_console(text: str) -> str:
    """Remove OcNOS syslog lines and prompt echoes from captured output."""
    text = _CONSOLE_RE.sub("", text)
    text = _PROMPT_ECHO_RE.sub("", text)
    # Collapse runs of blank lines left behind
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def parse_uptime_seconds(text: str) -> int | None:
    """
    Parse uptime from OcNOS/SONiC output.
    Handles:
      "0 days, 0 hours, 8 minutes"
      "3 days, 2 hours, 15 minutes"
      "1 week, 2 days"
      "2 days, 3:14:56"   (SONiC-style H:M:S)
      "up 5 minutes"
    Returns seconds, or None if unparseable.
    """
    # First try to find an Uptime: line
    m = re.search(r"[Uu]ptime\s*[:=]?\s*(.+)", text)
    raw = m.group(1).strip() if m else text.strip()

    total = 0
    found = False

    # weeks
    mw = re.search(r"(\d+)\s*week", raw)
    if mw:
        total += int(mw.group(1)) * 7 * 86400
        found = True

    # days
    md = re.search(r"(\d+)\s*day", raw)
    if md:
        total += int(md.group(1)) * 86400
        found = True

    # H:M:S style (e.g. "2 days, 3:14:56")
    mhms = re.search(r"(\d+):(\d+):(\d+)", raw)
    if mhms:
        total += int(mhms.group(1)) * 3600 + int(mhms.group(2)) * 60 + int(mhms.group(3))
        found = True
    else:
        # hours
        mh = re.search(r"(\d+)\s*hour", raw)
        if mh:
            total += int(mh.group(1)) * 3600
            found = True
        # minutes
        mm2 = re.search(r"(\d+)\s*min", raw)
        if mm2:
            total += int(mm2.group(1)) * 60
            found = True
        # seconds
        ms = re.search(r"(\d+)\s*sec", raw)
        if ms:
            total += int(ms.group(1))
            found = True

    return total if found else None


def validate_device(entry: dict, registry_map: dict) -> tuple[str, list[str]]:
    """
    Validate a ledger entry.
    registry_map: {node_id_uppercase: serial}
    Returns ("ok", []) or ("incomplete", [reasons]).
    """
    errors = []
    outputs = entry.get("outputs") or {}
    node_id = (entry.get("node_id") or "").strip()

    # 1. node_id present
    if not node_id:
        errors.append("Node ID not found in output")

    # 2. All output sections non-empty
    for label, out in outputs.items():
        if not (out or "").strip():
            errors.append(f"Output section '{label}' is empty")

    # 3. At least one output section must exist
    if not outputs:
        errors.append("No command outputs captured")

    # 4. License must contain "permanent"
    lic_out = outputs.get("License", "")
    if lic_out and "permanent" not in lic_out.lower():
        errors.append("License is not Permanent")
    elif not lic_out:
        errors.append("License output missing")

    # 5. Serial match against registry
    if node_id and node_id in registry_map:
        reg_serial = registry_map[node_id].strip().upper()
        entry_serial = (entry.get("serial") or "").strip().upper()
        if reg_serial and entry_serial and reg_serial != entry_serial:
            errors.append(
                f"Serial mismatch: got '{entry_serial}', registry has '{reg_serial}'"
            )

    # 6. Uptime warning (non-blocking — added to errors but doesn't cause "incomplete" alone)
    uptime_s = entry.get("uptime_seconds")
    if uptime_s is not None and uptime_s < 600:
        errors.append(f"Uptime only {uptime_s}s — may still be running ZTP")

    # Determine status: uptime-only errors don't cause incomplete
    blocking = [e for e in errors if "Uptime" not in e]
    if blocking:
        return "incomplete", errors
    return "ok", errors


def build_export(ledger: dict, order: dict, registry: list, start: int = 1,
                 include_order_details: bool = True) -> str:
    """Build a single complete log file from the ledger."""
    W = 80
    sep = "=" * W
    dash = "-" * W
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = [sep, "AUTOPROVISION V3 — PROVISIONING LOG", sep,
             f"Generated : {now}", ""]

    if include_order_details:
        lines += [
            "ORDER DETAILS", dash,
            f"Customer         : {order.get('customer', '')}",
            f"Customer PO      : {order.get('customer_po', '')}",
            f"SO               : {order.get('so', '')}",
            f"Part Number      : {order.get('order_part_number', '')}",
            f"License A/C      : {order.get('license_ac', '')}",
            f"Qty              : {order.get('qty', '')}",
            f"Provision Date   : {order.get('provision_date', '')}",
            f"Activate Code    : {order.get('activate_code', '')}",
            f"License Details  : {order.get('license_order_details', '')}",
            "",
        ]

    # NODE ID LIST
    lines += [sep, "NODE ID LIST", sep, f"{'Node ID':<24}{'Serial Number'}", dash]
    for e in registry:
        nid = re.sub(r"[^0-9A-Fa-f]", "", str(e.get("node_id", "") or "")).upper()
        ser = str(e.get("serial", "") or "")
        lines.append(f"{nid:<24}{ser}")
    lines.append("")

    # WARNINGS if any devices missing or incomplete
    missing_devs = []
    incomplete_devs = []
    for idx, e in enumerate(registry, start):
        nid = re.sub(r"[^0-9A-Fa-f]", "", str(e.get("node_id", "") or "")).upper()
        entry = ledger.get(nid)
        if not entry:
            missing_devs.append((idx, nid))
        elif entry.get("status") != "ok":
            errs = "; ".join(entry.get("errors", []))
            incomplete_devs.append((idx, nid, errs))

    if missing_devs or incomplete_devs:
        lines += [sep, "WARNINGS", sep]
        for devno, nid in missing_devs:
            lines.append(f"  Device-{devno} ({nid}): NOT VERIFIED")
        for devno, nid, errs in incomplete_devs:
            lines.append(f"  Device-{devno} ({nid}): INCOMPLETE — {errs}")
        lines.append("")

    # DEVICE OUTCOMES
    lines += [sep, "DEVICE OUTCOMES", sep]
    for idx, e in enumerate(registry, start):
        nid = re.sub(r"[^0-9A-Fa-f]", "", str(e.get("node_id", "") or "")).upper()
        entry = ledger.get(nid)
        lines += ["", dash, f"Device-{idx}", dash, ""]
        if not entry:
            lines += ["  NOT VERIFIED", ""]
            continue
        status = entry.get("status", "unknown")
        if status != "ok":
            errs = "; ".join(entry.get("errors", []))
            lines += [f"  STATUS: {status.upper()} — {errs}", ""]
        outputs = entry.get("outputs") or {}
        for label, out in outputs.items():
            lines += [f"--- {label} ---", (out or "").strip(), ""]

    lines += [sep, "END OF LOG", sep]
    return "\n".join(lines)


def import_log_file(text: str, ledger: dict, registry_map: dict) -> tuple[int, int, int]:
    """
    Parse one or more old log files and upsert into ledger.
    Returns (added, skipped, rejected).
    """
    added = skipped = rejected = 0
    now_ts = datetime.now().isoformat(timespec="seconds")

    # Split text into Device-N blocks
    # A block starts at a line that is exactly "Device-N" (optionally with dash separators)
    blocks = _split_into_device_blocks(text)

    for block_text in blocks:
        # Extract sections within this block
        sections = _parse_sections(block_text)
        lic_out = sections.get("License", "") or sections.get("license", "")
        sys_out = sections.get("System info", "") or sections.get("system info", "") or \
                  sections.get("System Info", "") or sections.get("SYSTEM INFO", "")

        # Find Node ID
        node_id_raw = ""
        for sec_text in sections.values():
            m = re.search(r"Node Identifier:\s*(\S+)", sec_text, re.IGNORECASE)
            if m:
                node_id_raw = m.group(1)
                break
        node_id = re.sub(r"[^0-9A-Fa-f]", "", node_id_raw).upper()

        if not node_id:
            rejected += 1
            continue

        if node_id in ledger:
            skipped += 1
            continue

        # Find serial
        serial = ""
        for sec_text in sections.values():
            m = re.search(r"Serial Number\s*:\s*(\S+)", sec_text, re.IGNORECASE)
            if m:
                serial = m.group(1)
                break

        # Determine status
        is_permanent = "permanent" in (lic_out or "").lower()
        status = "ok" if (is_permanent and node_id) else "incomplete"
        errors = [] if status == "ok" else (["License is not Permanent"] if not is_permanent else [])

        entry = {
            "node_id": node_id,
            "serial": serial,
            "outputs": sections,
            "verified_at": now_ts,
            "status": status,
            "errors": errors,
            "imported": True,
        }
        ledger[node_id] = entry
        added += 1

    return added, skipped, rejected


def _split_into_device_blocks(text: str) -> list[str]:
    """Split a log file into per-device blocks."""
    # Find all positions of "Device-N" headings
    # They appear as standalone lines (possibly surrounded by dashes)
    pattern = re.compile(r"^Device-\d+\s*$", re.MULTILINE)
    matches = list(pattern.finditer(text))
    if not matches:
        return []

    blocks = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        blocks.append(text[start:end])
    return blocks


def _parse_sections(block_text: str) -> dict[str, str]:
    """
    Parse --- Label --- section headers within a device block.
    Returns {label: content}.
    """
    sections = {}
    # Pattern: "--- Label ---" or "--- Label---" etc.
    sec_pattern = re.compile(r"^---+\s*(.+?)\s*---+\s*$", re.MULTILINE)
    matches = list(sec_pattern.finditer(block_text))
    if not matches:
        return {}

    for i, m in enumerate(matches):
        label = m.group(1).strip()
        content_start = m.end()
        content_end = matches[i + 1].start() if i + 1 < len(matches) else len(block_text)
        content = block_text[content_start:content_end].strip()
        sections[label] = content

    return sections
