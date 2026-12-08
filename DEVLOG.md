# AutoProvisionV2 — Development Log

---

## Session: 2026-10-27

### Context review

- Read project memory and `CLAUDE.md` to establish last known state.
- Confirmed 4 open items from previous sessions:
  1. DNS not pushed to SONiC in `07_baseline.yml`
  2. Vault credentials plaintext in `group_vars/all.yml`
  3. `phase2_verifyV3.py` legacy script not yet retired
  4. Live switch test pending for dnsmasq/ZTP fix from 2026-10-19

---

### 1 · Review `05b_select_ztp_image.yml`

Read the file and identified two bugs:

**Bug A — `retries` without `until` on the `uri` task**
Ansible's `retries` keyword is silently ignored unless paired with `until`. The task was:
```yaml
retries: 2
delay: 1
register: http_check
```
Without `until`, the task only ever ran once. Fixed later in this session (see step 4).

**Bug B — `URL_VAR` mismatch in `ztp_dashboard.py`**
`URL_VAR = "image_url"` in the dashboard but the playbook on disk at that time had `vars_prompt` name `image_choice`. Fixed, then re-examined when the actual file was found to be a different (simpler) version — see step 3.

---

### 2 · Review `ztp_dashboard.py`

User introduced a new Streamlit dashboard file. Key features:

| Section | What it does |
|---|---|
| Status row (top) | 4 tiles: USB link, IP 192.168.50.1, dnsmasq, Apache — auto-refreshes every 5 s |
| Left panel | Image picker from `/var/www/html/ztp/`, URL builder, "Run 05b" button with live output |
| Right panel | dnsmasq journal log, auto-refreshes every 3 s, DHCP event indicators |
| Sidebar | Quick-fix buttons (add IP, make permanent, restart dnsmasq), log controls |

Issues found and fixed:

- `URL_VAR = "image_url"` (initially changed to `image_choice`, then reverted — see step 3)
- `choice` reference concern on line 106 investigated — confirmed already inside `else` block, no bug.

---

### 3 · Discover actual playbook version on disk

When fixing the `retries` bug, re-read `05b_select_ztp_image.yml` and found the file on disk was a **different, simpler version** than the one reviewed earlier. The new version:

- Takes a full URL directly via `vars_prompt` named `image_url` (no menu/catalog)
- Does not download from provision1 — assumes image is already in `/var/www/html/ztp/`
- Uses `stat` to verify file exists before proceeding
- Has no `retries`/`delay` on the `uri` check at all

This meant:
- `URL_VAR` in the dashboard needed to stay as `"image_url"` (not `"image_choice"`) — **reverted**
- `02_install_console.yml` had also been simplified in the same way (URL prompt replacing menu)

---

### 4 · Fix `retries` in `05b_select_ztp_image.yml`

Added `retries`, `delay`, and the required `until` condition to the HTTP reachability check:

```yaml
- name: Verify HTTP reachability of ZTP image
  uri:
    url: "{{ image_url | trim }}"
    method: HEAD
    status_code: 200
    timeout: 5
  register: http_check
  retries: 2
  delay: 1
  until: http_check.status is defined and http_check.status == 200
  ignore_errors: true
```

`http_check.status is defined` guards against the case where Apache is unreachable and the module returns no `.status` field — without this guard, the `until` expression itself would throw an undefined variable error.

---

### 5 · Run and test the dashboard

Created a Python venv and installed Streamlit:
```bash
python3 -m venv .venv && .venv/bin/pip install streamlit
```

Started the server:
```bash
.venv/bin/streamlit run ztp_dashboard.py --server.headless true --server.port 8501
```

Browser test results:

| Check | Result |
|---|---|
| Status tiles | All 4 green: USB UP, IP 192.168.50.1/24 present, dnsmasq active, Apache active |
| Image picker | `sonic-broadcom-enterprise-advanced.bin (1.16 GB)` detected, URL auto-populated |
| Run button | Playbook ran, streamed output live, completed with `ok=12` |
| Handler chain | dnsmasq restarted cleanly, "Warn if restart failed" skipped, journal snippet shown |
| HTTP check | Passed (`HTTP : OK` in final status task) |
| dnsmasq log | Live, DHCPDISCOVER / DHCPOFFER / DHCPACK / option:114 all lit green |

