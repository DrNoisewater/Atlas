"""Settings: locations (drives/shares) and protection rules. Stored as JSON next to the index."""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path

# Roles decide how a location is treated.
#   primary — where you work (C:, the 500 GB drive)
#   backup  — a place copies are meant to land (6 TB HDD, the server share)
#   games   — Steam library; steamapps is skipped, anything personal found there is still protected
#   scratch — downloads/temp; indexed for search only
ROLES = ("primary", "backup", "games", "scratch")

# Categories, by extension. "code" is also assigned to anything inside a detected project folder.
CATEGORY_EXTS = {
    "photos": "jpg jpeg png heic heif webp gif bmp tif tiff raw cr2 cr3 nef arw dng orf rw2 raf psd xcf kra",
    "documents": "doc docx odt rtf txt md pdf xls xlsx ods csv ppt pptx odp pages numbers key epub one",
    "creative": "blend fbx obj stl 3mf ai svg afdesign afphoto prproj aep veg rpp als flp ptx sesx mid midi psarc",
    "code": "py js ts tsx jsx rs go c h cpp hpp cs java kt swift rb php lua sh ps1 bat sql html css scss vue svelte json yaml yml toml ini cfg sln csproj xaml gd",
    "video": "mp4 mkv mov avi wmv webm m4v mts m2ts",
    "audio": "mp3 flac wav ogg m4a aac opus wma aiff",
    "archives": "zip 7z rar tar gz bz2 xz iso",
    "apps": "exe msi dll sys appx msix",
}
EXT_TO_CATEGORY = {e: cat for cat, exts in CATEGORY_EXTS.items() for e in exts.split()}

# Files that mark a folder as a code project.
PROJECT_MARKERS = {".git", "package.json", "Cargo.toml", "pyproject.toml", "setup.py", "go.mod",
                   "pom.xml", "build.gradle", "CMakeLists.txt", "Makefile", "project.godot", "requirements.txt"}
PROJECT_MARKER_EXTS = (".sln", ".csproj", ".uproject", ".xcodeproj")

# Never indexed at all (rebuildable or system noise).
DEFAULT_SKIP_DIRS = ["$Recycle.Bin", "System Volume Information", "Windows", "WinSxS", "$WINDOWS.~BT",
                     "node_modules", "__pycache__", ".vs", ".gradle", ".cache",
                     ".pytest_cache", ".mypy_cache", ".next", ".nuxt", "steamapps", "ProgramData",
                     "Config.Msi", "Recovery", "PerfLogs"]
# Always skipped, not user-editable.
TRASH_DIR = ".atlas-trash"
VERSIONS_DIR = ".atlas-versions"      # older versions of backed-up files, inside the backup folder
ALWAYS_SKIP = {TRASH_DIR, VERSIONS_DIR}

# Folders that are safe to delete because a tool can rebuild them.
JUNK_DIRS = {"node_modules": "node_modules", "__pycache__": "Python cache", ".pytest_cache": "Python cache",
             ".mypy_cache": "Python cache", ".next": "Build cache", ".nuxt": "Build cache",
             ".gradle": "Build cache", ".vs": "Visual Studio cache"}

DEFAULT_SKIP_FILES = ["pagefile.sys", "hiberfil.sys", "swapfile.sys", "DumpStack.log.tmp", "desktop.ini", "Thumbs.db"]

# Folder names that turn videos into "home video" worth protecting.
PERSONAL_MEDIA_DIRS = {"dcim", "camera", "camera roll", "pictures", "photos", "my videos", "home videos", "screenshots"}


@dataclass
class Location:
    id: str
    name: str
    path: str
    role: str = "primary"
    device: str = ""          # physical disk label; two locations on one disk don't count as two copies
    enabled: bool = True
    label: str = ""           # this location's folder name inside the backup; fixed once so renaming is harmless
    volume: str = ""          # Windows volume serial, so a different drive on the same letter is noticed

    def device_key(self) -> str:
        return (self.device or default_device(self.path)).strip().lower()


@dataclass
class Rules:
    protect_categories: list = field(default_factory=lambda: ["code", "photos", "documents", "creative"])
    include_folders: list = field(default_factory=list)   # always protect everything under these
    exclude_folders: list = field(default_factory=list)   # never protect under these (still searchable)
    skip_dirs: list = field(default_factory=lambda: list(DEFAULT_SKIP_DIRS))
    copies_required: int = 2
    max_copies: int = 3                                    # cleanup suggests trimming copies beyond this many drives
    min_size: int = 1                                      # ignore empty files


@dataclass
class BackupSettings:
    home: str = ""            # id of the location chosen as THE backup
    vault_id: str = ""        # matches the marker file on that drive, so the wrong drive is never used
    auto: bool = False        # back up after every scan
    schedule: str = ""        # daily "HH:MM" Windows scheduled task, "" = off
    guard_percent: int = 25   # pause when more than this share of backed-up files changed or vanished at once


