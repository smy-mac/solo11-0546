"""Cavity-source handover drill: signed-field beats, sheet certification and take-over.

The drill replaces the old driver while a signed cavity field remains stored. Each
beat reads a *signed* rational drive ``u`` and applies the fixed scatter

    a' = 3a/5 + 4u/5          b = -4a/5 + 3u/5

which preserves the four-term energy identity ``a**2 + u**2 == a'**2 + b**2``.
When ``a' > 0`` the equivalent forward energy ``F = a'**2`` is fed through the
zero-detune, ``L = 0`` :mod:`ringlab.rf` bucket rules; ``a' <= 0`` means no usable
bucket under the drill's fixed phase reference. Energy is always settled on the
actual signed amplitudes regardless of bucket availability.

A handover sheet binds two beats to one unknown drift ``lambda in [0, 1]`` through
two rational affine drive relations ``u = intercept + slope*lambda``. Certification
is fully symbolic: every constraint is a rational polynomial in ``lambda`` whose sign
is established on closed cells by Horner interval evaluation and derivative-based
monotonicity. Endpoint-only recomputation never certifies an interior reading.
"""
from fractions import Fraction

from . import orbit, rf, vacuum

DRILL_RULES = 2
SCATTER_A = Fraction(3, 5)
SCATTER_B = Fraction(4, 5)
LAMBDA_LO = Fraction(0)
LAMBDA_HI = Fraction(1)
CERTIFY_DEPTH = 48


class Poly:
    """Exact univariate polynomial in lambda with Fraction coefficients."""
    __slots__ = ('coef',)

    def __init__(self, coef):
        coef = [Fraction(x) for x in coef]
        while coef and coef[-1] == 0:
            coef.pop()
        self.coef = coef

    def __len__(self):
        return len(self.coef)

    def __getitem__(self, index):
        return self.coef[index] if index < len(self.coef) else Fraction(0)

    def __add__(self, other):
        other = _poly(other)
        size = max(len(self), len(other))
        return Poly([self[i] + other[i] for i in range(size)])

    __radd__ = __add__

    def __sub__(self, other):
        other = _poly(other)
        size = max(len(self), len(other))
        return Poly([self[i] - other[i] for i in range(size)])

    def __rsub__(self, other):
        return _poly(other) - self

    def __mul__(self, other):
        other = _poly(other)
        result = [Fraction(0)] * (len(self) + len(other) - 1)
        for i, left in enumerate(self.coef):
            for j, right in enumerate(other.coef):
                result[i + j] += left * right
        return Poly(result)

    __rmul__ = __mul__

    def __neg__(self):
        return Poly([-c for c in self.coef])

    def __call__(self, value):
        result = Fraction(0)
        for coef in reversed(self.coef):
            result = result * value + coef
        return result

    def derivative(self):
        return Poly([i * self[i] for i in range(1, len(self))])

    def __repr__(self):
        return 'Poly(' + ','.join(str(c) for c in self.coef) + ')'


def _poly(value):
    return value if isinstance(value, Poly) else Poly([value])


class _Interval:
    __slots__ = ('lo', 'hi')

    def __init__(self, lo, hi):
        if lo > hi:
            raise ArithmeticError('degenerate polynomial interval')
        self.lo, self.hi = lo, hi

    def __add__(self, other):
        return _Interval(self.lo + other.lo, self.hi + other.hi)

    def __sub__(self, other):
        return _Interval(self.lo - other.hi, self.hi - other.lo)

    def __mul__(self, other):
        corners = (self.lo * other.lo, self.lo * other.hi,
                   self.hi * other.lo, self.hi * other.hi)
        return _Interval(min(corners), max(corners))

    __rmul__ = __mul__


def poly_range(poly, lo, hi):
    """Rigorous interval enclosure of poly on [lo, hi] via interval Horner."""
    result = _Interval(Fraction(0), Fraction(0))
    variable = _Interval(lo, hi)
    for coef in reversed(poly.coef):
        result = result * variable + _Interval(coef, coef)
    return result


def _monotone(poly, lo, hi):
    span = poly_range(poly.derivative(), lo, hi)
    if span.hi < 0:
        return -1
    if span.lo > 0:
        return 1
    return 0


def scatter(a, u):
    a_next = SCATTER_A * a + SCATTER_B * u
    b = -SCATTER_B * a + SCATTER_A * u
    if a * a + u * u != a_next * a_next + b * b:
        raise ArithmeticError('cavity scatter energy identity failed')
    return a_next, b


