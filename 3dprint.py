#!/usr/bin/env python3
"""
Upload G-code files to Bambu Lab printers over FTPS (implicit TLS, port 990).

Usage:
    python 3dprint.py myprint.gcode                     # uses default machine
    python 3dprint.py myprint.gcode --machine yellow-finger
    python 3dprint.py myprint.gcode --folder queue      # upload to /model/queue
    python 3dprint.py myprint.gcode --no-archive        # skip archiving old files
    python 3dprint.py --list                            # list configured machines
    python 3dprint.py --list-files                      # list files on printer SD
    python 3dprint.py --list-files --machine blue-finger
"""

import argparse
import ftplib
import json
import os
import ssl
import sys


CONFIG_FILENAME = "3dprint_config.json"

# Bambu printers use implicit FTPS (TLS from the start on port 990).
# Python's FTP_TLS does explicit FTPS by default (plain connect, then AUTH TLS).
# This subclass wraps the socket in TLS before the FTP handshake begins.

class ImplicitFTPS(ftplib.FTP_TLS):
    """FTP_TLS subclass that connects with implicit TLS (port 990)."""

    def __init__(self, host=None, user=None, passwd=None, port=990, timeout=30):
        # Don't pass host to super().__init__ — we handle connect ourselves.
        super().__init__()
        self.timeout = timeout
        self._host = host
        self._port = port
        # Build a permissive SSL context — Bambu printers use self-signed certs.
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE
        if host:
            self.connect(host, port)
        if user:
            self.login(user, passwd)

    def connect(self, host=None, port=None, timeout=None):
        """Connect and immediately wrap the socket in TLS."""
        import socket

        host = host or self._host
        port = port or self._port
        timeout = timeout or self.timeout

        self.host = host
        self.port = port

        # Create a plain TCP socket, then wrap it in TLS before FTP talks.
        sock = socket.create_connection((host, port), timeout=timeout)
        self.sock = self.context.wrap_socket(sock, server_hostname=host)
        self.af = self.sock.family
        self.file = self.sock.makefile("r", encoding=self.encoding)

        # Read the server welcome.
        self.welcome = self.getresp()
        return self.welcome

    # No ntransfercmd override — let FTP_TLS handle data channel
    # TLS wrapping via prot_p() on its own.


def find_config():
    """Look for config file next to the script, then in the current directory."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(script_dir, CONFIG_FILENAME),
        os.path.join(os.getcwd(), CONFIG_FILENAME),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def load_config():
    """Load and validate the configuration file."""
    path = find_config()
    if not path:
        print(f"Error: Cannot find {CONFIG_FILENAME}")
        print(f"Expected next to this script or in the current directory.")
        sys.exit(1)

    with open(path, "r") as f:
        config = json.load(f)

    if "machines" not in config or not config["machines"]:
        print("Error: No machines defined in config.")
        sys.exit(1)

    return config


def get_machine(config, name=None):
    """Resolve a machine by name, falling back to the default."""
    if name is None:
        name = config.get("default_machine")
        if not name:
            print("Error: No machine specified and no default_machine in config.")
            sys.exit(1)

    machines = config["machines"]
    if name not in machines:
        print(f"Error: Machine '{name}' not found in config.")
        print(f"Available: {', '.join(machines.keys())}")
        sys.exit(1)

    machine = machines[name]

    # Quick sanity check for placeholder values.
    if machine["access_code"] == "CHANGE_ME" or "XXX" in machine["ip"]:
        print(f"Error: Machine '{name}' still has placeholder values in config.")
        print(f"  Update the ip and access_code in {CONFIG_FILENAME}")
        sys.exit(1)

    machine["name"] = name
    return machine


def disconnect(ftp):
    """Cleanly close the FTP connection, ignoring errors."""
    try:
        ftp.quit()
    except (EOFError, OSError):
        pass


def connect(machine):
    """Establish an implicit FTPS connection to the printer."""
    ip = machine["ip"]
    port = machine.get("port", 990)
    code = machine["access_code"]

    print(f"Connecting to {machine['name']} ({machine['type']}) at {ip}:{port}...")

    try:
        ftp = ImplicitFTPS(host=ip, port=port, timeout=30)
        ftp.login(user="bblp", passwd=code)
        ftp.prot_p()  # Enable TLS on data channels
        print("Connected.")
        return ftp
    except Exception as e:
        print(f"Connection failed: {e}")
        sys.exit(1)


def ensure_dir(ftp, path):
    """Create a remote directory if it doesn't already exist."""
    try:
        ftp.cwd(path)
    except ftplib.error_perm:
        ftp.mkd(path)
        ftp.cwd(path)


def get_remote_dir(config, machine, folder_override=None):
    """Build the remote upload path from config and overrides.

    Priority: --folder arg > machine config > global config > /model
    """
    base = "/model"

    if folder_override is not None:
        # Explicit --folder flag always wins.
        if folder_override == "":
            return base  # --folder "" means top-level /model
        return f"{base}/{folder_override}"

    # Check machine-level, then global-level config.
    folder = machine.get("upload_folder") or config.get("upload_folder") or ""
    if folder:
        return f"{base}/{folder}"

    return base


def get_archive_dir(remote_dir):
    """Return the archive subfolder path for a given remote directory."""
    return f"{remote_dir}/archive"


def list_files_in_dir(ftp, directory):
    """Return a list of (name, is_dir) tuples for entries in a directory."""
    entries = []
    lines = []
    try:
        ftp.cwd(directory)
        ftp.dir(lines.append)
    except ftplib.error_perm:
        return entries

    for line in lines:
        # FTP LIST format: "drwxr-xr-x ... name" or "-rw-r--r-- ... name"
        parts = line.split(None, 8)
        if len(parts) >= 9:
            name = parts[8]
            is_dir = line.startswith("d")
            entries.append((name, is_dir))
        elif parts:
            # Fallback: just grab the last token
            entries.append((parts[-1], line.startswith("d")))

    return entries


