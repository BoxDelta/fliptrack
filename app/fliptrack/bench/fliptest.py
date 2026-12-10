#!/usr/bin/env python3
"""fliptest: test a PC part on a Linux bench PC and send the results to FlipTrack.

    python3 fliptest.py setup --server http://192.168.1.20:8080 --token ftb_...   # once
    python3 fliptest.py gpu --item 1042            # stress test, temps, driver, VRAM size
    python3 fliptest.py cpu --item 1043            # stress-ng on all threads, temps
    python3 fliptest.py ram --item 1044            # memtester (sudo locks the memory)
    sudo python3 fliptest.py storage --item 1045 --device /dev/sdb   # SMART health + read speed
    sudo python3 fliptest.py pc --item 1046        # whole PC: CPU stress, RAM, SMART on every drive, GPU, network, USB, audio, displays
    python3 fliptest.py gpu --item https://fliptrack.local/I/1042   # --item also takes a scanned label (USB scanners type the URL)
    python3 fliptest.py gpu --item 1042 --simulate # fake readings: try the whole flow safely

Results (pass/fail, max temperature, checks, serial, the full log) go to
POST <server>/api/items/<item>/tests. FlipTrack moves passed items to Ready and failed ones to
Repair (or Parts only with --on-fail parts). --dry-run prints the JSON instead of sending it.

Uses whatever is installed: nvidia-smi, lm_sensors (sensors), gpu-burn or glmark2, stress-ng,
memtester, smartctl (smartmontools), fio, memtest_vulkan (VRAM, AUR). Arch: pacman -S stress-ng lm_sensors smartmontools memtester glmark2
Only the Python standard library is needed.
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "fliptest 0.1"
CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "fliptest.conf"
LIMITS = {"gpu": 85.0, "cpu": 90.0, "pc": 90.0}  # default max temperature (°C) to pass


# ---------- small helpers

class Log:
    """Everything printed is also kept for the log sent with the result."""

    def __init__(self):
        self.lines: list[str] = []

    def __call__(self, *parts):
        line = " ".join(str(p) for p in parts)
        print(line, flush=True)
        self.lines.append(f"[{time.strftime('%H:%M:%S')}] {line}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def run(cmd: list[str], timeout: float | None = None, input: str | None = None) -> tuple[int, str]:
    """Run a command; (exit code, stdout+stderr). 127 if missing, 124 on timeout."""
    if not shutil.which(cmd[0]):
        return 127, f"{cmd[0]}: not installed"
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input,
                           stdin=None if input is not None else subprocess.DEVNULL)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return 124, out


def ask(question: str, assume: bool | None) -> bool | None:
    """A yes/no check the script can't see for itself. None = not checked (--yes or no terminal)."""
    if assume is not None or not sys.stdin.isatty():
        return None
    while True:
        a = input(f"{question} [y/n] ").strip().lower()
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False


# ---------- readings (each parser takes command output, so it can be tested without hardware)

def parse_nvidia_smi(out: str) -> list[dict]:
    """nvidia-smi --query-gpu=name,memory.total,serial,temperature.gpu,driver_version --format=csv,noheader,nounits"""
    gpus = []
    for line in out.strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 4:
            continue
        num = lambda s: float(s) if re.fullmatch(r"[\d.]+", s or "") else None  # noqa: E731
        mem = num(f[1])
        gpus.append({"name": f[0], "vram_gb": round(mem / 1024, 1) if mem else None,
                     "serial": "" if f[2] in ("", "[N/A]", "N/A", "0") else f[2],
                     "temp_c": num(f[3]), "driver": f[4] if len(f) > 4 else ""})
    return gpus


def parse_sensors(out: str, want: str = "cpu") -> float | None:
    """Hottest relevant temperature from `sensors -j`. want: cpu (k10temp/coretemp/zenpower) or gpu (amdgpu/nouveau)."""
    try:
        data = json.loads(out)
    except ValueError:
        return None
    chips = ("k10temp", "coretemp", "zenpower", "cpu_thermal") if want == "cpu" else ("amdgpu", "nouveau", "radeon", "i915", "xe")
    best = None
    for chip, feats in data.items():
        if not chip.startswith(chips) or not isinstance(feats, dict):
            continue
        for name, vals in feats.items():
            if not isinstance(vals, dict):
                continue
            if want == "cpu" and not re.match(r"(Tctl|Tdie|Package|Core|CPU|temp1)", name):
                continue
            for k, v in vals.items():
                if k.endswith("_input") and k.startswith("temp") and isinstance(v, (int, float)) and 0 < v < 150:
                    best = v if best is None else max(best, v)
    return round(best, 1) if best is not None else None