def drill_bucket(rf_config, a_next):
    """Equivalent zero-detune cavity for the signed field a'."""
    if a_next <= 0:
        return {'F': a_next * a_next, 'R': Fraction(0), 'T': a_next * a_next,
                'V': Fraction(0), 'k': Fraction(0), 'p_star': None, 'bound': None,
                'B': rf_config['B'], 'status': 'NO_BUCKET',
                'reason': 'NEGATIVE_SIGNED_FIELD'}
    cavity = rf.cavity(rf_config, {'F': a_next * a_next, 'delta': Fraction(0)})
    return cavity


def _symbolic_beat(a, p, e, u):
    a_next = SCATTER_A * a + SCATTER_B * u
    b = -SCATTER_B * a + SCATTER_A * u
    k = a_next * a_next
    invariant = k * p * p + e * e + k * p * e
    next_e = e + k * p
    next_p = p - next_e
    return a_next, b, k, invariant, next_p, next_e


def constraint_polynomials(a0, point0, drive1, drive2, threshold):
    """Build the (numerator, denominator) sign constraints for the two beats.

    All drill denominators are positive integer constants, so each constraint
    polynomial is compared directly against zero. ``threshold`` is the rf bucket
    bound B used in both capture tests.
    """
    p0, e0 = point0
    lam = Poly([0, 1])
    u1 = _poly(drive1[0]) + _poly(drive1[1]) * lam
    a1, b1, k1, j1, p1, e1 = _symbolic_beat(_poly(a0), _poly(p0), _poly(e0), u1)
    u2 = _poly(drive2[0]) + _poly(drive2[1]) * lam
    a2, b2, k2, j2, p2, e2 = _symbolic_beat(a1, p1, e1, u2)
    one = _poly(1)
    constraints = []
    for tag, a_next, k, j, p in (('1', a1, k1, j1, p1), ('2', a2, k2, j2, p2)):
        constraints += [
            (f'a_positive_{tag}', a_next),
            (f'k_positive_{tag}', k),
            (f'k_below_four_{tag}', _poly(4) - k),
            (f'j_within_bucket_{tag}', _poly(threshold) - j),
            (f'phase_lower_{tag}', one - p),
            (f'phase_upper_{tag}', one + p),
        ]
    symbols = dict(a1=a1, b1=b1, k1=k1, j1=j1, p1=p1, e1=e1,
                   a2=a2, b2=b2, k2=k2, j2=j2, p2=p2, e2=e2)
    return constraints, symbols


def _cell_status(constraints, lo, hi):
    all_safe = True
    all_unsafe = True
    for _, numerator in constraints:
        span = poly_range(numerator, lo, hi)
        if span.lo >= 0:
            all_unsafe = False
            continue
        if span.hi < 0:
            return 'U'
        direction = _monotone(numerator, lo, hi)
        if direction == 0:
            all_safe = False
            all_unsafe = False
            continue
        endpoints = (numerator(lo), numerator(hi))
        if min(endpoints) >= 0:
            all_unsafe = False
        elif max(endpoints) < 0:
            return 'U'
        else:
            all_safe = False
            all_unsafe = False
    return 'S' if all_safe else ('U' if all_unsafe else '?')


def certify_cells(constraints, lo, hi, depth=0, cap=CERTIFY_DEPTH):
    """Branch-and-bound certification.

    Cells are always subdivided at dyadic midpoints and results collected in a
    fixed left-then-right order, so the full cell list is byte-stable across
    processes and replay audits.
    """
    status = _cell_status(constraints, lo, hi)
    if status in ('S', 'U'):
        return [(status, lo, hi)]
    if depth >= cap:
        return [('?', lo, hi)]
    middle = (lo + hi) / 2
    return (certify_cells(constraints, lo, middle, depth + 1, cap)
            + certify_cells(constraints, middle, hi, depth + 1, cap))


def safe_runs(cells):
    """Merge adjacent certified-safe cells into maximal closed rational runs."""
    runs = []
    current = None
    for status, lo, hi in cells:
        if status != 'S':
            if current is not None:
                runs.append(current)
                current = None
            continue
        if current is not None and current[1] == lo:
            current = (current[0], hi)
        else:
            if current is not None:
                runs.append(current)
            current = (lo, hi)
    if current is not None:
        runs.append(current)
    return runs


