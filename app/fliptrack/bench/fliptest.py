#!/usr/bin/env python3
"""fliptest: test a PC part on a Linux or Windows bench PC and send the results to FlipTrack.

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
Without stress-ng or memtester it uses its own CPU stress and RAM pattern test (plain Python).

Windows (PowerShell as Administrator, Python 3 from python.org; run with `py fliptest.py …`):
hardware is read with PowerShell (CIM), drives with smartctl (smartmontools for Windows),
temperatures from LibreHardwareMonitor while it runs (WMI). GPU stress: start FurMark or Unigine
Heaven when asked; fliptest watches temperatures meanwhile. memtest_vulkan.exe next to this script
adds the VRAM test. Storage: --device /dev/sdb (smartctl names, `smartctl --scan`).
Only the Python standard library is needed.
"""
from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import math
import multiprocessing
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

VERSION = "fliptest 0.2"
WIN = os.name == "nt"
HERE = Path(__file__).resolve().parent
CONF = (Path(os.environ.get("APPDATA") or Path.home()) if WIN
        else Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))) / "fliptest.conf"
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
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, input=input,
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


def find_tool(name: str) -> str | None:
    """A program on PATH, or next to this script (handy on Windows: drop memtest_vulkan.exe beside it)."""
    found = shutil.which(name)
    if found:
        return found
    for cand in (HERE / name, HERE / f"{name}.exe"):
        if cand.is_file():
            return str(cand)
    return None


def is_admin() -> bool:
    if WIN:
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False
    return os.geteuid() == 0


def _memstatus():
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                                              "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m


def total_ram() -> int:
    """Installed memory the OS sees, in bytes."""
    if WIN:
        return int(_memstatus().ullTotalPhys)
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def avail_ram() -> int:
    if WIN:
        return int(_memstatus().ullAvailPhys)
    try:
        m = re.search(r"^MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)
        return int(m.group(1)) * 1024 if m else total_ram() // 2
    except OSError:
        return total_ram() // 2


def ps(script: str, timeout: float = 60):
    """Windows: run a PowerShell snippet and return its output objects parsed from JSON (None on failure)."""
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return None
    code, out = run([exe, "-NoProfile", "-NonInteractive", "-Command",
                     f"$ProgressPreference='SilentlyContinue'; {script} | ConvertTo-Json -Depth 4 -Compress"], timeout=timeout)
    return parse_ps_json(out) if code == 0 else None


# ---------- readings (each parser takes command output, so it can be tested without hardware)

def parse_ps_json(out: str):
    """ConvertTo-Json output → Python. Strips anything PowerShell printed before the JSON."""
    out = (out or "").strip()
    start = min([i for i in (out.find("{"), out.find("[")) if i >= 0], default=-1)
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except ValueError:
        return None


def as_list(v) -> list[dict]:
    """PowerShell gives one object instead of a one-item list; normalise to a list of dicts."""
    if v is None:
        return []
    return [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, dict)]


def parse_win_cpu(objs) -> dict:
    """Win32_Processor (Name, NumberOfLogicalProcessors) → model and thread count (all sockets)."""
    cpus = as_list(objs)
    return {"model": (cpus[0].get("Name") or "").strip() if cpus else "",
            "threads": sum(int(c.get("NumberOfLogicalProcessors") or 0) for c in cpus)}


def parse_win_memory(objs) -> dict:
    """Win32_PhysicalMemory → module count, total GB and the configured speed (MT/s)."""
    mods = as_list(objs)
    speeds = [int(m.get("ConfiguredClockSpeed") or m.get("Speed") or 0) for m in mods]
    return {"modules": len(mods), "size_gb": round(sum(int(m.get("Capacity") or 0) for m in mods) / 1024**3, 1),
            "speed_mts": max(speeds) if any(speeds) else None,
            "parts": ", ".join(sorted({(m.get("PartNumber") or "").strip() for m in mods} - {""}))}


