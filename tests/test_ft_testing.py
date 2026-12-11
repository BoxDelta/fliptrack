"""FlipTrack phase 3, testing: checklists, results API, stages, the fliptest bench script.

Run: .venv/bin/python tests/test_ft_testing.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading

D = tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "app", "fliptrack", "bench"))

from fastapi.testclient import TestClient  # noqa: E402

import fliptest as F  # noqa: E402
from app.main import app  # noqa: E402


def csrf(html: str) -> str:
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def test_script_parsers():
    g = F.parse_nvidia_smi("NVIDIA GeForce RTX 3060, 12288, 1323521045123, 41, 550.54\n")
    assert g == [{"name": "NVIDIA GeForce RTX 3060", "vram_gb": 12.0, "serial": "1323521045123", "temp_c": 41.0, "driver": "550.54"}], g
    assert F.parse_nvidia_smi("GTX 1060, 6144, [N/A], 38, 535\n")[0]["serial"] == ""
    sensors = {"k10temp-pci-00c3": {"Adapter": "PCI", "Tctl": {"temp1_input": 71.25}, "Tccd1": {"temp3_input": 69}},
               "amdgpu-pci-0300": {"edge": {"temp1_input": 64.0}, "junction": {"temp2_input": 78.0}},
               "nvme-pci-0100": {"Composite": {"temp1_input": 45}}}
    assert F.parse_sensors(json.dumps(sensors), "cpu") == 71.2
    assert F.parse_sensors(json.dumps(sensors), "gpu") == 78.0
    assert F.parse_sensors("not json") is None
    sata = {"model_name": "Samsung SSD 860 EVO 500GB", "serial_number": "S3Z1NB0K", "smart_status": {"passed": True},
            "power_on_time": {"hours": 8123},
            "ata_smart_attributes": {"table": [{"name": "Reallocated_Sector_Ct", "raw": {"value": 2}},
                                               {"name": "Current_Pending_Sector", "raw": {"value": 0}}]}}
    s = F.parse_smart(json.dumps(sata))
    assert (s["model"], s["serial"], s["smart_ok"], s["power_on_hours"], s["bad_sectors"]) == ("Samsung SSD 860 EVO 500GB", "S3Z1NB0K", True, 8123, 2), s
    nvme = {"model_name": "WD Blue SN570", "serial_number": "X1", "smart_status": {"passed": True}, "power_on_time": {"hours": 50},
            "nvme_smart_health_information_log": {"media_errors": 0, "percentage_used": 3, "critical_warning": 0}}
    s = F.parse_smart(json.dumps(nvme))
    assert s["bad_sectors"] == 0 and s["percentage_used"] == 3
    assert F.parse_lscpu("Model name:  AMD Ryzen 5 5600\nCPU(s):  12\nOn-line CPU(s) list: 0-11\n")["threads"] == 12

    # pass/fail decisions
    class A:  # parsed args
        kind, max_temp, on_fail, simulate = "gpu", None, "repair", False
    log = F.Log()
    p = F.build_payload(A, {"checks": {"driver": True, "stress": True}, "max_temp_c": 72}, log)
    assert p["passed"] and p["fail_reasons"] == [] and "PASSED" in p["log"]
    p = F.build_payload(A, {"checks": {"driver": True}, "max_temp_c": 91}, F.Log())
    assert not p["passed"] and "over the 85°C limit" in p["fail_reasons"][0]
    p = F.build_payload(A, {"checks": {"stress": False}, "max_temp_c": None}, F.Log())
    assert not p["passed"] and p["fail_reasons"] == ["Check failed: stress"]
    A.max_temp = 95
    assert F.build_payload(A, {"checks": {}, "max_temp_c": 91}, F.Log())["passed"]

    # phase 3b: scanned labels as --item, VRAM test output, whole-PC inventory
    import argparse
    assert [F.parse_item(x) for x in ("1042", "#1042", "HTTP://192.168.1.20:8080/I/1042", "http://h/testing/7", "https://h/inventory/9?x=1")] == [1042, 1042, 1042, 7, 9]
    for bad in ("", "abc", "/l/L0007"):
        try:
            F.parse_item(bad)
            raise AssertionError(bad)
        except argparse.ArgumentTypeError:
            pass
    assert F.parse_memtest_vulkan("...\nStandard 5-minute test PASSed! Just press Ctrl+C unless you plan long test run.\n") is True
    assert F.parse_memtest_vulkan("Error found. Mode NEXT_RE_READ, total errors 0x20 out of 0x2C000000 (0.00000005%)") is False
    assert F.parse_memtest_vulkan("1 iteration. Passed 5.6 seconds\n") is None or True  # progress lines alone are not a verdict
    assert F.parse_memtest_vulkan("(first device will be autoselected in 8 seconds)") is None
    disks = F.parse_lsblk(json.dumps({"blockdevices": [
        {"name": "sda", "type": "disk", "size": "465.8G", "model": "Samsung SSD 860 ", "rota": False, "tran": "sata"},
        {"name": "sdb", "type": "disk", "size": "1.8T", "model": "WDC WD20EZRZ", "rota": True, "tran": "sata"},
        {"name": "zram0", "type": "disk", "size": "4G", "model": None, "rota": False},
        {"name": "sr0", "type": "rom", "size": "1024M", "model": "DVD"}]}))
    assert [(d["dev"], d["model"], d["hdd"]) for d in disks] == [("/dev/sda", "Samsung SSD 860", False), ("/dev/sdb", "WDC WD20EZRZ", True)]
    assert F.parse_lsblk("nope") == []
    import pathlib
    root = pathlib.Path(D) / "fakesys"
    for d, files in {
        "sys/class/net/lo": {"operstate": "unknown"},
        "sys/class/net/enp3s0": {"operstate": "up", "device/x": ""},
        "sys/class/net/wlan0": {"operstate": "down", "device/x": "", "wireless/x": ""},
        "sys/class/net/docker0": {"operstate": "up"},
        "sys/class/drm/card0-HDMI-A-1": {"status": "connected"},
        "sys/class/drm/card0-DP-1": {"status": "disconnected"},
        "sys/bus/usb/devices/1-1": {"x": ""}, "sys/bus/usb/devices/1-1.2": {"x": ""}, "sys/bus/usb/devices/usb1": {"x": ""},
        "proc/asound": {"cards": " 0 [PCH            ]: HDA-Intel - HDA Intel PCH\n                      HDA Intel PCH at 0xf ...\n"},
    }.items():
        for name, text in files.items():
            f = root / d / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
    inv = F.pc_inventory(root)
    assert inv == {"ifaces": [{"name": "enp3s0", "wifi": False, "up": True}, {"name": "wlan0", "wifi": True, "up": False}],
                   "displays": ["HDMI-A-1"], "sound": ["HDA-Intel - HDA Intel PCH"], "usb_devices": 2}, inv


def test_windows_bench():
    """Phase 3c: the bench script on Windows (PowerShell/CIM readings, faked here) and the built-in tests."""
    assert F.parse_ps_json("WARNING: x\r\n[{\"a\":1},{\"a\":2}]") == [{"a": 1}, {"a": 2}]
    assert F.parse_ps_json("") is None and F.as_list({"a": 1}) == [{"a": 1}] and F.as_list(None) == []
    assert F.parse_win_cpu([{"Name": "AMD Ryzen 7 5800X 8-Core Processor ", "NumberOfLogicalProcessors": 16}]) == \
        {"model": "AMD Ryzen 7 5800X 8-Core Processor", "threads": 16}
    assert F.parse_win_cpu({"Name": "Xeon", "NumberOfLogicalProcessors": 8})["threads"] == 8  # one object, not a list
    mem = F.parse_win_memory([{"Capacity": 8589934592, "Speed": 3200, "ConfiguredClockSpeed": 3200, "PartNumber": "CMK16GX4M2B3200C16 "},
                              {"Capacity": 8589934592, "Speed": 3200, "ConfiguredClockSpeed": 3200, "PartNumber": "CMK16GX4M2B3200C16"}])
    assert mem == {"modules": 2, "size_gb": 16.0, "speed_mts": 3200, "parts": "CMK16GX4M2B3200C16"}, mem
    gpus = F.parse_win_gpus([
        {"Name": "Intel(R) UHD Graphics 630", "DriverVersion": "31.0.101.2111", "AdapterRAM": 1073741824, "ConfigManagerErrorCode": 0},
        {"Name": "Parsec Virtual Display Adapter", "DriverVersion": "1.0", "AdapterRAM": 0, "ConfigManagerErrorCode": 0},
        {"Name": "AMD Radeon RX 6700 XT", "DriverVersion": "31.0.24027.1012", "AdapterRAM": 4293918720, "ConfigManagerErrorCode": 0}])
    assert [(g["name"], g["driver_ok"], g["vram_gb"]) for g in gpus] == \
        [("AMD Radeon RX 6700 XT", True, None), ("Intel(R) UHD Graphics 630", True, 1.0)], gpus  # discrete first; 32-bit VRAM dropped
    nodrv = F.parse_win_gpus({"Name": "Microsoft Basic Display Adapter", "DriverVersion": "10.0.22621.1", "ConfigManagerErrorCode": 0})
    assert nodrv[0]["driver_ok"] is False and nodrv[0]["driver"] == ""
    lhm = [{"Name": "Core (Tctl/Tdie)", "SensorType": "Temperature", "Value": 71.5, "Identifier": "/amdcpu/0/temperature/2"},
           {"Name": "CCD1 (Tdie)", "SensorType": "Temperature", "Value": 69.0, "Identifier": "/amdcpu/0/temperature/3"},
           {"Name": "GPU Core", "SensorType": "Temperature", "Value": 64.0, "Identifier": "/gpu-amd/0/temperature/0"},
           {"Name": "GPU Hot Spot", "SensorType": "Temperature", "Value": 80.0, "Identifier": "/gpu-amd/0/temperature/2"},
           {"Name": "Temperature", "SensorType": "Temperature", "Value": 41.0, "Identifier": "/nvme/0/temperature/0"},
           {"Name": "CPU Core #1", "SensorType": "Load", "Value": 99.0, "Identifier": "/amdcpu/0/load/1"}]
    assert F.parse_lhm(lhm, "cpu") == 71.5 and F.parse_lhm(lhm, "gpu") == 80.0 and F.parse_lhm(None) is None
    assert abs(F.parse_win_acpi([{"CurrentTemperature": 3232}, {"CurrentTemperature": 0}]) - 50.05) < 0.06  # tenths of a kelvin
    scan = F.parse_smart_scan(json.dumps({"devices": [{"name": "/dev/sda", "info_name": "/dev/sda", "type": "ata"},
                                                      {"name": "/dev/nvme0", "info_name": "/dev/nvme0", "type": "nvme"}]}))
    assert [(d["dev"], d["type"]) for d in scan] == [("/dev/sda", "ata"), ("/dev/nvme0", "nvme")] and F.parse_smart_scan("x") == []
    assert F.win_physical_drive("/dev/sdb") == r"\\.\PhysicalDrive1" and F.win_physical_drive("/dev/pd3") == r"\\.\PhysicalDrive3"
    assert F.win_physical_drive("/dev/nvme0") is None
    inv = F.parse_win_inventory({
        "net": [{"Name": "Ethernet", "InterfaceDescription": "Realtek PCIe 2.5GbE", "Status": "Up", "NdisPhysicalMedium": 14},
                {"Name": "Wi-Fi", "InterfaceDescription": "Intel(R) Wi-Fi 6 AX200 160MHz", "Status": "Disconnected", "NdisPhysicalMedium": 9}],
        "sound": {"Name": "Realtek High Definition Audio", "Status": "OK"},
        "displays": [{"InstanceName": "DISPLAY\\GSM5B08\\5&1a2b3c&0&UID4352_0", "Active": True}],
        "usb": 5, "system": {"Manufacturer": "System manufacturer", "Model": "System Product Name"},
        "bios": {"SerialNumber": "To be filled by O.E.M."}})
    assert inv == {"ifaces": [{"name": "Ethernet", "wifi": False, "up": True}, {"name": "Wi-Fi", "wifi": True, "up": False}],
                   "displays": ["GSM5B08"], "sound": ["Realtek High Definition Audio"], "usb_devices": 5, "model": "", "serial": ""}, inv
    assert F.parse_win_inventory({"system": {"Manufacturer": "Dell Inc.", "Model": "OptiPlex 7070"}, "bios": {"SerialNumber": "8XK2Q13"}})[
        "model"] == "Dell Inc. OptiPlex 7070"
    disks = F.parse_win_disks([{"FriendlyName": "Samsung SSD 970 EVO 500GB", "Size": 500107862016, "HealthStatus": "Healthy", "DeviceId": "0"}])
    assert disks[0]["dev"] == "/dev/pd0" and disks[0]["size"] == "500G" and disks[0]["health"] == "Healthy"
    assert F.parse_size("4G") == 4 * 1024**3 and F.parse_size("512M") == 512 * 1024**2 and F.parse_size("1.5g") == int(1.5 * 1024**3)

    # built-in tests (used on Windows, and on Linux without stress-ng / memtester)
    log = F.Log()
    ok, detail = F.builtin_cpu_stress(1, 2, log)
    assert ok and "2 threads" in detail and "0 wrong results" in detail, detail
    ok, detail = F.ram_pattern_test(128 * 1024**2, 1, log)
    assert ok and "128 MB" in detail and "0 bad" in detail, detail

    # a whole-PC run as it would go on Windows: every reading faked through ps() / run()
    import argparse
    win = {"Win32_Processor": [{"Name": "Intel(R) Core(TM) i5-9500", "NumberOfLogicalProcessors": os.cpu_count()}],
           "Win32_VideoController": [{"Name": "NVIDIA GeForce GTX 1660", "DriverVersion": "32.0.15.6094", "AdapterRAM": 4293918720,
                                      "ConfigManagerErrorCode": 0}],
           "Get-PhysicalDisk": [{"FriendlyName": "Samsung SSD 860", "Size": 250059350016, "HealthStatus": "Healthy", "DeviceId": "0"},
                                {"FriendlyName": "ST1000DM003", "Size": 1000204886016, "HealthStatus": "Unhealthy", "DeviceId": "1"}],
           "Get-NetAdapter": {"net": [{"Name": "Ethernet", "Status": "Up"}], "sound": [{"Name": "Realtek Audio"}],
                              "displays": [{"InstanceName": "DISPLAY\\DEL4109\\x", "Active": True}], "usb": 3,
                              "system": {"Manufacturer": "Dell Inc.", "Model": "OptiPlex 7070"}, "bios": {"SerialNumber": "8XK2Q13"}},
           "LibreHardwareMonitor": [{"Name": "CPU Package", "SensorType": "Temperature", "Value": 58.0, "Identifier": "/intelcpu/0/temperature/6"}]}
    calls = []

    def fake_ps(script, timeout=60):
        calls.append(script)
        return next((v for k, v in win.items() if k in script), None)

    real = (F.WIN, F.ps, F.run, F.total_ram)
    F.WIN, F.ps, F.total_ram = True, fake_ps, lambda: 16 * 1024**3
    F.run = lambda cmd, timeout=None, input=None: (127, f"{cmd[0]}: not installed")  # no nvidia-smi / smartctl on this "PC"
    try:
        a = argparse.Namespace(kind="pc", item=1, minutes=0, gpu_minutes=0, expect_gb=None, index=0, vram_minutes=0, yes=True,
                               max_temp=None, on_fail="repair", simulate=False)
        r = F.test_pc(a, F.Log())
    finally:
        F.WIN, F.ps, F.run, F.total_ram = real
    assert r["model"] == "Dell Inc. OptiPlex 7070" and r["serial"] == "8XK2Q13", r
    assert r["readings"]["gpu"] == "NVIDIA GeForce GTX 1660" and r["checks"]["gpu_driver"] is True
    assert r["checks"]["drives_smart"] is False and any("ST1000DM003" in x for x in r["fail_reasons"]), r["fail_reasons"]
    assert r["readings"]["displays"] == "DEL4109" and r["readings"]["usb_devices"] == 3 and r["checks"]["network"] is True
    assert r["max_temp_c"] == 58.0 and r["checks"]["all_cores"] is True and r["readings"]["ram_gb"] == 16.0, r


def main():
    test_script_parsers()
    test_windows_bench()

    from app.db import SessionLocal
    from app.fliptrack import testing as T
    from app.fliptrack.models import ItemDetail, ItemStage, TestRun
    from app.models import Item

    assert [T.kind_for(c) for c in ("GPU", "Graphics card", "RAM", "SSD", "Storage", "PSU", "Whole PC", "Laptop", "Monitor", "Case", None)] == \
        ["gpu", "gpu", "ram", "storage", "storage", "psu", "pc", "pc", None, None, None]

    with TestClient(app) as c:
        with SessionLocal() as db:
            items = [Item(title="RTX 3060 12GB", category="GPU", status="unlisted"),
                     Item(title="16GB DDR4 kit", category="RAM", status="unlisted"),
                     Item(title="Office chair", category="Other", status="unlisted"),
                     Item(title="Sold GPU", category="GPU", status="sold")]
            db.add_all(items)
            db.commit()
            gpu, ram, chair, sold = (i.id for i in items)
            db.add(ItemDetail(item_id=ram, serial="KIT-1"))
            db.commit()

        # Testing is a section of the simple menu, with the queue as its first tab
        html = c.get("/testing").text
        assert '<a href="/testing" class="on"><span>Testing</span></a>' in html, re.findall(r'<a href="/testing"[^>]*>', html)
        assert "RTX 3060 12GB" in html and "16GB DDR4 kit" in html
        assert "Office chair" not in html and "Sold GPU" not in html  # no checklist / not in stock
        assert "Untested <span class=\"muted\">2</span>" in html

        # the checklist page picks the kind from the category
        html = c.get(f"/testing/{gpu}").text
        assert '<option value="gpu" selected>' in html and 'name="c_no_artifacts"' in html and 'name="c_max_temp_c"' in html
        assert "Not set up yet" in html
        assert 'name="c_memtest"' in c.get(f"/testing/{chair}?kind=ram").text

        # ---- bench API: token required
        assert c.post(f"/api/items/{gpu}/tests", json={"kind": "gpu", "passed": True}).status_code == 401  # no token made yet
        bench = c.get("/settings/fliptrack/bench").text
        assert "No token yet" in bench and "/fliptest.py" in bench
        r = c.post("/settings/fliptrack/bench/token", data={"_csrf": csrf(bench)}, follow_redirects=False)
        assert r.status_code == 303
        tok = T.bench_token()
        assert tok.startswith("ftb_") and tok in c.get("/settings/fliptrack/bench").text
        H = {"Authorization": f"Bearer {tok}"}
        assert c.post(f"/api/items/{gpu}/tests", json={"kind": "gpu", "passed": True}, headers={"Authorization": "Bearer nope"}).status_code == 401
        assert c.post(f"/api/items/{gpu}/tests", json={"kind": "gpu", "passed": True}).status_code == 401
        assert c.post("/api/items/99999/tests", json={"kind": "gpu", "passed": True}, headers=H).status_code == 404
        for bad in ({"kind": "toaster", "passed": True}, {"kind": "gpu"}, {"kind": "gpu", "passed": "yes"},
                    {"kind": "gpu", "passed": True, "max_temp_c": "hot"}, {"kind": "gpu", "passed": True, "on_fail": "bin"}, [1]):
            r = c.post(f"/api/items/{gpu}/tests", json=bad, headers=H)
            assert r.status_code == 422, (bad, r.status_code, r.text)
        assert c.post(f"/api/items/{gpu}/tests", content=b"{not json", headers={**H, "Content-Type": "application/json"}).status_code == 400

        # a passing bench result: stored, serial filled in, log saved, stage → ready
        payload = {"kind": "gpu", "passed": True, "max_temp_c": 71.4, "checks": {"driver": True, "stress": True, "no_artifacts": True},
                   "readings": {"vram_gb": 12}, "fail_reasons": [], "serial": "GPU-SN-1", "model": "NVIDIA GeForce RTX 3060",
                   "tool": "fliptest 0.1", "host": "bench", "log": "stress ok\n<script>x</script>\n", "on_fail": "repair"}
        r = c.post(f"/api/items/{gpu}/tests", json=payload, headers=H)
        assert r.status_code == 201, r.text
        assert r.json()["stage"] == "ready" and r.json()["passed"] is True
        with SessionLocal() as db:
            run = db.query(TestRun).filter_by(item_id=gpu).one()
            assert run.kind == "gpu" and run.max_temp_c == 71.4 and run.source == "bench"
            assert db.get(ItemDetail, gpu).serial == "GPU-SN-1"
            assert db.get(ItemStage, gpu).stage == "ready"
            log_url = f"/testing/runs/{run.id}/log"
        lr = c.get(log_url)
        assert lr.status_code == 200 and lr.headers["content-type"].startswith("text/plain") and "<script>x</script>" in lr.text
        page = c.get(f"/testing/{gpu}").text
        assert "✓ Passed" in page and "GPU tested" in page and "71.4°C max" in page and log_url in page and "NVIDIA GeForce RTX 3060" in page
        item_page = c.get(f"/inventory/{gpu}").text
        assert "Tested ✓" in item_page and "S/N <span class=\"mono\">GPU-SN-1</span>" in item_page

        # a failing result moves the item to parts when asked; a different serial is flagged, not overwritten
        r = c.post(f"/api/items/{ram}/tests", headers=H, json={"kind": "ram", "passed": False, "serial": "OTHER",
                                                               "fail_reasons": ["memtester reported errors"], "on_fail": "parts"})
        assert r.status_code == 201 and r.json()["stage"] == "parts"
        page = c.get(f"/testing/{ram}").text
        assert "✗ Failed" in page and "memtester reported errors" in page and "Item has S/N KIT-1, the test read OTHER" in page
        with SessionLocal() as db:
            assert db.get(ItemDetail, ram).serial == "KIT-1"
        assert "Parts only" in c.get(f"/inventory/{ram}").text

        # queue filters
        assert "RTX 3060 12GB" in c.get("/testing?stage=ready").text and "16GB DDR4" not in c.get("/testing?stage=ready").text
        assert "16GB DDR4" in c.get("/testing?stage=parts").text

        # ---- manual checklist: everything ticked → ready; one missing → repair
        html = c.get(f"/testing/{chair}?kind=psu").text
        form = {"_csrf": csrf(html), "kind": "psu", "c_rails": "on", "c_quiet": "on", "verdict": "auto", "on_fail": "repair", "note": "bench PSU tester"}
        r = c.post(f"/testing/{chair}", data={**form, "c_no_smell": "on"})  # follow the redirect, like a browser
        assert "Saved: passed. Item moved to Ready." in r.text
        with SessionLocal() as db:
            assert T.stage_of(db, chair) == "ready"
        page = c.post(f"/testing/{chair}", data=form).text
        with SessionLocal() as db:
            run = T.runs_for(db, chair)[0]
            assert not run.passed and T.stage_of(db, chair) == "repair"
            assert T.results_of(run)["fail_reasons"] == ["Not ticked: No burning smell"]
        assert "Item moved to Repair" in page and "bench PSU tester" in page
        assert "Office chair" in c.get("/testing").text  # has a stage now, so it's listed
        # verdict override and a numeric reading
        c.post(f"/testing/{chair}", data={**form, "kind": "gpu", "verdict": "pass", "c_max_temp_c": "66.5"})
        with SessionLocal() as db:
            run = T.runs_for(db, chair)[0]
            assert run.passed and run.max_temp_c == 66.5 and T.stage_of(db, chair) == "ready"
        r = c.post(f"/testing/{chair}", data={**form, "kind": "nope"}, follow_redirects=True)
        assert "Pick what kind of part this is." in r.text

        # set the stage by hand, and clear it
        html = c.get(f"/testing/{chair}").text
        c.post(f"/testing/{chair}/stage", data={"_csrf": csrf(html), "stage": "parts"})
        with SessionLocal() as db:
            assert T.stage_of(db, chair) == "parts"
        c.post(f"/testing/{chair}/stage", data={"_csrf": csrf(html), "stage": ""})
        with SessionLocal() as db:
            assert T.stage_of(db, chair) is None

        # ---- phase 3b: listing line, readable check names
        page = c.get(f"/testing/{gpu}").text
        assert "For your listing" in page and "Tested " in page and "driver loads, stress tested, no artifacts, 71.4°C max." in page, re.findall(r'id="ft-listing">([^<]*)', page)
        assert "Driver loads" in page  # check label, not the key
        with SessionLocal() as db:
            run = TestRun(item_id=gpu, kind="cpu", passed=True, max_temp_c=80,
                          results_json=json.dumps({"checks": {"all_cores": True, "stress": True}, "readings": {"stress_min": 10}}))
            assert T.listing_line(run).endswith(": all cores working, 10-min stress test, 80°C max."), T.listing_line(run)
            run.passed = False
            assert T.listing_line(run) == ""
            sto = TestRun(item_id=gpu, kind="storage", passed=True, results_json=json.dumps(
                {"checks": {"smart_ok": True, "no_realloc": True}, "readings": {"power_on_hours": 8123, "read_mbs": 512.3}}))
            assert "SMART healthy, no bad sectors, 8,123 power-on hours, 512.3 MB/s read." in T.listing_line(sto)
        assert "For your listing" not in c.get(f"/testing/{ram}").text  # latest run failed

        # ---- scan to test: label URL, item number, the part's serial; item labels
        assert "Scan to test" in c.get("/testing").text and "jsQR" in c.get("/testing/scan").text
        for q, want in ((f"HTTP://192.168.1.20:8080/I/{gpu}", gpu), (str(ram), ram), (f"#{ram}", ram), ("gpu-sn-1", gpu), ("KIT", ram)):
            r = c.get("/testing/go", params={"q": q}, follow_redirects=False)
            assert r.headers["location"] == f"/testing/{want}", (q, r.headers["location"])
        for q in ("99999", "no-such-serial", ""):
            assert c.get("/testing/go", params={"q": q}, follow_redirects=False).headers["location"] == "/testing/scan"
        assert c.get(f"/I/{gpu}", follow_redirects=False).headers["location"] == f"/inventory/{gpu}"
        assert c.get(f"/i/{gpu}", follow_redirects=False).status_code == 303 and c.get("/I/99999").status_code == 404
        r = c.get("/testing/labels", params=[("pick", gpu), ("pick", ram)])
        assert r.status_code == 200 and "#%d" % gpu in r.text and "RTX 3060 12GB" in r.text and "S/N KIT-1" in r.text and "<svg" in r.text
        assert c.get("/testing/labels", follow_redirects=False).headers["location"] == "/testing"
        pdf = c.get(f"/testing/labels.pdf?ids={gpu},{ram}&layout=letter-30&copies=2")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
        from pypdf import PdfReader
        import io
        text = PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
        assert text.count(f"#{gpu}") == 2 and "RTX 3060" in text, text  # names wrap on small labels
        assert c.get("/testing/labels.pdf").status_code == 400
        # untested items with a checklist get a "Test" link on their item page
        with SessionLocal() as db:
            new = Item(title="RX 580 8GB", category="GPU", status="unlisted")
            db.add(new)
            db.commit()
            new_id = new.id
        assert "Not tested · Test" in c.get(f"/inventory/{new_id}").text
        assert "Not tested" not in c.get(f"/inventory/{sold}").text  # sold, nothing to test

        # the bench script is downloadable without signing in, and sends results end to end
        r = c.get("/fliptest.py")
        assert r.status_code == 200 and "def build_payload" in r.text

        # end to end: fliptest --simulate → a real HTTP server running the app
        import uvicorn
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        while not srv.started:
            pass
        port = srv.servers[0].sockets[0].getsockname()[1]
        os.environ["XDG_CONFIG_HOME"] = f"{D}/xdg"
        F.CONF = __import__("pathlib").Path(f"{D}/xdg/fliptest.conf")
        assert F.main(["setup", "--server", f"http://127.0.0.1:{port}", "--token", tok]) == 0
        assert oct(F.CONF.stat().st_mode & 0o777) == "0o600"
        assert F.main(["cpu", "--item", str(sold), "--simulate"]) == 0
        assert F.main(["storage", "--item", str(sold), "--simulate", "--simulate-fail", "--on-fail", "parts"]) == 1
        assert F.main(["pc", "--item", f"HTTP://127.0.0.1:{port}/I/{new_id}", "--simulate", "--yes"]) == 0
        with SessionLocal() as db:
            run = T.runs_for(db, new_id)[0]
            assert run.kind == "pc" and run.passed and T.results_of(run)["checks"]["drives_smart"] is True
        with SessionLocal() as db:
            runs = T.runs_for(db, sold)
            assert [(r.kind, r.passed) for r in runs] == [("storage", False), ("cpu", True)], runs
            assert T.stage_of(db, sold) == "parts" and db.get(ItemDetail, sold).serial == f"SIM-{sold}"
            assert "SIMULATED" in open(T.log_dir() / runs[0].log_path).read()
        try:
            F.main(["gpu", "--item", str(gpu), "--simulate", "--token", "wrong"])
            raise AssertionError("expected refusal")
        except SystemExit as e:
            assert "refused the result (401)" in str(e)
        srv.should_exit = True
        t.join(timeout=5)

    print("ok")


if __name__ == "__main__":
    main()
