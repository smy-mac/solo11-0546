import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction as F
from pathlib import Path

from ringlab import demo, orbit, rf, store, vacuum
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
