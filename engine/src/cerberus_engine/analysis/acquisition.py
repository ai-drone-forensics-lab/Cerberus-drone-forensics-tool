"""Step 0: which sides of the evidence the COMMON DB holds (aircraft, devices or both)."""

from .common_db import PLATFORMS, CommonDb, CommonRun

RULE_VERSION = "0.1.0"
DEVICE_PLATFORMS = ("android", "ios")


def condition(present: dict[str, bool]) -> str | None:
    """both, aircraft_only or device_only; None when no record has a confirmed platform."""
    aircraft = present["aircraft"]
    device = any(present[platform] for platform in DEVICE_PLATFORMS)
    if aircraft and device:
        return "both"
    if aircraft:
        return "aircraft_only"
    return "device_only" if device else None


def acquisition(common: CommonDb, runs: list[CommonRun]) -> dict:
    """Acquisition condition per plugin, with the record count of each source.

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
    return groups
