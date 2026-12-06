"""Source-scoped RPC correlation and relative log-wall-clock definitions."""
from collections import defaultdict, Counter
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import re

RULE='hover.rpc.correspondence.v1'


def clock_value(token):
    if not isinstance(token,str):
        return None
    try:
        return datetime.fromisoformat(token if len(token)>12 else '2000-01-01T'+token)
    except ValueError:
        return None


def build_rpc_config(pairs):
    """Use unique named native IDs in one file; never equate clocks across sources."""
    rows=[];by_file=defaultdict(list);groups=defaultdict(list);counts=Counter();packet_entries=[]
    for row,scope in pairs():
        fields=[f for part in ('fields','captures','auxiliary') for f in row['parsed_snapshot'][part]]
        clock=next((o for o in row['observations'] if o['common_field']=='raw_log_elapsed' and o['source_fields'][0]['field_path']=='__parsed.log.clock'),None)
        token=next((f['value'] for f in fields if f['field_path']=='__parsed.log.clock' and f.get('presence')=='present'),None)
        at=clock_value(token)
        if row['record_ref']['record_kind']=='realtime_packet':
            values={f['field_path']:f.get('value') for f in fields if f.get('presence')=='present'}
            wrapper='FlightRealtimeLog' if row['platform']=='android' else 'H130PBFlightRealtimeLog'
            epoch=values.get(wrapper+'.timestamp')
            if type(epoch) is int and epoch>0:
                packet_entries.append(dict(file_ref=scope['source_file_ref'],identity=row['record_ref']['record_id'],
                    sequence=row['record_seq'],epoch_ms=epoch,log_token=token))
        if clock and at is not None:
            by_file[(scope['source_input_ref'],scope['source_file_ref'])].append(dict(
                row_id=row['record_ref']['record_id'],seq=row['record_seq'],profile=row['profile_id'],revision=row['profile_revision'],
                scope=scope,sha=row['record_ref']['source']['source_sha256'],clock=clock,token=token,at=at))
        names=[f for f in fields if re.fullmatch(r'__parsed.rpc\[\d+\].message_name',f['field_path']) and f.get('presence')=='present']
        if len(names)!=1:
            continue
        name=names[0]['value'];flow='request' if name.endswith('_request') else 'response' if name.endswith('_response') else None
        if flow is None:
            continue
        kind=row['record_ref']['structure'].get('message_kind')
        path='id' if row['platform']=='aircraft' else kind+'.id'
        ids=[(i,f) for i,f in enumerate(row['parsed_snapshot']['fields']) if f['field_path']==path and f.get('presence')=='present' and type(f.get('value')) is int and f['value']>=0]
        obs=next((o for o in row['observations'] if o['common_field']==('request_command' if flow=='request' else 'request_result')),None)
        if at is None and row['platform']=='aircraft':
            elapsed=next((f['value'] for f in fields if f['field_path']=='__parsed.log.elapsed_token' and f.get('presence')=='present'),None)
            if elapsed is not None:
                from .log_clock import elapsed_microseconds
                at=elapsed_microseconds(elapsed)/1e6
        item=dict(row_id=row['record_ref']['record_id'],seq=row['record_seq'],profile=row['profile_id'],revision=row['profile_revision'],
            scope=scope,sha=row['record_ref']['source']['source_sha256'],name=name,flow=flow,obs=obs,clock=clock,token=token,at=at,
            id=ids[0][1]['value'] if len(ids)==1 else None,id_path='/parsed_snapshot/fields/'+str(ids[0][0]) if len(ids)==1 else None)
        rows.append(item)
        if item['id'] is not None and obs and at is not None:
            groups[(scope['source_input_ref'],scope['source_file_ref'],item['id'])].append(item)
    overrides=[]
    def reference(item,*,path=None,obs=None):
        return {**item['scope'],'path':path,'observation_id':obs['observation_id'] if obs else None}
    def definition(item,field,params,refs,first,last,segment,proof):
        return dict(profile_id=item['profile'],profile_revision=item['revision'],source_input_ref=item['scope']['source_input_ref'],
            source_file_ref=item['scope']['source_file_ref'],source_sha256=item['sha'],common_field=field,confirmed=True,
            parameters=params,evidence_refs=refs,scope=dict(segment_key=segment,record_seq_first=first,record_seq_last=last),
            source_definition=dict(kind=RULE,**proof))
    from .clock_scope import log_packet_diagnostics
    relationships=log_packet_diagnostics(packet_entries)
    for key,items in by_file.items():
        segments=[[]]
        for item in sorted(items,key=lambda i:i['seq']):
            if segments[-1] and abs((item['at']-segments[-1][-1]['at']).total_seconds())>21600:
                segments.append([])
            elif segments[-1] and (item['at']-segments[-1][-1]['at']).total_seconds() < -1:
                segments.append([])
            segments[-1].append(item)
        for n,segment in enumerate(segments):
            origin=min(segment,key=lambda i:i['at']);first=min(i['seq'] for i in segment);last=max(i['seq'] for i in segment)
            overrides.append(definition(origin,'raw_log_elapsed',dict(source_unit='calendar',origin='log',calendar_origin=origin['token']),
                [reference(origin,obs=origin['clock'])],first,last,'rpc-wall.'+str(n),
                dict(clock_kind='LOG_WALL_CLOCK',calendar_origin=origin['token'],timezone_confirmed=False,utc_claimed=False,
                     packet_relationship=relationships.get(key[1]))))
            counts['relative_clock_segments']+=1
    for key,items in groups.items():
        requests=[i for i in items if i['flow']=='request'];responses=[i for i in items if i['flow']=='response']
        if len(requests)!=1:
            counts['held_nonunique_request_ids']+=bool(requests)
            continue
        request=requests[0];stem=request['name'].removesuffix('_request');matching=[]
        for response in responses:
            if response['name'].removesuffix('_response')!=stem or type(request['at']) is not type(response['at']):
                continue
            delta=response['at']-request['at'];seconds=delta.total_seconds() if hasattr(delta,'total_seconds') else delta
            if 0<=seconds<=5:
                matching.append(response)
        if not matching:
            continue
        # Several log carriers may record the same native response. Different
        # business payloads are not collapsed or assigned one transaction here.
        payloads=set()
        from cerberus_engine.mapping.value_codec import final_value_node
        for response in matching:
            obs=response['obs']
            payloads.add(json.dumps(final_value_node(obs['raw_value_encoding'],obs['raw_value'],value_type=obs['raw_type']),sort_keys=True,separators=(',',':')))
        if len(payloads)!=1:
            counts['held_conflicting_responses']+=1
            continue
        opaque='hover-rpc:'+hashlib.sha256(json.dumps([*key,request['row_id']],separators=(',',':')).encode()).hexdigest()
        refs=[reference(request,path=request['id_path']),reference(request,obs=request['obs'])]
        refs.extend(reference(i,obs=i['obs']) for i in matching)
        for item in (request,*matching):
            scoped=definition(item,item['obs']['common_field'],dict(rpc_link_key=opaque),refs,item['seq'],item['seq'],
                'rpc-link.'+request['row_id'],dict(native_id=item['id'],request_record=request['row_id'],
                    named_pair=stem,maximum_local_delay_s=5,utc_claimed=False))
            scoped['scope'].update(definition_evidence_seq_first=min(i['seq'] for i in (request,*matching)),
                                   definition_evidence_seq_last=max(i['seq'] for i in (request,*matching)))
            overrides.append(scoped)
        counts['linked_request_groups']+=1;counts['linked_response_records']+=len(matching)
    return {'overrides':overrides},dict(counts)
