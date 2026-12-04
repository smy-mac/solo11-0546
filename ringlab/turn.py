"""Order the bench decisions and compose their committed evidence."""
from . import orbit, rf, vacuum


def initial(pressure, config):
    return {'P': pressure, 'N': 0, 'Z': 0, 'point': None,
            'gate': vacuum.gate(pressure, config['vacuum']) if 'vacuum' in config else 'OPEN'}


def advance(config, inputs, state):
    books = {}
    if 'orbit' in config:
        books['orbit'] = orbit.solve(config['orbit'])
    if set(config) == {'orbit'}:
        return state, books

    requested = inputs['I']
    orbit_status = books.get('orbit', {}).get('status', 'CLEAR')
    has_stored = state['N'] > 0
    point = None
    if 'rf' in config:
        rf_config = config['rf']
        cavity = rf.cavity(rf_config, inputs)
        entry = [inputs['p'], inputs['e']] if requested else None
        stored = rf.capture(rf_config, cavity, state['point'], 'NO_STORED_BEAM')
        injection = rf.capture(rf_config, cavity, entry, 'NO_REQUEST')
        keep_reason = (orbit_status if orbit_status != 'CLEAR' else stored['status'])
        keep = has_stored and keep_reason == 'CAPTURED'
        inject_reason = injection['status']
        if inject_reason == 'CAPTURED' and keep and entry != state['point']:
            inject_reason = 'COHORT_MISMATCH'
        books['rf_energy'] = cavity
        books['rf_capture'] = {'stored': stored, 'injection': injection,
                               'cohort_status': inject_reason}
    else:
        keep = has_stored and inputs['keep_ok']
        keep_reason = 'BENCH_ACCEPT' if inputs['keep_ok'] else 'BENCH_REJECT'
        inject_reason = 'CAPTURED' if inputs['inject_ok'] else 'BENCH_REJECT'

    if not requested:
        reason = 'NO_REQUEST'
    elif state['gate'] == 'HOLD':
        reason = 'HOLD'
    elif orbit_status != 'CLEAR':
        reason = orbit_status
    else:
        reason = 'ACCEPTED' if inject_reason == 'CAPTURED' else inject_reason
    lost = state['N'] if has_stored and not keep else 0
    rejected = requested if reason != 'ACCEPTED' else 0
    if 'rf' in config:
        if keep:
            point = stored['exit']
        elif reason == 'ACCEPTED':
            point = injection['exit']
        books['rf_capture'].update(injection_reason=reason, stored_reason=keep_reason if has_stored else 'NO_STORED_BEAM',
                                   Dloss=lost, U=rejected, advanced_point=point)
    if 'vacuum' not in config:
        return dict(state, N=state['N'] + requested - lost - rejected, point=point), books

    gas, beam = vacuum.settle(config['vacuum'], inputs, state, lost, rejected)
    beam.update(injection_reason=reason, stored_reason=keep_reason if has_stored else 'NO_STORED_BEAM',
                advanced_point=point, point_reason=('ADVANCED' if point is not None else
                   'VACUUM_BENCH_NO_PHASE_SPACE' if 'rf' not in config else 'NO_SURVIVING_CAPTURE'))
    books.update(vacuum_gas=gas, vacuum_beam=beam)
    return {'P': gas['P_after'], 'N': beam['N_after'], 'Z': gas['Z_after'],
            'gate': gas['gate_after'], 'point': point if beam['N_after'] else None}, books
