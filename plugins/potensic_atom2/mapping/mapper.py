# Stage 2: maps one ParsedRecord to common-field observations. Raw values and types are kept as parsed; unit and
# time conversion belongs to normalization.
from .rules import BY_KIND

# Reason codes of mapping issues. The spec lists no codes for them yet, so these are plugin-defined;
# INTERNAL_UNEXPECTED is the spec 10.2 code.
ON_HOLD = 'MAPPING_ON_HOLD'
CONDITION_NOT_MET = 'MAPPING_CONDITION_NOT_MET'
SOURCE_MISSING = 'MAPPING_SOURCE_MISSING'
SOURCE_NULL = 'MAPPING_SOURCE_NULL'
UPSTREAM = 'MAPPING_UPSTREAM_ERROR'
NO_RULE = 'MAPPING_NO_RULE'
UNEXPECTED = 'INTERNAL_UNEXPECTED'

PROFILE_PREFIX = 'potensic.atom2.'
MESSAGE_KINDS = ('app_log_message', 'log_header_label', 'camera_log_message')


def record_kind(ref):
    """Kind the mapping rows are written for: the message kind for app log records, else the record kind."""
    if ref['record_kind'] in MESSAGE_KINDS:
        return ref['structure'].get('message_kind') or ref['record_kind']
    return ref['record_kind']


class _Mapping:
    def __init__(self, parsed):
        self.ref, self.snap = parsed['record_ref'], parsed['parsed_snapshot']
        self.rid = self.ref['record_id']
        self.kind = record_kind(self.ref)
        self.values = self.snap['fields'] + self.snap['captures']
        self.observations, self.issues = [], []
        self.problem = False

    def issue(self, code, severity, message, rule=None, path=None, field=None, causes=()):
        d = {'issue_id': f'{self.rid}.m{len(self.issues)}', 'stage': 'mapping', 'code': code, 'severity': severity,
             'message': message, 'record_id': self.rid,
             'field_path': field['field_path'] if field is not None else path,
             'locator': field.get('locator') if field is not None else None,
             'rule_id': rule.rule_id if rule is not None else None, 'cause_issue_ids': list(causes)}
        if field is not None:
            for k in ('parent_ref', 'array_index'):
                if k in field:
                    d[k] = field[k]
        self.issues.append(d)

    def groups(self, rule, found):
        """Field sets that each give one observation: one per array element, per occurrence, or one per record."""
        if any('[]' in p for p in rule.fields):
            by = {}
            for f in found:
                by.setdefault((str(f.get('parent_ref')), f.get('array_index')), []).append(f)
            return [by[k] for k in sorted(by, key=lambda k: (k[0], -1 if k[1] is None else k[1]))]
        if len(rule.fields) == 1:
            return [[f] for f in found]      # a repeated field keeps every occurrence
        return [found]

    def apply(self, rule):
        found = [f for f in self.values if f['field_path'] in rule.fields]
        if not found:
            if self.snap['parse_status'] == 'partial':
                self.problem = True
                self.issue(UPSTREAM, 'warning', 'source fields were not read because of a parsing problem', rule,
                           path=rule.fields[0], causes=[e['issue_id'] for e in self.snap['errors']])
                return True
            return False
        if rule.when is not None:
            path, want = rule.when
            if not any(f['field_path'] == path and f.get('presence') == 'present' and f.get('value') == want
                       for f in self.values):
                self.issue(CONDITION_NOT_MET, 'info', f'row applies only when {path} is {want}', rule, field=found[0])
                return True
        if rule.hold is not None:
            self.issue(ON_HOLD, 'info', f'보류: {rule.hold}', rule, field=found[0])
            return True
        for group in self.groups(rule, found):
            by, usable = {}, True
            for f in group:
                if f['field_path'] in by:
                    usable = False
                    self.problem = True
                    self.issue(CONDITION_NOT_MET, 'warning', 'field occurs more than once in one component group',
                               rule, field=f)
                by[f['field_path']] = f
            members, names = [], []
            for path, name in zip(rule.fields, rule.keys or rule.fields):
                f = by.get(path)
                if path in rule.optional and (f is None or (f['field_status'] == 'ok'
                                                            and f.get('presence') == 'missing')):
                    continue                # written only at times: the value leaves it out
                if f is None or (f['field_status'] == 'ok' and f.get('presence') == 'missing'):
                    usable = False
                    self.issue(SOURCE_MISSING, 'info', 'source field is not present in this record', rule,
                               path=path, field=f)
                elif f['field_status'] == 'error':
                    usable = False
                    self.problem = True
                    self.issue(UPSTREAM, 'warning', 'source field could not be read', rule, field=f,
                               causes=f.get('error_refs', ()))
                elif f.get('presence') == 'explicit_null':
                    usable = False
                    self.issue(SOURCE_NULL, 'info', 'source value is an explicit null; the row keeps no null '
                                                    'observation', rule, field=f)
                else:
                    members.append(f)
                    names.append(name)
            if not usable:
                if members and len(rule.fields) > 1:
                    self.problem = True      # a component value without its siblings is not kept
                continue
            if len(rule.fields) == 1:
                f = members[0]
                raw_type, encoding, raw = f['value_type'], f['value_encoding'], f['value']
            else:
                raw_type, encoding = 'object', 'component_object'
                raw = {k: m['value'] for k, m in zip(names, members)}
            self.observations.append({
                'observation_id': f'{self.rid}.o{len(self.observations)}', 'common_field': rule.common_field,
                'role': f'{self.kind}.{rule.common_field}', 'mapping_rule_id': rule.rule_id,
                'mapping_condition_id': rule.condition_id, 'mapping_status': 'mapped', 'presence': 'present',
                'raw_type': raw_type, 'raw_value_encoding': encoding, 'raw_value': raw, 'source_fields': members,
                'source_semantics': {}, 'context_refs': []})
        return True


def map_record(parsed):
    """Returns (observations, issues, mapping_status) for ParsedRecord.to_dict()."""
    m = _Mapping(parsed)
    if m.snap['parse_status'] in ('error', 'unsupported'):
        m.issue(UPSTREAM, 'warning', f'record was not parsed ({m.snap["parse_status"]}); nothing to map',
                causes=[e['issue_id'] for e in m.snap['errors']])
        return [], m.issues, 'upstream_error'
    profile = parsed['profile_id'].split(PROFILE_PREFIX, 1)[-1]
    applied = [m.apply(rule) for rule in BY_KIND.get((profile, m.kind), ())]
    if not any(applied):
        m.issue(NO_RULE, 'info', 'no row of the mapping table applies to this record')
    if m.observations:
        status = 'partial' if m.problem else 'mapped'
    else:
        status = 'upstream_error' if m.problem else 'unmapped'
    return m.observations, m.issues, status