def sign_sheet(a0, point0, drive1, drive2, threshold, min_width):
    """Certify the sheet and deterministically pick one closed safe interval.

    Preference order, fully explained in the receipt:
      1. the safe component attached to ``lambda = 0`` (low-drive handover),
      2. the component attached to ``lambda = 1`` (destructive-interference side),
      3. the component with the smallest lower endpoint.
    A component qualifies only when a closed sub-interval of at least ``min_width``
    fits inside it. Signed intervals are the qualifying components themselves,
    trimmed to dyadic closure points produced by the subdivision proof.
    """
    constraints, symbols = constraint_polynomials(a0, point0, drive1, drive2, threshold)
    cells = certify_cells(constraints, LAMBDA_LO, LAMBDA_HI)
    components = safe_runs(cells)
    eligible = [(lo, hi) for lo, hi in components if hi - lo >= min_width]
    evidence = {'constraints': constraints, 'cells': cells, 'components': components,
                'symbols': symbols}
    if min_width > LAMBDA_HI - LAMBDA_LO or not eligible:
        return None, evidence

    def preference(component):
        lo, hi = component
        return (0 if lo == LAMBDA_LO else 1 if hi == LAMBDA_HI else 2, lo)

    chosen = min(eligible, key=preference)
    attached = ('lambda_zero' if chosen[0] == LAMBDA_LO else
                'lambda_one' if chosen[1] == LAMBDA_HI else 'interior')
    return {'lo': chosen[0], 'hi': chosen[1], 'attached': attached}, evidence


def exact_beat(rf_config, a, point, u):
    """Recompute one drill beat exactly, returning receipt evidence."""
    a_next, b = scatter(a, u)
    cavity = drill_bucket(rf_config, a_next)
    stored = rf.capture(rf_config, cavity, point, 'NO_STORED_BEAM')
    return {'a': a, 'u': u, 'a_next': a_next, 'b': b, 'cavity': cavity,
            'capture': stored,
            'energy': {'a2': a * a, 'u2': u * u, 'a_next2': a_next * a_next,
                       'b2': b * b,
                       'identity_ok': a * a + u * u == a_next * a_next + b * b}}


def compatible_lambdas(u_measured, intercept, slope, signed_lo, signed_hi):
    """Set of lambda in the signed interval consistent with a measured drive.

    A constant relation (slope zero) keeps the whole signed interval when the
    reading matches the constant; the operator is never forced onto one lambda.
    """
    if slope == 0:
        return (signed_lo, signed_hi) if u_measured == intercept else None
    lam = (u_measured - intercept) / slope
    if signed_lo <= lam <= signed_hi:
        return lam, lam
    return None


def vacuum_after_loss(vacuum_config, state, lost, rejected=0):
    """Drill beats have no incoming gas and no pumping: Q = s = 0, I = 0."""
    inputs = {'Q': Fraction(0), 's': Fraction(0), 'I': Fraction(0)}
    gas, beam = vacuum.settle(vacuum_config, inputs, state, lost, rejected)
    return gas, beam


def ordinary_advance(config, inputs, state):
    """One ordinary drill report beat.

    The signed drive ``u`` scatters the stored field; when the resulting signed
    field is positive its squared amplitude becomes the equivalent zero-detune
    forward energy and the normal rf bucket rules transport the cohort. Losses
    are settled by :mod:`ringlab.vacuum` with no incoming gas and no pumping.
    """
    books = {'orbit': orbit.solve(config['orbit'])}
    rf_config, vacuum_config = config['rf'], config['vacuum']
    requested = inputs['I']
    orbit_status = books['orbit']['status']
    has_stored = state['N'] > 0
    a = state['a']
    evidence = exact_beat(rf_config, a, state['point'], inputs['u'])
    cavity = evidence['cavity']
    stored = rf.capture(rf_config, cavity, state['point'], 'NO_STORED_BEAM')
    entry = [inputs['p'], inputs['e']] if requested else None
    injection = rf.capture(rf_config, cavity, entry, 'NO_REQUEST')
    keep_reason = (orbit_status if orbit_status != 'CLEAR' else stored['status'])
    keep = has_stored and keep_reason == 'CAPTURED'
    inject_reason = injection['status']
    if inject_reason == 'CAPTURED' and keep and entry != state['point']:
        inject_reason = 'COHORT_MISMATCH'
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
    point = None
    if keep:
        point = stored['exit']
    elif reason == 'ACCEPTED':
        point = injection['exit']
    books['handoff'] = {
        'phase': 'ORDINARY', 'scatter': evidence,
        'rf_capture': {'stored': stored, 'injection': injection,
                       'cohort_status': inject_reason, 'injection_reason': reason,
                       'stored_reason': keep_reason if has_stored else 'NO_STORED_BEAM',
                       'Dloss': lost, 'U': rejected, 'advanced_point': point}}
    gas, beam = vacuum.settle(vacuum_config,
                              {'Q': inputs['Q'], 's': inputs['s'], 'I': requested},
                              state, lost, rejected)
    beam.update(injection_reason=reason,
                stored_reason=keep_reason if has_stored else 'NO_STORED_BEAM',
                advanced_point=point,
                point_reason='ADVANCED' if point is not None else 'NO_SURVIVING_CAPTURE')
    books['vacuum_gas'], books['vacuum_beam'] = gas, beam
    next_state = {'P': gas['P_after'], 'N': beam['N_after'], 'Z': gas['Z_after'],
                  'gate': gas['gate_after'], 'point': point if beam['N_after'] else None,
                  'a': evidence['a_next']}
    return next_state, books


