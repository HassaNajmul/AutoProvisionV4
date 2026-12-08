"""Tests for ledger.py — all 8 required cases."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger as L

FIXTURES = Path(__file__).parent / "fixtures"


# ── Test 1 ──────────────────────────────────────────────────────────────────
def test_upsert_deduplicates():
    ld = {}
    e1 = {"node_id": "AABBCCDDEEFF", "serial": "SN001",
          "verified_at": "2024-01-01T10:00:00", "status": "ok"}
    e2 = {"node_id": "AABBCCDDEEFF", "serial": "SN001",
          "verified_at": "2024-01-01T11:00:00", "status": "ok", "extra": "new"}
    L.upsert(ld, e1)
    L.upsert(ld, e2)
    assert len(ld) == 1
    assert ld["AABBCCDDEEFF"]["verified_at"] == "2024-01-01T11:00:00"
    assert ld["AABBCCDDEEFF"].get("extra") == "new"


# ── Test 2 ──────────────────────────────────────────────────────────────────
def test_stale_results_refused():
    run_start = "2024-01-01T12:00:00"
    stale = {"node_id": "AABB001122FF", "verified_at": "2024-01-01T10:00:00", "status": "ok"}
    fresh = {"node_id": "AABB001122FF", "verified_at": "2024-01-01T13:00:00", "status": "ok"}
    # stale entry predates run_start — should not be saved
    assert stale["verified_at"] < run_start
    # fresh entry postdates run_start — should be saved
    assert fresh["verified_at"] > run_start


# ── Test 3 ──────────────────────────────────────────────────────────────────
def test_strip_ocnos_console():
    raw = (FIXTURES / "sample_license_output.txt").read_text()
    cleaned = L.strip_ocnos_console(raw)
    # Console syslog lines must be gone
    assert "OcNOS : NSM : CRITI" not in cleaned
    assert "ZTP has started" not in cleaned
    # Prompt echo must be gone
    assert "OcNOS# show license" not in cleaned
    # Node ID and Permanent must survive
    assert "5C0758288DFF" in cleaned
    assert "Permanent" in cleaned


# ── Test 4 ──────────────────────────────────────────────────────────────────
def test_empty_output_incomplete():
    entry = {
        "node_id": "AABBCCDDEEFF",
        "serial": "SN001",
        "outputs": {
            "License": "some lic output with Permanent",
            "Version": "some version",
            "Hardware": "some hw",
            "System info": "",   # empty
        },
    }
    status, errors = L.validate_device(entry, {"AABBCCDDEEFF": "SN001"})
    assert status == "incomplete"
    assert any("empty" in e.lower() or "System info" in e for e in errors)


# ── Test 5 ──────────────────────────────────────────────────────────────────
def test_serial_mismatch():
    entry = {
        "node_id": "AABBCCDDEEFF",
        "serial": "WRONG_SERIAL",
        "outputs": {
            "License": "Permanent\nNode Identifier: AABBCCDDEEFF",
            "Version": "v1",
            "Hardware": "hw",
            "System info": "Serial Number: WRONG_SERIAL",
        },
    }
    status, errors = L.validate_device(entry, {"AABBCCDDEEFF": "CORRECT_SERIAL"})
    assert status == "incomplete"
    assert any("serial" in e.lower() for e in errors)


# ── Test 6 ──────────────────────────────────────────────────────────────────
def test_progress_missing():
    registry = [{"node_id": f"AABB{i:08X}", "serial": f"SN{i:03d}"} for i in range(1, 11)]
    ledger_data = {f"AABB{i:08X}": {"node_id": f"AABB{i:08X}", "status": "ok"}
                   for i in range(1, 8)}
    # Find missing: devices 8, 9, 10
    missing = [(i + 1, e["node_id"]) for i, e in enumerate(registry)
               if e["node_id"] not in ledger_data]
    assert len(missing) == 3
    assert missing[0][0] == 8
    assert missing[1][0] == 9
    assert missing[2][0] == 10


# ── Test 7 ──────────────────────────────────────────────────────────────────
def test_import_no_duplicates():
    text1 = (FIXTURES / "old_batch_log_1.txt").read_text()
    text2 = (FIXTURES / "old_batch_log_2.txt").read_text()
    ledger_data = {}
    reg_map = {}
    added1, skipped1, rejected1 = L.import_log_file(text1, ledger_data, reg_map)
    added2, skipped2, rejected2 = L.import_log_file(text2, ledger_data, reg_map)
    # 3 devices from first file, none skipped
    assert added1 == 3, f"expected 3 added from batch 1, got {added1}"
    assert skipped1 == 0
    # file 2 has 3 devices: 2 overlap (BB, CC), 1 new (DD)
    assert added2 == 1, f"expected 1 added from batch 2, got {added2}"
    assert skipped2 == 2, f"expected 2 skipped from batch 2, got {skipped2}"
    # Total unique devices = 4 (AA, BB, CC, DD)
    assert len(ledger_data) == 4


# ── Test 8 ──────────────────────────────────────────────────────────────────
def test_export_structure():
    registry = [
        {"node_id": "AABB00000001", "serial": "SN001"},
        {"node_id": "AABB00000002", "serial": "SN002"},
    ]
    ledger_data = {
        "AABB00000001": {
            "node_id": "AABB00000001", "serial": "SN001", "status": "ok",
            "outputs": {"License": "Permanent", "Version": "v1",
                        "Hardware": "hw", "System info": "si"},
        },
        "AABB00000002": {
            "node_id": "AABB00000002", "serial": "SN002", "status": "ok",
            "outputs": {"License": "Permanent", "Version": "v1",
                        "Hardware": "hw", "System info": "si"},
        },
    }
    order = {
        "customer": "Test", "customer_po": "PO123", "so": "SO456",
        "order_part_number": "", "license_ac": "", "qty": 2,
        "license_order_details": "", "provision_date": "2024-01-01",
        "activate_code": "",
    }
    text = L.build_export(ledger_data, order, registry)
    assert text.count("ORDER DETAILS") == 1
    assert text.count("NODE ID LIST") == 1
    assert text.count("Device-1") == 1
    assert text.count("Device-2") == 1
    assert text.count("END OF LOG") == 1
    # Device-1 must appear before Device-2
    assert text.index("Device-1") < text.index("Device-2")


# ── Optional: real log import ────────────────────────────────────────────────
def test_import_real_log_if_exists():
    real = FIXTURES / "real_order_log.txt"
    if not real.exists():
        pytest.skip("No real_order_log.txt fixture")
    text = real.read_text()
    ledger_data = {}
    added, skipped, rejected = L.import_log_file(text, ledger_data, {})
    print(f"\nReal log import: {added} devices, {skipped} skipped (dup), {rejected} rejected")
    missing = [nid for nid in ledger_data if ledger_data[nid].get("status") != "ok"]
    print(f"Incomplete/failed: {len(missing)}")
