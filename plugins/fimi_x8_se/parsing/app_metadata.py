"""Allowlisted metadata from an iTunes backup containing the FIMI app."""

import plistlib

BACKUP_FORMAT = 'itunes-fimi-backup-info-v1'
BACKUP_LAYOUT = 'iOS backup / Info.plist'
ACCOUNT_LAYOUT = 'SecurePreferences / account'
MAX_METADATA_BYTES = 1024 * 1024


class _UniqueDictionary(dict):
    def __init__(self, items=()):
        super().__init__()
        for key, value in items.items() if isinstance(items, dict) else items:
            self[key] = value

    def __setitem__(self, key, value):
        if key in self:
            raise ValueError('Duplicate backup metadata key.')
        super().__setitem__(key, value)


def backup_fields(data):
    if len(data) > MAX_METADATA_BYTES:
        raise ValueError('Backup metadata exceeds the size limit.')
    if not data.startswith(b'bplist') and b'<!ENTITY' in data.upper():
        raise ValueError('Property list entities are unsupported.')
    doc = plistlib.loads(data, dict_type=_UniqueDictionary)
    if not isinstance(doc, dict):
        raise ValueError('Expected backup metadata dictionary.')
    model, version = doc.get('Product Type'), doc.get('Product Version')
    installed, apps = doc.get('Installed Applications'), doc.get('Applications')
    if (not isinstance(model, str) or not model.strip() or not isinstance(version, str) or not version.strip()
            or not isinstance(installed, list) or 'com.fimi.x8h' not in installed
            or not isinstance(apps, dict) or not isinstance(apps.get('com.fimi.x8h'), dict)):
        raise ValueError('Backup device and FIMI installation fields are missing.')
    result = {'product_type': model, 'product_version': version, 'device_platform': 'ios',
              'app_id': 'com.fimi.x8h'}
    metadata = apps['com.fimi.x8h'].get('iTunesMetadata')
    if isinstance(metadata, bytes):
        try:
            app = plistlib.loads(metadata, dict_type=_UniqueDictionary)
        except (ValueError, plistlib.InvalidFileException):
            app = None
        if isinstance(app, dict) and app.get('softwareVersionBundleId') == 'com.fimi.x8h':
            for key in ('bundleShortVersionString', 'bundleVersion'):
                if isinstance(app.get(key), str) and app[key].strip():
                    result[key] = app[key]
    return result
