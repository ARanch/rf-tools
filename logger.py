#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
RF Logger - Log RF Explorer sweep data directly to CSV

(c) 2019-2024 Xose Pérez (@xoseperez)
"""

import sys
import time
import signal
import argparse
import textwrap
import csv
import atexit
from datetime import datetime

import RFExplorer
from lib.RFExplorerComm import RFExplorerComm

# ---------------------------------------------------------
# Configuration defaults
# ---------------------------------------------------------

BAUDRATE = 500000
DURATION = 0  # 0 = indefinite (until Ctrl+C)
# Max span is 85 MHz on most RF Explorer models
FREQ_FROM = 2400.0
FREQ_TO = 2485.0
FREQ_CENTER = (FREQ_FROM + FREQ_TO) / 2
FREQ_SPAN = FREQ_TO - FREQ_FROM

# ---------------------------------------------------------
# Globals
# ---------------------------------------------------------

objRFE = None
output_file = None

# ---------------------------------------------------------
# Cleanup
# ---------------------------------------------------------

def cleanup():
    global objRFE, output_file

    if output_file:
        try:
            output_file.close()
        except:
            pass
        output_file = None
        print("Data saved.", file=sys.stderr)

    if objRFE:
        try:
            objRFE.Close()
        except:
            pass
        objRFE = None
        print("Connection closed.", file=sys.stderr)

# Register cleanup on exit
atexit.register(cleanup)

# ---------------------------------------------------------
# Signal handler
# ---------------------------------------------------------

def signal_handler(sig, frame):
    print("\nInterrupted.", file=sys.stderr)
    cleanup()
    sys.exit(0)

# ---------------------------------------------------------
# Command line arguments
# ---------------------------------------------------------

def arguments():
    epilog = """
Usage examples:

Log sweeps for 60 seconds to output.csv:
    python {0} -o output.csv -d 60

Log specific frequency range:
    python {0} -f 863 -t 870 -o scan.csv

Run continuously until Ctrl+C:
    python {0} -d 0 -o continuous.csv

