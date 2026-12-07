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