def handover_advance(config, inputs, state, handover):
    """One bound take-over beat: readings must share one lambda trajectory."""
    books = {'orbit': orbit.solve(config['orbit'])}
    rf_config, vacuum_config = config['rf'], config['vacuum']
    stage = handover['stage']
    signed_lo, signed_hi = handover['lo'], handover['hi']
    drive1 = (handover['u1_intercept'], handover['u1_slope'])
    drive2 = (handover['u2_intercept'], handover['u2_slope'])
    u_measured = inputs['u']
    if stage == 1:
        intercept, slope = drive1
        compat = compatible_lambdas(u_measured, intercept, slope, signed_lo, signed_hi)
        if compat is None:
            raise _HandoverReject('LAMBDA_OUT_OF_SIGNED_INTERVAL')
        lam_lo, lam_hi = compat
        a, point = state['a'], state['point']
        evidence = exact_beat(rf_config, a, point, u_measured)
        if evidence['capture']['status'] != 'CAPTURED':
            raise _HandoverReject('HANDOVER_BEAT_UNSAFE', evidence['capture']['reason'])
        gas, beam = vacuum_after_loss(vacuum_config, state, 0)
        if gas['gate_after'] != 'OPEN' or beam['N_after'] != state['N']:
            raise _HandoverReject('HANDOVER_GATE_CLOSED')
        books['handoff'] = {
            'phase': 'HANDOVER_BEAT_1', 'scatter': evidence,
            'lambda': {'lo': lam_lo, 'hi': lam_hi},
            'vacuum_beam': {'Dloss': 0, 'U': 0, 'N_after': beam['N_after']},
            'gate_after': gas['gate_after']}
        books['vacuum_gas'], books['vacuum_beam'] = gas, beam
        next_state = dict(state, P=gas['P_after'], Z=gas['Z_after'],
                          gate=gas['gate_after'], point=evidence['capture']['exit'],
                          a=evidence['a_next'])
        continuation = dict(handover, stage=2,
                            lam_lo=lam_lo, lam_hi=lam_hi,
                            u1=u_measured, a1=evidence['a_next'],
                            point1=evidence['capture']['exit'])
        return next_state, books, continuation

    # second beat: must share the common lambda established by the first reading
    compat = compatible_lambdas(u_measured, drive2[0], drive2[1],
                                handover['lam_lo'], handover['lam_hi'])
    if compat is None:
        raise _HandoverReject('LAMBDA_OUT_OF_SIGNED_INTERVAL')
    evidence = exact_beat(rf_config, handover['a1'], handover['point1'], u_measured)
    if evidence['capture']['status'] != 'CAPTURED':
        raise _HandoverReject('HANDOVER_BEAT_UNSAFE', evidence['capture']['reason'])
    gas, beam = vacuum_after_loss(vacuum_config, state, 0)
    if gas['gate_after'] != 'OPEN' or beam['N_after'] != state['N']:
        raise _HandoverReject('HANDOVER_GATE_CLOSED')
    books['handoff'] = {
        'phase': 'HANDOVER_BEAT_2', 'scatter': evidence,
        'lambda': {'lo': compat[0], 'hi': compat[1]},
        'vacuum_beam': {'Dloss': 0, 'U': 0, 'N_after': beam['N_after']},
        'gate_after': gas['gate_after']}
    books['vacuum_gas'], books['vacuum_beam'] = gas, beam
    next_state = dict(state, P=gas['P_after'], Z=gas['Z_after'],
                      gate=gas['gate_after'], point=evidence['capture']['exit'],
                      a=evidence['a_next'])
    continuation = dict(handover, stage=3)
    return next_state, books, continuation


class _HandoverReject(Exception):
    def __init__(self, code, detail=''):
        super().__init__(detail)
        self.code = code