BASIC_DISPLAY = re.compile(r"Microsoft Basic (Display|Render)", re.I)
VIRTUAL_DISPLAY = re.compile(r"Remote Display|Virtual Display|Parsec|Meta Virtual|Hyper-V|Citrix|IddSample|Spacedesk|Mirage", re.I)


def parse_win_gpus(objs) -> list[dict]:
    """Win32_VideoController → GPUs. A card without its driver shows as Microsoft Basic Display Adapter.
    AdapterRAM is a 32-bit field (wrong above 4 GB), so VRAM is only kept when it's below that."""
    gpus = []
    for v in as_list(objs):
        name = (v.get("Name") or "").strip()
        if not name or VIRTUAL_DISPLAY.search(name):
            continue
        ram = v.get("AdapterRAM")
        basic = bool(BASIC_DISPLAY.search(name))
        gpus.append({"name": name, "driver": "" if basic else (v.get("DriverVersion") or ""),
                     "driver_ok": not basic and bool(v.get("DriverVersion")) and int(v.get("ConfigManagerErrorCode") or 0) == 0,
                     "vram_gb": round(ram / 1024**3, 1) if isinstance(ram, (int, float)) and 0 < ram < 4 * 1024**3 - 2**20 else None,
                     "serial": "", "temp_c": None})
    gpus.sort(key=lambda g: (not g["driver_ok"] and not BASIC_DISPLAY.search(g["name"]), bool(re.search(r"Intel", g["name"]))))
    return gpus


def parse_lhm(objs, want: str = "cpu") -> float | None:
    """LibreHardwareMonitor / OpenHardwareMonitor WMI sensors (Name, SensorType, Value, Identifier) → hottest CPU or GPU temp."""
    best = None
    for s in as_list(objs):
        if (s.get("SensorType") or "") != "Temperature":
            continue
        ident, name, val = (s.get("Identifier") or "").lower(), s.get("Name") or "", s.get("Value")
        if not isinstance(val, (int, float)) or not 0 < val < 150:
            continue
        if want == "cpu" and not (re.match(r"/(amdcpu|intelcpu)", ident) and re.search(r"Package|Tctl|Tdie|Core|CPU", name)):
            continue
        if want == "gpu" and not re.match(r"/(gpu|nvidiagpu|atigpu)", ident):
            continue
        best = val if best is None else max(best, val)
    return round(best, 1) if best is not None else None


def parse_win_acpi(objs) -> float | None:
    """MSAcpi_ThermalZoneTemperature (tenths of a kelvin) → hottest °C. Many boards report nothing useful here."""
    temps = [round(int(t["CurrentTemperature"]) / 10 - 273.15, 1) for t in as_list(objs)
             if isinstance(t.get("CurrentTemperature"), (int, float))]
    temps = [t for t in temps if 0 < t < 150]
    return max(temps) if temps else None


def parse_smart_scan(out: str) -> list[dict]:
    """`smartctl --scan -j` → [{"dev": "/dev/sda", "type": "ata", "info": "…"}] (Windows: /dev/sda = PhysicalDrive0)."""
    try:
        devs = json.loads(out).get("devices", [])
    except (ValueError, AttributeError):
        return []
    return [{"dev": d["name"], "type": d.get("type") or "", "info": d.get("info_name") or "", "size": "", "model": ""}
            for d in devs if d.get("name")]


def win_physical_drive(dev: str) -> str | None:
    r"""smartctl's Windows names → the raw device to read: /dev/sdb or /dev/pd1 → \\.\PhysicalDrive1."""
    m = re.fullmatch(r"/dev/sd([a-z])", dev or "") or re.fullmatch(r"/dev/pd(\d+)", dev or "")
    if not m:
        return None
    n = ord(m.group(1)) - ord("a") if m.group(1).isalpha() else int(m.group(1))
    return rf"\\.\PhysicalDrive{n}"


JUNK = re.compile(r"To be filled|System Product Name|System manufacturer|Default string|O\.E\.M\.|^None$|^0+$", re.I)


