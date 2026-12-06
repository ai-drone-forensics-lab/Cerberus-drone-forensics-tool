"""Read the observed self-contained SecurePreferences representation.

The embedded AES/HMAC keys establish file-local integrity, not account ownership
or authenticity against somebody who can rewrite the preferences and the keys.
Only known account fields are returned; credentials and key bytes are never output.
"""

import base64
import hashlib
import hmac
import json


ACCOUNT_KEYS = ('sp_key_user_detail', 'sp_key_user_info_email_or_iphone')
FORMAT = 'secure-preferences-aes128-hmac256-v1'


def _parts(value, lengths):
    parts = value.split(':')
    if len(parts) != len(lengths):
        raise ValueError('Unsupported SecurePreferences envelope.')
    decoded = tuple(base64.b64decode(p, validate=True) for p in parts)
    if any(len(p) != size for p, size in zip(decoded, lengths) if size is not None):
        raise ValueError('Invalid SecurePreferences component size.')
    return decoded


def inspect_accounts(root):
    """Validate the complete preference map, returning only allowlisted values."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.padding import PKCS7

    if root.tag != 'map':
        raise ValueError('Expected a preference map.')
    entries = list(root)
    if not entries or any(e.tag != 'string' or not e.get('name') or e.text is None or len(e) for e in entries):
        raise ValueError('Unsupported preference entries.')
    names = [e.get('name') for e in entries]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate preference names.')
    candidates = [(i, e) for i, e in enumerate(entries) if len(e.text.split(':')) == 2]
    if len(candidates) != 1:
        raise ValueError('A unique embedded key entry is required.')
    key_index, key_entry = candidates[0]
    aes_key, mac_key = _parts(key_entry.text, (16, 32))
    known = {base64.b64encode(hashlib.sha256(k.encode()).digest()).decode(): k for k in ACCOUNT_KEYS}
    selected = []
    verified = 0
    for index, entry in enumerate(entries):
        if index == key_index:
            continue
        iv, tag, ciphertext = _parts(entry.text, (16, 32, None))
        if not ciphertext or len(ciphertext) % 16:
            raise ValueError('Invalid account ciphertext length.')
        if not hmac.compare_digest(tag, hmac.new(mac_key, iv + ciphertext, hashlib.sha256).digest()):
            raise ValueError('SecurePreferences HMAC verification failed.')
        verified += 1
        logical = known.get(entry.get('name'))
        if logical is None:
            continue
        decryptor = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = PKCS7(128).unpadder()
        plaintext = (unpadder.update(padded) + unpadder.finalize()).decode('utf-8')
        fields = {}
        if logical == 'sp_key_user_detail':
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError('Duplicate account JSON key.')
                    result[key] = value
                return result
            detail = json.loads(plaintext, object_pairs_hook=unique)
            if not isinstance(detail, dict):
                raise ValueError('Expected account detail object.')
            for key in ('email', 'fimiId'):
                value = detail.get(key)
                if type(value) in (str, int) and str(value).strip():
                    fields['sp_key_user_detail.' + key] = str(value)
        elif plaintext.strip():
            fields[logical] = plaintext
        selected.append({'entry_index': index, 'entry_name': entry.get('name'),
                         'logical_key': logical, 'fields': fields})
    if not any(e['fields'] for e in selected):
        raise ValueError('No supported account field was verified.')
    return {'entries': selected, 'verified_entries': verified, 'key_entry_index': key_index,
            'format': FORMAT, 'integrity_scope': 'embedded_key_file_local'}
