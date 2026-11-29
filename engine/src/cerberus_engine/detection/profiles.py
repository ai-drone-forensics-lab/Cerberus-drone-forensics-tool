"""Select a parser profile for an identified artifact."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace

from .models import DetectionRule, ParserProfile


type ProfileVersion = tuple[str, str]

DEFAULT_PARSER_PROFILES: tuple[ParserProfile, ...] = ()


def detection_profiles(
    rules: Sequence[DetectionRule],
    supplied: Sequence[ParserProfile] | None,
) -> tuple[ParserProfile, ...]:
    """Use explicit caller profiles or combine catalog profiles with registry fallbacks."""
    if supplied is not None and not getattr(supplied, "from_plugin_registry", False):
        return tuple(supplied)
    extraction_roles = getattr(supplied, "extraction_roles", {})
    catalog = tuple(
        replace(profile, require_available=True, extraction_roles=extraction_roles.get((profile.key, profile.version)))
        for rule in rules for profile in rule.profiles
    )
    catalog_keys = {(profile.artifact_key, profile.key, profile.version) for profile in catalog}
    return (
        *catalog,
        *(replace(profile, extraction_roles=extraction_roles.get((profile.key, profile.version)))
          for profile in (supplied or ()) if (profile.artifact_key, profile.key, profile.version) not in catalog_keys),
    )


def select_profile(
    artifact_key: str,
    format_version: str | None,
    aircraft_model: str,
    profiles: Sequence[ParserProfile],
    available: Collection[ProfileVersion],
    *, model_observation: dict | None = None,
    data_format: str | None = None,
    format_variant: str | None = None,
    require_observed_model: bool | None = None,
    normalize_observed_model: Callable[[str], str] | None = None,
    catalog_profiles: Sequence[ParserProfile] = (),
) -> tuple[ParserProfile | None, str | None, list[ProfileVersion]]:
    """Rank matches by availability, catalog binding, model, format, and variant."""
    if require_observed_model is None:
        from .catalog import catalog_rules

        rule = next((rule for rule in catalog_rules() if rule.key == artifact_key), None)
        if rule is not None:
            require_observed_model = rule.require_observed_model
            normalize_observed_model = normalize_observed_model or rule.normalize_observed_model
    normalize_model = normalize_observed_model or str.casefold
    observed = model_observation.get("model") if model_observation and model_observation.get("status") == "identified" else None
    observed_name = normalize_model(observed) if observed else None
    profiles_for_format = [
        profile for profile in profiles
        if profile.artifact_key == artifact_key and profile.format_version == format_version
        and (profile.data_format is None or profile.data_format == data_format)
        and (profile.format_variant is None or profile.format_variant == format_variant)
    ]
    model_restricted = []
    matching = []
    for profile in profiles_for_format:
        if require_observed_model and profile.aircraft_model is not None:
            required_model = normalize_model(profile.aircraft_model)
            model_restricted.append((profile, required_model))
            if required_model != observed_name:
                continue
        matching.append(profile)
    matching = [
        profile for profile in matching if profile.aircraft_model is None or (
            normalize_model(profile.aircraft_model) == observed_name if observed_name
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
    catalog_matches = [profile for profile in eligible if profile in catalog_profiles]
    eligible = catalog_matches or eligible
    model_specific = [profile for profile in eligible if profile.aircraft_model is not None]
    preferred = model_specific or eligible
    format_specific = [profile for profile in preferred if profile.data_format is not None]
    preferred = format_specific or preferred
    variant_specific = [profile for profile in preferred if profile.format_variant is not None]
    preferred = variant_specific or preferred
    candidates = [(profile.key, profile.version) for profile in preferred]
    if not installed and all(profile.require_available for profile in preferred):
        return None, "PROFILE_UNAVAILABLE", candidates
    if len(preferred) != 1:
        return None, "PROFILE_AMBIGUOUS", candidates
    return preferred[0], None if installed else "PROFILE_UNAVAILABLE", candidates
