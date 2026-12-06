"""FIMI X8 SE 2022 V2 Android and iOS extraction profiles."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
import xml.etree.ElementTree as ET

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.readers.xml_reader import XmlReader
from cerberus_engine.plugin_runtime.contracts import DetectionBinding, ExtractionDefinition, PluginSpec

from plugins.fimi_x8_se.parsing.mobile_decode import decode_protected_log
from plugins.fimi_x8_se.parsing.mobile_frames import MODULE, _field, _range, _record_context, _selected_json, _source_path, decode_additional_logs, decode_playback, decode_settings
from plugins.fimi_x8_se.profile_ids import PLUGIN_ID, PROFILE_PREFIX
from plugins.fimi_x8_se.parsing.record_layouts import INSTALL_CACHE
from plugins.fimi_x8_se.parsing.reader_source import DecoderReaderSource
from plugins.fimi_x8_se.parsing.sd_media import _jpeg_geometry, _meta
from plugins.fimi_x8_se.parsing.soloader import read_install_cache
from plugins.fimi_x8_se.parsing.account_crypto import inspect_accounts, FORMAT as ACCOUNT_FORMAT
from plugins.fimi_x8_se.parsing.app_metadata import (
    backup_fields, BACKUP_FORMAT, BACKUP_LAYOUT, ACCOUNT_LAYOUT, MAX_METADATA_BYTES,
)


_MODEL = "X8 SE 2022 V2"
_ANDROID_PACKAGE = "com.fimi.app.x8h"
_CONTRACT = "cerberus-parsed-record-draft-v1"
_SUPPORTED_ACCOUNT_FIELDS = {
    "/sp_key_user_info_email_or_iphone": ("sp_key_user_info_email_or_iphone", "외부 복호화 entry / 논리 키"),
    "/sp_key_user_detail/email": ("sp_key_user_detail.email", "외부 복호화 entry / JSON 객체"),
}


def _read_xml_accounts(decoder):
    records = XmlReader().read_source(
        DecoderReaderSource(decoder), {"path": ".", "iterate": True, "ancestor_attributes": True},
    )
    occurrences = Counter()
    for record in records:
        if record.parent_locator.get("path") != "/map[1]":
            raise fail("PARSE_INVALID_XML", "The account XML does not contain a preference map.", MODULE)
        if record.context.get("xml_element_type") != "string":
            continue
        path = record.locator["path"]
        name_field = next((item for item in record.fields if item.field_path == path + "/@name"), None)
        if name_field is None or not name_field.value or any("[" in item.field_path[len(path):] for item in record.fields):
            continue
        name = name_field.value
        occurrence = occurrences[name]
        occurrences[name] += 1
        locator = {**record.locator, "entry_name": name, "entry_occurrence": occurrence}
        text = next((item.value for item in record.fields if item.field_path == path + "/text()"), "")
        fields = (_field("@name", name, "string", {**locator, "path": path + "/@name"}),
                  _field("text", text, "string", {**locator, "path": path + "/text()"},
                         context={"source_semantics": {"protection_state": "ciphertext"}}))
        yield replace(record, fields=fields, locator=locator,
                      context=_record_context(decoder.context, "SPStoreManager.xml / XML entry"))


def _account_entry_link(context, key):
    if not context.provenance.get("external_processing"):
        return None
    registered = {str(item.get("original_file_entry_id")): item for item in
                  context.provenance.get("verified_original_links", ()) if isinstance(item, Mapping)}
    identity_keys = ("original_file_entry_id", "logical_key", "entry_name", "entry_occurrence")
    candidates = []
    for item in context.provenance.get("account_entry_links", ()):
        if not isinstance(item, Mapping) or item.get("logical_key") != key:
            continue
        ref = str(item.get("original_file_entry_id"))
        name, index = item.get("entry_name"), item.get("entry_occurrence")
        confirmed = registered.get(ref)
        if not (confirmed and isinstance(confirmed.get("original_path"), str) and isinstance(name, str) and name
                and type(index) is int and index >= 0):
            continue
        for verified in confirmed.get("verified_account_entry_links", ()):
            if not isinstance(verified, Mapping) or any(verified.get(part) != item.get(part) for part in identity_keys):
                continue
            sequence = verified.get("source_sequence")
            if type(sequence) is int and sequence >= 0:
                candidates.append({"file_entry_id": ref, "path": confirmed["original_path"],
                                   "entry_name": name, "entry_occurrence": index, "source_sequence": sequence})
    return candidates[0] if len(candidates) == 1 else None


def decode_accounts(decoder):
    with decoder.open() as cursor:
        body = cursor.read_exact(cursor.size)
    context = decoder.context
    if body.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        yield from _read_xml_accounts(decoder)
        return
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise fail("PARSE_INVALID_JSON", "The processed account file is not UTF-8.", MODULE) from None
    selected, ambiguous = _selected_json(text, tuple(_SUPPORTED_ACCOUNT_FIELDS), decoder.check_cancel)
    for index, item in enumerate(selected):
        if item.field_path in ambiguous or not isinstance(item.value, str):
            continue
        name, structure = _SUPPORTED_ACCOUNT_FIELDS[item.field_path]
        original = _account_entry_link(context, name)
        if original:
            locator = {"kind": "json", "path": item.field_path, "original": original}
            field = replace(item, field_path=name, locator=locator, context={})
            yield ReadRecord((field,), locator, source_sequence=index,
                             context={**_record_context(context, structure), "original_locator": original,
                                      "original_record_index": original["source_sequence"]})


def decode_secure_accounts(decoder):
    if decoder.size > MAX_METADATA_BYTES:
        raise fail('PARSE_INVALID_XML', 'Account preferences exceed the size limit.', MODULE)
    with decoder.open() as cursor:
        data = cursor.read_exact(cursor.size)
    try:
        text = data.decode('utf-8-sig')
        if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
            raise ValueError('XML declarations requiring external entities are unsupported.')
        result = inspect_accounts(ET.fromstring(text))
    except (ValueError, UnicodeError, ET.ParseError, RecursionError):
        raise fail('FIMI_ACCOUNT_INTEGRITY_FAILED', 'Account layout or integrity verification failed.', MODULE) from None
    for entry in result['entries']:
        locator = {'kind': 'xml', 'path': f"/map[1]/string[{entry['entry_index'] + 1}]",
                   'entry_name': entry['entry_name'], 'entry_occurrence': 0,
                   'logical_key': entry['logical_key']}
        semantics = {'protection_state': 'decoded', 'integrity': 'hmac_sha256_verified',
                     'integrity_scope': result['integrity_scope'], 'key_binding': 'sha256_logical_key'}
        fimi_id = entry['fields'].get('sp_key_user_detail.fimiId')
        if fimi_id:
            semantics['account_fimi_id'] = fimi_id
        fields = tuple(_field(k, v, 'string', {**locator, 'decoded_field': k},
                              context={'source_semantics': semantics}) for k, v in entry['fields'].items())
        if fields:
            yield ReadRecord(fields, locator, source_sequence=entry['entry_index'],
                             context=_record_context(decoder.context, ACCOUNT_LAYOUT,
                                                     verified_entries=result['verified_entries'],
                                                     integrity_scope=result['integrity_scope']))


def decode_backup_info(decoder):
    with decoder.open() as cursor:
        if cursor.size > MAX_METADATA_BYTES:
            raise fail('PARSE_UNSUPPORTED_LAYOUT', 'Backup metadata exceeds the size limit.', MODULE)
        data = cursor.read_exact(cursor.size)
    try:
        values = backup_fields(data)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise fail('PARSE_UNSUPPORTED_LAYOUT', 'Unsupported FIMI backup metadata.', MODULE) from None
    paths = {'product_type': '/Product Type', 'product_version': '/Product Version',
             'device_platform': '/Product Type', 'app_id': '/Installed Applications',
             'bundleShortVersionString': '/Applications/com.fimi.x8h/iTunesMetadata/bundleShortVersionString',
             'bundleVersion': '/Applications/com.fimi.x8h/iTunesMetadata/bundleVersion'}
    def location(key):
        if key in ('bundleShortVersionString', 'bundleVersion'):
            return {'kind': 'plist', 'path': '/Applications/com.fimi.x8h/iTunesMetadata',
                    'decoded_field': '/' + key, 'container_encoding': 'embedded_plist_data'}
        return {'kind': 'plist', 'path': paths[key]}
    fields = tuple(_field(k, v, 'string', location(k), context={
        'source_semantics': {'metadata_role': 'backup_device' if k.startswith(('product_', 'device_')) else 'backup_app',
                             'os_version': values['product_version'],
                             'os_version_field': 'product_version',
                             'operation': 'backup_platform' if k == 'device_platform' else
                                          'matched_installed_application' if k == 'app_id' else 'preserve',
                             'version_kind': 'CFBundleShortVersionString' if k == 'bundleShortVersionString'
                                             else 'CFBundleVersion' if k == 'bundleVersion' else 'not_version'},
    }) for k, v in values.items())
    yield ReadRecord(fields, {'kind': 'plist', 'path': '/'}, source_sequence=0,
                     context=_record_context(decoder.context, BACKUP_LAYOUT))


def decode_preferences(record, context):
    basename = _source_path(context).name.casefold()
    if basename == "setting.plist":
        expected, data_type, structure = "/set-device-sn", "string", "UAVX8/Setting.plist / 속성"
    elif basename == "userinfo.plist":
        expected, data_type, structure = "/lastEmail", "bytes", "Login/UserInfo.plist / 속성"
    else:
        raise fail("PARSE_UNSUPPORTED_LAYOUT", "No FIMI preferences role matches this source.", MODULE)
    source = next(item for item in record.fields if item.field_path == expected)
    source = replace(source, field_path=expected[1:])
    fields = (source,)
    reason = None
    if source.value_state == "absent":
        reason = "FIMI_PLIST_MISSING_KEY"
    elif source.value_state != "present" or source.data_type != data_type:
        reason = "FIMI_PLIST_TYPE_MISMATCH"
    elif data_type == "bytes":
        try:
            decoded = source.value.decode("utf-8")
        except UnicodeDecodeError:
            reason = "FIMI_PLIST_INVALID_UTF8"
            diagnostic = Diagnostic(reason, "The stored email data is not UTF-8.", MODULE,
                                    scope="field", locator=source.locator)
            fields += (ParsedField("lastEmail_utf8", value_state="unreadable", locator=source.locator,
                                   diagnostic=diagnostic),)
        else:
            fields += (_field("lastEmail_utf8", decoded, "string", source.locator),)
    return replace(record, fields=fields, locator={"kind": "plist", "path": expected},
                   context=_record_context(context, structure, status="partial" if reason else "ok", reason=reason))


def decode_thumbnail(decoder):
    dimensions, _ = _jpeg_geometry(decoder)
    locator = {"kind": "file", "byte_offset": 0, "byte_length": decoder.size}
    path = _source_path(decoder.context)
    fields = (_meta("basename", path.name), _meta("논리 경로", decoder.context.logical_path),
              _meta("확장자", path.suffix), _meta("형식", "jpeg"))
    yield ReadRecord(fields + dimensions, locator, context=_record_context(decoder.context, "썸네일 / 파일 속성"))


def decode_install_cache(decoder):
    """Read a registered original Android APK dependency cache."""
    context = decoder.context
    if context.locator_space != "source_file":
        raise fail("PARSE_UNSUPPORTED_LAYOUT", "SoLoader installation metadata requires its original CE file.", MODULE)
    with decoder.open() as cursor:
        try:
            cache = read_install_cache(cursor, decoder.size, _ANDROID_PACKAGE)
        except ValueError as error:
            raise fail("PARSE_INVALID_HEADER", str(error), MODULE) from None
    fields = (
        _field("install_apk_path", cache.apk_path, "string", _range(8, cache.apk_path_bytes)),
        _field("install_package_name", cache.package_name, "string",
               _range(cache.package_offset, len(cache.package_name.encode("utf-16-le"))),
               context={"source_semantics": {"identity_kind": "package_from_install_apk_path"}}),
        _field("install_apk_mtime_ms", cache.apk_mtime_ms, "int64 LE", _range(cache.apk_mtime_offset, 8)),
        _field("install_version_code", cache.version_code, "int32 LE", _range(cache.apk_mtime_offset + 8, 4),
               context={"source_semantics": {"version_kind": "versionCode"}}),
    )
    yield ReadRecord(fields, _range(0, decoder.size), source_sequence=0,
                     context=_record_context(context, INSTALL_CACHE))


def _make_profile(platform, name, artifact, definition, *, format_versions=(None,), metadata=False):
    return PluginSpec(
        plugin_id=PLUGIN_ID, plugin_version="0.1.0",
        profile_key=f"{PROFILE_PREFIX}.{platform}.{name}", profile_version="1",
        parser_ruleset_version="fimi-x8-se-2022-v2-mobile-v6" if metadata else "fimi-x8-se-2022-v2-mobile-v5", output_contract_version=_CONTRACT,
        extractions=(definition,),
        detection_bindings=tuple(DetectionBinding(artifact, version, _MODEL, "FIMI") for version in format_versions),
    )


def get_mobile_plugins():
    plugins = []
    for platform, playback, setting, additional in (("android", "FIM02", "FIM04", "FIM12"),
                                                    ("ios", "FIM03", "FIM05", "FIM11")):
        for name, artifact, decoder, representation, versions in (
            ("playback", playback, decode_playback, None, (None,)),
            ("playback_mapped", playback, decode_playback, "mapped", ("inner-message", "retained-header")),
            ("setting", setting, decode_settings, "fd-json", ("fd-json",)),
            ("setting_json", setting, decode_settings, "plain-json", ("plain-json",)),
            ("additional_log", additional, decode_additional_logs, None, (None,)),
        ):
            context = {"platform": platform}
            if representation:
                context["representation"] = representation
            definition = ExtractionDefinition("primary", "decoder-v1", "raw_record",
                                              file_decoder=decoder, context=context)
            plugins.append(_make_profile(platform, name, artifact, definition, format_versions=versions,
                                         metadata=name.startswith('setting')))
    for platform, version, artifacts in (
        ("android", "fd-block-v44", ("FIM13", "FIM14", "FIM15")),
        ("ios", "fd-block-ios-1", ("FIM16", "FIM17", "FIM18")),
    ):
        for name, artifact in zip(("playback_encrypted", "setting_encrypted", "additional_log_encrypted"),
                                  artifacts, strict=True):
            definition = ExtractionDefinition("primary", "decoder-v1", "raw_record",
                                              file_decoder=decode_protected_log,
                                              context={"platform": platform})
            plugins.append(_make_profile(platform, name, artifact, definition, format_versions=(version,),
                                         metadata=name.startswith('setting')))
    for name, artifact, decoder, kind in (("account", "FIM06", decode_accounts, "raw_record"),
                                         ("thumbnail", "FIM09", decode_thumbnail, "capture")):
        definition = ExtractionDefinition("primary", "decoder-v1", kind,
                                          file_decoder=decoder, context={"platform": "android"})
        plugins.append(_make_profile("android", name, artifact, definition))
    definition = ExtractionDefinition("primary", "decoder-v1", "raw_record",
                                      file_decoder=decode_install_cache,
                                      context={"platform": "android"})
    plugins.append(_make_profile("android", "installation_cache", "FIM19", definition,
                                 format_versions=("parcel-v2",)))
    definition = ExtractionDefinition("primary", "plist-v1", "raw_record",
                                      {"fields": ("/set-device-sn", "/lastEmail"), "flatten": False},
                                      decoder_with_context=decode_preferences, context={"platform": "ios"})
    plugins.append(_make_profile("ios", "preferences", "FIM07", definition))
    for platform, name, artifact, decoder, version in (
        ('android', 'account_secure', 'FIM06', decode_secure_accounts, ACCOUNT_FORMAT),
        ('ios', 'backup_info', 'FIM20', decode_backup_info, BACKUP_FORMAT),
    ):
        definition = ExtractionDefinition('primary', 'decoder-v1', 'raw_record',
                                          file_decoder=decoder, context={'platform': platform})
        plugins.append(_make_profile(platform, name, artifact, definition, format_versions=(version,), metadata=True))
    return tuple(plugins)
