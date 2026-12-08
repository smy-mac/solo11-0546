"""SQLite event store, forward transactions and read-only replay verification."""
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from . import cavity_handoff
from .contract import (PARTS, Reject, configuration, drill_inputs, dump, envelope, fractions,
                       handover_event, identifier, identity, load, rational, tick_inputs, wire)
from .turn import advance, initial

BOOKS = ('orbit', 'rf_energy', 'rf_capture', 'vacuum_gas', 'vacuum_beam', 'handoff')
CONFIGS = ('orbit', 'rf', 'vacuum')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS scene (
 id TEXT PRIMARY KEY, mode TEXT NOT NULL, rules INTEGER NOT NULL, ticks INTEGER NOT NULL,
 revision INTEGER NOT NULL, next_tick INTEGER NOT NULL, status TEXT NOT NULL, state TEXT NOT NULL,
 exercise TEXT
);
CREATE TABLE IF NOT EXISTS event (
 scene TEXT NOT NULL REFERENCES scene(id), id TEXT NOT NULL, revision INTEGER NOT NULL,
 kind TEXT NOT NULL, tick INTEGER, command TEXT NOT NULL, payload TEXT NOT NULL, receipt TEXT NOT NULL,
 PRIMARY KEY(scene,id), UNIQUE(scene,revision)
);
CREATE TABLE IF NOT EXISTS config (
 scene TEXT NOT NULL, revision INTEGER NOT NULL, tick INTEGER NOT NULL,
 PRIMARY KEY(scene,revision), FOREIGN KEY(scene,revision) REFERENCES event(scene,revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS config_boundary ON config(scene,tick) WHERE revision > 0;
CREATE TABLE IF NOT EXISTS handover (
 scene TEXT PRIMARY KEY, revision INTEGER NOT NULL, tick INTEGER NOT NULL, stage INTEGER NOT NULL,
 sheet TEXT NOT NULL, FOREIGN KEY(scene) REFERENCES scene(id)
);
CREATE TABLE IF NOT EXISTS turn (
 scene TEXT NOT NULL, tick INTEGER NOT NULL, revision INTEGER NOT NULL, config_revision INTEGER NOT NULL,
 PRIMARY KEY(scene,tick), FOREIGN KEY(scene,revision) REFERENCES event(scene,revision),
 FOREIGN KEY(scene,config_revision) REFERENCES config(scene,revision)
);
'''
for name in CONFIGS:
    SCHEMA += f'''CREATE TABLE IF NOT EXISTS cfg_{name} (
     scene TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(scene,revision),
     FOREIGN KEY(scene,revision) REFERENCES config(scene,revision));\n'''
for name in BOOKS:
    SCHEMA += f'''CREATE TABLE IF NOT EXISTS book_{name} (
     scene TEXT NOT NULL, tick INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(scene,tick),
     FOREIGN KEY(scene,tick) REFERENCES turn(scene,tick));\n'''


@contextmanager
def database(path, readonly=False):
    target = Path(path).resolve().as_uri() + '?mode=ro' if readonly else path
    db = sqlite3.connect(target, uri=readonly, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        yield db
    finally:
        db.close()


def init(path):
    with database(path) as db:
        db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + 'COMMIT;')


def one(db, sql, args):
    return db.execute(sql, args).fetchone()


def row_config(db, scene, revision, mode):
    result = {}
    for part in PARTS[mode]:
        row = one(db, f'SELECT body FROM cfg_{part} WHERE scene=? AND revision=?', (scene, revision))
        if row is None:
            raise sqlite3.DatabaseError(f'missing configuration {part}')
        result[part] = load(row['body'])
    return result


def apply(path, command, event, *, before_commit=None):
    scene_id, event_id = identity(event)
    init(path)
    with database(path) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            scene = one(db, 'SELECT * FROM scene WHERE id=?', (scene_id,))
            prior = one(db, 'SELECT * FROM event WHERE scene=? AND id=?', (scene_id, event_id))
            if prior and prior['command'] != command:
                raise Reject('EVENT_CONFLICT')
            mode = scene['mode'] if command == 'configure' and scene else command
            if mode not in PARTS:
                raise Reject('SCENE_NOT_FOUND')
            normalized = dict(event)
            try:
                kind = envelope(command, event)
                if kind in ('create', 'configure'):
                    normalized['config'] = configuration(mode, event['config'])
                if kind == 'create':
                    normalized['P0'] = rational(event['P0'], lo=0)
                if kind == 'handover':
                    normalized['handover'] = handover_event(event['handover'])
                if kind == 'tick' and not (scene and scene['exercise'] == 'cavity_handoff'):
                    normalized['inputs'] = tick_inputs(mode, event['inputs'])
            except Reject:
                if prior:
                    raise Reject('EVENT_CONFLICT') from None
                raise
            payload = dump({'command': command, 'mode': mode, 'event': normalized})
            if prior:
                if prior['payload'] != payload:
                    raise Reject('EVENT_CONFLICT')
                db.rollback()
                return load(prior['receipt'])
            receipt = transact(db, scene, mode, command, kind, normalized, payload)
            if before_commit is not None:
                before_commit()
            db.commit()
            return wire(receipt)
        except BaseException:
            db.rollback()
            raise


def _active_handover(db, scene_id):
    row = one(db, 'SELECT * FROM handover WHERE scene=?', (scene_id,))
    if row is None:
        return None
    handover = fractions(load(row['sheet']))
    handover['stage'] = row['stage']
    return handover


def transact(db, scene, mode, command, kind, event, payload):
    scene_id = event['scene_id']
    tick = event.get('tick')
    books = {}
    status = 'RUNNING'
    if kind == 'create':
        if scene:
            raise Reject('SCENE_EXISTS')
        exercise = event.get('exercise')
        if exercise is not None:
            if mode != 'step':
                raise Reject('INVALID_INPUT', 'cavity handover requires a step scene')
            _require_drill_config(event['config'])
        revision = next_tick = config_revision = 0
        state = initial(event['P0'], event['config'])
        if exercise is not None:
            state['a'] = Fraction(0)
        db.execute('INSERT INTO scene VALUES (?,?,?,?,?,?,?,?,?)',
                   (scene_id, mode, cavity_handoff.DRILL_RULES if exercise else 1, event['ticks'],
                    revision, next_tick, status, dump(state), exercise))
        receipt = {'scene_id': scene_id, 'event_id': event['event_id'], 'mode': mode, 'type': kind,
                   'rules_version': cavity_handoff.DRILL_RULES if exercise else 1, 'tick': 0,
                   'revision': revision, 'config_revision': config_revision, 'next_tick': next_tick,
                   'status': status, 'state': public_state(state, mode), 'books': books}
        db.execute('INSERT INTO event VALUES (?,?,?,?,?,?,?,?)',
                   (scene_id, event['event_id'], revision, kind, tick, command, payload, dump(receipt)))
        db.execute('INSERT INTO config VALUES (?,?,?)', (scene_id, revision, 0))
        for part, body in event['config'].items():
            db.execute(f'INSERT INTO cfg_{part} VALUES (?,?,?)', (scene_id, revision, dump(body)))
        return receipt

    if not scene:
        raise Reject('SCENE_NOT_FOUND')
    if scene['mode'] != mode:
        raise Reject('MODE_MISMATCH')
    if scene['revision'] != event['expected_revision']:
        raise Reject('REVISION_CONFLICT')
    if scene['status'] != 'RUNNING':
        raise Reject('SCENE_COMPLETE')
    next_tick = scene['next_tick']
    if tick != next_tick:
        raise Reject('TICK_OUT_OF_ORDER')
    revision = scene['revision'] + 1
    state = fractions(load(scene['state']))
    exercise = scene['exercise']
    handover = _active_handover(db, scene_id)

    if kind == 'configure':
        if handover is not None and handover['stage'] < 3:
            raise Reject('HANDOVER_ACTIVE', 'configuration change blocked during handover')
        if one(db, 'SELECT 1 FROM config WHERE scene=? AND tick=? AND revision>0', (scene_id, tick)):
            raise Reject('CONFIG_BOUNDARY_CONFLICT')
        if exercise is not None:
            _require_drill_config(event['config'])
        config_revision = revision
        config = None
    elif kind == 'handover':
        if exercise != 'cavity_handoff':
            raise Reject('INVALID_INPUT', 'handover sheet requires a cavity handover scene')
        if handover is not None and handover['stage'] < 3:
            raise Reject('HANDOVER_ACTIVE')
        config_revision = one(db, 'SELECT max(revision) AS rev FROM config WHERE scene=? AND tick<=?',
                              (scene_id, tick))['rev']
        config = fractions(row_config(db, scene_id, config_revision, mode))
        receipt = _sign_handover(db, scene, event, config, state, revision, config_revision, payload)
        return receipt
    else:
        config_revision = one(db, 'SELECT max(revision) AS rev FROM config WHERE scene=? AND tick<=?',
                              (scene_id, tick))['rev']
        config = fractions(row_config(db, scene_id, config_revision, mode))
        if exercise == 'cavity_handoff':
            active = handover is not None and handover['stage'] < 3
            inputs = drill_inputs(event['inputs'], active)
            if not active:
                state, books = cavity_handoff.ordinary_advance(config, inputs, state)
                continuation = None
            else:
                try:
                    state, books, continuation = cavity_handoff.handover_advance(
                        config, inputs, state, handover)
                except cavity_handoff._HandoverReject as error:
                    raise Reject(error.code, str(error)) from None
        else:
            inputs = event['inputs']
            state, books = advance(config, inputs, state)
            continuation = None
        next_tick += 1
        if next_tick == scene['ticks']:
            status = 'COMPLETE'

    receipt = {'scene_id': scene_id, 'event_id': event['event_id'], 'mode': mode, 'type': kind,
               'rules_version': scene['rules'], 'tick': tick, 'revision': revision,
               'config_revision': config_revision, 'next_tick': next_tick, 'status': status,
               'state': public_state(state, mode), 'books': books}
    db.execute('INSERT INTO event VALUES (?,?,?,?,?,?,?,?)',
               (scene_id, event['event_id'], revision, kind, tick, command, payload, dump(receipt)))
    if kind == 'configure':
        db.execute('INSERT INTO config VALUES (?,?,?)', (scene_id, revision, tick))
        for part, body in event['config'].items():
            db.execute(f'INSERT INTO cfg_{part} VALUES (?,?,?)', (scene_id, revision, dump(body)))
    else:
        db.execute('INSERT INTO turn VALUES (?,?,?,?)', (scene_id, tick, revision, config_revision))
        for book, body in books.items():
            db.execute(f'INSERT INTO book_{book} VALUES (?,?,?)', (scene_id, tick, dump(body)))
        if continuation is not None:
            sheet = {key: value for key, value in continuation.items() if key != 'stage'}
            db.execute('UPDATE handover SET stage=?, sheet=? WHERE scene=?',
                       (continuation['stage'], dump(sheet), scene_id))
    db.execute('UPDATE scene SET revision=?, next_tick=?, status=?, state=? WHERE id=?',
               (revision, next_tick, status, dump(state), scene_id))
    return receipt


def _require_drill_config(config):
    rf_config = config['rf']
    if rf_config['L'] != 0:
        raise Reject('INVALID_INPUT', 'cavity handover drill requires L = 0')


def _sign_handover(db, scene, event, config, state, revision, config_revision, payload):
    """Certify a two-beat sheet against the current revision without advancing."""
    scene_id = event['scene_id']
    tick = event['tick']
    sheet_input = event['handover']
    if state['N'] <= 0 or state['point'] is None:
        raise Reject('NO_STORED_BEAM', 'handover requires a stored cohort')
    if state['gate'] != 'OPEN':
        raise Reject('HOLD', 'handover requires an open gate')
    rf_config = config['rf']
    drive1 = (sheet_input['drive1']['intercept'], sheet_input['drive1']['slope'])
    drive2 = (sheet_input['drive2']['intercept'], sheet_input['drive2']['slope'])
    signed, evidence = cavity_handoff.sign_sheet(
        state['a'], state['point'], drive1, drive2, rf_config['B'], sheet_input['min_width'])
    if signed is None:
        raise Reject('SHEET_UNSIGNABLE')
    sheet = {'lo': signed['lo'], 'hi': signed['hi'], 'attached': signed['attached'],
             'min_width': sheet_input['min_width'],
             'u1_intercept': drive1[0], 'u1_slope': drive1[1],
             'u2_intercept': drive2[0], 'u2_slope': drive2[1],
             'a0': state['a'], 'point0': state['point'],
             'certified_components': evidence['components'],
             'certificate_cells': evidence['cells']}
    receipt = {'scene_id': scene_id, 'event_id': event['event_id'], 'mode': scene['mode'],
               'type': 'handover', 'rules_version': scene['rules'], 'tick': tick,
               'revision': revision, 'config_revision': config_revision,
               'next_tick': scene['next_tick'], 'status': scene['status'],
               'state': public_state(state, scene['mode']),
               'handover': {'signed_interval': {'lo': signed['lo'], 'hi': signed['hi']},
                            'attached': signed['attached'],
                            'min_width': sheet_input['min_width'],
                            'components': evidence['components'],
                            'certificate': [{'status': state_name, 'lo': lo, 'hi': hi}
                                            for state_name, lo, hi in evidence['cells']],
                            'selection_note': _selection_note(signed),
                            'sample_evidence': _sample_evidence(
                                rf_config, state, drive1, drive2, signed)}}
    db.execute('INSERT INTO event VALUES (?,?,?,?,?,?,?,?)',
               (scene_id, event['event_id'], revision, 'handover', tick, 'step',
                payload, dump(receipt)))
    db.execute('INSERT INTO handover VALUES (?,?,?,?,?)',
               (scene_id, revision, tick, 1, dump(sheet)))
    db.execute('UPDATE scene SET revision=? WHERE id=?', (revision, scene_id))
    return receipt


def _selection_note(signed):
    if signed['attached'] == 'lambda_zero':
        return ('signed the certified safe component attached to lambda=0: lowest first-beat '
                'drive; readings outside this interval, including the separate component near '
                'lambda=1, are not admitted')
    if signed['attached'] == 'lambda_one':
        return ('signed the certified safe component attached to lambda=1: first-beat return '
                'amplitude sits near destructive interference; the low-drive component is not admitted')
    return 'signed the certified safe component with the smallest lower endpoint'


def _sample_evidence(rf_config, state, drive1, drive2, signed):
    """Recompute both beats exactly at each signed endpoint, plus lambda=1/2 checks."""
    samples = {}
    for name, lam in (('lo', signed['lo']), ('hi', signed['hi'])):
        u1 = drive1[0] + drive1[1] * lam
        first = cavity_handoff.exact_beat(rf_config, state['a'], state['point'], u1)
        u2 = drive2[0] + drive2[1] * lam
        second = cavity_handoff.exact_beat(rf_config, first['a_next'],
                                           first['capture']['exit'], u2)
        samples[name] = {'lambda': lam, 'beat1': first, 'beat2': second}
    return samples


def public_state(state, mode):
    if state['point'] is not None:
        reason = 'ADVANCED'
    elif mode in ('vacuum', 'orbit'):
        reason = 'NO_PHASE_SPACE_IN_MODE'
    else:
        reason = 'NO_STORED_BEAM'
    return dict(state, point_reason=reason)


def read_books(db, scene, tick):
    result = {}
    for book in BOOKS:
        row = one(db, f'SELECT body FROM book_{book} WHERE scene=? AND tick=?', (scene, tick))
        if row:
            result[book] = load(row['body'])
    return result


def report(path, scene_id):
    identifier(scene_id, 'scene_id')
    with database(path, readonly=True) as db:
        db.execute('BEGIN')
        scene = one(db, 'SELECT * FROM scene WHERE id=?', (scene_id,))
        if scene is None:
            raise Reject('SCENE_NOT_FOUND')
        configs = [{'revision': row['revision'], 'tick': row['tick'],
                    'config': row_config(db, scene_id, row['revision'], scene['mode'])}
                   for row in db.execute('SELECT * FROM config WHERE scene=? ORDER BY revision', (scene_id,))]
        turns = []
        totals = {}
        fields = {'rf_energy': 'F R T',
                  'vacuum_gas': 'Q H E desorption immediate_heat stored_loss_heat rejected_injection_heat pending_consumed heat_generated',
                  'vacuum_beam': 'I Dloss U S', 'rf_capture': 'Dloss U'}
        for row in db.execute('''SELECT t.*,e.payload,e.receipt FROM turn t JOIN event e
                              ON e.scene=t.scene AND e.revision=t.revision WHERE t.scene=? ORDER BY t.tick''', (scene_id,)):
            books = read_books(db, scene_id, row['tick'])
            turns.append({'tick': row['tick'], 'revision': row['revision'], 'config_revision': row['config_revision'],
                          'inputs': load(row['payload'])['event']['inputs'], 'books': books,
                          'state_after': load(row['receipt'])['state']})
            for book, keys in fields.items():
                if book in books:
                    subtotal = totals.setdefault(book, {})
                    for key in keys.split():
                        subtotal[key] = subtotal.get(key, 0) + fractions(books[book][key])
            if 'rf_capture' in books and 'vacuum_beam' not in books:
                totals['rf_capture']['I'] = totals['rf_capture'].get('I', 0) + fractions(turns[-1]['inputs']['I'])
        state = load(scene['state'])
        if 'vacuum_gas' in totals:
            gas = totals['vacuum_gas']
            gas['heat_balance_ok'] = gas['H'] + fractions(state['Z']) == gas['heat_generated']
        return wire(dict(dict(scene), state=public_state(state, scene['mode']), configs=configs, turns=turns, totals=totals))


class Divergence(Reject):
    def __init__(self, entity, tick):
        super().__init__('AUDIT_MISMATCH', f'{entity} at tick {tick}')
        self.entity, self.tick = entity, tick


def audit(path, scene_id):
    identifier(scene_id, 'scene_id')
    tables = ['event', 'config', *(f'cfg_{name}' for name in CONFIGS), 'turn',
              *(f'book_{name}' for name in BOOKS)]
    with database(path, readonly=True) as original, TemporaryDirectory() as temp:
        original.execute('BEGIN')
        front = one(original, 'SELECT * FROM scene WHERE id=?', (scene_id,))
        if front is None:
            raise Reject('SCENE_NOT_FOUND')
        events = list(original.execute('SELECT * FROM event WHERE scene=? ORDER BY revision', (scene_id,)))
        replay = Path(temp) / 'replay.sqlite'
        init(replay)
        compared = {table: 0 for table in tables}
        with database(replay) as copy:
            for event in events:
                tick = event['tick'] if event['tick'] is not None else 0
                try:
                    data = load(event['payload'])
                    receipt = apply(replay, data['command'], data['event'])
                except (ValueError, TypeError, KeyError, ArithmeticError) as error:
                    raise Divergence('event.payload', tick) from error
                for table in tables:
                    if table.startswith('book_'):
                        if event['kind'] != 'tick':
                            continue
                        column, index = 'tick', tick
                    else:
                        column, index = 'revision', event['revision']
                    query = f'SELECT * FROM {table} WHERE scene=? AND {column}=?'
                    actual = one(original, query, (scene_id, index))
                    expected = one(copy, query, (scene_id, index))
                    if table == 'event' and actual and expected:
                        a, e = dict(actual), dict(expected)
                        a.pop('receipt')
                        e.pop('receipt')
                        if a != e:
                            raise Divergence('event.payload', tick)
                    elif actual != expected:
                        raise Divergence(table, tick)
                    compared[table] += expected is not None
                if dump(receipt) != event['receipt']:
                    raise Divergence('event.receipt', tick)
            actual_handover = one(original, 'SELECT * FROM handover WHERE scene=?', (scene_id,))
            replayed_handover = one(copy, 'SELECT * FROM handover WHERE scene=?', (scene_id,))
            if actual_handover != replayed_handover:
                raise Divergence('handover', front['next_tick'])
            for table, count in compared.items():
                rows = original.execute(f'SELECT * FROM {table} WHERE scene=?', (scene_id,))
                if sum(1 for _ in rows) != count:
                    column = 'tick' if table == 'turn' or table.startswith('book_') else 'revision'
                    query = f'SELECT {column} FROM {table} WHERE scene=? ORDER BY {column}'
                    expected = {row[0] for row in copy.execute(query, (scene_id,))}
                    extra = next(row[0] for row in original.execute(query, (scene_id,)) if row[0] not in expected)
                    if column == 'revision':
                        reference = one(original, 'SELECT tick FROM event WHERE scene=? AND revision=?', (scene_id, extra))
                        extra = reference['tick'] if reference else front['next_tick']
                    raise Divergence(table, extra)
            if front != one(copy, 'SELECT * FROM scene WHERE id=?', (scene_id,)):
                raise Divergence('scene', front['next_tick'])
        return {'scene_id': scene_id, 'status': 'VERIFIED', 'events': len(events)}
