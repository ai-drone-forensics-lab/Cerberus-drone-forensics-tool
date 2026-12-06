"""Private Desktop input compatibility; platform hints are not verified platforms."""
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace


def inputs_for(request):
    entries = [{"key": role, "role": role, "path": path, "acquisitionSource": None}
               for role, path in (request.get("sourceFolders") or {}).items()]
    extra = request.get("additionalInputs") or []
    if extra and (request.get("manufacturer"), request.get("model")) != ("Potensic", "ATOM 2"):
        raise ValueError("Additional SD input is available only for Potensic ATOM 2")
    for item in extra:
        if (item.get("key"), item.get("role"), item.get("acquisitionSource")) != ("aircraft-sd", "aircraft", "SD card"):
            raise ValueError("Invalid Desktop SD binding; SD is aircraft media, not a source platform")
        entries.append(item)
    keys = set()
    paths = set()
    for entry in entries:
        if entry["role"] not in {"aircraft", "android", "ios"} or not isinstance(entry["path"], str) or not entry["path"]:
            raise ValueError("Invalid evidence role/path")
        if entry["key"] not in {"aircraft", "android", "ios", "aircraft-sd"} or entry["key"] in keys:
            raise ValueError("Duplicate or unknown evidence key")
        canonical = str(Path(entry["path"]).resolve(strict=True)).casefold()
        if canonical in paths:
            raise ValueError("The same evidence path cannot be selected twice")
        keys.add(entry["key"])
        paths.add(canonical)
    return entries


def register_inputs(case, entries):
    from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
    opened = []
    for entry in entries:
        result, = open_inputs(case, **{entry["role"]: EvidenceInput(Path(entry["path"]),
            user_selected_platform=entry["role"], acquisition_source=entry.get("acquisitionSource"))}).evidence
        # Keep engine role and immutable registration UUID; only the Desktop root key differs.
        opened.append(SimpleNamespace(**{f.name: getattr(result, f.name) for f in fields(result)},
            desktop_key=entry["key"], desktop_acquisition_source=entry.get("acquisitionSource")))
    return tuple(opened)
