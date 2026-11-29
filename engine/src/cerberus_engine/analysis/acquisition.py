"""Step 0: which sides of the evidence the COMMON DB holds (aircraft, devices or both).

The condition decides what the analysis can show. With one side alone there is no other side to pair a session
with, so no session link and no clock offset. Aircraft records alone do not show who sent a request: the request
stage is the record of the device that sent it. Device records alone hold what the device received of the
aircraft, not the aircraft's own record of carrying a request out. unavailable names what a condition leaves out
and why; the steps that follow keep to it (links.py pairs only an aircraft session with a device session,
actions.py judges each action by the sides its session has).

Time condition. Once step 1 has read the times, each source of a plugin is put in one of three time conditions
by its records with a confirmed platform: utc when any record has a UTC time, relative when none has but some
have seconds on a relative clock (an aircraft that counts from power on, for one), none when neither. It is
written to time (and the record counts to time_records), and it adds to unavailable, unless the acquisition
condition already leaves the item out:

    clock_offset    relative_time_only when the aircraft, or every device source, has no UTC: an offset is
                    between two UTC clocks. Pairs are related on their tracks instead (links.py).
    action_timing   relative_time_only when a source has no UTC: the time grounds of step 4 chains and the
                    execution span of step 7 are on UTC, so records of that source join a chain by request_id
                    alone.
"""

from .common_db import PLATFORMS, CommonDb, CommonRun

RULE_VERSION = "0.3.0"
UTC_TIME, RELATIVE_TIME, NO_TIME = "utc", "relative", "none"
RELATIVE_TIME_ONLY = "relative_time_only"
DEVICE_PLATFORMS = ("android", "ios")
BOTH, AIRCRAFT_ONLY, DEVICE_ONLY = "both", "aircraft_only", "device_only"
DEVICE_NOT_ACQUIRED, AIRCRAFT_NOT_ACQUIRED, PLATFORM_UNCONFIRMED = (
    "device_not_acquired", "aircraft_not_acquired", "platform_unconfirmed")
UNAVAILABLE = {     # condition -> what the analysis does not show, and why
    BOTH: {},
    AIRCRAFT_ONLY: dict.fromkeys(("session_link", "clock_offset", "request_stage"), DEVICE_NOT_ACQUIRED),
    DEVICE_ONLY: dict.fromkeys(("session_link", "clock_offset", "aircraft_execution"), AIRCRAFT_NOT_ACQUIRED),
    None: dict.fromkeys(("session_link", "clock_offset", "request_stage", "aircraft_execution"),
                        PLATFORM_UNCONFIRMED),
}


def condition(present: dict[str, bool]) -> str | None:
    """both, aircraft_only or device_only; None when no record has a confirmed platform."""
    aircraft = present["aircraft"]
    device = any(present[platform] for platform in DEVICE_PLATFORMS)
    if aircraft and device:
        return BOTH
    if aircraft:
        return AIRCRAFT_ONLY
    return DEVICE_ONLY if device else None


def acquisition(common: CommonDb, runs: list[CommonRun]) -> dict:
    """Acquisition condition per plugin, with the record count of each source and what the condition leaves out.

    COMMON runs carry the plugin that read the evidence; the aircraft model is added where an aircraft row
    names it. A record whose platform is not confirmed counts for no side.
    """
    groups: dict[str, dict] = {}
    for run in runs:
        group = groups.setdefault(run.plugin_id, {
            "manufacturer": run.manufacturer, "models": [], "records": dict.fromkeys(PLATFORMS, 0),
            "platform_unconfirmed": 0,
        })
        for model in common.models(run):
            if model not in group["models"]:
                group["models"].append(model)
        for platform, count in common.platform_counts(run).items():
            if platform is None:
                group["platform_unconfirmed"] += count
            else:
                group["records"][platform] += count
    for group in groups.values():
        group["models"].sort()
        group["sources"] = {platform: group["records"][platform] > 0 for platform in PLATFORMS}
        group["condition"] = condition(group["sources"])
        group["unavailable"] = dict(UNAVAILABLE[group["condition"]])
    return groups


def time_conditions(groups: dict, recs) -> None:
    """Add the time condition of each source to the acquisition groups (step 1 done), and what it leaves out."""
    counts: dict[str, dict[str, dict[str, int]]] = {}
    for rec in recs:
        if rec.platform is None:
            continue
        kind = UTC_TIME if rec.when is not None else RELATIVE_TIME if rec.rel_base is not None else NO_TIME
        source = counts.setdefault(rec.plugin_id, {}).setdefault(rec.platform, dict.fromkeys(
            (UTC_TIME, RELATIVE_TIME, NO_TIME), 0))
        source[kind] += 1
    for plugin, group in groups.items():
        found = counts.get(plugin, {})
        group["time_records"] = {platform: found[platform] for platform in PLATFORMS if platform in found}
        group["time"] = {platform: UTC_TIME if n[UTC_TIME] else RELATIVE_TIME if n[RELATIVE_TIME] else NO_TIME
                         for platform, n in group["time_records"].items()}
        time = group["time"]
        devices = [time[platform] for platform in DEVICE_PLATFORMS if platform in time]
        if time.get("aircraft", UTC_TIME) != UTC_TIME or (devices and UTC_TIME not in devices):
            group["unavailable"].setdefault("clock_offset", RELATIVE_TIME_ONLY)
        if any(value != UTC_TIME for value in time.values()):
            group["unavailable"].setdefault("action_timing", RELATIVE_TIME_ONLY)
