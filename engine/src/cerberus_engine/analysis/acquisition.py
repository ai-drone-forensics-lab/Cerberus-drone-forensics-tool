"""Step 0: which sides of the evidence the COMMON DB holds (aircraft, devices or both).

The condition decides what the analysis can show. With one side alone there is no other side to pair a session
with, so no session link and no clock offset. Aircraft records alone do not show who sent a request: the request
stage is the record of the device that sent it. Device records alone hold what the device received of the
aircraft, not the aircraft's own record of carrying a request out. unavailable names what a condition leaves out
and why; the steps that follow keep to it (links.py pairs only an aircraft session with a device session,
actions.py judges each action by the sides its session has).
"""

from .common_db import PLATFORMS, CommonDb, CommonRun

RULE_VERSION = "0.2.0"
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