def parse_win_inventory(d) -> dict:
    """The PowerShell inventory in win_inventory() → the same shape as pc_inventory(), plus model and serial."""
    d = d if isinstance(d, dict) else {}
    ifaces = []
    for n in as_list(d.get("net")):
        desc = f"{n.get('Name') or ''} {n.get('InterfaceDescription') or ''}"
        wifi = n.get("NdisPhysicalMedium") == 9 or bool(re.search(r"Wi-?Fi|Wireless|802\.11|WLAN", desc, re.I))
        ifaces.append({"name": n.get("Name") or "?", "wifi": wifi, "up": str(n.get("Status") or "").lower() == "up"})
    displays = [(m.get("InstanceName") or "").split("\\")[1] if "\\" in (m.get("InstanceName") or "") else (m.get("InstanceName") or "display")
                for m in as_list(d.get("displays")) if m.get("Active", True)]
    sound = [(x.get("Name") or "").strip() for x in as_list(d.get("sound")) if (x.get("Name") or "").strip()]
    system = d.get("system") if isinstance(d.get("system"), dict) else {}
    model = " ".join(x.strip() for x in (system.get("Manufacturer") or "", system.get("Model") or "") if x.strip() and not JUNK.search(x.strip()))
    serial = ((d.get("bios") or {}).get("SerialNumber") or "").strip() if isinstance(d.get("bios"), dict) else ""
    return {"ifaces": ifaces, "displays": displays, "sound": sound, "usb_devices": int(d.get("usb") or 0),
            "model": model, "serial": "" if JUNK.search(serial or "None") else serial}


def parse_win_disks(objs) -> list[dict]:
    """Get-PhysicalDisk (FriendlyName, Size, MediaType, HealthStatus, DeviceId) → drives, when smartctl isn't installed."""
    out = []
    for d in as_list(objs):
        size = d.get("Size")
        out.append({"dev": f"/dev/pd{d.get('DeviceId')}", "type": "", "model": (d.get("FriendlyName") or "").strip(),
                    "size": f"{round(size / 1e9)}G" if isinstance(size, (int, float)) else "",
                    "health": d.get("HealthStatus") or ""})
    return out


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


