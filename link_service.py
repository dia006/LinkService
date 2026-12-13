# ------------------------------------------------------------
# link_service.py
# Windows service - Directory Link Manager
# ------------------------------------------------------------

import json
import os
import sys
import time
import logging
import subprocess
import threading
import stat

import win32serviceutil
import win32service
import servicemanager


# ------------------------------------------------------------
# Paths and logging
# ------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

LOG_DIR = os.path.join(
    os.environ.get("PROGRAMDATA", BASE_DIR),
    "LinkService"
)

os.makedirs(LOG_DIR, exist_ok=True)

LOG_FILE = os.path.join(LOG_DIR, "link_service.log")

# Delete previous log file at service startup
try:
    if os.path.exists(LOG_FILE):
        os.remove(LOG_FILE)
except Exception as e:
    print(f"Cannot delete previous log file: {e}")

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    encoding="utf-8"
)

log = logging.getLogger("LinkService")


# ------------------------------------------------------------
# Configuration
# ------------------------------------------------------------

def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    if "mappings" not in cfg:
        raise ValueError("Missing mappings configuration")

    mappings = []
    for mapping in cfg["mappings"]:
        if "active" not in mapping or "linked" not in mapping:
            raise ValueError("Each mapping must have 'active' and 'linked' keys")

        active_path = os.path.abspath(os.path.join(BASE_DIR, mapping["active"]))
        linked_paths = [os.path.abspath(os.path.join(BASE_DIR, p)) for p in mapping["linked"]]
        
        mappings.append({
            "active": active_path,
            "linked": linked_paths
        })

    monitor_wait = cfg.get("monitor_wait", 60)
    return mappings, monitor_wait


# ------------------------------------------------------------
# Create symbolic link / junction
# ------------------------------------------------------------

def is_link_or_junction(path):
    """Return True for symbolic links and Windows directory junctions."""
    if os.path.islink(path):
        return True

    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(path):
                return True
        except OSError:
            return False

    # Compatibility with Python versions before os.path.isjunction().
    # The service itself creates only symbolic links and directory junctions.
    try:
        attributes = os.lstat(path).st_file_attributes
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(attributes & reparse_flag)
    except (OSError, AttributeError):
        return False


def normalized_path(path):
    """Normalize paths for case-insensitive Windows target comparisons."""
    path = os.path.abspath(os.path.normpath(path))

    # readlink() may expose the extended-length Windows path prefix.
    if path.startswith("\\\\?\\"):
        path = path[4:]

    return os.path.normcase(path)


def remove_link(path):
    """Remove a link itself, never the directory/file it points to."""
    if not is_link_or_junction(path):
        log.warning("Refusing to remove non-link entry: %s", path)
        return False

    try:
        isjunction = getattr(os.path, "isjunction", None)
        if (isjunction is not None and isjunction(path)) or os.path.isdir(path):
            os.rmdir(path)
        else:
            os.unlink(path)

        return True

    except Exception:
        log.exception("Cannot remove link: %s", path)
        return False


def create_link(src, dst):

    if os.path.lexists(dst):
        log.debug("Already exists: %s", dst)
        return False

    if not os.path.exists(src):
        log.error("Source does not exist: %s", src)
        return False

    if os.path.isdir(src):
        # Directory junction
        command = f'mklink /J "{dst}" "{src}"'
    else:
        # File symbolic link
        command = f'mklink "{dst}" "{src}"'

    try:

        result = subprocess.run(
            command,
            shell=True,
            executable=os.environ.get("COMSPEC", "cmd.exe"),
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=30
        )

        if result.returncode == 0:
            log.info("Link created: %s -> %s", dst, src)
            return True

        log.error(
            "Cannot create link: %s -> %s | Error: %s",
            dst,
            src,
            result.stderr.strip() or result.stdout.strip()
        )

        return False

    except Exception:
        log.exception("Error creating link: %s", dst)
        return False


def ensure_link(src, dst):
    """
    Ensure dst points to src.
    If dst is an existing link to another location, replace the link.
    Ordinary files/directories in active are never overwritten or removed.
    """
    if not os.path.exists(src):
        log.error("Source does not exist: %s", src)
        return False

    if os.path.lexists(dst):
        if not is_link_or_junction(dst):
            log.warning(
                "Destination exists and is not a link; leaving untouched: %s",
                dst
            )
            return False

        try:
            current_target = os.readlink(dst)
        except OSError:
            log.exception("Cannot read existing link target: %s", dst)
            return False

        if normalized_path(current_target) == normalized_path(src):
            log.debug("Link already points to the correct target: %s -> %s",
                      dst, src)
            return False

        log.info(
            "Link target changed; replacing: %s | old: %s | new: %s",
            dst, current_target, src
        )

        if not remove_link(dst):
            return False

    return create_link(src, dst)


# ------------------------------------------------------------
# Remove stale links
# ------------------------------------------------------------

def ensure_real_directory(path):
    """
    Ensure path is a real directory, not a junction/symbolic link.
    Old directory junctions created by previous versions are removed
    before creating the corresponding physical directory in active.
    """
    if os.path.lexists(path):
        if is_link_or_junction(path):
            if not remove_link(path):
                return False
        elif not os.path.isdir(path):
            # Never overwrite an ordinary file already present in active.
            log.warning(
                "Cannot create directory; a non-directory entry exists: %s",
                path
            )
            return False
        else:
            return True

    try:
        os.makedirs(path, exist_ok=True)
        log.info("Directory created: %s", path)
        return True
    except Exception:
        log.exception("Cannot create directory: %s", path)
        return False


