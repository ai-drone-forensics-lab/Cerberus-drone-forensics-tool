"""RPC grouping, correlation isolation and unzoned relative clocks."""
import json
import unittest
from uuid import uuid4

import test_hover_normalization_rules as helpers
from test_hover_normalization_rules import source_scope
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.normalization.validation import validate_normalized_record
from cerberus_engine.normalization.conversions import calendar_elapsed_seconds,ConversionError
from plugins.hover_x1_pro.normalization import rules_for,NORMALIZATION_VERSION
from plugins.hover_x1_pro.rpc_basis import build_rpc_config


class RpcRepairTests(unittest.TestCase):
    parse_logs=helpers.HoverNormalizationRuleTests.parse_logs

    def rows(self,body):
        return self.parse_logs('android',[f'2026-10-30 12:00:0{i}.000 child DEBUG CUSTOM # cn.zerozero.proto.h130.{name}@a {payload}\n'
            for i,(name,payload) in enumerate(body)])

    def normalize(self,rows):
        config,counts=build_rpc_config(lambda:((r,source_scope(r)) for r in rows))
        normalizer=Normalizer(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION,config=config)
        for row in rows:normalizer.register_evidence(row,source_scope(row))
        normalizer.seal_evidence();results=[]
        for row in rows:
            result=normalizer.normalize(row,source_ref=source_scope(row));validate_normalized_record(result,row);results.append(result)
        return results,counts

    def test_one_request_keeps_named_parameters_and_linked_reply_without_inventing_utc(self):
        rows=self.rows([('RpcRequest','id:7 set_time_utc_request{time_utc:1 time_zone:9 time_zone_str:"Asia/Seoul"}'),
                        ('RpcResponse','id:7 set_time_utc_response{}')])
        results,counts=self.normalize(rows)
        controls=[[r for r in result['normalization']['records'] if r['table']=='control'] for result in results]
        self.assertEqual([len(r) for r in controls],[1,1])
        self.assertEqual(controls[0][0]['values']['request_parameters_json'],{'time_utc':1,'time_zone':9,'time_zone_str':'Asia/Seoul'})
        self.assertTrue(controls[0][0]['values']['link_key'])
        self.assertEqual(controls[0][0]['values']['link_key'],controls[1][0]['values']['link_key'])
        self.assertEqual(counts['linked_request_groups'],1)
        elapsed=[]
        for result in results:
            for r in result['normalization']['records']:
                if r['table']=='time_position':
                    self.assertIsNone(r['values'].get('sample_time_utc_s'))
                    if r['values'].get('log_elapsed_s') is not None:elapsed.append(r['values']['log_elapsed_s'])
        self.assertEqual(elapsed,[0.0,1.0])

    def test_reused_ids_do_not_receive_a_correlation_key(self):
        results,counts=self.normalize(self.rows([('RpcRequest','id:7 takeoff_request{}'),('RpcResponse','id:7 takeoff_response{}'),('RpcRequest','id:7 takeoff_request{}')]))
        self.assertEqual(counts['held_nonunique_request_ids'],1)
        self.assertTrue(all(r['values']['link_key'] is None for result in results for r in result['normalization']['records'] if r['table']=='control'))

    def test_state_and_rpc_share_a_log_clock_without_claiming_utc(self):
        rows=self.rows([('CaptainInfo','flying_manual{}'),('RpcRequest','id:7 takeoff_request{}'),
            ('RpcResponse','id:7 takeoff_response{}')])
        results,counts=self.normalize(rows)
        clocks=[];elapsed=[]
        for result in results:
            for record in result['normalization']['records']:
                if record['table']=='time_position':
                    self.assertIsNone(record['values'].get('sample_time_utc_s'))
                    if record['values'].get('log_elapsed_s') is not None:
                        elapsed.append(record['values']['log_elapsed_s']);clocks.append(record['links']['time_basis_ref'])
        self.assertEqual(elapsed,[0.0,1.0,2.0])
        self.assertEqual(len(set(clocks)),1)
        self.assertEqual(counts['linked_request_groups'],1)
        self.assertTrue(any('flight_state' in r['values'] for r in results[0]['normalization']['records']))

    def test_ios_state_only_clock_does_not_need_an_invented_date(self):
        rows=self.parse_logs('ios',(
            '12:00:00.125 INFO ble <H130PBCaptainInfo 0xa>: {flying_manual{}}\n',
            '12:00:02.125 INFO ble <H130PBCaptainInfo 0xb>: {idle{}}\n'))
        results,counts=self.normalize(rows)
        elapsed=[]
        for result in results:
            for record in result['normalization']['records']:
                if record['table']=='time_position':
                    self.assertIsNone(record['values'].get('sample_time_utc_s'))
                    if record['values'].get('log_elapsed_s') is not None:elapsed.append(record['values']['log_elapsed_s'])
        self.assertEqual(elapsed,[0.0,2.0])
        self.assertEqual(counts['relative_clock_segments'],1)
        self.assertNotIn('linked_request_groups',counts)

    def test_matching_native_id_in_another_file_is_not_a_link(self):
        rows=self.rows([('RpcRequest','id:7 takeoff_request{}')])+self.rows([('RpcResponse','id:7 takeoff_response{}')])
        results,counts=self.normalize(rows)
        self.assertNotIn('linked_request_groups',counts)

    def test_empty_manual_state_is_still_a_real_response(self):
        results,_=self.normalize(self.rows([('RpcResponse','id:7 get_flight_status_response{flying_manual{}}')]))
        control,=[r for r in results[0]['normalization']['records'] if r['table']=='control']
        payload=json.loads(control['values']['request_result'])['payload']
        self.assertEqual(payload['members'][0]['name'],'flying_manual')

    def test_calendar_wall_delta_rejects_reverse_and_missing_origin(self):
        self.assertEqual(calendar_elapsed_seconds('2026-10-30 12:00:01.125','2026-10-30 12:00:00.000'),1.125)
        for origin in (None,'13:00:00.000'):
            with self.assertRaises(ConversionError):calendar_elapsed_seconds('12:00:00.000',origin)

    def test_fc_state_is_not_motor_state_and_does_not_infer_ground_from_arming(self):
        for state in ('FLIGHT_CONTROL_STATE_FLYING','FLIGHT_CONTROL_STATE_TAKEING_OFF','FLIGHT_CONTROL_STATE_ARM',5):
            row=helpers.mapped('aircraft','app_log','aircraft_message',(helpers.raw('state',state),),
                structure={'message_kind':'fc_state_changed'})
            result=Normalizer(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION).normalize(row,source_ref=source_scope(row))
            validate_normalized_record(result,row)
            behavior,=[r for r in result['normalization']['records'] if r['table']=='behavior']
            self.assertEqual(behavior['values']['flight_state'],str(state))
            self.assertNotIn('motor_state',behavior['values'])
            if state=='FLIGHT_CONTROL_STATE_FLYING':self.assertEqual(behavior['values']['on_ground'],0)
            else:self.assertNotIn('on_ground',behavior['values'])

    def test_sidecar_end_requires_an_explicit_start_clock(self):
        for stamp,valid in [('2026-10-30 12:00:00+09:00',True),(' 2026-10-30 12:00:00+09:00 ',True),('2026-10-30 12:00:00',False)]:
            row=helpers.mapped('aircraft','video_sidecar','sidecar_property',(
                helpers.raw('StartSystime',stamp),helpers.raw('__parsed.Duration.value',1234,kind='int'),
                helpers.raw('__parsed.Duration.unit','ms')))
            result=Normalizer(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION).normalize(row,source_ref=source_scope(row))
            media,=[r for r in result['normalization']['records'] if r['table']=='media']
            if valid:
                self.assertAlmostEqual(media['values']['media_end_utc_s']-media['values']['media_start_utc_s'],1.234,places=5)
            else:
                self.assertIsNone(media['values']['media_start_utc_s'])
                self.assertIsNone(media['values']['media_end_utc_s'])

