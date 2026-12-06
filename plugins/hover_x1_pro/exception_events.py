"""Preserve published exception occurrences and their source annotations."""
import re
from collections import Counter
from .parsing.common import field

PATH = re.compile(r"exceptions\.exceptions\[(\d+)\]\.error_code\Z")
TOKEN = re.compile(r"(?P<code>[0-9]+)\((?P<hex>0x[0-9a-fA-F]+) (?P<module>MODULE_ID_[A-Z0-9_]+) (?P<name>[A-Z0-9_]+)\)\Z")

def exception_fields(fields, payload, location):
    candidates = [f for f in fields if PATH.fullmatch(f.field_path)]
    counts = Counter(f.field_path for f in candidates)
    raw = payload.encode('utf8')
    result = []
    for source in candidates:
        if counts[source.field_path] != 1 or source.value_state != 'present' or type(source.value) is not int:
            continue
        index = int(PATH.fullmatch(source.field_path)[1])
        start = source.locator['byte_offset'] - location['byte_offset']
        token = raw[start:start + source.locator['byte_length']].decode('utf8')
        match = TOKEN.fullmatch(token)
        verified = bool(match and int(match['code']) == source.value == int(match['hex'], 16))
        domains = [f.value for f in fields if f.field_path == f'exceptions.exceptions[{index}].domains'
                   and f.value_state == 'present']
        value = dict(code=source.value, name=match['name'] if verified else None,
                     module=match['module'] if verified else None, domains=domains,
                     source_token=token, annotation_verified=verified)
        result.append(field(f'__parsed.exception_events[{index}]', value, source.locator,
                            origin='source_structure', context={'source_path': source.field_path}))
    return result