(c) 2019-2024 Xose Pérez (@xoseperez)""".format(sys.argv[0])

    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(epilog),
        description="Log RF Explorer sweep data to CSV"
    )
    parser.add_argument("-c", dest="freq_center", type=float, help="frequency center (MHz)", default=None)
    parser.add_argument("-s", dest="freq_span", type=float, help="frequency span (MHz)", default=FREQ_SPAN)
    parser.add_argument("-f", dest="freq_from", type=float, help="frequency start (MHz)", default=None)
    parser.add_argument("-t", dest="freq_to", type=float, help="frequency stop (MHz)", default=None)
    parser.add_argument("-d", dest="duration", type=int, help="log for these many seconds (0 for non-stop)", default=DURATION)
    parser.add_argument("-p", dest="port", help="USB port to use, otherwise will try to find it", default=None)
    parser.add_argument("-r", dest="reset", help="reset RF Explorer", action='store_true')
    parser.add_argument("-o", dest="output", help="output CSV file (required)", required=True)
    return parser.parse_args()

# ---------------------------------------------------------
# Main
# ---------------------------------------------------------

def main():
    global objRFE, output_file

    # Set up signal handlers
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # Parse arguments
    args = arguments()

    # Calculate frequency range
    center = args.freq_center
    span = args.freq_span
    if not center:
        start = args.freq_from or FREQ_FROM
        end = args.freq_to or FREQ_TO
        if end > start:
            center = (start + end) / 2
            span = end - start
        else:
            center = FREQ_CENTER

    # Initialize RF Explorer
    objRFE = RFExplorerComm()
    objRFE.AutoConfigure = False

    # Connect
    if not objRFE.connect(args.port, BAUDRATE):
        print("Error: Could not connect to RF Explorer", file=sys.stderr)
        sys.exit(1)

    # User requested a reset?
    if args.reset:
        print("Resetting device...", file=sys.stderr)
        objRFE.reset()

    # Request RF Explorer configuration with timeout
    print("Initializing...", file=sys.stderr)
    objRFE.SendCommand_RequestConfigData()
    timeout = time.time() + 10
    while objRFE.ActiveModel == RFExplorer.RFE_Common.eModel.MODEL_NONE:
        objRFE.ProcessReceivedString(True)
        time.sleep(0.01)
        if time.time() > timeout:
            print("Device not responding, trying reset...", file=sys.stderr)
            objRFE.SendCommand("r")
            time.sleep(3)
            objRFE.SendCommand_RequestConfigData()
            timeout = time.time() + 10

    # Check if it's an analyzer
    if not objRFE.IsAnalyzer():
        print("Error: Device connected is a Signal Generator. Please connect a Spectrum Analyzer", file=sys.stderr)
        sys.exit(1)

    # Define frequency span
    objRFE.range(center, span)

    # Open output file
    try:
        output_file = open(args.output, 'w', newline='')
        csv_writer = csv.writer(output_file)
    except IOError as e:
        print(f"Error opening output file: {e}", file=sys.stderr)
        sys.exit(1)

    # Wait for first sweep to get frequency info
    print("Waiting for first sweep...", file=sys.stderr)
    timeout = time.time() + 10  # 10 second timeout
    while objRFE.SweepData.Count == 0:
        objRFE.ProcessReceivedString(True)
        time.sleep(0.01)
        if time.time() > timeout:
            print("Error: Timeout waiting for sweep data", file=sys.stderr)
            sys.exit(1)

    # Get sweep info for header
    objSweepTemp = objRFE.SweepData.GetData(0)
    total_steps = objSweepTemp.TotalSteps

    # Write header: iso_time, timestamp, average, then each frequency as a column
    header = ['iso_time', 'timestamp', 'average']
    for nStep in range(total_steps):
        freq = objSweepTemp.GetFrequencyMHZ(nStep)
        header.append(f"{freq:.2f}")
    csv_writer.writerow(header)
    output_file.flush()

    print(f"Logging {total_steps} frequency points to {args.output}...", file=sys.stderr)
    if args.duration > 0:
        print(f"Duration: {args.duration} seconds (Ctrl+C to stop early)", file=sys.stderr)
    else:
        print("Running until Ctrl+C...", file=sys.stderr)

    # Process sweeps
    last_count = objRFE.SweepData.Count
    start_time = time.time()
    sweep_count = 0

    while True:
        # Check duration
        if args.duration > 0 and (time.time() - start_time) >= args.duration:
            break

        # Process received data
        objRFE.ProcessReceivedString(True)

        # Write new sweeps
        if objRFE.SweepData.Count > last_count:
            nIndex = objRFE.SweepData.Count - 1
            objSweepTemp = objRFE.SweepData.GetData(nIndex)

            iso_time = datetime.now().isoformat()
            timestamp = int(1000 * (time.time() - start_time))

            # Collect amplitudes and calculate average
            amplitudes = []
            for nStep in range(objSweepTemp.TotalSteps):
                amp = objSweepTemp.GetAmplitudeDBM(nStep, None, False)
                amplitudes.append(amp)
            average = sum(amplitudes) / len(amplitudes)

            row = [iso_time, f"{timestamp:06d}", f"{average:.1f}"]
            row.extend([f"{amp:.1f}" for amp in amplitudes])

            csv_writer.writerow(row)
            output_file.flush()

            last_count = objRFE.SweepData.Count
            sweep_count += 1

            # Show progress
            elapsed = time.time() - start_time
            print(f"\rSweeps: {sweep_count} | Elapsed: {elapsed:.1f}s | Avg: {average:.1f} dBm", end='', file=sys.stderr)

        time.sleep(0.001)

    elapsed = time.time() - start_time
    print(f"\nLogged {sweep_count} sweeps in {elapsed:.1f} seconds", file=sys.stderr)

if __name__ == "__main__":
    main()
