"""
This script is set up to parse and log data from the SKYRC Ultimate 1000W Balance Charger/Discharger.

There are two ways to use the script,
    (1) Log whatever the device outputs for a set amount of time.
    (2) Log the output when the device gives the ACTIVE status, meaning while it is charging/discharging

For option (1) set LOG_FOR_SET_TIME to True, and decide SECONDS_TO_LOG. For option (2) set 
LOG_FOR_SET_TIME to False, and decide for how many seconds to log after the charge is complete by 
setting the POST_ACTIVE_STATE_LOG_TIME.

Each run writes a new CSV named <base>_<YYYY-MM-DD_HHMMSS>.csv, from the local time at program start:
    python skyrc_ultimate_1000w_logger.py [base_name]
If base_name is not given, LOG_BASE_NAME is used.

Based on the example charging script from https://pypi.org/project/py-skyrc-charger/ 
sjurbarndon@proton.me
2026-12-07
"""

import argparse
import csv
import queue
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
from py_skyrc_charger import Charger, Config, Action, ChargerResponse
import py_skyrc_charger.charger as skyrc_charger_module

# This charger (0000:0001) exposes EP 0x01 OUT / 0x81 IN; the library defaults to 0x02 for writes.
skyrc_charger_module.ENDPOINT_WRITE = 0x01

# SkyRC Ultimate 1000W (single output, up to 8S): value polls get a 41-byte frame
# (header 0f 27 55) instead of the T1000's 36-byte one (0f 22 55). Same layout up to the
# cell voltages, but 8 cells (bytes 17-32) instead of 6; checksum at byte 40.
# Bytes 33-39 are not decoded yet. Port is always 0: the charger ignores the requested port.
from py_skyrc_charger.commands import (CmdIn, Status, bytes_to_u16, check_checksum,
                                       parse_data as _library_parse_data)

VALUES_REPLY_HEADER_LONG = [0x0f, 0x27, 0x55]
VALUES_REPLY_LEN_LONG = 41


############## Configuration   #####################
NUMBER_OF_CELLS =  0 
LOG_FOR_SET_TIME = False # If you for example never activate the charger, and only want to log idle state, set to True
SECONDS_TO_LOG = 60 # seconds to log if LOG_FOR_SET_TIME is set to true, (will also limit the log in ACTIVE state for same time).

# Wait time before ending the program, and how much to log after ACTIVE status ends.
LISTEN_FOR_ACTIVATION_TIME = 2*60 # 2 min to listen for charger activation before ending the program.
POST_ACTIVE_STATE_LOG_TIME = 60*60 # 60 min to log data after ACTIVE status is ended.
NO_REPLY_TIMEOUT = 30 # stop the ACTIVE logging if the charger sends no values for this many seconds.

# What and where to log:
LOG_BASE_NAME = "lead_battery_discharge"  # default base name; the log file is <base>_<YYYY-MM-DD_HHMMSS>.csv
LOG_COLUMNS = (['timestamp', 'status', 'charge_total', 'time', 'volt_total', 'current',
                'system_temp'] + [f'volt_{i}' for i in range(NUMBER_OF_CELLS)])
# can also use 'port' and 'raw_tail', as well as up to 8 cells (any extra cells will just be noise)
###################################################

def parse_data_with_long_values(data):
    if len(data) >= VALUES_REPLY_LEN_LONG and list(data[0:3]) == VALUES_REPLY_HEADER_LONG:
        frame = bytes(data[:VALUES_REPLY_LEN_LONG])
        if not check_checksum(frame):
            return ChargerResponse(is_error=True, error_str="invalid checksum", command=CmdIn.VALUES)
        values = {
            'port': frame[3],
            'status': Status.from_value(frame[4]),
            'charge_total': bytes_to_u16(frame[5], frame[6]) / 1000,  # Ah
            'time': bytes_to_u16(frame[7], frame[8]),  # s
            'volt_total': bytes_to_u16(frame[9], frame[10]) / 1000,  # V
            'current': bytes_to_u16(frame[11], frame[12]) / 1000,  # A
            'system_temp': frame[14],  # C
            **{f'volt_{i}': bytes_to_u16(frame[17 + 2 * i], frame[18 + 2 * i]) / 1000 for i in range(8)},
            'raw_tail': frame[33:40].hex(' '),  # undecoded
        }
        return ChargerResponse(data=values, command=CmdIn.VALUES)
    return _library_parse_data(data)