def remove_stale_links(active, expected_files):
    """
    Remove file links in active that no longer have a corresponding source.

    The scan is recursive, but it never follows directory links. Ordinary
    directories and ordinary files are preserved. Directory junctions left
    by an older version are removed because directories are now materialized
    locally instead of being linked.
    """
    def scan_directory(current_dir, relative_dir=""):
        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    relative_path = os.path.join(relative_dir, entry.name)
                    normalized_relative = os.path.normcase(
                        os.path.normpath(relative_path)
                    )

                    # Do not recurse through links: doing so could scan or
                    # modify content outside the active directory.
                    if is_link_or_junction(entry.path):
                        if entry.is_dir(follow_symlinks=True):
                            # Directory links are no longer part of the
                            # desired layout, even if they point to a source.
                            remove_link(entry.path)
                        elif normalized_relative not in expected_files:
                            if remove_link(entry.path):
                                log.info("Stale file link removed: %s", entry.path)
                        continue

                    if entry.is_dir(follow_symlinks=False):
                        scan_directory(entry.path, relative_path)

        except Exception:
            log.exception("Cannot scan directory: %s", current_dir)

    if os.path.isdir(active):
        scan_directory(active)


# ------------------------------------------------------------
# Synchronize one linked directory
# ------------------------------------------------------------

def sync_directory(linked_root, active, expected_files=None, relative_dir=""):
    """
    Reproduce the source directory structure under active.

    Every source directory becomes a real directory under active. Only files
    are represented by symbolic links. The relative file paths are collected
    so stale links can be removed after all configured roots are processed.
    """
    if expected_files is None:
        expected_files = set()

    if not os.path.isdir(linked_root):
        log.error("Linked directory does not exist: %s", linked_root)
        return expected_files

    log.info("Scanning: %s", linked_root)

    # Create the matching physical directory in active.
    destination_dir = os.path.join(active, relative_dir) if relative_dir else active
    if not ensure_real_directory(destination_dir):
        return expected_files

    try:
        with os.scandir(linked_root) as entries:
            for entry in entries:
                src = entry.path
                relative_path = os.path.join(relative_dir, entry.name)
                dst = os.path.join(active, relative_path)

                try:
                    if entry.is_dir(follow_symlinks=False):
                        # Recreate every subdirectory locally, then process
                        # its contents recursively. No directory junctions.
                        sync_directory(
                            src,
                            active,
                            expected_files,
                            relative_path
                        )
                    elif entry.is_file(follow_symlinks=True):
                        # Files alone are linked into the matching directory.
                        expected_files.add(os.path.normcase(
                            os.path.normpath(relative_path)
                        ))
                        ensure_link(src, dst)
                    else:
                        log.debug("Skipping unsupported filesystem entry: %s", src)

                except Exception:
                    log.exception("Error processing: %s", src)

    except Exception:
        log.exception("Cannot scan directory: %s", linked_root)

    return expected_files


# ------------------------------------------------------------
# Synchronize all configured directories
# ------------------------------------------------------------

def link_all(active, linked):

    log.info("Starting synchronization")

    try:
        os.makedirs(active, exist_ok=True)
    except Exception:
        log.exception("Cannot create active directory: %s", active)
        return

    # Recreate the directory tree under active and link only its files.
    # Keep one shared set so stale-link cleanup considers every linked root.
    expected_files = set()
    for directory in linked:
        try:
            sync_directory(directory, active, expected_files)
        except Exception:
            log.exception("Error processing directory: %s", directory)

    # Remove obsolete file links, including links in nested directories.
    remove_stale_links(active, expected_files)

    log.info("Synchronization completed")


# ------------------------------------------------------------
# Windows Service
# ------------------------------------------------------------

class LinkService(win32serviceutil.ServiceFramework):

    _svc_name_ = "LinkService"

    _svc_display_name_ = "Directory Link Service"

    _svc_description_ = (
        "Recreates linked directory trees in the active directory "
        "and maintains symbolic links for files."
    )

    def __init__(self, args):

        super().__init__(args)

        self.stop_event = threading.Event()

        self.mappings, self.monitor_wait = load_config()

        log.info("Service initialized")
        for mapping in self.mappings:
            log.info(
                "Mapping initialized: active=%s, linked=%s",
                mapping['active'],
                mapping['linked']
            )

    # --------------------------------------------------------
    # Service start
    # --------------------------------------------------------

    def SvcDoRun(self):

        log.info("Service starting")

        servicemanager.LogInfoMsg(
            "LinkService starting"
        )

        try:

            self.ReportServiceStatus(
                win32service.SERVICE_RUNNING
            )

            while not self.stop_event.is_set():

                try:
                    for mapping in self.mappings:
                        link_all(mapping['active'], mapping['linked'])

                except Exception:
                    log.exception("Synchronization error")

                # Wait for the specified time or until stop is requested
                self.stop_event.wait(self.monitor_wait)

        except Exception:
            log.exception("Fatal service error")
            raise

        finally:
            log.info("Service stopped")

    # --------------------------------------------------------
    # Service stop
    # --------------------------------------------------------

    def SvcStop(self):

        log.info("Stop requested")

        self.ReportServiceStatus(
            win32service.SERVICE_STOP_PENDING
        )

        self.stop_event.set()


# ------------------------------------------------------------
# Entry point
# ------------------------------------------------------------

if __name__ == "__main__":

    win32serviceutil.HandleCommandLine(LinkService)
