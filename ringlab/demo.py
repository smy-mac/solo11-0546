"""Run complete synthetic example scenes through the same event service as the CLI."""
from pathlib import Path

from . import store
from .contract import Reject, load


class DemoInterruption(RuntimeError):
    pass


def interrupt():
    raise DemoInterruption('simulated interruption before commit')


def run(path):
    fixtures = load(Path(__file__).with_name('fixtures.json').read_text(encoding='utf-8'))
    results, recovery = [], {}
    for actions in fixtures:
        scene = actions[0]['event']['scene_id']
        for action in actions:
            command, event = action['command'], action['event']
            if scene == 'joint-limit' and event['event_id'] == 'tick-1':
                try:
                    store.apply(path, command, dict(event, event_id='stale-at-config', expected_revision=1))
                except Reject as error:
                    if error.code not in ('REVISION_CONFLICT', 'SCENE_COMPLETE'):
                        raise
                    recovery['stale_revision'] = error.code
                else:
                    raise ArithmeticError('stale revision unexpectedly accepted')
            if scene == 'joint-interrupt' and event['event_id'] == 'tick-2':
                before = store.report(path, scene)
                if before['next_tick'] == 2:
                    try:
                        store.apply(path, command, event, before_commit=interrupt)
                    except DemoInterruption:
                        if store.report(path, scene) != before:
                            raise ArithmeticError('interrupted transaction changed scene')
                        recovery['rollback'] = 'VERIFIED'
                else:
                    recovery['rollback'] = 'ALREADY_COMMITTED'
            store.apply(path, command, event)
        results.append(store.report(path, scene))
    return {'scenes': results, 'recovery': recovery}
