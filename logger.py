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
import shutil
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
# Channel definitions (frequencies in MHz)
# ---------------------------------------------------------

CHANNELS = [
    2400.6,  # 00
    2404.0,  # 01
    2406.0,  # 02
    2408.0,  # 03
    2410.0,  # 04
    2412.0,  # 05
    2414.0,  # 06
    2416.0,  # 07
    2418.0,  # 08
    2420.0,  # 09
    2422.0,  # 10
    2424.0,  # 11
    2428.0,  # 12
    2430.0,  # 13
    2432.0,  # 14
    2434.0,  # 15
    2436.0,  # 16
    2438.0,  # 17
    2440.0,  # 18
    2442.0,  # 19
    2444.0,  # 20
    2446.0,  # 21
    2448.0,  # 22
    2450.0,  # 23
    2452.0,  # 24
    2454.0,  # 25
    2456.0,  # 26
    2458.0,  # 27
    2460.0,  # 28
    2462.0,  # 29
    2464.0,  # 30
    2466.0,  # 31
    2468.0,  # 32
    2470.0,  # 33
    2472.0,  # 34
    2474.0,  # 35
    2476.0,  # 36
    2478.0,  # 37
    2481.6,  # 38 broadcast
    2482.8,  # 39 broadcast
]

# Channel groups: each group contains 4 channel indices
CHANNEL_GROUPS = [
    [7, 17, 27, 37],   # Group 0
    [0, 10, 20, 30],   # Group 1
    [5, 15, 25, 35],   # Group 2
    [2, 12, 22, 32],   # Group 3
    [6, 26, 16, 36],   # Group 4
    [4, 24, 14, 34],   # Group 5
    [1, 21, 11, 31],   # Group 6
    [3, 23, 13, 33],   # Group 7
]

BROADCAST_CHANNELS = [38, 39]

# Group colors (ANSI 256 color codes)
GROUP_COLORS = [
    196,  # Group 0 - red
    208,  # Group 1 - orange
    226,  # Group 2 - yellow
    46,   # Group 3 - green
    51,   # Group 4 - cyan
    21,   # Group 5 - blue
    93,   # Group 6 - purple
    201,  # Group 7 - magenta
]
BROADCAST_COLOR = 255  # white

# ---------------------------------------------------------
# Terminal waterfall display
# ---------------------------------------------------------

WATERFALL_HEIGHT = 20  # rows of history

def get_terminal_width():
    """Get terminal width, with fallback"""
    try:
        return shutil.get_terminal_size().columns
    except:
        return 80

