# SkyRC Ultimate 1000W logger and plotter

Log data from a SkyRC Ultimate 1000W charger over USB, and plot the log to check battery health.

## Setup

```bash
python -m venv .venv
.venv/bin/pip install py-skyrc-charger pandas matplotlib
```

Add permissions configuration:
```bash
echo 'SUBSYSTEMS=="usb", ATTRS{idVendor}=="0000", ATTRS{idProduct}=="0001", MODE="0660", GROUP="plugdev"' | sudo tee /etc/udev/rules.d/50-skyrc-t1000.rules
udevadm verify /etc/udev/rules.d/50-skyrc-t1000.rules
sudo udevadm control --reload && sudo udevadm trigger

```

Add the user:
```bash
sudo usermod -aG plugdev $USER
```

Log in and out and check if plugdev is listed as user:
```bash
id -nG
```


## Windows with WSL (Ubuntu)

WSL2 cannot see USB devices by default. The charger is passed through from Windows with
[usbipd-win](https://github.com/dorssel/usbipd-win).

### One-time setup

**In WSL (Ubuntu):**

1. Install the venv module and the libusb backend. Without libusb, pyusb fails with "No backend available".
   ```bash
   sudo apt update
   sudo apt install python3-venv libusb-1.0-0 usbutils
   ```
2. Create a fresh venv in WSL with `python3 -m venv .venv`, then install the packages as in [Setup](#setup).
   Don't reuse a venv made on another machine. Keep the project in the Linux filesystem (`~/...`), not under `/mnt/c/...`.
3. Enable systemd so that udev runs and applies the permission rule. Add this to `/etc/wsl.conf`:
   ```ini
   [boot]
   systemd=true
   ```
4. Add the udev rule and the `plugdev` group as in [Setup](#setup). If `plugdev` doesn't exist, create it first with `sudo groupadd plugdev`.

**In Windows (admin PowerShell):**

5. Install usbipd. Open a **new** PowerShell window afterwards so that `usbipd` is on the PATH.
   ```powershell
   winget install usbipd
   ```
6. If `usbipd attach` later warns that a firewall blocks TCP port 3240, allow it on the WSL adapter:
   ```powershell
   $wsl = (Get-NetAdapter | Where-Object Name -like "vEthernet (WSL*").Name
   New-NetFirewallRule -DisplayName "usbipd (WSL)" -Direction Inbound -Protocol TCP -LocalPort 3240 `
     -Action Allow -Profile Any -InterfaceAlias $wsl
   ```
   On managed PCs a Group Policy can ignore local rules for the Public profile, which includes WSL.
   Switching WSL to mirrored networking worked here. Check with IT first on a managed PC.
   Put this in `%UserProfile%\.wslconfig`:
   ```ini
   [wsl2]
   networkingMode=mirrored
   ```
7. Restart WSL so that steps 3 and 6 take effect, and the new group is picked up:
   ```powershell
   wsl --shutdown
   ```
8. With the charger plugged in and switched on, find its BUSID (VID:PID `0000:0001`) and share it. This is needed only once per device:
   ```powershell
   usbipd list
   usbipd bind --busid <BUSID>
   ```

### Each session

1. Open a WSL terminal and keep it open.
2. In PowerShell, attach the charger to WSL. The firewall warning can be ignored if the device shows up.
   ```powershell
   usbipd attach --wsl --busid <BUSID>
   ```
3. In WSL, check that the charger is visible and accessible:
   ```bash
   lsusb                              # should list ID 0000:0001 (Bus XXX Device YYY)
   ls -l /dev/bus/usb/XXX/YYY         # group should be plugdev, crw-rw----
   ```
4. Run the logger as described under [Logging](#logging).
5. When finished, release the charger back to Windows with `usbipd detach --busid <BUSID>`.

### Troubleshooting

- **`usbipd` not recognised:** open a new PowerShell window, or call `"C:\Program Files\usbipd-win\usbipd.exe"` directly.
- **`ensurepip is not available` / `python3.x-venv` not found:** run `sudo apt update`, then install `python3-venv` and create the venv with `python3`.
- **`Errno 13 Access denied`:** udev has not applied the rule. Check that systemd is enabled, that `id -nG` lists `plugdev`, and re-attach the charger.
- **`lsusb` shows nothing, but `attach` says the device is already attached:** the attachment is stale, usually after `wsl --shutdown`. Run `usbipd detach --busid <BUSID>`, then attach again.
  If that fails, re-plug the USB cable or run `Restart-Service usbipd` (admin). To avoid this, detach before shutting WSL down.


## Logging

Connect the charger by USB, then run:

```bash
.venv/bin/python skyrc_ultimate_1000w_logger.py
```

Rows are added to `charge_log.csv` about once per second. Stop early with Ctrl+C.

Settings at the top of the script:

| Setting | What it does |
|---|---|
| `NUMBER_OF_CELLS` | Number of cells in the pack (up to 8) |
| `LOG_FOR_SET_TIME` | `True`: log for `SECONDS_TO_LOG` seconds, whatever the charger is doing. `False`: wait for the charger to start, then log |
| `LISTEN_FOR_ACTIVATION_TIME` | How long to wait for the charger to start before quitting |
| `POST_ACTIVE_STATE_LOG_TIME` | How long to keep logging after the charge or discharge ends |
| `NO_REPLY_TIMEOUT` | Stop if the charger sends nothing for this many seconds |
| `LOG_FILE` | Where the CSV is written |

With `LOG_FOR_SET_TIME = False`, start the logger first, then start the charge on the charger.

## Plotting
This script is written by AI.
Plot the newest run in `charge_log.csv`:

```bash
.venv/bin/python skyrc_ultimate_1000w_plotter.py
```

Other options:

```bash
.venv/bin/python skyrc_ultimate_1000w_plotter.py --live             # follow the log while the logger runs
.venv/bin/python skyrc_ultimate_1000w_plotter.py --save test.png    # save the plot instead of showing it
.venv/bin/python skyrc_ultimate_1000w_plotter.py --list-sessions    # list the runs in the log
.venv/bin/python skyrc_ultimate_1000w_plotter.py --session 0        # plot a specific run
.venv/bin/python skyrc_ultimate_1000w_plotter.py other_log.csv      # use another log file
```

For a live test, run the logger in one terminal and the plotter with `--live` in another.

The plot shows pack voltage, cell voltages, current, charge and charger temperature. The time the
charger was active is shaded grey. A summary is also printed in the terminal:

- **Charge:** the charger's own count next to the charge worked out from the measured current.
  A difference of more than 5 % is marked "CHECK"; then the capacity number should not be trusted.
- **Energy (Wh)**
- **Internal resistance:** a rough estimate, needs a few idle rows logged before the charge starts.
- **Cell spread (mV):** the difference between the highest and lowest cell.
- **Temperature rise:** of the charger, not the battery.

The log keeps every run in the same file. A gap of more than 10 seconds between rows starts a new run.
