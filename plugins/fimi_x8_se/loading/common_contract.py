"""Emit the common code-reference contract of engine PR #136.

Legacy plugin context is kept as an audit record. Only reviewed reference
meanings become common keys; unresolved tracking and height never do.
"""
from copy import deepcopy

_BASES = frozenset(('reference_sdk_verified','reference_app_supported','cross_source_supported'))
_WARNING_BASES = {'android_FCS_bitmask_profile_revision_1':'reference_app_supported',
                  'box_FCS_bitmask_profile_revision_1':'cross_source_supported'}


def common_code_meaning(value):
    if value.get('status') not in _BASES:
        return None
    result={name:deepcopy(value[name]) for name in ('scope','code','label','enum','evidence') if name in value}
    result.update(codebook=value['version'],basis=value['status'])
    extra={k:deepcopy(v) for k,v in value.items()
           if k not in ('version','status','scope','code','label','enum','evidence')}
    if extra:
        result.setdefault('evidence',{})['plugin_details']=extra
    return result


def common_warning_bits(value):
    # The APK definitions are reference material; BOX applicability has only
    # cross-source support. This mapping is explicit, not a status rename.
    basis=_WARNING_BASES.get(value.get('scope'))
    if basis is None or value.get('status')!='reference_app_definitions':
        return None
    evidence=deepcopy(value['evidence'])
    evidence['plugin_details']={k:deepcopy(value[k]) for k in
        ('status','displayed_warning','condition_evaluation','active_bits')}
    return {'codebook':value['version'],'scope':value['scope'],'basis':basis,
            'raw':deepcopy(value['raw_masks']),
            'active':[{'code':v['code'],'definitions':deepcopy(v['definitions'])}
                      for v in value['active_bits']], 'evidence':evidence}
