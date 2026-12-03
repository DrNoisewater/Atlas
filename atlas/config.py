"""Settings: locations (drives/shares) and protection rules. Stored as JSON next to the index."""
from __future__ import annotations

import json
import os
import re
import sys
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
ALWAYS_SKIP = {".atlas-trash"}
TRASH_DIR = ".atlas-trash"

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
class Config:
    locations: list = field(default_factory=list)
    rules: Rules = field(default_factory=Rules)
    backup_folder_name: str = "Atlas Backup"

    # ---- persistence -------------------------------------------------
    @staticmethod
    def load(path: Path) -> "Config":
        if not path.exists():
            return Config()
        raw = json.loads(path.read_text(encoding="utf-8"))
        rules = Rules(**{k: v for k, v in raw.get("rules", {}).items() if k in Rules.__dataclass_fields__})
        locs = [Location(**{k: v for k, v in l.items() if k in Location.__dataclass_fields__})
                for l in raw.get("locations", [])]
        return Config(locations=locs, rules=rules,
                      backup_folder_name=raw.get("backup_folder_name", "Atlas Backup"))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def location(self, loc_id: str) -> Location | None:
        return next((l for l in self.locations if l.id == loc_id), None)

    def add_location(self, name: str, path: str, role: str = "primary", device: str = "") -> Location:
        loc = Location(id=uuid.uuid4().hex[:8], name=name, path=path, role=role, device=device)
        self.locations.append(loc)
        return loc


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


def norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))