def parse_smart(out: str) -> dict:
    """smartctl -j -a: model, serial, health, power-on hours, reallocated/pending sectors (SATA or NVMe)."""
    try:
        d = json.loads(out)
    except ValueError:
        return {}
    r = {"model": d.get("model_name") or d.get("model_family") or "", "serial": d.get("serial_number") or "",
         "smart_ok": (d.get("smart_status") or {}).get("passed"),
         "power_on_hours": (d.get("power_on_time") or {}).get("hours")}
    attrs = {a.get("name"): (a.get("raw") or {}).get("value") for a in (d.get("ata_smart_attributes") or {}).get("table", [])}
    bad = [attrs.get(k) or 0 for k in ("Reallocated_Sector_Ct", "Current_Pending_Sector", "Offline_Uncorrectable")]
    nv = d.get("nvme_smart_health_information_log") or {}
    if nv:
        bad.append(nv.get("media_errors") or 0)
        r["percentage_used"] = nv.get("percentage_used")
        r["critical_warning"] = nv.get("critical_warning")
    r["bad_sectors"] = sum(int(b) for b in bad if isinstance(b, (int, float)))
    if r["power_on_hours"] is None:
        r["power_on_hours"] = attrs.get("Power_On_Hours")
    return r


def parse_lscpu(out: str) -> dict:
    info = dict(re.findall(r"^([^:\n]+):\s*(.+)$", out, re.M))
    return {"model": info.get("Model name", "").strip(), "threads": int(info.get("CPU(s)", "0") or 0),
            "online": info.get("On-line CPU(s) list", "").strip()}


def parse_item(text: str) -> int:
    """Item number from what was typed or scanned: 1042, #1042, or a label/page URL (…/I/1042, …/testing/1042)."""
    t = str(text or "").strip()
    m = re.search(r"/(?:i|inventory|testing)/(\d+)\b", t, re.I) or re.fullmatch(r"#?\s*(\d+)", t)
    if not m:
        raise argparse.ArgumentTypeError(f"not an item number or FlipTrack label: {t!r}")
    return int(m.group(1))


def parse_memtest_vulkan(out: str) -> bool | None:
    """memtest_vulkan output → True (standard test passed), False (errors found), None (didn't finish)."""
    if re.search(r"error(?:s)? found|errors? (?:detected|count)[^0\n]*[1-9]|total errors 0x0*[1-9a-f]", out, re.I):
        return False
    if re.search(r"test pass(?:ed)?", out, re.I):
        return True
    return None


def parse_lsblk(out: str) -> list[dict]:
    """`lsblk -J -d -o NAME,TYPE,SIZE,MODEL,ROTA,TRAN` → whole disks (no loop/zram/optical)."""
    try:
        devs = json.loads(out).get("blockdevices", [])
    except ValueError:
        return []
    return [{"dev": f"/dev/{d['name']}", "size": d.get("size") or "", "model": (d.get("model") or "").strip(),
             "hdd": str(d.get("rota")) in ("1", "True", "true"), "tran": d.get("tran") or ""}
            for d in devs if d.get("type") == "disk" and not str(d.get("name", "")).startswith(("zram", "loop"))]


def pc_inventory(root: Path = Path("/")) -> dict:
    """What a whole PC has, read from /sys and /proc (root is a parameter so tests can fake it)."""
    net = root / "sys/class/net"
    ifaces = []
    for d in sorted(net.glob("*")) if net.exists() else []:
        if d.name == "lo" or not ((d / "device").exists() or (d / "wireless").exists()):
            continue  # virtual interfaces (docker, bridges, vpn) have no device link
        state = (d / "operstate").read_text().strip() if (d / "operstate").exists() else "unknown"
        ifaces.append({"name": d.name, "wifi": (d / "wireless").exists() or (d / "phy80211").exists(), "up": state == "up"})
    displays = []
    for st in sorted((root / "sys/class/drm").glob("card*-*/status")):
        if st.read_text().strip() == "connected":
            displays.append(st.parent.name.split("-", 1)[1])
    cards = (root / "proc/asound/cards").read_text() if (root / "proc/asound/cards").exists() else ""
    sound = [m.group(1).strip() for m in re.finditer(r"^\s*\d+ \[[^\]]+\]: (.+)$", cards, re.M)]
    usb = [d for d in (root / "sys/bus/usb/devices").glob("*") if re.fullmatch(r"\d+-[\d.]+", d.name)] if (root / "sys/bus/usb/devices").exists() else []
    return {"ifaces": ifaces, "displays": displays, "sound": sound, "usb_devices": len(usb)}