def archive_existing_files(ftp, remote_dir):
    """Move all files (not subdirectories) in remote_dir to an archive subfolder."""
    entries = list_files_in_dir(ftp, remote_dir)

    # Filter to just files, skip the archive directory itself.
    files = [name for name, is_dir in entries if not is_dir]

    if not files:
        print("No existing files to archive.")
        return

    archive_dir = get_archive_dir(remote_dir)
    ensure_dir(ftp, archive_dir)
    ftp.cwd(remote_dir)  # Go back to source after ensure_dir changed cwd

    print(f"Archiving {len(files)} file(s) to {archive_dir}/")
    for filename in files:
        src = f"{remote_dir}/{filename}"
        dst = f"{archive_dir}/{filename}"
        try:
            ftp.rename(src, dst)
            print(f"  {filename} -> archive/")
        except ftplib.error_perm as e:
            print(f"  Warning: Could not archive {filename}: {e}")


def upload_file(ftp, local_path, remote_dir, archive):
    """Upload a G-code file to the printer's SD card."""
    filename = os.path.basename(local_path)

    if not os.path.isfile(local_path):
        print(f"Error: File not found: {local_path}")
        sys.exit(1)

    # Archive existing files before uploading (unless --no-archive).
    if archive:
        archive_existing_files(ftp, remote_dir)

    # Make sure the upload directory exists and cd into it.
    ensure_dir(ftp, remote_dir)

    file_size = os.path.getsize(local_path)
    print(f"Uploading {filename} ({file_size:,} bytes) to {remote_dir}/{filename} ...")

    uploaded = [0]

    def progress(block):
        uploaded[0] += len(block)
        pct = (uploaded[0] / file_size * 100) if file_size else 0
        print(f"\r  {uploaded[0]:,} / {file_size:,} bytes ({pct:.0f}%)", end="", flush=True)

    with open(local_path, "rb") as f:
        try:
            ftp.storbinary(f"STOR {filename}", f, blocksize=8192, callback=progress)
        except (TimeoutError, OSError) as e:
            # Bambu printers often fail to complete the TLS shutdown on the data
            # connection after the file has been fully transferred.  If we have
            # already sent every byte, treat this as a successful upload.
            if uploaded[0] >= file_size:
                pass  # all bytes sent — ignore the TLS-unwrap timeout
            else:
                raise

    print(f"\nDone. File is on the printer as {remote_dir}/{filename}")
    print("Start the print from the printer's touchscreen.")


def list_files(ftp, remote_dir):
    """List files on the printer, starting from the upload directory."""
    dirs_to_check = [remote_dir]

    # Also show archive contents if it exists.
    archive_dir = get_archive_dir(remote_dir)

    # If upload dir differs from /model, show /model root too.
    if remote_dir != "/model":
        dirs_to_check.insert(0, "/model")

    dirs_to_check.append(archive_dir)

    for d in dirs_to_check:
        try:
            ftp.cwd(d)
            print(f"\nFiles in {d}:")
            entries = []
            ftp.dir(entries.append)
            if entries:
                for entry in entries:
                    print(f"  {entry}")
            else:
                print("  (empty)")
        except ftplib.error_perm:
            continue


def list_machines(config):
    """Print all configured machines."""
    default = config.get("default_machine", "")
    global_folder = config.get("upload_folder", "")
    if global_folder:
        print(f"Global upload folder: /model/{global_folder}")
    print("Configured machines:\n")
    for name, info in config["machines"].items():
        marker = " (default)" if name == default else ""
        ready = "ready" if info["access_code"] != "CHANGE_ME" and "XXX" not in info["ip"] else "needs config"
        folder = info.get("upload_folder", global_folder) or "(top level)"
        print(f"  {name}{marker}")
        print(f"    Type: {info['type']}  IP: {info['ip']}  Status: {ready}  Folder: {folder}")
    print()


def main():
    parser = argparse.ArgumentParser(
        description="Upload G-code files to Bambu Lab printers over FTPS."
    )
    parser.add_argument(
        "file",
        nargs="?",
        help="Path to the .gcode or .3mf file to upload.",
    )
    parser.add_argument(
        "--machine", "-m",
        help="Machine name from config (uses default if omitted).",
    )
    parser.add_argument(
        "--folder",
        default=None,
        help="Remote subfolder under /model to upload to (overrides config).",
    )
    parser.add_argument(
        "--no-archive",
        action="store_true",
        help="Skip archiving existing files before upload.",
    )
    parser.add_argument(
        "--list", "-l",
        action="store_true",
        dest="list_machines",
        help="List all configured machines.",
    )
    parser.add_argument(
        "--list-files", "-f",
        action="store_true",
        help="List files on the printer's SD card.",
    )

    args = parser.parse_args()
    config = load_config()

    if args.list_machines:
        list_machines(config)
        return

    if args.list_files:
        machine = get_machine(config, args.machine)
        remote_dir = get_remote_dir(config, machine, args.folder)
        ftp = connect(machine)
        try:
            list_files(ftp, remote_dir)
        finally:
            disconnect(ftp)
        return

    if not args.file:
        parser.print_help()
        sys.exit(1)

    machine = get_machine(config, args.machine)
    remote_dir = get_remote_dir(config, machine, args.folder)
    archive = not args.no_archive
    ftp = connect(machine)
    try:
        upload_file(ftp, args.file, remote_dir, archive)
    finally:
        disconnect(ftp)


if __name__ == "__main__":
    main()
