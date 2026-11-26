"""FIMI recording, settings, and media rules."""

from collections.abc import Callable
from dataclasses import replace
from fnmatch import fnmatchcase
from functools import partial
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from .catalog_types import Artifact
from .fimi_protected_checks import protected_additional_log_probe, protected_log_probe
from .models import DetectionContext, FormatProbe
from .recording_checks import (
    has_account_signature, has_box_signature, json_signature, probe_account, probe_account_plist, probe_additional_log, probe_box,
    probe_playback, settings_probe,
)
from .recording_media_checks import has_realm_signature, probe_image_or_video, probe_jpeg, probe_realm


_ANDROID_PACKAGE = "com.fimi.app.x8h"
_IOS_DOMAIN = "appdomain-com.fimi.x8h"
_ANDROID_PLAYBACK = "cache/fimilogger/x8se2022/flightplayback-*/*/*.playback"
_IOS_PLAYBACK = "documents/uavx8/flightrecord/*/*/*.playback"
_ANDROID_SDK_LOG = "cache/fimilogger/x8se2022/box/*/*"
_IOS_SDK_LOG = "documents/uavx8sdk/flightlog/*/*/*"
_ANDROID_SETTINGS = _ANDROID_SDK_LOG + ".setting"
_IOS_SETTINGS = _IOS_SDK_LOG + ".setting"
_IOS_PREFERENCES = ("library/preferences/uavx8/setting.plist", "library/preferences/login/userinfo.plist")
_AIRCRAFT_MEDIA = "dcim/*/*"
_ANDROID_THUMBNAILS = "cache/x8se2022/media/thum/*"
_IOS_MEDIA = "documents/servicekit/medias/*"
_PROCESSING = ("processing_provenance",)
_ADDITIONAL_PATHS = tuple(f"documents/uavx8sdk/flightlog/*/*/*.{suffix}" for suffix in ("fc", "relay", "ar1002"))


def _parts(path: str) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.replace("\\", "/").replace("!", "/").split("/") if part)


def _matches(path: tuple[str, ...], pattern: str) -> bool:
    parts = tuple(pattern.split("/"))
    return len(path) >= len(parts) and all(
        fnmatchcase(actual, expected) for actual, expected in zip(path[-len(parts):], parts, strict=True)
    )


def _source_paths(context: DetectionContext) -> tuple[tuple[str, ...], ...]:
    current = _parts(context.original_path)
    file = context.inventory.files.get(context.file_id)
    seen = {context.file_id}
    while file is not None and file.parent_id is not None and file.parent_id not in seen:
        seen.add(file.parent_id)
        file = context.inventory.files.get(file.parent_id)
        if file is not None:
            current = _parts(file.original_path) + current
    source = _parts(unquote(urlsplit(context.inventory.original_uri).path))
    linked = tuple(_parts(link["original_path"]) for link in context.original_links
                   if isinstance(link.get("original_path"), str))
    return (source + current, current, *linked)