class TempWatch(threading.Thread):
    """Samples a temperature function every few seconds while a stress test runs."""

    def __init__(self, read, every: float = 3.0):
        super().__init__(daemon=True)
        self.read, self.every, self.samples, self._halt = read, every, [], threading.Event()

    def run(self):
        while not self._halt.is_set():
            t = self.read()
            if t is not None:
                self.samples.append(t)
            self._halt.wait(self.every)

    def stop(self) -> float | None:
        self._halt.set()
        self.join(timeout=10)
        return max(self.samples) if self.samples else None


def cpu_temp() -> float | None:
    code, out = run(["sensors", "-j"], timeout=10)
    if code == 0:
        t = parse_sensors(out, "cpu")
        if t is not None:
            return t
    temps = []
    for z in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            temps.append(int(z.read_text()) / 1000)
        except (OSError, ValueError):
            pass
    return round(max(temps), 1) if temps else None


def gpu_temp() -> float | None:
    code, out = run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"], timeout=10)
    if code == 0 and out.strip().split("\n")[0].strip().isdigit():
        return float(out.strip().split("\n")[0])
    code, out = run(["sensors", "-j"], timeout=10)
    return parse_sensors(out, "gpu") if code == 0 else None


# ---------- tests. Each returns the payload fields: passed, checks, readings, max_temp_c, serial, model, fail_reasons

def stress_secs(a) -> int:
    return max(int(a.minutes * 60), 5)  # callers skip the stress test when --minutes is 0


def detect_gpu(a, log: Log, checks: dict, readings: dict, required: bool = True) -> dict | None:
    """Name, serial and driver of the GPU (nvidia-smi, else lspci + sysfs). Fills checks["driver"] and VRAM size."""
    code, out = run(["nvidia-smi", "--query-gpu=name,memory.total,serial,temperature.gpu,driver_version",
                     "--format=csv,noheader,nounits"], timeout=20)
    gpus = parse_nvidia_smi(out) if code == 0 else []
    gpu = gpus[a.index] if len(gpus) > a.index else None
    if gpu:
        log(f"GPU: {gpu['name']}, {gpu['vram_gb']} GB, driver {gpu['driver']}")
        checks["driver"] = True
        readings["vram_gb"] = gpu["vram_gb"]
    else:
        code, lsp = run(["lspci", "-nnk"], timeout=20)
        blocks = re.findall(r"^\S+ (?:VGA compatible controller|3D controller|Display controller).*?(?=^\S|\Z)", lsp, re.M | re.S)
        if not blocks:
            if not required:
                return None
            raise SystemExit("No GPU found (lspci shows no display controller).")
        block = blocks[min(a.index, len(blocks) - 1)]
        drv = re.search(r"Kernel driver in use: (\S+)", block)
        log("GPU:", block.splitlines()[0].split(": ", 1)[-1])
        checks["driver"] = bool(drv)
        log("Driver in use:", drv.group(1) if drv else "none")
        gpu = {"name": block.splitlines()[0].split(": ", 1)[-1][:120], "serial": ""}
        vram = list(Path("/sys/class/drm").glob("card*/device/mem_info_vram_total"))
        if vram:
            readings["vram_gb"] = round(int(vram[0].read_text()) / 1024**3, 1)
    return gpu


def vram_test(a, log: Log, checks: dict, reasons: list) -> None:
    """memtest_vulkan (AUR: memtest_vulkan-bin) for --vram-minutes; skipped with a note if it isn't installed."""
    if a.vram_minutes <= 0:
        return
    if not shutil.which("memtest_vulkan"):
        log("VRAM test: skipped (install memtest_vulkan from the AUR to test video memory)")
        return
    secs = max(int(a.vram_minutes * 60), 30)
    log(f"VRAM test: memtest_vulkan for {secs // 60} min {secs % 60} s…")
    code, out = run(["memtest_vulkan"], timeout=secs, input="\n")  # Enter = test the first (auto-selected) GPU
    log(out[-2500:].strip())
    res = parse_memtest_vulkan(out)
    if res is None:
        log("VRAM test: didn't reach a result (try a longer --vram-minutes; the standard test takes 5 minutes)")
        return
    checks["vram"] = res
    if not res:
        reasons.append("VRAM errors found (memtest_vulkan)")


