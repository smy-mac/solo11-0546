"""Pressure and beam balances with delayed scattering heat."""
from fractions import Fraction


def gate(pressure, config):
    return 'OPEN' if pressure <= config['Pmax'] else 'HOLD'


def settle(config, inputs, state, lost, rejected):
    alpha = config['alpha']
    immediate = alpha * (lost + rejected)
    heat = immediate + state['Z']
    desorption = config['beta'] * heat
    available = state['P'] + inputs['Q'] + desorption
    extracted = inputs['s'] * available
    pressure = available - extracted
    fraction = min(Fraction(1), config["c"] * pressure)
    incoming = state['N'] + inputs['I']
    before_scatter = incoming - lost - rejected
    scattered = before_scatter * fraction
    remaining = before_scatter - scattered
    pending = alpha * scattered
    if available != extracted + pressure or incoming != lost + rejected + scattered + remaining:
        raise ArithmeticError('vacuum balance failed')
    deposited = alpha * (lost + rejected + scattered)
    if heat + pending != state['Z'] + deposited:
        raise ArithmeticError('heat balance failed')
    gas = {'P': state['P'], 'Q': inputs['Q'], 's': inputs['s'], 'H': heat, 'A': available,
           'E': extracted, 'P_after': pressure, 'desorption': desorption, 'immediate_heat': immediate,
           'stored_loss_heat': alpha * lost, 'rejected_injection_heat': alpha * rejected,
           'pending_consumed': state['Z'], 'Z_after': pending, 'heat_generated': deposited,
           'gate_before': state['gate'], 'gate_after': gate(pressure, config)}
    beam = {'N': state['N'], 'I': inputs['I'], 'Dloss': lost, 'U': rejected, 'M': before_scatter,
            'f': fraction, 'S': scattered, 'N_after': remaining, 'tau': 1 / fraction if fraction else None,
            'lifetime_status': 'FINITE' if fraction else 'INFINITE'}
    return gas, beam
