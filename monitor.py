"""Read-only sampling of Linux block devices and visible process file handles."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

MEDIA = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts", ".mp3", ".flac", ".ogg", ".wav", ".m4a"}
PLAYERS = {"vlc", "mpv", "totem", "celluloid", "haruna", "ffplay", "smplayer", "kodi.bin", "parole"}
PARTIAL = (".crdownload", ".part", ".download", ".partial")


def descendants(node):
    yield node
    for child in node.get("children", []):
        yield from descendants(child)


def inventory():
    columns = "KNAME,TYPE,TRAN,RM,HOTPLUG,MODEL,SIZE,MOUNTPOINTS"
    raw = subprocess.check_output(["lsblk", "--json", "--tree", "--bytes", "--output", columns],
                                  timeout=4, env={**os.environ, "LC_ALL": "C"})
    disks = {}
    for root in json.loads(raw)["blockdevices"]:
        name = root["kname"]
        location = os.path.realpath("/sys/class/block/" + name)
        if root["type"] not in ("disk", "rom") or not (root["rm"] or root["hotplug"]
                or root["tran"] in ("usb", "firewire", "mmc") or "/thunderbolt" in location):
            continue
        mounts = sorted({p for n in descendants(root) for p in n["mountpoints"] or [] if p})
        sizes = {}
        for path in mounts:
            try:
                sizes[os.stat(path).st_dev] = shutil.disk_usage(path)
            except OSError:
                continue
        dev = Path("/sys/class/block") / name
        try:
            sectors = (dev / "stat").read_text().split()
            counts = (int(sectors[2]) * 512, int(sectors[6]) * 512)
        except (OSError, IndexError, ValueError):
            continue
        try:
            seq = (dev / "diskseq").read_text().strip()
        except OSError:
            seq = location
        disks[name] = dict(model=(root["model"] or name).strip(), kind=(root["tran"] or "external").upper(),
                           size=root["size"], mounts=mounts, counts=counts, seq=seq,
                           used=sum(s.used for s in sizes.values()) if sizes else None)
    return disks


def activity(disks, proc=Path("/proc")):
    mounts = sorted(((mp.rstrip("/") + "/", name) for name, disk in disks.items()
                     for mp in disk["mounts"]), key=lambda item: -len(item[0]))
    if not mounts:
        return []
    rows = []
    for directory in proc.iterdir():
        if not directory.name.isdigit():
            continue
        try:
            app = (directory / "comm").read_text().strip()
            handles = list((directory / "fd").iterdir())
        except OSError:
            continue
        items = {}
        def record(path, mode, fd=None):
            if not path.startswith("/"):
                return
            drive = next((d for prefix, d in mounts if path.startswith(prefix) or path + "/" == prefix), None)
            if drive is None:
                return
            suffix = Path(path).suffix.lower()
            size = position = None
            if mode == "Running":
                label = mode
            elif mode == "Directory":
                label = "Working directory"
            else:
                try:
                    info = (directory / "fdinfo" / fd.name).read_text().splitlines()
                    position = int(next(s.split()[1] for s in info if s.startswith("pos:")))
                    flags = int(next(s.split()[1] for s in info if s.startswith("flags:")), 8)
                    writable = flags & os.O_ACCMODE in (os.O_WRONLY, os.O_RDWR)
                except (OSError, ValueError, StopIteration, IndexError):
                    writable = False
                if writable and path.lower().endswith(PARTIAL):
                    label = "Download file"
                    try:
                        size = fd.stat().st_size
                    except OSError:
                        pass
                elif suffix in MEDIA and app.casefold() in PLAYERS:
                    label = "Media open"
                else:
                    label = "Open for writing" if writable else "Open"
            items[(drive, path, label)] = dict(pid=int(directory.name), app=app, drive=drive,
                                               path=path, label=label, size=size, position=position,
                                               handle=fd.name if fd else mode)
        for link, mode in (("exe", "Running"), ("cwd", "Directory")):
            try:
                record(os.readlink(directory / link), mode)
            except OSError:
                pass
        try:
            executable = os.readlink(directory / "exe")
            if "/.mount_" in executable:
                entries = (directory / "environ").read_bytes().split(b"\0")
                image = next((entry[9:] for entry in entries if entry.startswith(b"APPIMAGE=")), b"")
                record(os.fsdecode(image), "Running")
        except OSError:
            pass
        for fd in handles:
            try:
                record(os.readlink(fd), "Open", fd)
            except OSError:
                continue
        rows.extend(items.values())
    priority = {"Download file": 0, "Media open": 1, "Running": 2, "Open for writing": 3, "Open": 4}
    return sorted(rows, key=lambda x: (priority.get(x["label"], 5), x["app"], x["pid"], x["path"]))


class Sampler:
    def __init__(self):
        self.previous = {}
        self.last = None
        self.handles = {}

    def sample(self):
        disks = inventory()
        now = time.monotonic()
        for name, disk in disks.items():
            old = self.previous.get(name)
            rates = [0.0, 0.0]
            if old and old["seq"] == disk["seq"]:
                rates = [max(0, a-b) / max(.001, now-self.last)
                         for a, b in zip(disk["counts"], old["counts"])]
            disk["read"], disk["write"] = rates
        self.previous, self.last = disks, now
        tasks = activity(disks)
        current = {}
        for row in tasks:
            key = (row["pid"], row["handle"], row["drive"], disks[row["drive"]]["seq"], row["path"])
            current[key] = row
            old = self.handles.get(key)
            row["detail"] = row["label"]
            if old and old["position"] is not None and row["position"] is not None:
                advanced = row["position"] > old["position"]
                if row["label"] == "Download file" and (advanced or (row["size"] or 0) > (old["size"] or 0)):
                    row["detail"] = "Download advancing"
                elif advanced and row["label"] == "Media open":
                    row["detail"] = "Reading media"
                elif advanced:
                    row["detail"] = "File I/O"
        self.handles = current
        return {"disks": disks, "activities": tasks}