# The read thread looks up parse_data in the charger module at call time.
skyrc_charger_module.parse_data = parse_data_with_long_values


def poll_values_bare(charger: Charger):
    # Value poll without a charge config in the payload (the library's poll_vals copies
    # port/cells/mode/currents into the request, as the T1000 software does). Same shape
    # as the version/settings polls: 0f 03 55 01 <checksum>.
    from py_skyrc_charger.commands import finalize_cmd
    charger._write_data(finalize_cmd([0x0f, 0x03, 0x55, 0x01]))


# The callback runs on the library's read thread; it hands responses to the main
# thread through this thread-safe queue.
responses: queue.Queue = queue.Queue()


def rec_data_callback_sample(data: ChargerResponse):
    responses.put((time.time(), data))
    if data.is_error:
        print(f"{data.command}: error: {data.error_str}")


def make_log_path(base_name: str) -> Path:
    """Build the log file path '<base>_<YYYY-MM-DD_HHMMSS>.csv' from the current local time.

    Parameters
    ----------
    base_name : str
        Base part of the file name; a trailing '.csv' is dropped.

    Returns
    -------
    Path
        Path of the new log file, relative to the working directory.
    """
    base_name = base_name.removesuffix('.csv')
    stamp = datetime.now().strftime('%Y-%m-%d_%H%M%S')
    return Path(f"{base_name}_{stamp}.csv")


def open_log(path: Path):
    # Open the CSV for appending; write the header only if the file is new or empty.
    write_header = not path.exists() or path.stat().st_size == 0
    log_file = path.open('a', newline='')
    writer = csv.DictWriter(log_file, fieldnames=LOG_COLUMNS, extrasaction='ignore')
    if write_header:
        writer.writeheader()
        log_file.flush()
    return log_file, writer


def drain_responses(rows: list[dict], log_file, writer: csv.DictWriter):
    # Move every queued VALUES reply into rows and append it to the CSV; print the other replies.
    last_status = None
    while True:
        try:
            timestamp, resp = responses.get_nowait()
        except queue.Empty:
            return last_status
        if resp.is_error:
            continue
        if resp.command == CmdIn.VALUES:
            last_status = resp.data['status']
            row = {**resp.data,
                   'timestamp': datetime.fromtimestamp(timestamp).isoformat(timespec='milliseconds'),
                   'status': resp.data['status'].name}
            rows.append(row)
            writer.writerow(row)
            log_file.flush()
        else:
            print(f"{resp.command}: {resp.data}")

def format_values_line(data: dict) -> str:
     cells = [data[f'volt_{i}'] for i in range(NUMBER_OF_CELLS)]
     return f"{data['status']}  {data['volt_total']:.3f} V  {data['current']:.3f} A  cells {cells}"


def print_responses():
    # Print every queued reply to the terminal, without saving to csv.
    # Returns the Status of the last VALUES reply, or None if none arrived.
    last_status = None
    while True:
        try:
            _, resp = responses.get_nowait()
        except queue.Empty:
            return last_status
        if resp.is_error:
            continue
        if resp.command == CmdIn.VALUES:
            last_status = resp.data['status']
            print(format_values_line({**resp.data, 'status': last_status.name}))
        else:
            print(f"{resp.command}: {resp.data}")


