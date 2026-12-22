<p align="center"><img src="KM.png" width="96" alt="KM"></p>

# KM

One mouse and keyboard for two Windows PCs on the same network, as if their screens were side by side.

**[Download the latest release](https://github.com/abanoubnasser1/KM/releases/latest)**

## Features

- **No main PC:** the same program runs on both. Any mouse can move to either screen, and any keyboard types on the PC the mouse is on.
- The two PCs find each other on the network by themselves (or type the IP yourself).
- Change where the other PC sits (right / left / above / below) while the program is running, and the other PC adjusts by itself.
- Copy text on one PC and paste it on the other.
- Send files and folders both ways: drag and drop, pick them, or press <kbd>Ctrl+Alt+C</kbd> for copied files. Whatever arrives is saved in `Downloads\KM` and copied automatically, ready for <kbd>Ctrl+V</kbd>.
- The connection is encrypted with your PIN.
- <kbd>Ctrl+Alt+Q</kbd> brings the mouse and keyboard back to your PC at any time.
- A tray icon changes colour with the connection status, and KM can start with Windows.

## Installation (on both PCs)

1. Download `KM-Setup` from the [releases page](https://github.com/abanoubnasser1/KM/releases/latest) and extract it to any folder.
2. Double-click **`Install KM.cmd`**. A setup window opens: click **Install KM**. It adds icons to the desktop and Start menu, sets KM to start with Windows, and opens it.
   - If Python is missing, it is downloaded from python.org and installed for you (no administrator rights needed).
   - If Python is already installed, you can double-click `setup_km.pyw` instead.
3. Enter **the same PIN** on both PCs, and choose where the other PC sits.
4. The first time, Windows asks about the firewall: choose **Allow** for private networks.

If Windows (Smart App Control) blocks `Install KM.cmd`, install Python 3.10 or newer (`winget install -e --id Python.Python.3.12`), then double-click `setup_km.pyw`.

**To uninstall:** in Windows Settings, open Apps, find KM and choose Uninstall.

KM uses no external libraries, only Python. Its window uses WebView2, which comes with Windows 11; if that is missing, it opens in Microsoft Edge.

## For developers

| File | What it does |
|---|---|
| `KM.pyw` | The program itself. Serves the interface on `127.0.0.1` with a random token. |
| `km_core.py` | Networking (TCP on port 24860, device discovery over UDP on 24861), encryption, capturing and sending mouse and keyboard input, and file transfer. |
| `km_win.py` | Icon drawing, clipboard, tray icon, shortcut and file picking. |
| `km_window.py` | A frameless window that shows WebView2 through ctypes. |
| `km_page.html` | The interface. |

**Encryption:** a PBKDF2 key derived from the PIN, an HMAC handshake, data encrypted with SHAKE-256, and integrity checked with BLAKE2b.

**To try it on one PC:** this command opens a preview window with a simulated second PC:

```powershell
python KM.pyw --preview --window
```