def test_gpu(a, log: Log) -> dict:
    checks, readings, reasons = {}, {}, []
    gpu = detect_gpu(a, log, checks, readings)
    if not checks["driver"]:
        reasons.append("No driver loaded for the GPU")

    secs = stress_secs(a)
    tools = [(["gpu-burn", str(secs)], "gpu-burn"), (["glmark2", "--run-forever"], "glmark2"), (["vkmark", "--run-forever"], "vkmark")]
    tool = next(((c, n) for c, n in tools if shutil.which(c[0])), None)
    if tool is None:
        raise SystemExit("No GPU stress tool found. Install gpu-burn (NVIDIA, AUR) or glmark2 (pacman -S glmark2).")
    log(f"Stress test: {tool[1]} for {secs // 60} min {secs % 60} s (temperature sampled every 3 s)…")
    readings["stress_min"] = round(secs / 60, 1)
    watch = TempWatch(gpu_temp)
    watch.start()
    code, out = run(tool[0], timeout=secs + (60 if tool[1] == "gpu-burn" else 0))
    max_t = watch.stop()
    log(out[-3000:].strip())
    # glmark2/vkmark run until stopped, so a timeout (124) is the expected end
    ok = (code == 0 and "FAULTY" not in out) if tool[1] == "gpu-burn" else code in (0, 124)
    checks["stress"] = ok
    if not ok:
        reasons.append(f"{tool[1]} failed (exit {code})")
    if gpu.get("temp_c") is not None:
        readings["idle_temp_c"] = gpu["temp_c"]
    vram_test(a, log, checks, reasons)
    for q, key in (("Any artifacts, flicker or glitches on screen during the test?", "no_artifacts"),
                   ("Fans spin without grinding or rattling?", "fans")):
        ans = ask(q, a.yes)
        if ans is not None:
            checks[key] = (not ans) if key == "no_artifacts" else ans
            if not checks[key]:
                reasons.append({"no_artifacts": "Artifacts seen", "fans": "Fan problem"}[key])
    return {"checks": checks, "readings": readings, "max_temp_c": max_t, "serial": gpu.get("serial", ""),
            "model": gpu.get("name", ""), "fail_reasons": reasons}


def test_cpu(a, log: Log) -> dict:
    checks, readings, reasons = {}, {}, []
    _, out = run(["lscpu"], timeout=20)
    info = parse_lscpu(out)
    seen = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 0)  # online CPUs
    log(f"CPU: {info['model']}, {info['threads']} threads listed, {seen} online")
    checks["all_cores"] = info["threads"] > 0 and seen == info["threads"]
    readings["threads"] = seen
    if not checks["all_cores"]:
        reasons.append(f"Only {seen} of {info['threads']} threads online")
    if a.minutes <= 0:
        log("Stress test: skipped (--minutes 0)")
        t = cpu_temp()
        return {"checks": checks, "readings": readings, "max_temp_c": t, "serial": "", "model": info["model"], "fail_reasons": reasons}
    if not shutil.which("stress-ng"):
        raise SystemExit("stress-ng is not installed (Arch: sudo pacman -S stress-ng).")
    secs = stress_secs(a)
    log(f"Stress test: stress-ng on all threads for {secs // 60} min {secs % 60} s…")
    readings["stress_min"] = round(secs / 60, 1)
    idle = cpu_temp()
    watch = TempWatch(cpu_temp)
    watch.start()
    code, out = run(["stress-ng", "--cpu", "0", "--cpu-method", "all", "--verify", "--timeout", f"{secs}s", "--metrics-brief"],
                    timeout=secs + 60)
    max_t = watch.stop()
    log(out[-3000:].strip())
    checks["stress"] = code == 0
    if code != 0:
        reasons.append(f"stress-ng failed (exit {code})")
    if idle is not None:
        readings["idle_temp_c"] = idle
    return {"checks": checks, "readings": readings, "max_temp_c": max_t, "serial": "", "model": info["model"], "fail_reasons": reasons}