def parse_size(text: str) -> int:
    """4G, 512M, 1.5G → bytes."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([KMGT]?)B?\s*", str(text or ""), re.I)
    if not m:
        raise SystemExit(f"Size like 4G or 512M, not {text!r}")
    return int(float(m.group(1)) * 1024 ** "BKMGT".index((m.group(2) or "B").upper()))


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


def win_temp(want: str) -> float | None:
    """LibreHardwareMonitor (or OpenHardwareMonitor) must be running for real readings; ACPI is a weak fallback for the CPU."""
    for ns in ("root/LibreHardwareMonitor", "root/OpenHardwareMonitor"):
        t = parse_lhm(ps(f"Get-CimInstance -Namespace {ns} -ClassName Sensor -ErrorAction Stop | "
                         "Where-Object SensorType -eq 'Temperature' | Select-Object Name,SensorType,Value,Identifier", timeout=20), want)
        if t is not None:
            return t
    if want == "cpu":
        return parse_win_acpi(ps("Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop | "
                                 "Select-Object CurrentTemperature", timeout=20))
    return None


def cpu_temp() -> float | None:
    if WIN:
        return win_temp("cpu")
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
    if WIN:
        return win_temp("gpu")
    code, out = run(["sensors", "-j"], timeout=10)
    return parse_sensors(out, "gpu") if code == 0 else None


# ---------- built-in tests (no extra tools: Windows, or Linux without stress-ng / memtester)

def _burn_round() -> tuple[bytes, float]:
    """A fixed piece of integer (SHA-256) and floating-point work; every round must give the same answer."""
    h = b"fliptest" * 4096
    for _ in range(40):
        h = hashlib.sha256(h).digest() * 1024
    x = 0.0
    for i in range(1, 30000):
        x += math.sqrt(i) * math.sin(i) / (1 + math.log(i))
    return h[:32], x


def _burn(args) -> tuple[int, int]:
    secs, ref = args
    end, rounds, bad = time.time() + secs, 0, 0
    while time.time() < end:
        if _burn_round() != ref:
            bad += 1
        rounds += 1
    return rounds, bad


def builtin_cpu_stress(secs: int, threads: int, log: Log) -> tuple[bool, str]:
    """Every thread repeats a fixed calculation and checks the answer: a wrong result or a crashed worker fails."""
    ref = _burn_round()
    try:
        with multiprocessing.Pool(threads) as pool:
            res = pool.map(_burn, [(secs, ref)] * threads)
    except Exception as e:  # a worker died (e.g. the machine is unstable)
        return False, f"built-in stress stopped: {e}"
    rounds, bad = sum(r for r, _ in res), sum(b for _, b in res)
    return bad == 0, f"built-in stress: {threads} threads, {rounds} rounds, {bad} wrong results"


def ram_pattern_test(size: int, loops: int, log: Log) -> tuple[bool, str]:
    """Fill memory with patterns (and each block's own number, to catch address faults) and read them back.
    A user-space test: it catches bad modules that fail often; MemTest86 from a USB stick is more thorough."""
    chunk = 64 * 1024**2
    blocks = []
    try:
        for _ in range(max(1, size // chunk)):
            blocks.append(bytearray(chunk))
    except MemoryError:
        log(f"  (could only take {len(blocks) * 64} MB)")
    if not blocks:
        return False, "could not allocate memory"
    patterns = [b"\x00", b"\xff", b"\xaa", b"\x55", bytes(range(256))]
    errors = 0
    for loop in range(loops):
        for pat in patterns + [None]:
            refs = [(i.to_bytes(4, "little") * (chunk // 4)) if pat is None else None for i in range(len(blocks))]
            fill = None if pat is None else (pat * (chunk // len(pat) + 1))[:chunk]
            for i, b in enumerate(blocks):
                b[:] = refs[i] if pat is None else fill
            for i, b in enumerate(blocks):
                if b != (refs[i] if pat is None else fill):
                    errors += 1
            refs = None
        log(f"  pass {loop + 1}/{loops}: {errors} bad blocks so far")
    return errors == 0, f"pattern test: {len(blocks) * 64} MB × {loops} pass(es), {errors} bad 64 MB blocks"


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
    elif WIN:
        wg = parse_win_gpus(ps("Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,AdapterRAM,ConfigManagerErrorCode"))
        if not wg:
            if not required:
                return None
            raise SystemExit("No GPU found (Windows lists no display adapter).")
        gpu = wg[min(a.index, len(wg) - 1)]
        checks["driver"] = gpu["driver_ok"]
        log(f"GPU: {gpu['name']}, driver {gpu['driver'] or 'none (Microsoft Basic Display Adapter)'}")
        if gpu["vram_gb"]:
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
    exe = find_tool("memtest_vulkan")
    if not exe:
        log("VRAM test: skipped (" + ("put memtest_vulkan.exe from github.com/GpuZelenograd/memtest_vulkan/releases next to fliptest.py"
                                       if WIN else "install memtest_vulkan from the AUR") + " to test video memory)")
        return
    secs = max(int(a.vram_minutes * 60), 30)
    log(f"VRAM test: memtest_vulkan for {secs // 60} min {secs % 60} s…")
    code, out = run([exe], timeout=secs, input="\n")  # Enter = test the first (auto-selected) GPU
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
    if tool is None and (a.yes is not None or not sys.stdin.isatty()):
        raise SystemExit("No GPU stress tool found. " + ("Run fliptest in a terminal: it watches temperatures while you run FurMark or Unigine Heaven."
                                                         if WIN else "Install gpu-burn (NVIDIA, AUR) or glmark2 (pacman -S glmark2)."))
    readings["stress_min"] = round(secs / 60, 1)
    watch = TempWatch(gpu_temp)
    if tool is None:  # Windows (or no tool): the person runs a stress app, fliptest watches the temperature
        log(f"Stress test: start a GPU stress test now (FurMark, Unigine Heaven…) and leave it running for {secs // 60} min {secs % 60} s.")
        input("Press Enter once it's running… ")
        watch.start()
        log("Watching temperatures (sampled every 3 s)…")
        time.sleep(secs)
        max_t = watch.stop()
        log("Time's up: you can stop the stress test.")
        ok = ask("Did it run the whole time without crashing, freezing or a driver reset?", None)
        checks["stress"] = ok
        if ok is False:
            reasons.append("Crashed or reset during the stress test")
        if max_t is None:
            log("No GPU temperature readings" + (" (start LibreHardwareMonitor as admin, or use an NVIDIA card with nvidia-smi)" if WIN else ""))
    else:
        log(f"Stress test: {tool[1]} for {secs // 60} min {secs % 60} s (temperature sampled every 3 s)…")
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
    if WIN:
        info = parse_win_cpu(ps("Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors"))
    else:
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
    secs = stress_secs(a)
    ng = shutil.which("stress-ng")
    log(f"Stress test: {'stress-ng' if ng else 'built-in (stress-ng not found)'} on all threads for {secs // 60} min {secs % 60} s…")
    readings["stress_min"] = round(secs / 60, 1)
    idle = cpu_temp()
    watch = TempWatch(cpu_temp)
    watch.start()
    if ng:
        code, out = run(["stress-ng", "--cpu", "0", "--cpu-method", "all", "--verify", "--timeout", f"{secs}s", "--metrics-brief"],
                        timeout=secs + 60)
        ok, detail = code == 0, f"stress-ng failed (exit {code})"
        log(out[-3000:].strip())
    else:
        ok, detail = builtin_cpu_stress(secs, max(seen, 1), log)
        log(detail)
    max_t = watch.stop()
    if max_t is None and WIN:
        log("No CPU temperature readings: start LibreHardwareMonitor as admin to record them.")
    checks["stress"] = ok
    if not ok:
        reasons.append(detail)
    if idle is not None:
        readings["idle_temp_c"] = idle
    return {"checks": checks, "readings": readings, "max_temp_c": max_t, "serial": "", "model": info["model"], "fail_reasons": reasons}


def test_ram(a, log: Log) -> dict:
    checks, readings, reasons = {}, {}, []
    total = total_ram()
    readings["size_gb"] = round(total / 1024**3, 1)
    log(f"Memory seen: {readings['size_gb']} GB")
    if a.expect_gb:
        checks["detected"] = readings["size_gb"] >= a.expect_gb * 0.9
        if not checks["detected"]:
            reasons.append(f"Expected about {a.expect_gb} GB, saw {readings['size_gb']} GB")
    if WIN:
        mem = parse_win_memory(ps("Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,Speed,ConfiguredClockSpeed,PartNumber"))
        speeds = [mem["speed_mts"]] if mem["speed_mts"] else []
        if mem["modules"]:
            readings["modules"] = mem["modules"]
            log(f"Modules: {mem['modules']}{' (' + mem['parts'] + ')' if mem['parts'] else ''}")
    else:
        code, out = run(["dmidecode", "-t", "memory"], timeout=20)
        speeds = [int(s) for s in re.findall(r"Configured (?:Memory|Clock) Speed: (\d+) MT/s", out)] if code == 0 else []
    if speeds:
        readings["speed_mts"] = max(speeds)
        log(f"Speed: {readings['speed_mts']} MT/s")
    if shutil.which("memtester"):
        size = a.size or f"{max(int(total / 1024**2 * 0.7), 64)}M"
        log(f"memtester {size}, {a.loops} pass(es){'' if is_admin() else ' (not root: memory may not be locked; run with sudo)'}…")
        code, out = run(["memtester", size, str(a.loops)])
        log(out[-4000:].strip())
        checks["memtest"] = code == 0 and "FAILURE" not in out
        if not checks["memtest"]:
            reasons.append(f"memtester reported errors (exit {code})")
    else:
        size = parse_size(a.size) if a.size else int(avail_ram() * (0.6 if WIN else 0.7))
        log(f"Built-in RAM pattern test ({'memtester not found, ' if not WIN else ''}{size // 1024**2} MB, {a.loops} pass(es))…")
        ok, detail = ram_pattern_test(max(size, 64 * 1024**2), a.loops, log)
        log(detail)
        checks["memtest"] = ok
        if not ok:
            reasons.append(f"RAM {detail}")
    return {"checks": checks, "readings": readings, "max_temp_c": None, "serial": "", "model": "", "fail_reasons": reasons}


def test_storage(a, log: Log) -> dict:
    if not a.device:
        raise SystemExit("Give the drive: --device /dev/sdb (" + ("list them with: smartctl --scan" if WIN else "check with lsblk")
                         + "; it only reads, but pick the right one).")
    checks, readings, reasons = {}, {}, []
    code, out = run(["smartctl", "-j", "-a", a.device], timeout=60)
    if code == 127:
        raise SystemExit("smartctl is not installed (" + ("smartmontools for Windows: smartmontools.org, add it to PATH"
                                                          if WIN else "Arch: sudo pacman -S smartmontools") + ").")
    s = parse_smart(out)
    if not s:
        raise SystemExit(f"smartctl could not read {a.device} ({'run PowerShell as Administrator' if WIN else 'run with sudo'}?).")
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

    readings["ram_gb"] = round(total_ram() / 1024**3, 1)
    log(f"Memory: {readings['ram_gb']} GB")
    if a.expect_gb:
        checks["ram_size"] = readings["ram_gb"] >= a.expect_gb * 0.9
        if not checks["ram_size"]:
            reasons.append(f"Expected about {a.expect_gb} GB of RAM, saw {readings['ram_gb']} GB")

    if WIN:
        code, out = run(["smartctl", "--scan", "-j"], timeout=30)
        disks = parse_smart_scan(out) if code != 127 else []
        if not disks:
            disks = parse_win_disks(ps("Get-PhysicalDisk | Select-Object FriendlyName,Size,MediaType,HealthStatus,DeviceId"))
    else:
        _, out = run(["lsblk", "-J", "-d", "-o", "NAME,TYPE,SIZE,MODEL,ROTA,TRAN"], timeout=20)
        disks = parse_lsblk(out)
    readings["drives"] = ", ".join(f"{d['model'] or d.get('info') or d['dev']} {d['size']}".strip() for d in disks) or "none"
    log("Drives:", readings["drives"])
    smart_ok, unread = True, []
    for d in disks:
        code, out = run(["smartctl", "-j", "-a", *(["-d", d["type"]] if d.get("type") else []), d["dev"]], timeout=60)
        sm = parse_smart(out) if code != 127 else {}
        if sm.get("model") and not d.get("model"):
            d["model"] = sm["model"]
        if sm.get("smart_ok") is None and d.get("health"):  # Windows without smartctl: its own health status
            sm = {"smart_ok": d["health"].lower() == "healthy", "bad_sectors": 0, "power_on_hours": None}
        if sm.get("smart_ok") is None:
            unread.append(d["dev"])
            continue
        bad = (not sm["smart_ok"]) or sm["bad_sectors"] > 0
        log(f"  {d['dev']}: SMART {'PASSED' if sm['smart_ok'] else 'FAILED'}, {sm['power_on_hours']} h, bad sectors {sm['bad_sectors']}")
        if bad:
            smart_ok = False
            reasons.append(f"{d['dev']} ({d['model']}): SMART {'failed' if not sm['smart_ok'] else str(sm['bad_sectors']) + ' bad sectors'}")
    if unread:
        log(f"  SMART not read for {', '.join(unread)} ({'run as Administrator' if WIN else 'run with sudo'}, and install smartmontools)")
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

    inv = win_inventory() if WIN else pc_inventory()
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
    if WIN:
        model, serial = inv["model"], inv["serial"]
    else:
        _, out = run(["cat", "/sys/class/dmi/id/product_name"], timeout=5)
        _, vendor = run(["cat", "/sys/class/dmi/id/sys_vendor"], timeout=5)
        model = " ".join(x.strip() for x in (vendor, out) if x.strip() and "not installed" not in x and "To be filled" not in x)
        _, serial = run(["cat", "/sys/class/dmi/id/product_serial"], timeout=5)  # readable by root only
        serial = serial.strip() if "Permission" not in serial and "not installed" not in serial and "To be filled" not in serial else ""
    return {"checks": checks, "readings": readings, "max_temp_c": max_t, "serial": serial,
            "model": model or cpu["model"], "fail_reasons": reasons}


def win_inventory() -> dict:
    """Network adapters, sound devices, active displays, USB devices, maker/model and serial (Windows)."""
    return parse_win_inventory(ps(
        "[ordered]@{"
        "net=@(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Select-Object Name,InterfaceDescription,Status,NdisPhysicalMedium);"
        "sound=@(Get-CimInstance Win32_SoundDevice | Select-Object Name,Status);"
        "displays=@(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBasicDisplayParams -ErrorAction SilentlyContinue | Select-Object InstanceName,Active);"
        "usb=@(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object InstanceId -like 'USB\\VID_*').Count;"
        "system=(Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model);"
        "bios=(Get-CimInstance Win32_BIOS | Select-Object SerialNumber)}", timeout=90))


def raw_read_speed(path: str, log: Log, limit: int = 1024**3) -> float | None:
    """Read the first GiB of a raw disk (Windows: \\\\.\\PhysicalDriveN, needs Administrator)."""
    try:
        t0, done = time.perf_counter(), 0
        with open(path, "rb", buffering=0) as f:
            while done < limit:
                b = f.read(1024 * 1024)
                if not b:
                    break
                done += len(b)
        secs = time.perf_counter() - t0
    except OSError as e:
        log(f"Read speed: could not read {path} ({e.strerror or e}; run as Administrator?)")
        return None
    mbs = round(done / 1e6 / secs, 1) if secs > 0 and done else None
    if mbs:
        log(f"Read speed: {mbs} MB/s ({done // 1024**2} MB)")
    return mbs


def read_speed(dev: str, log: Log) -> float | None:
    """Sequential read speed (read-only). fio if installed, else dd of 1 GiB (Windows: a raw read of the drive)."""
    if WIN:
        path = win_physical_drive(dev)
        if not path:
            log(f"Read speed: skipped ({dev} isn't a /dev/sdX or /dev/pdN name)")
            return None
        return raw_read_speed(path, log)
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
            p.add_argument("--size", help="how much to test, e.g. 4G (default: memtester 70%% of RAM; built-in test 60-70%% of free RAM)")
            p.add_argument("--loops", type=int, default=1)
            p.add_argument("--expect-gb", type=float, help="fail if less memory than this is seen")
        if k == "storage":
            p.add_argument("--device", help="e.g. /dev/sdb or /dev/nvme1n1")
            p.add_argument("--no-read-test", action="store_true")
    a = ap.parse_args(argv)
    if WIN:  # the console code page can't print °C, … and ✓; replace instead of crashing
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except (AttributeError, ValueError):
                pass

    if a.kind == "setup":
        CONF.parent.mkdir(parents=True, exist_ok=True)
        CONF.write_text(f"[fliptest]\nserver = {a.server.rstrip('/')}\ntoken = {a.token}\n")
        CONF.chmod(0o600)
        print(f"Saved to {CONF}")
        return 0

    server, token = load_conf()
    server, token = a.server or server, a.token or token
    if not a.dry_run and not (server and token):
        raise SystemExit(f"Run `{'py' if WIN else 'python3'} fliptest.py setup --server URL --token TOKEN` first (see FlipTrack → Testing → Bench setup).")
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
