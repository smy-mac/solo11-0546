"""Cavity energy accounting and exact longitudinal phase-space transport."""


def cavity(config, inputs):
    forward, detune = inputs['F'], inputs['delta']
    ratio = abs(detune) / (1 + abs(detune))
    reflected = forward * ratio
    coupled = forward - reflected
    voltage = config['g_rf'] * coupled
    k = voltage / config['D']
    sync = config['L'] / voltage if voltage else None
    bound = k * (1 - abs(sync))**2 * (1 - k / 4) if sync is not None else None
    if not voltage:
        reason = 'ZERO_VOLTAGE'
    elif not 0 < k < 4:
        reason = 'UNSTABLE_K'
    elif abs(sync) >= 1:
        reason = 'SYNC_OUT_OF_RANGE'
    elif config['B'] > bound:
        reason = 'THRESHOLD_EXCEEDS_BOUND'
    else:
        reason = 'VALID'
    if forward != reflected + coupled:
        raise ArithmeticError('cavity balance failed')
    return {'F': forward, 'delta': detune, 'r': ratio, 'R': reflected, 'T': coupled,
            'V': voltage, 'k': k, 'p_star': sync, 'bound': bound, 'B': config['B'],
            'status': 'BUCKET_VALID' if reason == 'VALID' else 'NO_BUCKET', 'reason': reason}


def capture(config, bucket, point, absent):
    result = {'entrance': point, 'exit': None, 'J': None, 'J_after': None}
    if point is None:
        return dict(result, status=absent, reason=absent)
    if bucket['status'] != 'BUCKET_VALID':
        return dict(result, status='NO_BUCKET', reason=bucket['reason'])
    p, e = point
    if abs(p) > 1:
        return dict(result, status='OUTSIDE_BUCKET', reason='PHASE_OUT_OF_RANGE')
    k, sync, drift = bucket['k'], bucket['p_star'], config['D']

    def invariant(x, y):
        return k*x*x + y*y + k*x*y

    x, y = p - sync, e / drift
    j = invariant(x, y)
    if j > config['B']:
        return dict(result, status='OUTSIDE_BUCKET', reason='J_EXCEEDS_THRESHOLD', J=j)
    next_y = y + k*x
    next_p = p - next_y
    after = invariant(next_p - sync, next_y)
    if j != after:
        raise ArithmeticError('bucket invariant failed')
    return dict(result, status='CAPTURED', reason='CAPTURED', J=j, J_after=after,
                exit=[next_p, drift * next_y])
