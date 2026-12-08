import json
import re
from fractions import Fraction


class Reject(ValueError):
    def __init__(self, code, detail=''):
        super().__init__(detail)
        self.code = code


def require(condition, detail):
    if not condition:
        raise Reject('INVALID_INPUT', detail)


def pairs(items):
    result = dict(items)
    require(len(result) == len(items), 'duplicate JSON key')
    return result


def load(text):
    def invalid(value):
        raise Reject('INVALID_INPUT', f'invalid JSON number {value}')
    return json.loads(text, object_pairs_hook=pairs, parse_float=invalid, parse_constant=invalid)


def wire(value):
    if isinstance(value, Fraction):
        return value.numerator if value.denominator == 1 else str(value)
    if isinstance(value, dict):
        return {key: wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [wire(item) for item in value]
    return value


def dump(value):
    return json.dumps(wire(value), sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def shape(value, keys):
    require(type(value) is dict and set(value) == set(keys.split()), f'expected fields {keys}')


def integer(value, lo, hi):
    require(type(value) is int and lo <= value <= hi, f'expected integer in [{lo},{hi}]')
    return value


def rational(value, lo=None, hi=None, positive=False):
    if type(value) is int:
        numerator, denominator = value, 1
    else:
        require(type(value) is str and re.fullmatch(r'[+-]?[0-9]+/[0-9]+', value), 'expected rational')
        numerator, denominator = map(int, value.split('/'))
    require(abs(numerator) <= 1000 and 1 <= denominator <= 1000, 'rational components out of range')
    result = Fraction(numerator, denominator)
    require((lo is None or result >= lo) and (hi is None or result <= hi)
            and (not positive or result > 0), 'rational out of range')
    return result


def vector(value, length, item):
    require(type(value) is list and len(value) == length, f'expected list of length {length}')
    return [item(element) for element in value]


PARTS = {'orbit': ('orbit',), 'rf': ('rf',), 'vacuum': ('vacuum',),
         'step': ('orbit', 'rf', 'vacuum')}
EXERCISES = (None, 'cavity_handoff')
AFFINE_KEYS = ('intercept', 'slope')


def configuration(mode, value):
    parts = PARTS[mode]
    shape(value, ' '.join(parts))
    result = {}
    if 'orbit' in parts:
        orbit = value['orbit']
        shape(orbit, 'segments h g jmin jmax')

        def segment(entry):
            shape(entry, 'A b')
            return {'A': vector(entry['A'], 2, lambda row: vector(row, 2, rational)),
                    'b': vector(entry['b'], 2, rational)}

        low = integer(orbit['jmin'], -16, 16)
        result['orbit'] = {'segments': vector(orbit['segments'], 2, segment),
                           'h': vector(orbit['h'], 3, lambda h: rational(h, positive=True)),
                           'g': rational(orbit['g'], positive=True), 'jmin': low,
                           'jmax': integer(orbit['jmax'], low, 16)}
    if 'rf' in parts:
        rf = value['rf']
        shape(rf, 'g_rf L D B')
        result['rf'] = {key: rational(rf[key], lo=0, positive=key != 'L') for key in rf}
    if 'vacuum' in parts:
        vacuum = value['vacuum']
        shape(vacuum, 'c alpha beta Pmax')
        result['vacuum'] = {key: rational(vacuum[key], lo=0) for key in vacuum}
    return result


def tick_inputs(mode, value):
    require(type(value) is dict, 'expected tick inputs object')
    keys = {'orbit': '', 'rf': 'F delta I', 'vacuum': 'Q s I keep_ok inject_ok',
            'step': 'F delta Q s I'}[mode]
    has_coordinates = mode in ('rf', 'step') and rational(value.get('I'), lo=0) > 0
    shape(value, keys + (' p e' if has_coordinates else ''))
    result = {}
    for key, item in value.items():
        if key in ('keep_ok', 'inject_ok'):
            require(type(item) is bool, f'{key} must be boolean')
            result[key] = item
        else:
            result[key] = rational(item, lo=-2 if key == 'p' else 0 if key in ('F','I','Q','s') else None,
                                   hi={'p': 2, 's': 1}.get(key))
    return result


def affine_relation(value):
    shape(value, ' '.join(AFFINE_KEYS))
    return {key: rational(value[key]) for key in AFFINE_KEYS}


def drill_inputs(value, handover):
    """Validate one cavity-handover drill beat reading.

    Bound take-over beats carry only the signed measured drive ``u``; ordinary
    drill report beats may also inject beam and carry the vacuum shares.
    """
    require(type(value) is dict, 'expected tick inputs object')
    if handover:
        shape(value, 'u')
        return {'u': rational(value['u'])}
    keys = 'u Q s I'
    has_coordinates = rational(value.get('I'), lo=0) > 0
    shape(value, keys + (' p e' if has_coordinates else ''))
    result = {}
    for key, item in value.items():
        result[key] = rational(item, lo=-2 if key == 'p' else 0 if key in ('I', 'Q', 's') else None,
                               hi={'p': 2, 's': 1}.get(key))
    return result


def handover_event(value):
    shape(value, 'min_width drive1 drive2')
    return {'min_width': rational(value['min_width'], lo=0),
            'drive1': affine_relation(value['drive1']),
            'drive2': affine_relation(value['drive2'])}


def identifier(value, field):
    require(type(value) is str and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value), f'invalid {field}')
    return value


def identity(event):
    require(type(event) is dict, 'expected event object')
    return tuple(identifier(event.get(key), key) for key in ('scene_id', 'event_id'))


def envelope(command, event):
    kind = event.get('type')
    common = 'type scene_id event_id expected_revision'
    if command == 'configure':
        require(kind == 'configure', 'expected configure event')
        shape(event, common + ' tick config')
    elif kind == 'create':
        optional = ' exercise' if event.get('exercise') is not None else ''
        shape(event, common + ' ticks P0 config' + optional)
        require(event.get('exercise') in EXERCISES, 'unknown exercise')
    elif kind == 'handover':
        shape(event, common + ' tick handover')
    else:
        require(kind == 'tick', 'expected create or tick event')
        shape(event, common + ' tick inputs')
    if kind == 'create':
        require(event['expected_revision'] is None, 'create requires null expected_revision')
        integer(event['ticks'], 1, 256)
    else:
        integer(event['expected_revision'], 0, 512)
        integer(event['tick'], 0, 255)
    return kind


def fractions(value):
    """Decode trusted persisted physical values, leaving booleans intact."""
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r'-?[0-9]+/[0-9]+', value)):
        return Fraction(value)
    if isinstance(value, list):
        return [fractions(item) for item in value]
    if isinstance(value, dict):
        return {key: fractions(item) for key, item in value.items()}
    return value