class Waterfall:
    # Color gradient from blue (low) -> cyan -> green -> yellow -> red (high)
    COLORS = [
        16,   # black (noise floor)
        17, 18, 19, 20, 21,  # dark blues
        27, 33, 39, 45, 51,  # blues to cyan
        50, 49, 48, 47, 46,  # cyan to green
        82, 118, 154, 190, 226,  # green to yellow
        220, 214, 208, 202, 196,  # yellow to red
        197, 198, 199, 200, 201,  # bright reds/magentas
    ]

    def __init__(self, height=WATERFALL_HEIGHT, width=None, show_channels=True):
        self.height = height
        self.width = width or get_terminal_width()
        self.rows = []  # list of amplitude arrays
        self.min_val = -100  # dBm floor
        self.max_val = -30   # dBm ceiling
        self.freq_start = 0
        self.freq_stop = 0
        self.show_channels = show_channels

    def set_freq_range(self, start, stop):
        self.freq_start = start
        self.freq_stop = stop

    def update_width(self):
        """Update width to current terminal size and resize rows"""
        new_width = get_terminal_width()
        if new_width != self.width:
            self.width = new_width
            # Resample existing rows to new width
            self.rows = [self._resample(row, new_width) for row in self.rows]

    def _freq_to_pos(self, freq_mhz):
        """Convert frequency to x position"""
        if self.freq_stop == self.freq_start:
            return 0
        normalized = (freq_mhz - self.freq_start) / (self.freq_stop - self.freq_start)
        return int(normalized * (self.width - 1))

    def _get_channel_group(self, ch_idx):
        """Get the group number for a channel index"""
        for group_idx, group in enumerate(CHANNEL_GROUPS):
            if ch_idx in group:
                return group_idx
        return None

    def add(self, amplitudes):
        # Resample amplitudes to fit width
        resampled = self._resample(amplitudes, self.width)
        self.rows.insert(0, resampled)
        # Keep only height rows
        if len(self.rows) > self.height:
            self.rows = self.rows[:self.height]

    def _resample(self, data, target_len):
        """Resample data to target length"""
        if len(data) == target_len:
            return data
        result = []
        ratio = len(data) / target_len
        for i in range(target_len):
            start = int(i * ratio)
            end = int((i + 1) * ratio)
            if end > start:
                result.append(sum(data[start:end]) / (end - start))
            else:
                result.append(data[start])
        return result

    def _get_color(self, value):
        """Map dBm value to color index"""
        normalized = (value - self.min_val) / (self.max_val - self.min_val)
        normalized = max(0, min(1, normalized))
        idx = int(normalized * (len(self.COLORS) - 1))
        return self.COLORS[idx]

    def render(self):
        lines = []

        # Render existing rows
        for row in self.rows:
            line = ""
            for val in row:
                color = self._get_color(val)
                # Use block character with background color
                line += f"\033[48;5;{color}m \033[0m"
            lines.append(line)

        # Pad with empty rows to reach height
        empty_line = " " * self.width
        while len(lines) < self.height:
            lines.append(empty_line)

        return lines

    def render_freq_scale(self):
        """Render frequency axis with ticks"""
        if self.freq_start == 0 and self.freq_stop == 0:
            return "", ""

        freq_range = self.freq_stop - self.freq_start
        num_ticks = 5  # Number of labeled ticks

        # Build tick marks line
        ticks = [" "] * self.width
        labels_line = [" "] * self.width

        for i in range(num_ticks):
            pos = int(i * (self.width - 1) / (num_ticks - 1))
            freq = self.freq_start + (i * freq_range / (num_ticks - 1))
            ticks[pos] = "│"

            # Format label
            label = f"{freq:.0f}"
            # Center label on tick position
            label_start = pos - len(label) // 2
            if label_start < 0:
                label_start = 0
            if label_start + len(label) > self.width:
                label_start = self.width - len(label)

            for j, char in enumerate(label):
                if 0 <= label_start + j < self.width:
                    labels_line[label_start + j] = char

        tick_line = "".join(ticks)
        label_line = "".join(labels_line)

        return tick_line, label_line

    def render_color_legend(self):
        """Render a horizontal color legend showing dBm scale"""
        legend_width = 40
        label = "dBm: "

        # Build color bar
        bar = ""
        for i in range(legend_width):
            normalized = i / (legend_width - 1)
            idx = int(normalized * (len(self.COLORS) - 1))
            color = self.COLORS[idx]
            bar += f"\033[48;5;{color}m \033[0m"

        # Build scale labels
        low_label = f"{self.min_val:.0f}"
        high_label = f"{self.max_val:.0f}"
        mid_val = (self.min_val + self.max_val) / 2
        mid_label = f"{mid_val:.0f}"

        # Position labels
        scale_line = low_label
        padding = legend_width - len(low_label) - len(high_label)
        mid_pos = legend_width // 2 - len(mid_label) // 2 - len(low_label)

        if mid_pos > 0:
            scale_line += " " * mid_pos + mid_label
            remaining = legend_width - len(scale_line) - len(high_label)
            scale_line += " " * remaining + high_label
        else:
            scale_line += " " * padding + high_label

        return f"{label}{bar}", f"     {scale_line}"

    def render_group_legend(self):
        """Render channel group color legend"""
        if not self.show_channels:
            return ""

        parts = []
        for i, color in enumerate(GROUP_COLORS):
            parts.append(f"\033[38;5;{color}m■\033[0m G{i}")

        # Add broadcast
        parts.append(f"\033[38;5;{BROADCAST_COLOR}m■\033[0m BC")

        return "Groups: " + "  ".join(parts)

    def render_channel_markers(self):
        """Render channel markers with group colors"""
        if not self.show_channels:
            return "", ""
        if self.freq_start == 0 and self.freq_stop == 0:
            return "", ""

        # Build marker line and label line
        markers = [" "] * self.width
        labels = [" "] * self.width
        marker_colors = [None] * self.width
        label_colors = [None] * self.width

        for ch_idx, freq in enumerate(CHANNELS):
            # Skip if outside range
            if freq < self.freq_start or freq > self.freq_stop:
                continue

            pos = self._freq_to_pos(freq)
            if pos < 0 or pos >= self.width:
                continue

            # Determine color
            if ch_idx in BROADCAST_CHANNELS:
                color = BROADCAST_COLOR
            else:
                group = self._get_channel_group(ch_idx)
                color = GROUP_COLORS[group] if group is not None else 244

            # Set marker
            markers[pos] = "▼"
            marker_colors[pos] = color

            # Channel number label (try to place it)
            label = f"{ch_idx}"
            label_start = pos - len(label) // 2

            # Check if space is available
            can_place = True
            for j in range(len(label)):
                check_pos = label_start + j
                if check_pos < 0 or check_pos >= self.width:
                    can_place = False
                    break
                if labels[check_pos] != " ":
                    can_place = False
                    break

            if can_place:
                for j, char in enumerate(label):
                    if 0 <= label_start + j < self.width:
                        labels[label_start + j] = char
                        label_colors[label_start + j] = color

        # Build colored output strings
        marker_line = ""
        for i, char in enumerate(markers):
            if marker_colors[i] is not None:
                marker_line += f"\033[38;5;{marker_colors[i]}m{char}\033[0m"
            else:
                marker_line += char

        label_line = ""
        for i, char in enumerate(labels):
            if label_colors[i] is not None:
                label_line += f"\033[38;5;{label_colors[i]}m{char}\033[0m"
            else:
                label_line += char

        return marker_line, label_line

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
    parser.add_argument("--no-channels", dest="no_channels", help="hide channel markers", action='store_true')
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
    show_channels = not args.no_channels
    waterfall = Waterfall(show_channels=show_channels)

    # Set frequency range for scale
    freq_start = objSweepTemp.GetFrequencyMHZ(0)
    freq_stop = objSweepTemp.GetFrequencyMHZ(total_steps - 1)
    waterfall.set_freq_range(freq_start, freq_stop)

    # Calculate display height:
    # - 1 status line
    # - WATERFALL_HEIGHT rows
    # - 2 channel lines (markers + labels) if enabled
    # - 2 freq scale lines (ticks + labels)
    # - 2 dBm legend lines (bar + scale)
    # - 1 group legend line (if channels enabled)
    display_lines = 1 + WATERFALL_HEIGHT + 2 + 2  # status + waterfall + freq scale + dBm legend
    if show_channels:
        display_lines += 2 + 1  # channel markers/labels + group legend

    # Print initial display structure (so cursor positioning works correctly)
    print("Initializing display...", file=sys.stderr)
    for _ in range(WATERFALL_HEIGHT):
        print("", file=sys.stderr)
    if show_channels:
        print("", file=sys.stderr)  # channel markers
        print("", file=sys.stderr)  # channel labels
    print("", file=sys.stderr)  # freq ticks
    print("", file=sys.stderr)  # freq labels
    print("", file=sys.stderr)  # dBm bar
    print("", file=sys.stderr)  # dBm scale
    if show_channels:
        print("", file=sys.stderr)  # group legend

    # Move cursor up to start of display area
    print(f"\033[{display_lines}A", end='', file=sys.stderr)

    while True:
        # Check duration
        if args.duration > 0 and (time.time() - start_time) >= args.duration:
            break

        # Process received data
        objRFE.ProcessReceivedString(True)

        # Clean buffer before it gets full (library buffer holds ~1000)
        if objRFE.SweepData.Count > 500:
            objRFE.SweepData.CleanAll()
            last_count = 0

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
            elapsed = time.time() - start_time

            # Update waterfall (with dynamic width)
            waterfall.update_width()
            waterfall.add(amplitudes)

            # Status line
            print(f"\033[KSweeps: {sweep_count} | Elapsed: {elapsed:.1f}s | Avg: {average:.1f} dBm", file=sys.stderr)

            # Render waterfall
            for line in waterfall.render():
                print(f"\033[K{line}", file=sys.stderr)

            # Render channel markers (if enabled)
            if show_channels:
                ch_markers, ch_labels = waterfall.render_channel_markers()
                print(f"\033[K{ch_markers}", file=sys.stderr)
                print(f"\033[K{ch_labels}", file=sys.stderr)

            # Render frequency scale
            tick_line, label_line = waterfall.render_freq_scale()
            print(f"\033[K{tick_line}", file=sys.stderr)
            print(f"\033[K{label_line}", file=sys.stderr)

            # Render legends at bottom
            legend_bar, legend_scale = waterfall.render_color_legend()
            print(f"\033[K{legend_bar}", file=sys.stderr)
            print(f"\033[K{legend_scale}", file=sys.stderr)

            # Group legend only if channels enabled
            if show_channels:
                group_legend = waterfall.render_group_legend()
                print(f"\033[K{group_legend}", file=sys.stderr)

            # Move cursor back up for next redraw (cursor is now on line after last print)
            print(f"\033[{display_lines}A", end='', file=sys.stderr)
            sys.stderr.flush()

        time.sleep(0.001)

    # Move cursor down to after display, then print summary
    elapsed = time.time() - start_time
    print(f"\033[{display_lines}B", end='', file=sys.stderr)  # Move down
    print(f"\nLogged {sweep_count} sweeps in {elapsed:.1f} seconds", file=sys.stderr)

if __name__ == "__main__":
    main()