def _app_scope(
    platform: str, *roles: str, structure_requires_package: bool = False,
) -> Callable[[DetectionContext, FormatProbe], FormatProbe]:
    package = _ANDROID_PACKAGE if platform == "android" else _IOS_DOMAIN
    directories = tuple(dict.fromkeys(role.rsplit("/", 1)[0] + "/*" for role in roles))

    def check(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
        package_paths = tuple(path for path in _source_paths(context) if package in path)
        if any(_matches(path, directory) for path in package_paths for directory in directories):
            return replace(probe, confirmed_platform=platform, details={**probe.details, "app_scope": package})
        details = {**probe.details, "hold_kind": "missing_acquisition_context"}
        if structure_requires_package and not package_paths:
            details["condition_structure_match"] = False
        return replace(probe, status="pending", basis="The registered path does not establish the expected app scope.",
                       details=details)

    return check


def _aircraft_media(context: DetectionContext, probe: FormatProbe) -> FormatProbe:
    if not ((context.input_source_metadata.get("input_role") == "aircraft"
             and any(_matches(path, _AIRCRAFT_MEDIA) for path in _source_paths(context)))
            or any(link.get("original_input_role") == "aircraft"
                   and _matches(_parts(link.get("original_path") or ""), _AIRCRAFT_MEDIA)
                   for link in context.original_links)):
        return replace(probe, status="pending", basis="The registered source does not establish aircraft media acquisition.",
                       details={**probe.details, "hold_kind": "missing_acquisition_context"})

    current = context.inventory.files.get(context.file_id)
    candidates = []
    if current is not None:
        path = PurePosixPath(current.original_path.replace("\\", "/"))
        counterpart = {".mp4": ".lrv", ".lrv": ".mp4", ".jpg": ".thm", ".thm": ".jpg"}.get(path.suffix.casefold())
        if counterpart is not None:
            expected = str(path.with_suffix(counterpart)).casefold()
            candidates = sorted(
                str(file.file_id) for file in context.inventory.files.values()
                if file.file_id != current.file_id and file.parent_id == current.parent_id and file.entry_type == "file"
                and file.original_path.replace("\\", "/").casefold() == expected
            )
    details = {**probe.details, "acquisition_scope": "aircraft_dcim", "preview_candidates": candidates}
    if candidates:
        details["preview_candidate_basis"] = "Same stem and directory in the registered input."
    return replace(probe, details=details)


_PROTECTED_MOBILE = (
    ("FIM13", "android", "playback", (_ANDROID_PLAYBACK,), ("*.playback",)),
    ("FIM14", "android", "setting", (_ANDROID_SETTINGS,), ("*.setting",)),
    ("FIM15", "android", "additional", (_ANDROID_SDK_LOG + ".relay", _ANDROID_SDK_LOG + ".fc"), ("*.relay", "*.fc")),
    ("FIM16", "ios", "playback", (_IOS_PLAYBACK,), ("*.playback",)),
    ("FIM17", "ios", "setting", (_IOS_SETTINGS,), ("*.setting",)),
    ("FIM18", "ios", "additional", (_IOS_SDK_LOG + ".relay", _IOS_SDK_LOG + ".fc"), ("*.relay", "*.fc")),
)


def _protected_signature(kind, prefix):
    if kind == "playback":
        return (len(prefix) >= 4 and prefix.startswith(b"\xfd\x00")
                and (length := int.from_bytes(prefix[2:4], "little")) >= 16 and length % 8 == 0)
    if len(prefix) < 3 or not prefix.startswith(b"\xfd"):
        return False
    length = int.from_bytes(prefix[1:3], "little")
    if kind == "setting":
        return length >= 11 and (length - 3) % 8 == 0
    # Outer sizes of the padded relay and FC messages supported by the strict codec.
    return length in {27, 75, 83, 115}


def _protected_scope(platform, paths):
    app_scope = _app_scope(platform, *paths, structure_requires_package=True)

    def check(context, probe):
        in_original_input = (context.input_source_metadata.get("input_role") == platform
                             and not context.inventory.processing.get("external_processing")
                             and context.file_id not in context.inventory.original_links)
        original_kind = PurePosixPath(context.original_path.replace("\\", "/")).suffix.casefold()
        if not in_original_input or original_kind != "." + probe.details["native_log_kind"]:
            return replace(probe, status="pending",
                           basis="The registered file and acquisition do not establish an original FIMI log of this type.",
                           details={**probe.details, "hold_kind": "missing_acquisition_context",
                                    "condition_structure_match": False})
        return app_scope(context, probe)

    return check


def _protected_mobile_artifacts():
    return tuple(
        Artifact(
            artifact, paths=paths, names=names, kind="binary", formats=(),
            check=protected_additional_log_probe(platform) if kind == "additional" else protected_log_probe(platform, kind),
            signature=partial(_protected_signature, kind),
            context_check=_protected_scope(platform, paths), platform_hints=(platform,),
        )
        for artifact, platform, kind, paths, names in _PROTECTED_MOBILE
    )


ARTIFACTS = (
    Artifact(
        "FIM01", paths=("blackbox/*.box",), names=("*.box",), kind="binary",
        check=probe_box, signature=has_box_signature, extended_signature=True, version="3",
    ),
    Artifact(
        "FIM02", paths=(_ANDROID_PLAYBACK,), names=("*.playback",), kind="binary", check=probe_playback,
        signature=lambda prefix: prefix.startswith((b"\xfd\x00", b"\xfd\x01")),
        requirements=_PROCESSING, context_check=_app_scope("android", _ANDROID_PLAYBACK),
        note="The sampled FE layout does not establish full FIMILink CRC validation.",
    ),
    Artifact(
        "FIM03", paths=(_IOS_PLAYBACK,), names=("*.playback",), kind="binary", check=probe_playback,
        signature=lambda prefix: prefix.startswith((b"\xfd\x00", b"\xfd\x01")),
        requirements=_PROCESSING, context_check=_app_scope("ios", _IOS_PLAYBACK),
        note="The iOS elapsed time is signed. Full FIMILink CRC validation is unspecified.",
    ),
    Artifact(
        "FIM04", paths=(_ANDROID_SETTINGS,), names=("*.setting",), kind="json",
        evidence={"key_groups": [["data.gpsTimestamp", "startupTime", "time"]]},
        check=settings_probe("data.gpsTimestamp", "startupTime", "time"), signature=json_signature,
        requirements=_PROCESSING, context_check=_app_scope("android", _ANDROID_SETTINGS),
        note="The key paths are specified. Their value types need separate confirmation.",
    ),
    Artifact(
        "FIM05", paths=(_IOS_SETTINGS,), names=("*.setting",), kind="json",
        evidence={"key_groups": [["gpsTimestamp", "startupTime"]]},
        check=settings_probe("gpsTimestamp", "startupTime"), signature=json_signature,
        requirements=_PROCESSING, context_check=_app_scope("ios", _IOS_SETTINGS),
    ),
    Artifact(
        "FIM06",
        paths=("shared_prefs/spstoremanager.xml", f"{_ANDROID_PACKAGE}/shared_prefs/*.xml",
               f"*_{_ANDROID_PACKAGE}/shared_prefs/*.xml"),
        names=("spstoremanager.xml",), kind="xml",
        check=probe_account,
        signature=has_account_signature,
        note="A file-level original link does not establish the corresponding account entry.",
        version="2",
    ),
    Artifact(
        "FIM07", paths=_IOS_PREFERENCES, names=("setting.plist", "userinfo.plist"), kind="plist",
        evidence={"key_groups": [["set-device-sn"], ["lastEmail"]]},
        check=probe_account_plist, context_check=_app_scope("ios", *_IOS_PREFERENCES),
    ),
    Artifact(
        "FIM08", paths=(_AIRCRAFT_MEDIA,), names=("*.mp4", "*.jpg", "*.lrv", "*.thm"), kind="media",
        evidence={"formats": ["jpeg", "mp4"]}, check=probe_image_or_video, context_check=_aircraft_media,
        note="Media format and acquisition role do not identify the device model.",
    ),
    Artifact(
        "FIM09", paths=(_ANDROID_THUMBNAILS,), names=("*.jpg",), kind="media", evidence={"formats": ["jpeg"]},
        check=probe_jpeg, context_check=_app_scope("android", _ANDROID_THUMBNAILS),
    ),
    Artifact(
        "FIM10", paths=(_IOS_MEDIA,), names=("media-v1.0.0-db.realm",), kind="realm",
        check=probe_realm, signature=has_realm_signature,
        context_check=_app_scope("ios", _IOS_MEDIA, structure_requires_package=True),
        note="Preserve the Realm file reference and format evidence. The specification selects no object fields.",
        version="2",
    ),
    Artifact(
        "FIM11", paths=_ADDITIONAL_PATHS, names=("*.fc", "*.relay", "*.ar1002"), kind="binary",
        check=probe_additional_log, signature=lambda prefix: prefix.startswith(b"\xfd"),
        requirements=_PROCESSING, context_check=_app_scope("ios", *_ADDITIONAL_PATHS),
        note="Relay and AR1002 have known body lengths. FC length, full FIMILink CRC and relay's final field are unspecified.",
    ),
    *_protected_mobile_artifacts(),
)
