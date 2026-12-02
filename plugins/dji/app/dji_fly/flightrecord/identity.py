"""Identify the aircraft in one prepared DJI Fly FlightRecord."""

from __future__ import annotations

from dataclasses import dataclass

from plugins.dji import DecryptedV1FlightRecordParser, FlightRecordTarget, ParseError


NEO_PRODUCT_TYPE = 182
PRODUCT_NAMES = {
    67: "DJI Mavic Air 2",
    158: "DJI NEO 2",
    NEO_PRODUCT_TYPE: "DJI NEO",
}
PRODUCT_TYPES_BY_NORMALIZED_NAME = {
    "dji mavic air 2": 67,
    "dji neo 2": 158,
    "dji neo": NEO_PRODUCT_TYPE,
}


@dataclass(frozen=True, slots=True)
class DjiProductIdentity:
    product_type: int
    model: str
    normalized_aircraft_names: tuple[str, ...]
    binary_sha256: str
    index_sha256: str


def detect_dji_product(target: FlightRecordTarget) -> DjiProductIdentity:
    """Classify a prepared FlightRecord using validated Recover identity fields.

    The Recover layout is currently validated for the NEO v14 profile. Other
    products must validate this layout before using it for automatic routing.
    Type 1 OSD layouts overlap and are not model discriminators.
    """
    from .layouts.v14 import build_decoder_registry

    parser = DecryptedV1FlightRecordParser(
        model="DJI (unclassified)", decoder_registry=build_decoder_registry()
    )
    product_types: set[int] = set()
    aircraft_names: set[str] = set()
    trusted_model_names: set[str] = set()
    binary_sha256: str | None = None
    index_sha256: str | None = None
    for evidence in target.identity_evidence:
        if (
            evidence.key == "dji.product_type"
            and isinstance(evidence.value, int)
            and not isinstance(evidence.value, bool)
        ):
            product_types.add(evidence.value)
        elif evidence.key in {"dji.aircraft_name", "dji.model_name"} and isinstance(
            evidence.value, str
        ):
            normalized = _normalize_product_name(evidence.value)
            if normalized:
                if evidence.key == "dji.model_name":
                    trusted_model_names.add(normalized)
                else:
                    aircraft_names.add(normalized)
    for record in parser.iter_records(target):
        binary_sha256 = binary_sha256 or record.record_ref.binary_sha256
        index_sha256 = index_sha256 or record.record_ref.index_sha256
        if record.record_ref.record_structure != "recover":
            continue
        for field in record.fields_named("recover.product_type"):
            if field.field_status == "ok" and isinstance(field.value, int):
                product_types.add(field.value)
        for field in record.fields_named("recover.aircraft_name"):
            if field.field_status == "ok" and isinstance(field.value, str):
                normalized = _normalize_product_name(field.value)
                if normalized:
                    aircraft_names.add(normalized)

    if not product_types:
        raise ParseError(
            "PROFILE_IDENTITY_MISSING",
            "no verified Recover product_type was found",
            path=target.index.path,
        )
    if binary_sha256 is None or index_sha256 is None:
        raise ParseError(
            "PROFILE_IDENTITY_MISSING",
            "identity was supplied but the prepared file contains no records",
            path=target.index.path,
        )
    if len(product_types) != 1:
        raise ParseError(
            "PROFILE_IDENTITY_CONFLICT",
            f"conflicting Recover product_type values: {sorted(product_types)}",
            path=target.index.path,
        )
    product_type = next(iter(product_types))
    conflicting_names = tuple(
        sorted(
            name
            for name in aircraft_names | trusted_model_names
            if name in PRODUCT_TYPES_BY_NORMALIZED_NAME
            and PRODUCT_TYPES_BY_NORMALIZED_NAME[name] != product_type
        )
    )
    unknown_trusted_names = tuple(
        sorted(
            name
            for name in trusted_model_names
            if name not in PRODUCT_TYPES_BY_NORMALIZED_NAME
        )
    )
    if conflicting_names or unknown_trusted_names:
        raise ParseError(
            "PROFILE_IDENTITY_CONFLICT",
            "model-name evidence conflicts with the detected product_type",
            path=target.index.path,
        )
    return DjiProductIdentity(
        product_type=product_type,
        model=PRODUCT_NAMES.get(product_type, f"DJI product {product_type}"),
        normalized_aircraft_names=tuple(
            sorted(aircraft_names | trusted_model_names)
        ),
        binary_sha256=binary_sha256,
        index_sha256=index_sha256,
    )


def _normalize_product_name(value: str) -> str:
    return " ".join(value.split()).casefold()
