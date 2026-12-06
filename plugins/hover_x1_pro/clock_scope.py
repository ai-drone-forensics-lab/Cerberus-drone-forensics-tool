"""Keep verified packet counters and AP synchronization inside source intervals."""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
import re
from uuid import UUID

RULE_VERSION = "hover.clock-scope.v1"


def packet_scopes(entries):
    """Group original packet counters; isolate stale packets and reuse exact duplicates."""
    files = defaultdict(list)
    for entry in entries:
        if type(entry.get("boot_ms")) is not int or type(entry.get("epoch_ms")) is not int:
            raise ValueError("Native integer packet clocks are required")
        if entry["boot_ms"] < 0 or entry["epoch_ms"] <= 0:
            raise ValueError("Invalid packet counter")
        key = tuple(UUID(str(entry[name])).hex for name in ("input_ref", "file_ref"))
        files[key].append(entry)
    result = {}
    for (input_ref, file_ref), rows in files.items():
        previous, reset, seen = None, None, {}
        for row in sorted(rows, key=lambda r: r["sequence"]):
            fingerprint = row["boot_ms"], row["epoch_ms"]
            if fingerprint in seen:
                result[row["identity"]] = deepcopy(seen[fingerprint])
                continue
            stale = previous is not None and row["epoch_ms"] < previous["epoch_ms"]
            conflicting = (previous is not None and row["epoch_ms"] == previous["epoch_ms"]
                           and row["boot_ms"] != previous["boot_ms"])
            if not stale and not conflicting and previous is not None and row["boot_ms"] < previous["boot_ms"]:
                reset = {"before": deepcopy(previous), "after": deepcopy(row), "reason": "DEVICE_BOOT_CLOCK_RESET"}
            label = row["identity"] if stale or conflicting else reset["after"]["identity"] if reset else "initial"
            scope = {"rule_id": RULE_VERSION, "clock_id": "hover.packet-monotonic:" + input_ref + ":" + file_ref,
                     "id": "hover.packet-monotonic:" + input_ref + ":" + file_ref + ":" + label,
                     "kind": "isolated_packet" if stale or conflicting else "observed_boot_interval",
                     "reset": deepcopy(reset), "order_confirmed": not stale and not conflicting,
                     "cross_file_identity_claimed": False, "suspend_time_included": False}
            result[row["identity"]] = scope
            seen[fingerprint] = scope
            if not stale and not conflicting:
                previous = row
    return result


def synchronization_windows(content):
    """A suspend or reverse counter closes synchronization; resume never reopens it."""
    windows, start, previous = [], None, None
    for line_no, line in enumerate(content.splitlines(), 1):
        match = re.match(rb"\[([0-9]+(?:\.[0-9]+)?) ", line)
        if match is None:
            continue
        tick = int(Decimal(match[1].decode()) * 1000)
        if previous is not None and tick < previous - 1000000:
            if start is not None:
                windows.append(dict(start, last_boot_us=previous, closed_by="counter_reverse"))
            start = None
        complete = b"time sync from ap to adsp complete" in line
        invalid = re.search(rb"SUSPEND_NOTIFY|reboot|restart|resync", line, re.I) is not None
        if (complete or invalid) and start is not None:
            windows.append(dict(start, last_boot_us=tick, closed_by="new_sync" if complete else "suspend_or_restart"))
            start = None
        if complete:
            start = dict(first_boot_us=tick, sync_line=line_no)
        previous = tick
    if start is not None:
        windows.append(dict(start, last_boot_us=None, closed_by=None))
    return windows


def segment_inside_sync(segment, windows):
    """Both ends of a GNSS interval must belong to one verified synchronization window."""
    if any(w["closed_by"] == "counter_reverse" for w in windows):
        # Numeric ranges alone cannot identify the boot of an external ULog.
        return False
    low, high = segment[0].boot_us, segment[-1].boot_us
    return any(low >= w["first_boot_us"] and (w["last_boot_us"] is None or high < w["last_boot_us"])
               for w in windows)


def log_packet_diagnostics(entries):
    """Report observed drift only; transit delay and UTC conversion stay unconfirmed."""
    from datetime import datetime
    groups = defaultdict(list)
    for entry in entries:
        token = entry.get("log_token")
        if not isinstance(token, str):
            continue
        try:
            stamp = datetime.fromisoformat(token if len(token) > 12 else "2000-01-01T" + token)
        except ValueError:
            continue
        key = entry["file_ref"]
        groups[key].append((entry, stamp))
    result = {}
    for file_ref, rows in groups.items():
        rows.sort(key=lambda pair: pair[0]["sequence"])
        first, origin = rows[0]
        deltas = [(stamp - origin).total_seconds() - (row["epoch_ms"] - first["epoch_ms"]) / 1000
                  for row, stamp in rows]
        result[file_ref] = {"kind": "observed_log_packet_relationship", "observations": len(rows),
            "first_record": first["identity"], "last_record": rows[-1][0]["identity"],
            "observed_elapsed_difference_min_s": min(deltas), "observed_elapsed_difference_max_s": max(deltas),
            "calendar_date_recorded": all(len(row["log_token"]) > 12 for row, _ in rows),
            "timezone_confirmed": False, "conversion_confirmed": False,
            "absolute_delay_bound_s": None, "offset_bound_s": None,
            "reason": "Observed spread does not bound transit delay, cache age or independent clock changes."}
    return result
