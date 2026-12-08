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

    if "active" not in cfg or "linked" not in cfg:
        raise ValueError("Missing active or linked configuration")

    active = cfg["active"]
    linked = cfg["linked"]
    monitor_wait = cfg["monitor_wait"]

    if not isinstance(active, str) or not active.strip():
        raise ValueError("Invalid active directory")

    if not isinstance(linked, list) or not linked:
        raise ValueError("linked must be a non-empty list")

    # Resolve relative paths against config directory
    active = os.path.abspath(
        os.path.join(BASE_DIR, active)
    )

    linked = [
        os.path.abspath(os.path.join(BASE_DIR, p))
        for p in linked
    ]

    return active, linked, monitor_wait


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

def remove_stale_links(active, linked):

    # Build the set of filenames that should exist
    expected = set()

    for directory in linked:

        if not os.path.isdir(directory):
            continue

        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    expected.add(entry.name.lower())

        except Exception:
            log.exception("Cannot scan directory: %s", directory)

    # Check existing entries in active directory
    try:
        with os.scandir(active) as entries:

            for entry in entries:

                # Keep entries that still exist in linked directories
                if entry.name.lower() in expected:
                    continue

                path = entry.path

                # Remove only links, never ordinary files/directories
                if not is_link_or_junction(path):
                    continue

                if remove_link(path):
                    log.info("Stale link removed: %s", path)

    except Exception:
        log.exception("Cannot scan active directory: %s", active)

# ------------------------------------------------------------
# Synchronize one linked directory
# ------------------------------------------------------------

def sync_directory(linked_root, active):

    if not os.path.isdir(linked_root):
        log.error("Linked directory does not exist: %s", linked_root)
        return

    log.info("Scanning: %s", linked_root)

    os.makedirs(active, exist_ok=True)

    try:
        entries = os.scandir(linked_root)

        with entries:
            for entry in entries:

                src = entry.path
                dst = os.path.join(active, entry.name)

                # Directory -> Junction
                # File -> Symbolic link

                try:
                    ensure_link(src, dst)

                except Exception:
                    log.exception("Error processing: %s", src)

    except Exception:
        log.exception("Cannot scan directory: %s", linked_root)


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

    # Create missing links
    for directory in linked:

        try:
            sync_directory(directory, active)

        except Exception:
            log.exception("Error processing directory: %s", directory)

    # Remove links whose original files/directories no longer exist
    remove_stale_links(active, linked)

    log.info("Synchronization completed")


# ------------------------------------------------------------
# Windows Service
# ------------------------------------------------------------

class LinkService(win32serviceutil.ServiceFramework):

    _svc_name_ = "LinkService"

    _svc_display_name_ = "Directory Link Service"

    _svc_description_ = (
        "Creates and maintains directory junctions "
        "and symbolic links in the active directory."
    )

    def __init__(self, args):

        super().__init__(args)

        self.stop_event = threading.Event()

        self.active, self.linked, self.monitor_wait = load_config()

        log.info("Service initialized")
        log.info("Active directory: %s", self.active)

        for directory in self.linked:
            log.info("Linked directory: %s", directory)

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
                    link_all(self.active, self.linked)

                except Exception:
                    log.exception("Synchronization error")

                # Wait 60 seconds or until stop is requested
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
