"""Select a parser profile for an identified artifact."""

from collections.abc import Collection, Sequence

from .models import ParserProfile


type ProfileVersion = tuple[str, str]

_OBSERVED_MODEL_REQUIRED = {
    "fly.android.external.air2.v1": "mavic air 2",
    "fly.ios.external.air2.v1": "mavic air 2",
}
_OBSERVED_MODEL_ARTIFACTS = frozenset({"FLY02", "FLY03"})


DEFAULT_PARSER_PROFILES = (
    ParserProfile(
        key="hover_x1_pro.gps_log_ubx",
        version="1",
        artifact_key="ubx.nav_pvt",
        format_version="NAV-PVT-92",
        aircraft_model="Hover X1 Pro",
        manufacturer="Hover",
    ),
    ParserProfile("fly.android.external.air2.v1", "1", "FLY02", None, "Mavic Air 2", "DJI"),
    ParserProfile("fly.ios.external.air2.v1", "1", "FLY03", None, "Mavic Air 2", "DJI"),
)


def _model_name(model: str) -> str:
    return model.casefold().removeprefix("dji ")


def select_profile(
    artifact_key: str,
    format_version: str | None,
    aircraft_model: str,
    profiles: Sequence[ParserProfile],
    available: Collection[ProfileVersion],
    *, model_observation: dict | None = None,
    data_format: str | None = None,
    format_variant: str | None = None,
) -> tuple[ParserProfile | None, str | None, list[ProfileVersion]]:
    """Rank matches by availability, model, format, then variant."""
    observed = model_observation.get("model") if model_observation and model_observation.get("status") == "identified" else None
    observed_name = _model_name(observed) if observed else None
    profiles_for_format = [
        profile for profile in profiles
        if profile.artifact_key == artifact_key and profile.format_version == format_version
        and (profile.data_format is None or profile.data_format == data_format)
        and (profile.format_variant is None or profile.format_variant == format_variant)
    ]
    model_restricted = []
    matching = []
    for profile in profiles_for_format:
        required_model = _OBSERVED_MODEL_REQUIRED.get(profile.key)
        if required_model is None and artifact_key in _OBSERVED_MODEL_ARTIFACTS and profile.aircraft_model is not None:
            required_model = _model_name(profile.aircraft_model)
        if required_model is not None:
            model_restricted.append((profile, required_model))
            if required_model != observed_name:
                continue
        matching.append(profile)
    matching = [
        profile for profile in matching if profile.aircraft_model is None or (
            _model_name(profile.aircraft_model) == observed_name if observed_name
            else profile.aircraft_model.casefold() == aircraft_model.casefold()
        )
    ]
    if not matching:
        if model_restricted and all(required != observed_name for _, required in model_restricted):
            issue = "MODEL_UNCONFIRMED" if observed_name is None else "MODEL_INCOMPATIBLE"
            return None, issue, [(profile.key, profile.version) for profile, _ in model_restricted]
        return None, "NO_COMPATIBLE_PROFILE", []

    installed = [profile for profile in matching if (profile.key, profile.version) in available]
    eligible = installed or matching
    model_specific = [profile for profile in eligible if profile.aircraft_model is not None]
    preferred = model_specific or eligible
    format_specific = [profile for profile in preferred if profile.data_format is not None]
    preferred = format_specific or preferred
    variant_specific = [profile for profile in preferred if profile.format_variant is not None]
    preferred = variant_specific or preferred
    candidates = [(profile.key, profile.version) for profile in preferred]
    if len(preferred) != 1:
        return None, "PROFILE_AMBIGUOUS", candidates
    return preferred[0], None if installed else "PROFILE_UNAVAILABLE", candidates
