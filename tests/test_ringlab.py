import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction as F
from pathlib import Path

from ringlab import cavity_handoff, demo, orbit, rf, store, vacuum
from ringlab.contract import Reject, dump, load

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = load((ROOT / 'ringlab' / 'fixtures.json').read_text())
CASES = {steps[0]['event']['scene_id']: steps for steps in FIXTURES}
BASE = CASES['joint-normal'][0]['event']['config']


def create(scene, mode, ticks, config=None, pressure=0):
    return dict(type='create', scene_id=scene, event_id='create', expected_revision=None,
                ticks=ticks, config=config if config is not None else {mode: BASE[mode]}, P0=pressure)


def tick(scene, index, inputs, revision=None, event_id=None):
    return dict(type='tick', scene_id=scene, event_id=event_id or f'tick-{index}',
                expected_revision=index if revision is None else revision, tick=index, inputs=inputs)


def gas(i=0, q=0, s=0, keep=True, inject=True):
    return dict(Q=q, I=i, s=s, keep_ok=keep, inject_ok=inject)


def radio(i=0, p='1/2', e=0, forward=2, delta=0):
    return dict(F=forward, delta=delta, I=i, **({'p': p, 'e': e} if i else {}))


class RingTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / 'ring.sqlite'

    def send(self, action):
        return store.apply(self.db, **action)

    def fail(self, code, command, event):
        with self.assertRaises(Reject) as ctx:
            store.apply(self.db, command, event)
        self.assertEqual(ctx.exception.code, code)

    def cli_args(self, command, *args):
        return [sys.executable or shutil.which('python3') or str(Path(sys.base_exec_prefix) / 'bin' / 'python3'), '-B', '-m', 'ringlab', command, '--db', str(self.db), *args]

    def cli(self, command, *args, code=0):
        result = subprocess.run(self.cli_args(command, *args), cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return load(result.stdout)

    def test_import_paths(self):
        for module in (orbit, rf, vacuum):
            print(f'{module.__name__}.__file__ = {module.__file__}', flush=True)
            self.assertEqual(Path(module.__file__).resolve().parent, ROOT / 'ringlab')

    def test_orbit_noncommuting_and_exact_aperture(self):
        config = {'orbit': {'segments': [{'A': [[0,1],[0,0]], 'b': [1,1]},
                                         {'A': [[0,0],['1/2',0]], 'b': [1,0]}],
                            'h': [1,2,1], 'jmin': 0, 'jmax': 0, 'g': 1}}
        store.apply(self.db, 'orbit', create('matrix', 'orbit', 1, config))
        answer = store.apply(self.db, 'orbit', tick('matrix', 0, {}))['books']['orbit']
        self.assertEqual(answer['matrix'], [[0,0],[0,'1/2']])
        self.assertEqual(answer['coordinates'], [[1,1],[2,1],[1,1]])
        self.assertEqual(answer['margins'], [0,0,0])
        self.assertEqual(answer['status'], 'CLEAR')

    def test_orbit_tie_singular_and_stations(self):
        config = copy.deepcopy(BASE['orbit'])
        config['segments'][0]['b'][0] = '1/2'
        store.apply(self.db, 'orbit', create('tie', 'orbit', 1, {'orbit': config}))
        answer = store.apply(self.db, 'orbit', tick('tie', 0, {}))['books']['orbit']
        self.assertEqual((answer['reference_j'], answer['selected_j']), (0,0))
        for scene, status in [('orbit-clear','CLEAR'), ('orbit-limit','APERTURE_LOSS'), ('orbit-singular','UNSOLVABLE')]:
            _, out = [self.send(action) for action in CASES[scene]]
            answer = out['books']['orbit']
            self.assertEqual(answer['status'], status)
            if status == 'UNSOLVABLE':
                self.assertEqual((answer['selected_j'], answer['coordinates']), (None,None))
            if status == 'APERTURE_LOSS':
                self.assertEqual(answer['outside_stations'], [1])

    def test_rf_zero_detune_sign_and_unstable_k(self):
        store.apply(self.db, 'rf', create('cavity', 'rf', 4))
        books = [store.apply(self.db, 'rf', tick('cavity', i, radio(forward=f, delta=d)))['books']['rf_energy']
                 for i, (f,d) in enumerate([(0,0),(2,1),(2,-1),(8,0)])]
        self.assertEqual((books[0]['p_star'], books[0]['reason']), (None,'ZERO_VOLTAGE'))
        self.assertEqual((books[1]['R'], books[1]['T'], books[1]['V'], books[1]['p_star']), (1,1,'1/2',1))
        self.assertEqual({k:v for k,v in books[1].items() if k != 'delta'},
                         {k:v for k,v in books[2].items() if k != 'delta'})
        self.assertEqual((books[3]['k'], books[3]['reason']), (4,'UNSTABLE_K'))
        for book in books:
            self.assertEqual(F(book['F']), F(book['R'])+F(book['T']))

    def test_rf_bucket_bound_invariant_and_cohort(self):
        config = {'rf': dict(BASE['rf'], B='3/16')}
        store.apply(self.db, 'rf', create('beam', 'rf', 5, config))
        sequence = [radio(1, p=1, e='-1/4'), radio(1, p=1, e='-1/4'),
                    radio(1, p=1, e=0), radio(1, p='9/8'), radio(2, delta=1)]
        receipts = [store.apply(self.db, 'rf', tick('beam', i, data)) for i,data in enumerate(sequence)]
        evidence = [r['books']['rf_capture'] for r in receipts]
        self.assertEqual(receipts[0]['books']['rf_energy']['bound'], '3/16')
        self.assertEqual((evidence[0]['injection']['J'], evidence[0]['injection']['J_after']), ('3/16','3/16'))
        self.assertEqual([b['injection_reason'] for b in evidence],
                         ['ACCEPTED','COHORT_MISMATCH','OUTSIDE_BUCKET','OUTSIDE_BUCKET','NO_BUCKET'])
        self.assertEqual([b['injection']['reason'] for b in evidence[2:4]], ['J_EXCEEDS_THRESHOLD','PHASE_OUT_OF_RANGE'])
        self.assertEqual((evidence[-1]['Dloss'], evidence[-1]['U']), (1,2))
        store.apply(self.db, 'rf', create('merge', 'rf', 2))
        for i in range(2):
            r = store.apply(self.db, 'rf', tick('merge', i, radio(2)))
        self.assertEqual((r['state']['N'], r['state']['point']), (4,['1/2',0]))
        store.apply(self.db, 'rf', create('overbound', 'rf', 1, {'rf': dict(BASE['rf'], B='1/5')}))
        r = store.apply(self.db, 'rf', tick('overbound', 0, radio(1)))
        self.assertEqual(r['books']['rf_energy']['reason'], 'THRESHOLD_EXCEEDS_BOUND')

    def test_vacuum_saturation_and_loss_accounts(self):
        store.apply(self.db, 'vacuum', create('vac', 'vacuum', 3))
        steps = [gas(i=4), gas(i=2,q=4,keep=False,inject=False), gas(i=2,s=1)]
        receipts = [store.apply(self.db, 'vacuum', tick('vac', i, inputs)) for i,inputs in enumerate(steps)]
        loss = receipts[1]['books']; recover = receipts[2]['books']
        self.assertEqual((loss['vacuum_beam']['Dloss'], loss['vacuum_beam']['U']), (4,2))
        self.assertEqual((loss['vacuum_gas']['stored_loss_heat'], loss['vacuum_gas']['rejected_injection_heat']), (4,2))
        self.assertEqual((loss['vacuum_beam']['f'], loss['vacuum_beam']['tau']), (1,1))
        self.assertEqual((recover['vacuum_beam']['injection_reason'], recover['vacuum_gas']['P_after']), ('HOLD',0))
        store.apply(self.db, 'vacuum', create('saturated', 'vacuum', 2))
        r = store.apply(self.db, 'vacuum', tick('saturated', 0, gas(i=4,q=4)))
        self.assertEqual((r['state']['N'], r['state']['Z']), (0,4))
        self.assertEqual(r['books']['vacuum_beam']['S'], 4)
        r = store.apply(self.db, 'vacuum', tick('saturated', 1, gas(s=1)))
        self.assertEqual((r['books']['vacuum_gas']['H'], r['state']['P']), (4,0))

    def test_vacuum_revision_gate_and_alpha(self):
        store.apply(self.db, 'vacuum', create('gate', 'vacuum', 3, pressure=1))
        config = {'vacuum': dict(BASE['vacuum'], Pmax=10, alpha=2)}
        change = dict(type='configure', scene_id='gate', event_id='change', expected_revision=0, tick=0, config=config)
        r = store.apply(self.db, 'configure', change)
        self.assertEqual((r['next_tick'],r['state']['gate']), (0,'HOLD'))
        self.fail('CONFIG_BOUNDARY_CONFLICT', 'configure', dict(change,event_id='again',expected_revision=1))
        r = store.apply(self.db, 'vacuum', tick('gate',0,gas(i=1),1))
        self.assertEqual((r['state']['gate'], r['books']['vacuum_beam']['injection_reason']), ('OPEN','HOLD'))
        r = store.apply(self.db, 'vacuum', tick('gate',1,gas(i=4),2))
        self.assertEqual(r['state']['Z'],4)
        store.apply(self.db, 'configure', dict(change,event_id='new-alpha',expected_revision=3,tick=2,
                      config={'vacuum':dict(config['vacuum'],alpha=3)}))
        r = store.apply(self.db, 'vacuum', tick('gate',2,gas(s=1),4))
        self.assertEqual((r['config_revision'], r['books']['vacuum_gas']['H']), (4,4))
        self.assertTrue(store.report(self.db,'gate')['totals']['vacuum_gas']['heat_balance_ok'])

    def test_path_limit_reconfigure_and_reinject(self):
        create_action, initial, configure, recover, inject = CASES['joint-limit']
        self.send(create_action)
        first = self.send(initial)
        b = first['books']
        self.assertEqual((b['orbit']['reference_j'], b['orbit']['selected_j'], b['orbit']['coordinates']),
                         (-2,-1,[[1,0],[2,0],[1,0]]))
        self.assertEqual(b['orbit']['margins'], [0,-1,0])
        self.assertEqual((b['vacuum_beam']['U'], b['vacuum_gas']['H'],first['state']['P'],first['state']['gate']), (4,4,1,'HOLD'))
        self.send(configure)
        self.fail('REVISION_CONFLICT', 'step', dict(recover['event'], expected_revision=1))
        middle = self.send(recover)
        self.assertEqual((middle['books']['orbit']['status'],middle['state']['P'],middle['state']['gate']), ('CLEAR','1/2','OPEN'))
        last = self.send(inject)
        self.assertEqual((last['state']['P'], last['books']['vacuum_beam']['S'], last['state']['N']), ('1/4','1/4','15/4'))
        self.assertEqual(store.report(self.db,'joint-limit')['turns'][0]['books'], first['books'])

    def test_path_detune_reflection_and_recapture(self):
        _, start, loss, end = [self.send(action) for action in CASES['joint-detune']]
        self.assertEqual((start['state']['N'],start['state']['P'],start['state']['point']), (2,0,['1/2','1/4']))
        self.assertEqual(start['books']['rf_capture']['injection']['J'], '1/16')
        energy = loss['books']['rf_energy']
        self.assertEqual(tuple(energy[k] for k in ('R','T','V','p_star','status')), (1,1,'1/2',1,'NO_BUCKET'))
        self.assertEqual((loss['books']['vacuum_beam']['Dloss'],loss['books']['vacuum_gas']['H'],loss['state']['P'],loss['state']['gate']), (2,2,'1/2','OPEN'))
        self.assertEqual((end['state']['P'],end['books']['vacuum_beam']['S'],end['state']['N']), ('1/4','1/8','15/8'))

    def test_path_interruption_rollback_and_retry(self):
        actions = CASES['joint-interrupt']
        _, start, middle = [self.send(action) for action in actions[:3]]
        for r, expected in [(start,(2,2,2,2,2)), (middle,('3/2','3/4','5/4','3/4','8/3'))]:
            beam = r['books']['vacuum_beam']
            self.assertEqual((r['state']['P'],beam['S'],r['state']['N'],r['state']['Z'],beam['tau']), expected)
        self.assertEqual(middle['books']['vacuum_gas']['H'], 2)
        snapshot = store.report(self.db, 'joint-interrupt')
        command, event = actions[3]['command'], actions[3]['event']
        with self.assertRaises(demo.DemoInterruption):
            store.apply(self.db,command,event,before_commit=demo.interrupt)
        self.assertEqual(store.report(self.db,'joint-interrupt'),snapshot)
        with store.database(self.db) as db:
            for table in ('turn', 'event', *(f'book_{book}' for book in store.BOOKS)):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE tick=2').fetchone()[0],0)
        last = self.send(actions[3]); self.assertEqual(self.send(actions[3]),last)
        g = last['books']['vacuum_gas']
        self.assertEqual((g['H'],g['E'],last['state']['P'], last['state']['N'],last['state']['Z'],last['state']['gate'],last['status']),
                         ('3/4','15/8',0,'5/4',0,'OPEN','COMPLETE'))
        self.assertEqual(self.cli('audit','--scene','joint-interrupt')['events'],4)

    def test_process_exit_rolls_back_uncommitted_turn(self):
        for action in CASES['joint-interrupt'][:3]:
            self.send(action)
        before = store.report(self.db, 'joint-interrupt')
        event = CASES['joint-interrupt'][3]['event']
        script = ('import os, sys; from ringlab.store import apply; '
                  'from ringlab.contract import load; '
                  'apply(sys.argv[1], "step", load(sys.argv[2]), before_commit=lambda: os._exit(71))')
        python = self.cli_args('step')[0]
        process = subprocess.run([python, '-B', '-c', script, str(self.db), dump(event)],
                                 cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 71, process.stderr)
        self.assertEqual(store.report(self.db, 'joint-interrupt'), before)
        self.assertEqual(store.audit(self.db, 'joint-interrupt')['events'], 3)
        self.assertEqual(store.apply(self.db, 'step', event)['state']['Z'], 0)

    def test_demo_balances_idempotence_and_all_audits(self):
        self.cli('init'); self.cli('init')
        first = self.cli('demo'); repeated = self.cli('demo')
        self.assertEqual(first['scenes'], repeated['scenes'])
        self.assertEqual(first['recovery'], {'rollback':'VERIFIED','stale_revision':'REVISION_CONFLICT'})
        for scene in first['scenes']:
            self.assertEqual(store.audit(self.db,scene['id'])['events'],scene['revision']+1)
            for turn in scene['turns']:
                books = turn['books']
                if 'vacuum_gas' in books:
                    gas_book, beam = books['vacuum_gas'], books['vacuum_beam']
                    self.assertEqual(F(gas_book['A']), F(gas_book['E'])+F(gas_book['P_after']))
                    self.assertEqual(F(beam['N'])+F(beam['I']), sum(F(beam[k]) for k in ('Dloss','U','S','N_after')))
                if 'rf_energy' in books:
                    energy = books['rf_energy']
                    self.assertEqual(F(energy['F']),F(energy['R'])+F(energy['T']))
            if 'vacuum_gas' in scene['totals']:
                heat = scene['totals']['vacuum_gas']
                self.assertEqual(F(heat['H'])+F(scene['state']['Z']),F(heat['heat_generated']))
        normal = first['scenes'][0]
        self.assertEqual((normal['state']['N'],normal['state']['P']), (4,0))
        b = normal['turns'][0]['books']; self.assertEqual((b['vacuum_beam']['S'],b['vacuum_beam']['tau'],b['vacuum_beam']['lifetime_status']), (0,None,'INFINITE'))
        self.assertEqual((b['orbit']['selected_j'],b['orbit']['coordinates']),(-2,[[0,0],[0,0],[0,0]]))
        self.assertEqual(tuple(b['rf_energy'][k] for k in ('R','T','V','p_star','bound')), (0,2,1,'1/2','3/16'))

    def test_input_revision_sequence_and_idempotence(self):
        event = create('contract','rf',2)
        r = store.apply(self.db,'rf',event)
        self.assertEqual(store.apply(self.db,'rf',dict(event,P0='0/2')),r)
        self.fail('EVENT_CONFLICT','rf',dict(event,P0=1))
        self.fail('TICK_OUT_OF_ORDER','rf',tick('contract',1,radio(),0))
        self.fail('MODE_MISMATCH','vacuum',tick('contract',0,gas()))
        payload = tick('contract',0,radio(1))
        r = store.apply(self.db,'rf',payload)
        equivalent = copy.deepcopy(payload); equivalent['inputs']['F'] = '4/2'
        self.assertEqual(store.apply(self.db,'rf',equivalent),r)
        self.fail('EVENT_CONFLICT','rf',dict(payload,expected_revision=1))
        self.fail('TICK_OUT_OF_ORDER','rf',tick('contract',0,radio(),1,'late'))
        for invalid in [dict(radio(),p=0), dict(radio(),F=True),dict(radio(),F='1001/1000'),
                        dict(radio(),I=1),dict(radio(1),p='201/100'),dict(radio(),keep_ok=True)]:
            self.fail('INVALID_INPUT','rf',tick('contract',1,invalid))
        self.cli('rf','--input','{"F":0,"F":1}',code=2)
        self.cli('rf','--input','{"F":0.1}',code=2)
        self.assertEqual(store.report(self.db,'contract')['next_tick'],1)
        store.apply(self.db,'rf',tick('contract',1,radio()))
        self.fail('SCENE_COMPLETE','rf',tick('contract',1,radio(),2,'complete'))
        self.assertEqual(store.apply(self.db,'rf',payload),r)

    def test_concurrent_frontier(self):
        self.cli('orbit','--input',dump(create('race','orbit',2)))
        args = [self.cli_args('orbit','--input',dump(tick('race',0,{},event_id=name))) for name in ('a','b')]
        with subprocess.Popen(args[0],cwd=ROOT,stdout=subprocess.PIPE,text=True) as a, \
             subprocess.Popen(args[1],cwd=ROOT,stdout=subprocess.PIPE,text=True) as b:
            replies = [(p,load(p.communicate(timeout=15)[0])) for p in (a,b)]
        self.assertEqual(sorted(p.returncode for p,_ in replies),[0,2])
        self.assertEqual(next(r['error'] for p,r in replies if p.returncode),'REVISION_CONFLICT')
        self.assertEqual(store.report(self.db,'race')['next_tick'],1)

    def test_audit_tamper_and_storage_exit(self):
        for action in CASES['joint-normal']:
            self.send(action)
        original = self.db.read_bytes()
        self.assertEqual(self.cli('audit','--scene','joint-normal')['status'],'VERIFIED')
        self.assertEqual(self.db.read_bytes(),original)
        with store.database(self.db) as db:
            db.execute("UPDATE book_rf_energy SET body='{}' WHERE tick=0")
        result = self.cli('audit','--scene','joint-normal',code=2)
        self.assertEqual((result['error'],result['entity'],result['tick']),('AUDIT_MISMATCH','book_rf_energy',0))
        self.db = self.db / 'not-a-database'
        self.assertEqual(self.cli('init',code=3)['error'],'STORAGE_FAILURE')


DRILL_ORBIT = {'segments': [{'A': [[1, 0], [0, 1]], 'b': [2, 0]},
                            {'A': [['1/2', 0], [0, '1/2']], 'b': [0, 0]}],
               'h': [1, 1, 1], 'g': 1, 'jmin': -2, 'jmax': 2}
DRILL_RF = {'g_rf': 1, 'L': 0, 'D': 1, 'B': '1/4'}
DRILL_VACUUM = {'c': '1/4', 'alpha': 1, 'beta': '1/2', 'Pmax': '1/4'}
DRILL_CONFIG = {'orbit': DRILL_ORBIT, 'rf': DRILL_RF, 'vacuum': DRILL_VACUUM}
SHEET = {'min_width': '1/32',
         'drive1': {'intercept': '21/32', 'slope': '25/32'},
         'drive2': {'intercept': 0, 'slope': 1}}


def drill_create(scene, ticks=6):
    return dict(type='create', scene_id=scene, event_id='create', expected_revision=None,
                ticks=ticks, P0=0, config=DRILL_CONFIG, exercise='cavity_handoff')


def drill_tick(scene, event_id, revision, index, u, **extra):
    inputs = {'u': u, **extra}
    return dict(type='tick', scene_id=scene, event_id=event_id, expected_revision=revision,
                tick=index, inputs=inputs)


def sign_event(scene, event_id, revision, index, sheet=None):
    return dict(type='handover', scene_id=scene, event_id=event_id, expected_revision=revision,
                tick=index, handover=sheet or copy.deepcopy(SHEET))


class CavityHandoffTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / 'ring.sqlite'

    def send(self, event, command='step'):
        return store.apply(self.db, command, event)

    def fail(self, code, event, command='step'):
        with self.assertRaises(Reject) as ctx:
            store.apply(self.db, command, event)
        self.assertEqual(ctx.exception.code, code)

    def cli_args(self, command, *args):
        return [sys.executable or shutil.which('python3') or str(Path(sys.base_exec_prefix) / 'bin' / 'python3'),
                '-B', '-m', 'ringlab', command, '--db', str(self.db), *args]

    def cli(self, command, *args, code=0):
        result = subprocess.run(self.cli_args(command, *args), cwd=ROOT,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return load(result.stdout)

    def inject(self, scene='drill', revision=0, ticks=6):
        self.send(drill_create(scene, ticks=ticks))
        receipt = self.send(drill_tick(scene, 'inject', revision, 0, '5/4',
                                       Q=0, s=0, I=4, p=0, e='-1/2'))
        return receipt

    def test_drill_creation_guards_and_zero_field(self):
        receipt = self.send(drill_create('drill', ticks=4))
        self.assertEqual(receipt['rules_version'], 2)
        self.assertEqual((receipt['state']['a'], receipt['state']['N']), (0, 0))
        # drill is only available to step scenes and only with L = 0
        rf_create = dict(drill_create('rf-drill'), config={'rf': DRILL_RF})
        self.fail('INVALID_INPUT', rf_create, 'rf')
        nonzero_l = copy.deepcopy(DRILL_CONFIG)
        nonzero_l['rf']['L'] = '1/2'
        self.fail('INVALID_INPUT', dict(drill_create('l-drill'), config=nonzero_l))
        # scenes created without the exercise keep ordinary rules and inputs
        ordinary = dict(type='create', scene_id='plain', event_id='create',
                        expected_revision=None, ticks=2, P0=0, config=DRILL_CONFIG)
        self.assertEqual(self.send(ordinary)['rules_version'], 1)
        self.assertNotIn('exercise', load(self._payload(ordinary)))

    def _payload(self, event):
        return dump({'command': 'step', 'mode': 'step', 'event': event})

    def test_acceptance_injection_exact_balances(self):
        receipt = self.inject()
        state, books = receipt['state'], receipt['books']
        self.assertEqual((state['a'], state['N'], state['point']),
                         (1, 4, ['1/2', '-1/2']))
        scatter = books['handoff']['scatter']
        energy = scatter['energy']
        self.assertTrue(energy['identity_ok'])
        self.assertEqual(F(energy['a2']) + F(energy['u2']),
                         F(energy['a_next2']) + F(energy['b2']))
        self.assertEqual(scatter['cavity']['V'], 1)
        self.assertEqual(books['handoff']['rf_capture']['injection']['J'], '1/4')
        self.assertEqual(books['handoff']['rf_capture']['injection_reason'], 'ACCEPTED')

    def test_sheet_signs_low_drive_component_with_evidence(self):
        self.inject()
        receipt = self.sign_()
        handover = receipt['handover']
        signed = handover['signed_interval']
        self.assertEqual(signed['lo'], 0)
        self.assertGreaterEqual(F(signed['hi']) - F(signed['lo']), F(1, 32))
        self.assertLess(F(signed['hi']), F(1, 2))
        self.assertEqual(handover['attached'], 'lambda_zero')
        # two disconnected certified components; the high side also reaches 1
        components = [(F(lo), F(hi)) for lo, hi in handover['components']]
        self.assertEqual(len(components), 2)
        self.assertEqual(components[1][1], 1)
        # evidence recomputes both beats exactly at both signed endpoints
        for endpoint in ('lo', 'hi'):
            for beat in ('beat1', 'beat2'):
                self.assertEqual(handover['sample_evidence'][endpoint][beat]['capture']['status'],
                                 'CAPTURED')
        # signing does not advance the clock; retry returns the identical receipt
        self.assertEqual(receipt['next_tick'], 1)
        self.assertEqual(self.sign_(expected_revision=1), receipt)
        self.assertEqual(store.audit(self.db, 'drill')['status'], 'VERIFIED')

    def sign_(self, expected_revision=1):
        return self.send(sign_event('drill', 'sign', expected_revision, 1))

    def test_signed_interval_excludes_failing_half_lambda(self):
        from ringlab import cavity_handoff as ch
        constraints, symbols = ch.constraint_polynomials(
            F(1), (F(1, 2), F(-1, 2)),
            (F(21, 32), F(25, 32)), (F(0), F(1)), F(1, 4))
        self.assertEqual(symbols['j2'](F(1, 2)), F(105613, 409600))
        self.assertGreater(symbols['j2'](F(1, 2)), F(1, 4))
        # both canonical safe intervals are fully certified; 1/2 is in neither
        for lo, hi in ((F(0), F(1, 32)), (F(31, 32), F(1))):
            cells = ch.certify_cells(constraints, lo, hi)
            self.assertTrue(all(status == 'S' for status, _, _ in cells))
        runs = ch.safe_runs(ch.certify_cells(constraints, F(0), F(1)))
        self.assertFalse(any(lo <= F(1, 2) <= hi for lo, hi in runs))
        # returned-wave energies at the two canonical shifts
        rf_config = {'g_rf': F(1), 'L': F(0), 'D': F(1), 'B': F(1, 4)}
        r0 = cavity_handoff.exact_beat(rf_config,
                                       F(1), (F(1, 2), F(-1, 2)), F(21, 32))
        r1 = cavity_handoff.exact_beat(rf_config,
                                       F(1), (F(1, 2), F(-1, 2)), F(23, 16))
        self.assertEqual(r0['b'] ** 2, F(169, 1024))
        self.assertEqual(r1['b'] ** 2, F(1, 256))

    def test_ordinary_drill_loss_pressure_and_latched_gate(self):
        self.inject('loss')
        first = self.send(drill_tick('loss', 'b1', 1, 1, '67/64', Q=0, s=0, I=0))
        self.assertEqual(first['books']['handoff']['rf_capture']['stored']['status'], 'CAPTURED')
        second = self.send(drill_tick('loss', 'b2', 2, 2, '1/2', Q=0, s=0, I=0))
        self.assertEqual((second['state']['N'], second['state']['P'], second['state']['gate']),
                         (0, 2, 'HOLD'))
        self.assertEqual(second['books']['vacuum_beam']['Dloss'], 4)

    def test_handover_takeover_reject_and_consistent_recovery(self):
        self.inject()
        self.sign_()
        first = self.send(drill_tick('drill', 'beat1', 2, 1, '21/32'))
        self.assertEqual(first['state']['N'], 4)
        self.assertEqual(first['books']['handoff']['lambda'], {'lo': 0, 'hi': 0})
        before = store.report(self.db, 'drill')
        # a beat-2 reading inside its own allowed range but sharing no lambda is refused
        self.fail('LAMBDA_OUT_OF_SIGNED_INTERVAL',
                  drill_tick('drill', 'foreign', 3, 2, '1/32'))
        after = store.report(self.db, 'drill')
        self.assertEqual((after['next_tick'], after['state']['a'], after['revision']),
                         (before['next_tick'], before['state']['a'], before['revision']))
        # the consistent reading completes the handover with beam and gate intact
        done = self.send(drill_tick('drill', 'beat2', 3, 2, 0))
        self.assertEqual((done['state']['N'], done['state']['gate']), (4, 'OPEN'))
        # replaying a committed request returns the original receipt verbatim
        self.assertEqual(self.send(drill_tick('drill', 'beat1', 2, 1, '21/32')), first)
        self.assertEqual(self.send(drill_tick('drill', 'beat2', 3, 2, 0)), done)
        self.assertEqual(store.audit(self.db, 'drill')['events'], 5)

    def test_handover_blocks_ordinary_beat_and_configuration(self):
        self.inject()
        self.sign_()
        self.fail('HANDOVER_ACTIVE', sign_event('drill', 'again', 2, 1))
        configure = dict(type='configure', scene_id='drill', event_id='cfg',
                         expected_revision=2, tick=1, config=DRILL_CONFIG)
        self.fail('HANDOVER_ACTIVE', configure, 'configure')

    def test_first_beat_foreign_reading_rejected_without_advancing(self):
        self.inject()
        self.sign_()
        # u1(1) = 23/16 belongs to the other component; the signed interval never reaches it
        front = store.report(self.db, 'drill')
        self.fail('LAMBDA_OUT_OF_SIGNED_INTERVAL',
                  drill_tick('drill', 'foreign-beat1', 2, 1, '23/16'))
        after = store.report(self.db, 'drill')
        self.assertEqual((after['next_tick'], after['revision'], after['state']['a']),
                         (front['next_tick'], front['revision'], front['state']['a']))
        # rejected request can be retried with a fresh id at the same frontier
        accepted = self.send(drill_tick('drill', 'beat1', 2, 1, '21/32'))
        self.assertEqual(accepted['state']['N'], 4)

    def test_cli_drill_handover_reopen_and_reject(self):
        database = str(self.db)
        self.cli('step', '--input', dump(drill_create('cli', ticks=4)))
        self.cli('step', '--input', dump(drill_tick('cli', 'inject', 0, 0, '5/4',
                                                     Q=0, s=0, I=4, p=0, e='-1/2')))
        signed = self.cli('step', '--input', dump(sign_event('cli', 'sign', 1, 1)))
        self.assertEqual(signed['handover']['attached'], 'lambda_zero')
        self.cli('step', '--input', dump(drill_tick('cli', 'beat1', 2, 1, '21/32')))
        # reopening the database between beats must keep the bound trajectory
        foreign = self.cli('step', '--input',
                           dump(drill_tick('cli', 'foreign', 3, 2, '1/32')), code=2)
        self.assertEqual(foreign['error'], 'LAMBDA_OUT_OF_SIGNED_INTERVAL')
        done = self.cli('step', '--input', dump(drill_tick('cli', 'beat2', 3, 2, 0)))
        self.assertEqual((done['state']['N'], done['state']['gate']), (4, 'OPEN'))
        self.assertEqual(self.cli('audit', '--scene', 'cli')['status'], 'VERIFIED')

    def test_unsignable_sheet_does_not_advance_scene(self):
        self.inject('bad')
        unsignable = {'min_width': '1/32',
                      'drive1': {'intercept': -1, 'slope': 0},
                      'drive2': {'intercept': 0, 'slope': 1}}
        self.fail('SHEET_UNSIGNABLE', sign_event('bad', 'sign', 1, 1, unsignable))
        report = store.report(self.db, 'bad')
        self.assertEqual((report['next_tick'], report['revision']), (1, 1))

    def test_constant_amplitude_relation_keeps_full_interval(self):
        self.inject('constant', ticks=5)
        sheet = {'min_width': '1/32',
                 'drive1': {'intercept': '7/10', 'slope': 0},
                 'drive2': {'intercept': 0, 'slope': 1}}
        signed = self.send(sign_event('constant', 'sign', 1, 1, sheet))['handover']['signed_interval']
        beat = self.send(drill_tick('constant', 'beat1', 2, 1, '7/10'))
        self.assertEqual(beat['books']['handoff']['lambda'],
                         {'lo': signed['lo'], 'hi': signed['hi']})
        # after posting, a new event at the same tick is a revision conflict;
        # the constant reading itself binds no single lambda (whole interval kept above)
        self.fail('REVISION_CONFLICT',
                  drill_tick('constant', 'foreign', 2, 1, '3/4'), 'step')
        # an incompatible reading at the still-open next tick cannot share any lambda
        # (u2 = lambda must lie in the retained interval; 9/8 is outside [0, 1])
        self.fail('LAMBDA_OUT_OF_SIGNED_INTERVAL',
                  drill_tick('constant', 'foreign2', 3, 2, '9/8'), 'step')

    def test_negative_signed_field_has_no_bucket(self):
        rf_config = {'g_rf': F(1), 'L': F(0), 'D': F(1), 'B': F(1, 4)}
        evidence = cavity_handoff.exact_beat(rf_config, F(1), (F(1, 2), F(-1, 2)), F(-2))
        self.assertEqual(evidence['a_next'], -1)
        self.assertEqual(evidence['cavity']['status'], 'NO_BUCKET')
        self.assertEqual(evidence['cavity']['reason'], 'NEGATIVE_SIGNED_FIELD')
        self.assertTrue(evidence['energy']['identity_ok'])