One cosmetic issue noted: `st.code()` does not wrap long lines — horizontal scrollbar appears in both the output box and the log panel. Not fixed (low priority).

---

### 6 · Commit and push

```
git add playbooks/02_install_console.yml playbooks/05b_select_ztp_image.yml ztp_dashboard.py
git commit  # 80570bb
```

Commit message:
> Add Streamlit ZTP dashboard; simplify 02 and 05b to URL-based input

Remote was HTTPS (`https://github.com/HassaNajmul/AutoProvisionV2.git`) — authentication failed in non-interactive shell. Switched to SSH:
```bash
git remote set-url origin git@github.com:HassaNajmul/AutoProvisionV2.git
git push   # ab882c7..80570bb  master -> master
```

---

### 7 · Open dashboard in Chrome app mode

```bash
google-chrome --app=http://localhost:8501
```

Opens a standalone window with no browser chrome (no tab bar, no address bar) — behaves like a desktop app.

---

### 8 · Add Order Details form to dashboard

Added a collapsible **Order Details** expander between the status tiles and the provisioning workflow, containing all customer/order fields:

| Field | Widget |
|---|---|
| Customer | `text_input` |
| Customer PO | `text_input` |
| SO | `text_input` |
| Part Number | `text_input` |
| License A/C | `text_input` |
| Qty | `number_input` (min 0, step 1) |
| License Order Details | `text_area` (full width, 80 px tall) |
| Provision Date | `date_input` (defaults to today) |

Layout: two rows of three columns (Customer/PO/SO, then Part Number/License A/C/Qty), then License Order Details full-width, then Provision Date. Expander starts expanded so the fields are immediately visible; user can collapse it once filled.

Committed as `2d24bd7` and pushed to `origin/master`.

Also noted (same commit): `wrap_lines=True` was added to both `st.code()` calls by the user — resolves the horizontal scrollbar issue logged in step 5.

---

## Open items (carried forward)

| # | Item | Notes |
|---|---|---|
| 1 | DNS not pushed to SONiC | `07_baseline.yml` pushes hostname/NTP/syslog but no `config dns` tasks |
| 2 | Vault credentials | `switch_pass`, `sonic_pass_default`, `sonic_pass` plaintext in `group_vars/all.yml` |
| 3 | Retire `phase2_verifyV3.py` | Legacy Python script, superseded by Ansible pipeline |
| 4 | Live switch test | Confirm dnsmasq/ZTP changes work with a real switch connected |
| 5 | Order details persistence | Fields are in-memory only; not yet written to CSV or log file |

---

### 10 · Order ledger — duplicate-free multi-batch provisioning log

**Problem solved:** Verify runs kept stale session_state results; same switch appeared 2–3× in downloaded logs with identical uptime. Device numbers came from "Device starting #" box + IP order, causing gaps. OcNOS console log lines polluted command output, breaking Node ID parsing. No cross-batch deduplication.

**Solution:** Introduced `ledger.py` — a pure-Python module with no Streamlit dependency, holding all log-management logic. Key design:

| Component | Description |
|---|---|
| `ledger.py` | Pure functions: order_key, load/save (atomic), upsert, strip_ocnos_console, validate_device, build_export, import_log_file |
| `logs/orders/<key>/devices.json` | One JSON ledger per order (customer+PO+SO), keyed by Node ID |
| Device numbering | 1-indexed position in `device_registry.json`; "Device starting #" box removed |
| Verify run isolation | `run_start` timestamp set at button click; `session_state["verify_results"]` cleared; stale results never saved |
| OcNOS console stripping | Regex strips `^\d{4} \w{3} +\d+ \d\d:\d\d:\d\d\.\d+ : OcNOS : .*$` before parsing |
| Auto-retry | If validation returns "incomplete", device is verified a second time automatically |
| Order progress panel | Shows n_ok / n_listed / n_incomplete above Verify button; expandable table with device status |
| Single export | `build_export()` builds one log from ledger: ORDER DETAILS once, NODE ID LIST once, Device-1..N in list order, END OF LOG once |
| Import | File uploader parses any old log format, deduplicates by Node ID |

**Tests added:** `tests/test_ledger.py` — 8 unit tests covering dedup, stale rejection, console stripping, empty output, serial mismatch, missing devices, overlapping import, and export structure.
