# 3dprint — Upload G-code to Bambu Lab Printers

A Python CLI tool that uploads G-code files to Bambu Lab printers over FTPS (implicit TLS, port 990). It supports multiple printers, automatic archiving of previous prints, and organized file management on the printer's SD card.

## Requirements

- Python 3.10+
- No external dependencies — uses only the standard library (`ftplib`, `ssl`, `json`, `argparse`)

## Setup

Copy the example config and fill in your printer details:

```json
{
    "default_machine": "my-printer",
    "upload_folder": "print-queue",
    "machines": {
        "my-printer": {
            "ip": "192.168.1.100",
            "access_code": "12345678",
            "type": "P1S",
            "port": 990
        }
    }
}
```

Save this as `3dprint_config.json` next to `3dprint.py`.

- **ip** — your printer's LAN IP address (check the printer's network settings screen)
- **access_code** — the 8-digit access code from the printer's network settings
- **type** — printer model, for display purposes only (e.g. `P1S`, `A1`, `X1C`)
- **upload_folder** — subfolder under `/model` to upload into (can be set globally or per-machine)

## Usage

Upload a file to the default printer:

```
python 3dprint.py myprint.gcode
```

Upload to a specific printer:

```
python 3dprint.py myprint.gcode --machine yellow-finger
```

Upload to a specific folder:

```
python 3dprint.py myprint.gcode --folder queue
```

Skip archiving old files before upload:

```
python 3dprint.py myprint.gcode --no-archive
```

List configured machines:

```
python 3dprint.py --list
```

List files on the printer's SD card:

```
python 3dprint.py --list-files
python 3dprint.py --list-files --machine blue-finger
```

## How It Works

1. Connects to the printer over implicit FTPS on port 990 (the protocol Bambu printers use)
2. Archives any existing files in the upload directory to an `archive/` subfolder (unless `--no-archive` is passed)
3. Uploads the G-code file to the configured directory
4. You start the print from the printer's touchscreen — the file appears in the printer's file list regardless of which subdirectory it's in

## Notes

- Bambu printers use self-signed TLS certificates, so the tool skips certificate verification.
- The printer's touchscreen shows all G-code files in a flat list regardless of directory structure. The subdirectories are just for organizational housekeeping (archiving, etc.).
- The config file is searched for next to the script first, then in the current working directory.