def test_ram(a, log: Log) -> dict:
    checks, readings, reasons = {}, {}, []
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    readings["size_gb"] = round(total / 1024**3, 1)
    log(f"Memory seen: {readings['size_gb']} GB")
    if a.expect_gb:
        checks["detected"] = readings["size_gb"] >= a.expect_gb * 0.9
        if not checks["detected"]:
            reasons.append(f"Expected about {a.expect_gb} GB, saw {readings['size_gb']} GB")
    code, out = run(["dmidecode", "-t", "memory"], timeout=20)
    speeds = [int(s) for s in re.findall(r"Configured (?:Memory|Clock) Speed: (\d+) MT/s", out)] if code == 0 else []
    if speeds:
        readings["speed_mts"] = max(speeds)
        log(f"Speed: {readings['speed_mts']} MT/s")
    if not shutil.which("memtester"):
        raise SystemExit("memtester is not installed (Arch: sudo pacman -S memtester), or use memtest86+ from a boot USB.")
    size = a.size or f"{max(int(total / 1024**2 * 0.7), 64)}M"
    log(f"memtester {size}, {a.loops} pass(es){'' if os.geteuid() == 0 else ' (not root: memory may not be locked; run with sudo)'}…")
    code, out = run(["memtester", size, str(a.loops)])
    log(out[-4000:].strip())
    checks["memtest"] = code == 0 and "FAILURE" not in out
    if not checks["memtest"]:
        reasons.append(f"memtester reported errors (exit {code})")
    return {"checks": checks, "readings": readings, "max_temp_c": None, "serial": "", "model": "", "fail_reasons": reasons}


def test_storage(a, log: Log) -> dict:
    if not a.device:
        raise SystemExit("Give the drive: --device /dev/sdb (check with lsblk; never your system drive for write tests).")
    checks, readings, reasons = {}, {}, []
    code, out = run(["smartctl", "-j", "-a", a.device], timeout=60)
    if code == 127:
        raise SystemExit("smartctl is not installed (Arch: sudo pacman -S smartmontools).")
    s = parse_smart(out)
    if not s:
        raise SystemExit(f"smartctl could not read {a.device} (run with sudo?).")
    log(f"Drive: {s['model']} S/N {s['serial']}, {s['power_on_hours']} h, bad sectors {s['bad_sectors']}, SMART {'PASSED' if s['smart_ok'] else 'FAILED'}")
    checks["smart_ok"] = bool(s["smart_ok"])
    checks["no_realloc"] = s["bad_sectors"] == 0
    if not checks["smart_ok"]:
        reasons.append("SMART health check failed")
    if not checks["no_realloc"]:
        reasons.append(f"{s['bad_sectors']} reallocated/pending/bad sectors")
    if s["power_on_hours"] is not None:
        readings["power_on_hours"] = s["power_on_hours"]
    if s.get("percentage_used") is not None:
        readings["wear_pct"] = s["percentage_used"]
    if not a.no_read_test:
        mbs = read_speed(a.device, log)
        if mbs is not None:
            readings["read_mbs"] = mbs
    return {"checks": checks, "readings": readings, "max_temp_c": None, "serial": s["serial"], "model": s["model"],
            "fail_reasons": reasons, "device": a.device}


