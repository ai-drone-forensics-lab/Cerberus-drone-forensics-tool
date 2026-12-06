"""Decode exact app-use-case messages without asserting aircraft execution."""
import re
from .parsing.common import field

MESSAGE = re.compile(r'(?P<clock>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\s+\S+\s+[A-Z]+\s+\S+\s+FlightUseCases (?P<name>takeOff|land)(?: (?P<result>success))?\s*\Z')

def app_command(text, record, locate):
    match = MESSAGE.fullmatch(text)
    if match is None:
        return None
    fields = [field('__parsed.app_command.name', match['name'], locate(text, record.locator, *match.span('name'))),
              field('__parsed.log.clock', match['clock'], locate(text, record.locator, *match.span('clock')))]
    phase = 'result' if match['result'] else 'request'
    if match['result']:
        fields.append(field('__parsed.app_command.result', match['result'], locate(text, record.locator, *match.span('result'))))
    return fields, {'message_kind':'FlightUseCases', 'phase':phase, 'result_scope':'app_use_case'}
