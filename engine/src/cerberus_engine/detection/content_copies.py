"""Select one parser target for byte-identical archive/extracted mirror copies.

This operates within one registration, after profiles and companion membership
have been selected. It does not merge acquisitions or compare telemetry values.
"""

from collections import defaultdict
import json
from pathlib import PurePosixPath
import re


POLICY = "input.mirrored-content.v1"
_HASH = re.compile(r"[0-9a-f]{64}")


def _parts(entry):
    return PurePosixPath(entry.original_path.replace("\\", "/")).parts


def _signature(outcome, inventory):
    target = outcome.get("target")
    if (not target or target["target_status"] != "READY" or target.get("link_target")
            or target.get("content_copy_safe") is not True):
        return None
    members = []
    for member in target["files"]:
        entry = inventory.files[member["file_entry_id"]]
        digest = member["content_hash_snapshot"]
        if (entry.entry_type != "file" or entry.access_state != "READY"
                or not isinstance(digest, str) or not _HASH.fullmatch(digest)
                or digest != entry.sha256 or entry.size_bytes is None):
            return None
        members.append((member["file_role"], member["is_required"], digest,
                        entry.size_bytes, _parts(entry)[-1]))
    return (tuple(target.get(k) for k in (
        "manufacturer", "device_model", "profile_key", "profile_version", "data_format", "format_version")),
        json.dumps(outcome["detail"].get("format_variant"), sort_keys=True), tuple(sorted(members)))


def _mirrors(first, second, inventory):
    """Require the whole shorter relative path, not only matching file names.

    Equal paths in two independent archives are deliberately not collapsed.
    Every companion must be mirrored by the same prefix as the primary.
    """
    prefixes = set()
    left = sorted(first["target"]["files"], key=lambda m: (m["file_role"], str(m["file_entry_id"])))
    right = sorted(second["target"]["files"], key=lambda m: (m["file_role"], str(m["file_entry_id"])))
    # Repeated roles are ambiguous; do not pair them by random file UUID.
    if len({m["file_role"] for m in left}) != len(left):
        return False
    for a, b in zip(left, right, strict=True):
        x, y = inventory.files[a["file_entry_id"]], inventory.files[b["file_entry_id"]]
        short, long = _parts(x), _parts(y)
        if len(short) >= len(long) or len(short) < 2 or long[-len(short):] != short:
            return False
        # At least one side must be an archive member. A plain folder of
        # independent recordings is not a package mirror just because it nests.
        if not (x.metadata.get("archive_format") or y.metadata.get("archive_format")):
            return False
        prefixes.add(long[:-len(short)])
    return len(prefixes) == 1


def select_content_copies(outcomes, inventory):
    """Mark copies EXCLUDED, preserving their targets, files and audit relations."""
    if inventory.processing or inventory.original_links:
        return 0  # processed/decoded inputs can have independent transform context
    groups = defaultdict(list)
    for outcome in outcomes:
        signature = _signature(outcome, inventory)
        if signature is not None:
            groups[signature].append(outcome)
    count = 0
    for group in groups.values():
        representatives = []
        for outcome in sorted(group, key=lambda o: (
                len(_parts(inventory.files[o["file_id"]])),
                inventory.files[o["file_id"]].original_path, str(o["file_id"]))):
            representative = next((r for r in representatives if _mirrors(r, outcome, inventory)), None)
            if representative is None:
                representatives.append(outcome)
                continue
            basis = json.dumps({"policy": POLICY, "representative_file_id": str(representative["file_id"]),
                                "representative_path": inventory.files[representative["file_id"]].original_path,
                                "profile_key": outcome["target"]["profile_key"],
                                "profile_version": outcome["target"]["profile_version"],
                                "same_registration": True, "all_members_equal": True}, sort_keys=True)
            outcome["target"]["target_status"] = "EXCLUDED"
            outcome["target"]["decision_basis"] = basis
            outcome["reason"] = "DUPLICATE_CONTENT"
            outcome["detail"]["content_copy"] = json.loads(basis)
            relations = outcome.setdefault("relations", [])
            canonical = {m["file_role"]: m for m in representative["target"]["files"]}
            for member in outcome["target"]["files"]:
                relations.append({"from_file_id": member["file_entry_id"],
                                  "to_file_id": canonical[member["file_role"]]["file_entry_id"],
                                  "relation_type": "same_content_copy", "basis": basis})
            count += 1
    return count