def test_pc(a, log: Log) -> dict:
    """Whole PC: CPU stress + temps, RAM size, SMART on every drive, GPU driver (stress optional), network,
    Wi-Fi, USB, audio and displays; then asks about ports it can't check by itself."""
    checks, readings, reasons = {"os": True}, {}, []
    cpu = test_cpu(a, log)
    checks.update(cpu["checks"])
    readings.update(cpu["readings"])
    reasons += cpu["fail_reasons"]
    max_t = cpu["max_temp_c"]

    readings["ram_gb"] = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3, 1)
    log(f"Memory: {readings['ram_gb']} GB")
    if a.expect_gb:
        checks["ram_size"] = readings["ram_gb"] >= a.expect_gb * 0.9
        if not checks["ram_size"]:
            reasons.append(f"Expected about {a.expect_gb} GB of RAM, saw {readings['ram_gb']} GB")

    _, out = run(["lsblk", "-J", "-d", "-o", "NAME,TYPE,SIZE,MODEL,ROTA,TRAN"], timeout=20)
    disks = parse_lsblk(out)
    readings["drives"] = ", ".join(f"{d['model'] or d['dev']} {d['size']}" for d in disks) or "none"
    log("Drives:", readings["drives"])
    smart_ok, unread = True, []
    for d in disks:
        code, out = run(["smartctl", "-j", "-a", d["dev"]], timeout=60)
        sm = parse_smart(out) if code != 127 else {}
        if sm.get("smart_ok") is None:
            unread.append(d["dev"])
            continue
        bad = (not sm["smart_ok"]) or sm["bad_sectors"] > 0
        log(f"  {d['dev']}: SMART {'PASSED' if sm['smart_ok'] else 'FAILED'}, {sm['power_on_hours']} h, bad sectors {sm['bad_sectors']}")
        if bad:
            smart_ok = False
            reasons.append(f"{d['dev']} ({d['model']}): SMART {'failed' if not sm['smart_ok'] else str(sm['bad_sectors']) + ' bad sectors'}")
    if unread:
        log(f"  SMART not read for {', '.join(unread)} (run with sudo, and install smartmontools)")
    if disks and len(unread) < len(disks):
        checks["drives_smart"] = smart_ok
    if not disks:
        checks["drives_smart"] = False
        reasons.append("No drives found")

    gchecks, greadings = {}, {}
    gpu = detect_gpu(a, log, gchecks, greadings, required=False)
    if gpu:
        readings["gpu"] = gpu["name"]
        checks["gpu_driver"] = gchecks.get("driver", False)
        if not checks["gpu_driver"]:
            reasons.append("No driver loaded for the GPU")
        if greadings.get("vram_gb"):
            readings["vram_gb"] = greadings["vram_gb"]
        if a.gpu_minutes > 0:
            sub = argparse.Namespace(**{**vars(a), "minutes": a.gpu_minutes, "yes": True})
            g = test_gpu(sub, log)
            checks["gpu_stress"] = g["checks"].get("stress", False)
            reasons += [r for r in g["fail_reasons"] if r not in reasons]
            if g["max_temp_c"] is not None:
                readings["gpu_max_temp_c"] = g["max_temp_c"]
                limit = a.max_temp if a.max_temp is not None else LIMITS["gpu"]
                if g["max_temp_c"] > limit:
                    reasons.append(f"GPU max temperature {g['max_temp_c']:g}°C is over the {limit:g}°C limit")

    inv = pc_inventory()
    wifi = [i for i in inv["ifaces"] if i["wifi"]]
    checks["network"] = any(i["up"] for i in inv["ifaces"])
    readings["network"] = ", ".join(f"{i['name']}{' (Wi-Fi)' if i['wifi'] else ''}{' up' if i['up'] else ''}" for i in inv["ifaces"]) or "none"
    log(f"Network: {readings['network']}")
    if not checks["network"]:
        reasons.append("No network connection")
    if wifi:
        checks["wifi_seen"] = True
    readings["usb_devices"] = inv["usb_devices"]
    readings["displays"] = ", ".join(inv["displays"]) or "none"
    readings["sound"] = "; ".join(inv["sound"]) or "none"
    log(f"USB devices: {inv['usb_devices']} · displays connected: {readings['displays']} · sound: {readings['sound']}")
    checks["audio_seen"] = bool(inv["sound"])
    if not inv["sound"]:
        reasons.append("No sound card found")

    for q, key in (("Did every USB port work (plug a stick or mouse into each)?", "ports"),
                   ("Does audio play from the headphone / speaker jack?", "audio"),
                   ("Does every display output work?", "display_ports")):
        ans = ask(q, a.yes)
        if ans is not None:
            checks[key] = ans
            if not ans:
                reasons.append({"ports": "A USB port doesn't work", "audio": "No audio output", "display_ports": "A display output doesn't work"}[key])
    _, out = run(["cat", "/sys/class/dmi/id/product_name"], timeout=5)
    _, vendor = run(["cat", "/sys/class/dmi/id/sys_vendor"], timeout=5)
    model = " ".join(x.strip() for x in (vendor, out) if x.strip() and "not installed" not in x and "To be filled" not in x)
    _, serial = run(["cat", "/sys/class/dmi/id/product_serial"], timeout=5)  # readable by root only
    serial = serial.strip() if "Permission" not in serial and "not installed" not in serial and "To be filled" not in serial else ""
    return {"checks": checks, "readings": readings, "max_temp_c": max_t, "serial": serial,
            "model": model or cpu["model"], "fail_reasons": reasons}