@dataclass
class Config:
    locations: list = field(default_factory=list)
    rules: Rules = field(default_factory=Rules)
    backup_folder_name: str = "Atlas Backup"
    backup: BackupSettings = field(default_factory=BackupSettings)

    # ---- persistence -------------------------------------------------
    @staticmethod
    def load(path: Path) -> "Config":
        """Read settings; if the file is damaged, fall back to the copy kept from the previous save."""
        path = Path(path)
        bak = path.with_suffix(".bak")
        for p in (path, bak):
            if not p.exists():
                continue
            try:
                return Config._parse(json.loads(p.read_text(encoding="utf-8")))
            except (ValueError, TypeError, AttributeError, OSError):
                continue
        if path.exists():     # both unreadable: keep the evidence, start clean
            os.replace(path, path.with_suffix(".broken"))
        return Config()

    @staticmethod
    def _parse(raw: dict) -> "Config":
        def pick(cls, d):
            return cls(**{k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__})
        return Config(locations=[pick(Location, l) for l in raw.get("locations", [])], rules=pick(Rules, raw.get("rules")),
                      backup_folder_name=raw.get("backup_folder_name", "Atlas Backup"),
                      backup=pick(BackupSettings, raw.get("backup")))

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        if path.exists():
            os.replace(path, path.with_suffix(".bak"))
        os.replace(tmp, path)

    def location(self, loc_id: str) -> Location | None:
        return next((l for l in self.locations if l.id == loc_id), None)

    def add_location(self, name: str, path: str, role: str = "primary", device: str = "") -> Location:
        loc = Location(id=uuid.uuid4().hex[:8], name=name, path=path, role=role, device=device)
        self.locations.append(loc)
        return loc

    def home(self) -> Location | None:
        return self.location(self.backup.home) if self.backup.home else None

    def label_for(self, loc: Location) -> str:
        """Folder name for this location inside the backup. Picked once, unique, never changes."""
        if not loc.label:
            base = "".join(ch if ch.isalnum() or ch in " ._-" else "_" for ch in loc.name).strip(" .") or "Location"
            taken = {l.label.lower() for l in self.locations if l is not loc and l.label}
            name, i = base, 2
            while name.lower() in taken:
                name, i = f"{base} ({i})", i + 1
            loc.label = name
        return loc.label

    def in_vault(self, rel: str) -> bool:
        """Is this path (relative to its location) inside an Atlas Backup folder, this PC's or another's?"""
        top = norm(rel).split(os.sep, 1)[0].lower()
        return top == self.backup_folder_name.lower() or top == "atlas backup" or top.startswith("atlas backup (")


def default_device(path: str) -> str:
    """Best guess at which physical disk a path lives on: drive letter, or \\\\host\\share."""
    p = path.replace("/", "\\")
    m = re.match(r"^\\\\([^\\]+)\\([^\\]+)", p)
    if m:
        return f"\\\\{m.group(1)}\\{m.group(2)}".lower()
    m = re.match(r"^([A-Za-z]):", p)
    if m:
        return m.group(1).upper() + ":"
    # POSIX (tests / Linux): treat each location as its own device unless the user says otherwise
    return str(Path(path).resolve())


def data_dir() -> Path:
    override = os.environ.get("ATLAS_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Atlas"
    return Path.home() / ".atlas"


def count(n: int, thing: str) -> str:
    """'1 file', '2,000 files', '3 copies'"""
    return f"{n:,} {thing}" if n == 1 else f"{n:,} {thing[:-1] + 'ies' if thing.endswith('y') else thing + 's'}"


def norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def lp(p: str) -> str:
    """Windows paths over 260 characters only work with the \\\\?\\ prefix."""
    if sys.platform == "win32" and len(p) > 240 and not p.startswith("\\\\?\\"):
        p = os.path.abspath(p)
        return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p
    return p


_seen_alive: dict = {}


def _alive(path: str) -> bool:
    """Is this path reachable? Remembered for a minute: an unplugged share can take many seconds to say no."""
    t, ok = _seen_alive.get(path, (0, False))
    if time.time() - t > 60:
        ok = os.path.isdir(path)
        _seen_alive[path] = (time.time(), ok)
    return ok


def nested_rel(inner: str, outer: str) -> str | None:
    """Where `inner` sits inside `outer`: "" when they are the same folder (even under two names, like
    Z:\\ and \\\\server\\share), a relative path when nested, None when unrelated."""
    reachable = _alive(inner) and _alive(outer)

    def same(a, b):
        if norm(a) == norm(b):
            return True
        try:
            return reachable and os.path.samefile(a, b)
        except OSError:
            return False
    cur, tail = os.path.normpath(inner), []
    while True:
        if same(cur, outer):
            return os.path.join(*reversed(tail)) if tail else ""
        parent = os.path.dirname(cur)
        if parent == cur or not os.path.basename(cur):
            return None
        tail.append(os.path.basename(cur))
        cur = parent


def location_problem(locations: list) -> str | None:
    """The same folder added twice would look like two copies when there is only one."""
    for i, a in enumerate(locations):
        for b in locations[i + 1:]:
            if nested_rel(a.path, b.path) == "":
                return f"“{a.name}” and “{b.name}” are the same folder ({a.path}). Keep just one of them."
    return None


def volume_id(path: str) -> str:
    """Serial number of the local Windows volume holding this path ("" for shares and other systems)."""
    if sys.platform != "win32" or not re.match(r"^[A-Za-z]:", path):
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k, root, serial = ctypes.windll.kernel32, path[0].upper() + ":\\", wintypes.DWORD()
        if k.GetDriveTypeW(root) not in (2, 3):
            return ""
        if not k.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), None, None, None, 0):
            return ""
        return f"{serial.value:08X}"
    except Exception:  # noqa: BLE001 — identification is a bonus check, never a blocker
        return ""


def follow_volumes(cfg: Config) -> bool:
    """Remember each drive's serial; if a known drive comes back under another letter, follow it there."""
    changed = False
    for l in cfg.locations:
        vid = volume_id(l.path)
        if vid and not l.volume:
            l.volume, changed = vid, True
        elif l.volume and vid != l.volume and sys.platform == "win32":
            for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                if volume_id(f"{c}:\\") == l.volume:
                    l.path, changed = c + l.path[1:], True
                    break
    return changed