class AircraftIdentityProjectionTests(unittest.TestCase):
    def row(self):
        return helpers.mapped('aircraft','serial','key_value',(helpers.raw('hover','TEST-SERIAL'),))

    def test_normalized_and_direct_paths_preserve_verified_execution_identity(self):
        from cerberus_engine.normalization.routing import CommonRecordRouter
        row=self.row()
        for processor in (Normalizer,CommonRecordRouter):
            instance=processor(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION)
            if processor is Normalizer:
                result=instance.normalize(row,source_ref=source_scope(row))
                records=result['normalization']['records']
            else:
                routed=instance.route(row,source_ref=source_scope(row));records=routed.common_records
            aircraft,=[r for r in records if r['table']=='aircraft']
            self.assertEqual(aircraft['values']['model'],row['model'])
            self.assertEqual(aircraft['values']['manufacturer'],row['manufacturer'])
            self.assertEqual(aircraft['values']['serial_number'],'TEST-SERIAL')
            self.assertEqual(aircraft['quality']['model']['context']['identity_source'],'verified_parser_execution')

    def test_identity_tampering_is_rejected(self):
        row=self.row()
        result=Normalizer(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION).normalize(row,source_ref=source_scope(row))
        aircraft,=[r for r in result['normalization']['records'] if r['table']=='aircraft']
        aircraft['values']['model']='invented model'
        with self.assertRaises(ValueError):validate_normalized_record(result,row)

if __name__=='__main__':unittest.main()