def read_speed(dev: str, log: Log) -> float | None:
    """Sequential read speed (read-only). fio if installed, else dd of 1 GiB."""
    if shutil.which("fio"):
        code, out = run(["fio", "--name=read", f"--filename={dev}", "--rw=read", "--bs=1M", "--size=1G", "--direct=1",
                         "--readonly", "--output-format=json"], timeout=300)
        try:
            bw = json.loads(out[out.index("{"):])["jobs"][0]["read"]["bw"]  # KiB/s
            mbs = round(bw * 1024 / 1e6, 1)
            log(f"Read speed (fio): {mbs} MB/s")
            return mbs
        except (ValueError, KeyError, IndexError):
            pass
    t0 = time.time()
    code, out = run(["dd", f"if={dev}", "of=/dev/null", "bs=1M", "count=1024", "iflag=direct"], timeout=300)
    m = re.search(r"([\d.,]+) ([MG])B/s", out)
    if code == 0 and m:
        mbs = float(m.group(1).replace(",", ".")) * (1000 if m.group(2) == "G" else 1)
        log(f"Read speed (dd): {mbs} MB/s ({time.time() - t0:.0f} s)")
        return round(mbs, 1)
    log("Read speed: could not measure (needs sudo?)")
    return None


def simulate(a, log: Log) -> dict:
    """Plausible fake readings for trying the whole flow without stressing anything."""
    rnd = random.Random(a.item)
    log(f"SIMULATED {a.kind} test (no hardware touched)")
    fake = {
        "gpu": ({"driver": True, "stress": True, "no_artifacts": True, "fans": True}, {"vram_gb": 12}, 60 + rnd.random() * 20, "Simulated GPU"),
        "cpu": ({"all_cores": True, "stress": True}, {"threads": 12}, 65 + rnd.random() * 20, "Simulated CPU"),
        "ram": ({"detected": True, "memtest": True}, {"size_gb": 16, "speed_mts": 3200}, None, "Simulated RAM"),
        "storage": ({"smart_ok": True, "no_realloc": True}, {"power_on_hours": 8123, "read_mbs": 512.3}, None, "Simulated SSD"),
        "pc": ({"os": True, "all_cores": True, "stress": True, "drives_smart": True, "gpu_driver": True, "network": True, "audio_seen": True},
               {"threads": 8, "ram_gb": 16, "drives": "Simulated SSD 500G", "usb_devices": 4}, 70 + rnd.random() * 10, "Simulated PC"),
    }[a.kind]
    checks, readings, temp, model = fake
    reasons = []
    if a.simulate_fail:
        key = next(iter(checks))
        checks = {**checks, key: False}
        reasons.append(f"Simulated failure: {key}")
    for i in range(3):
        log(f"  …step {i + 1}/3")
    return {"checks": checks, "readings": readings, "max_temp_c": round(temp, 1) if temp else None,
            "serial": f"SIM-{a.item}", "model": model, "fail_reasons": reasons}


TESTS = {"gpu": test_gpu, "cpu": test_cpu, "ram": test_ram, "storage": test_storage, "pc": test_pc}


def build_payload(a, r: dict, log: Log) -> dict:
    """Decide pass/fail and shape the JSON for POST /api/items/<item>/tests."""
    reasons = list(r.get("fail_reasons") or [])
    limit = a.max_temp if a.max_temp is not None else LIMITS.get(a.kind)
    t = r.get("max_temp_c")
    if t is not None and limit is not None and t > limit:
        reasons.append(f"Max temperature {t:g}°C is over the {limit:g}°C limit")
    passed = not reasons and all(v is not False for v in r.get("checks", {}).values())
    for k, v in r.get("checks", {}).items():
        if v is False and not any(k in x for x in reasons):
            reasons.append(f"Check failed: {k}")
    log(f"Result: {'PASSED' if passed else 'FAILED'}" + (f" (max {t:g}°C)" if t is not None else ""))
    for x in reasons:
        log(" -", x)
    return {"kind": a.kind, "passed": passed, "max_temp_c": t, "checks": r.get("checks", {}), "readings": r.get("readings", {}),
            "fail_reasons": reasons, "serial": r.get("serial") or "", "model": r.get("model") or "", "device": r.get("device") or "",
            "on_fail": a.on_fail, "tool": VERSION + (" (simulated)" if a.simulate else ""), "host": platform.node(),
            "log": log.text()}


def send(server: str, token: str, item: int, payload: dict) -> dict:
    req = urllib.request.Request(f"{server.rstrip('/')}/api/items/{item}/tests", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                                          "User-Agent": VERSION})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except ValueError:
            msg = e.reason
        raise SystemExit(f"FlipTrack refused the result ({e.code}): {msg}") from None
    except urllib.error.URLError as e:
        raise SystemExit(f"Could not reach FlipTrack at {server}: {e.reason}") from None


