"""Bind automatic clock matching to registered app roots and container chains."""

from hashlib import sha256
import json
from pathlib import PurePosixPath

from cerberus_engine.persistence.detection_store import registered_provenance

AUTO_SCOPE_PREFIX = 'fimi.registered-mobile.v1:'
_ROOTS = {'android': 'com.fimi.app.x8h', 'ios': 'AppDomain-com.fimi.x8h'}
_CLOCK_PROFILES = {'playback', 'playback_mapped', 'playback_encrypted',
                   'additional_log', 'additional_log_encrypted', 'setting',
                   'setting_json', 'setting_encrypted'}


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _app_root(path, platform):
    parts = PurePosixPath(path.replace('\\', '/')).parts
    marker = _ROOTS[platform]
    if parts.count(marker) != 1 or '..' in parts:
        return None
    return PurePosixPath(*parts[:parts.index(marker) + 1]).as_posix()


def _container_links_match(chain):
    for index, entry in enumerate(chain):
        metadata = entry.get('metadata', {})
        if not isinstance(metadata, dict):
            return False
        declared = metadata.get('container_sha256')
        if declared is None:
            continue
        parent = next((item for item in chain[index + 1:] if item['sha256'] is not None), None)
        if parent is None or parent['sha256'] != declared:
            return False
    return True


def automatic_app_scopes(prepared_inputs, metadata, excluded=(), diagnostics=None):
    """Create matching boundaries; UTC still requires a unique verified log pair."""
    scopes, contexts = {}, {}

    def decline(input_id, platform, reason, file_id=None):
        if diagnostics is not None:
            diagnostic = {'code': 'FIMI_APP_SCOPE_UNVERIFIED', 'platform': platform,
                          'input_source_id': str(input_id), 'reason': reason,
                          'detail': 'Automatic app clock matching could not verify the registered provenance.'}
            if file_id is not None:
                diagnostic['source_file_ref'] = str(file_id)
            diagnostics.append(diagnostic)

    for prepared in prepared_inputs:
        input_id = prepared.input_source_id
        source = metadata.get(input_id, {})
        platform = source.get('input_role')
        if input_id in excluded or platform not in _ROOTS:
            continue
        if source.get('external_processing'):
            decline(input_id, platform, 'EXTERNAL_PROCESSING')
            continue
        targets = [target for target in prepared.targets
                   if target.profile_key.rsplit('.', 1)[-1] in _CLOCK_PROFILES]
        if not targets or any(target.source_platform != platform for target in targets):
            decline(input_id, platform, 'CLOCK_PROFILE_UNCONFIRMED')
            continue
        members = {member.file_entry_id: member for target in targets for member in target.files}
        if any(not member.content_hash_snapshot or member.access_state != 'READY' for member in members.values()):
            decline(input_id, platform, 'REGISTERED_MEMBER_UNAVAILABLE')
            continue
        proof = registered_provenance(prepared.database_path, prepared.case_id, input_id,
                                      {key: member.content_hash_snapshot for key, member in members.items()})
        if proof['inventory_status'] != 'SUCCEEDED' or proof['external_processing']:
            decline(input_id, platform, 'REGISTRATION_INCOMPLETE')
            continue
        pending = {}
        for file_id, member in members.items():
            root = _app_root(member.original_path, platform)
            chain = proof['files'][str(file_id)]
            if root is None:
                decline(input_id, platform, 'APP_ROOT_UNCONFIRMED', file_id)
                break
            if not chain or chain[0]['path'] != member.original_path:
                decline(input_id, platform, 'REGISTERED_PATH_MISMATCH', file_id)
                break
            if not _container_links_match(chain):
                decline(input_id, platform, 'CONTAINER_PROVENANCE_MISMATCH', file_id)
                break
            containers = [{'file_id': entry['file_id'], 'sha256': entry['sha256']}
                          for entry in chain[1:] if entry['sha256'] is not None]
            # Different roots and nested acquisitions never share an anchor group.
            pending[input_id, file_id] = {
                'rule': 'fimi.registered_mobile_root.v1',
                'source_input_ref': str(input_id), 'inventory_event_id': proof['inventory_event_id'],
                'source_sha256': proof['source_sha256'], 'package_root': root,
                'containers': containers,
            }
        else:
            seed = {'input': str(input_id), 'inventory': proof['inventory_event_id'],
                    'source_sha256': proof['source_sha256'],
                    'files': sorted((str(key), member.content_hash_snapshot) for key, member in members.items()),
                    'groups': sorted((str(key[1]), _digest(value)) for key, value in pending.items())}
            scopes[input_id] = AUTO_SCOPE_PREFIX + _digest(seed)
            contexts.update(pending)
    return scopes, contexts