def poll_and_log_once(charger: Charger, rows: list[dict], log_file, writer: csv.DictWriter):
    # One polling tick: request values, wait a second, log what arrived and print the latest row.
    # Returns the Status of the last VALUES reply in this tick, or None if none arrived.
    poll_values_bare(charger)
    time.sleep(1.0)
    status = drain_responses(rows, log_file, writer)
    if rows:
        print(format_values_line(rows[-1]))
    return status


def log_values_for(seconds: float, charger: Charger, rows: list[dict], log_file, writer: csv.DictWriter):
    # Poll and log every second for a fixed duration, whatever the charger status is.
    start_time = time.time()
    while time.time() - start_time < seconds:
        poll_and_log_once(charger, rows, log_file, writer)


def wait_for_activation(charger: Charger) -> bool:
    # Poll without logging until the charger reports ACTIVE, or LISTEN_FOR_ACTIVATION_TIME runs out.
    start_time = time.time()
    while time.time() - start_time < LISTEN_FOR_ACTIVATION_TIME:
        poll_values_bare(charger)
        time.sleep(1.0)
        if print_responses() == Status.ACTIVE:
            return True
    return False


def log_while_active(charger: Charger, rows: list[dict], log_file, writer: csv.DictWriter):
    # Log until the charger reports a status other than ACTIVE, and return that status.
    # A tick without any VALUES reply keeps the last known status, so one missed reply does not
    # end the logging. Returns None if no reply arrives for NO_REPLY_TIMEOUT seconds.
    last_reply_time = time.time()
    while True:
        status = poll_and_log_once(charger, rows, log_file, writer)
        if status is None:
            if time.time() - last_reply_time > NO_REPLY_TIMEOUT:
                print(f"No values from the charger for {NO_REPLY_TIMEOUT} seconds.")
                return None
            continue
        last_reply_time = time.time()
        if status != Status.ACTIVE:
            return status


def run_activation_triggered_logging(charger: Charger, rows: list[dict], log_file, writer: csv.DictWriter):
    # Wait for the charger to become ACTIVE, log while it is active, then keep logging for
    # POST_ACTIVE_STATE_LOG_TIME seconds after it leaves the ACTIVE status.
    if not wait_for_activation(charger):
        print("Charger never activated.")
        return

    print("Charger activated, logging...")
    final_status = log_while_active(charger, rows, log_file, writer)
    if final_status is None:
        return

    print(f"Charger de-activated (status {final_status.name}). "
          f"Logging for {POST_ACTIVE_STATE_LOG_TIME} seconds before quitting program.")
    log_values_for(POST_ACTIVE_STATE_LOG_TIME, charger, rows, log_file, writer)


def read_version_and_settings(charger: Charger):
    print("read version...")
    charger.poll_version()
    time.sleep(0.2)

    print("read settings...")
    charger.poll_settings()
    time.sleep(0.2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Log SkyRC Ultimate 1000W values to a new CSV file.")
    parser.add_argument('base_name', nargs='?', default=LOG_BASE_NAME,
                        help=f"base of the log file name (default: {LOG_BASE_NAME}); "
                             "the date and time are appended automatically")
    args = parser.parse_args()
    log_path = make_log_path(args.base_name)

    charger = Charger(rec_data_callback_sample, device_index=0)
    charger.connect()
    rows: list[dict] = []
    log_file, writer = open_log(log_path)
    print(f"logging to {log_path.resolve()}")

    try:
        time.sleep(1.0)
        read_version_and_settings(charger)

        if LOG_FOR_SET_TIME:
            log_values_for(SECONDS_TO_LOG, charger, rows, log_file, writer)
        else:
            run_activation_triggered_logging(charger, rows, log_file, writer)

    except KeyboardInterrupt:
        print("stopped by user")
    finally:
        charger.disconnect()
        drain_responses(rows, log_file, writer)
        log_file.close()

    # The same rows are also kept in memory for analysis after the run.
    df = pd.DataFrame(rows, columns=LOG_COLUMNS)
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    print(df)
    print(f"logged {len(rows)} rows to {log_path.resolve()}")