# ---------- CLI

def load_conf() -> tuple[str, str]:
    c = configparser.ConfigParser()
    c.read(CONF)
    s = c["fliptest"] if c.has_section("fliptest") else {}
    return (os.environ.get("FLIPTEST_SERVER") or s.get("server", ""), os.environ.get("FLIPTEST_TOKEN") or s.get("token", ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fliptest", description="Test a part on this PC and send the result to FlipTrack.")
    sub = ap.add_subparsers(dest="kind", required=True)
    st = sub.add_parser("setup", help="save the FlipTrack address and bench token")
    st.add_argument("--server", required=True)
    st.add_argument("--token", required=True)
    for k, h in (("gpu", "graphics card"), ("cpu", "processor"), ("ram", "memory"), ("storage", "SSD / HDD"), ("pc", "whole PC (this one)")):
        p = sub.add_parser(k, help=f"test a {h}")
        p.add_argument("--item", type=parse_item, required=True,
                       help="FlipTrack item number, or scan its label (a USB scanner types the URL)")
        p.add_argument("--server", help="FlipTrack address (default: saved by setup)")
        p.add_argument("--token", help="bench token (default: saved by setup)")
        p.add_argument("--on-fail", choices=("repair", "parts"), default="repair", help="where a failed item goes")
        p.add_argument("--yes", action="store_const", const=True, default=None, help="skip the questions (artifacts, fans)")
        p.add_argument("--dry-run", action="store_true", help="print the result instead of sending it")
        p.add_argument("--simulate", action="store_true", help="fake readings, no stress test (to try the flow)")
        p.add_argument("--simulate-fail", action="store_true", help=argparse.SUPPRESS)
        if k in ("gpu", "cpu", "pc"):
            p.add_argument("--minutes", type=float, default=20 if k == "gpu" else 10, help="stress test length" + (" (CPU)" if k == "pc" else ""))
            p.add_argument("--max-temp", type=float, default=None, help=f"fail above this °C (default {LIMITS[k]:g})")
        else:
            p.set_defaults(minutes=0, max_temp=None)
        if k in ("gpu", "pc"):
            p.add_argument("--index", type=int, default=0, help="which GPU if there are several")
            p.add_argument("--vram-minutes", type=float, default=6 if k == "gpu" else 0,
                           help="memtest_vulkan VRAM test length (0 = skip)")
        if k == "pc":
            p.add_argument("--gpu-minutes", type=float, default=0, help="also stress the GPU this long (0 = just check the driver)")
            p.add_argument("--expect-gb", type=float, help="fail if less RAM than this is seen")
        if k == "ram":
            p.add_argument("--size", help="memtester size, e.g. 4G (default 70%% of RAM)")
            p.add_argument("--loops", type=int, default=1)
            p.add_argument("--expect-gb", type=float, help="fail if less memory than this is seen")
        if k == "storage":
            p.add_argument("--device", help="e.g. /dev/sdb or /dev/nvme1n1")
            p.add_argument("--no-read-test", action="store_true")
    a = ap.parse_args(argv)

    if a.kind == "setup":
        CONF.parent.mkdir(parents=True, exist_ok=True)
        CONF.write_text(f"[fliptest]\nserver = {a.server.rstrip('/')}\ntoken = {a.token}\n")
        CONF.chmod(0o600)
        print(f"Saved to {CONF}")
        return 0

    server, token = load_conf()
    server, token = a.server or server, a.token or token
    if not a.dry_run and not (server and token):
        raise SystemExit("Run `fliptest.py setup --server URL --token TOKEN` first (see FlipTrack → Testing → Bench setup).")
    log = Log()
    log(f"{VERSION} · {a.kind} test for item {a.item} on {platform.node()}")
    r = simulate(a, log) if a.simulate else TESTS[a.kind](a, log)
    payload = build_payload(a, r, log)
    if a.dry_run:
        print(json.dumps({k: v for k, v in payload.items() if k != "log"}, indent=2))
        return 0 if payload["passed"] else 1
    res = send(server, token, a.item, payload)
    print(f"Sent. Item {a.item} ({res.get('title', '')}) is now: {res.get('stage')}. {server.rstrip('/')}{res.get('url', '')}")
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
