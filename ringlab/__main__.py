import argparse
import sqlite3
import sys
from pathlib import Path

from . import demo, store
from .contract import Reject, dump, load


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Reject('INVALID_ARGUMENTS', message)


def main(argv=None):
    parser = Parser(prog='python -m ringlab')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('init', 'orbit', 'rf', 'vacuum', 'step', 'configure', 'report', 'audit', 'demo'):
        p = commands.add_parser(name)
        p.add_argument('--db', required=True)
        if name in ('orbit', 'rf', 'vacuum', 'step', 'configure'):
            p.add_argument('--input', required=True, help='JSON document, @file, or - for stdin')
        if name in ('report', 'audit'):
            p.add_argument('--scene', required=True)
    try:
        args = parser.parse_args(argv)
        if args.command == 'init':
            store.init(args.db)
            result = {'status': 'INITIALIZED'}
        elif args.command in ('report', 'audit'):
            result = getattr(store, args.command)(args.db, args.scene)
        elif args.command == 'demo':
            result = demo.run(args.db)
        else:
            text = args.input
            if text == '-':
                text = sys.stdin.read()
            elif text.startswith('@'):
                text = Path(text[1:]).read_text(encoding='utf-8')
            result = store.apply(args.db, args.command, load(text))
        print(dump(result))
        return 0
    except Reject as error:
        result = {'error': error.code, 'detail': str(error)}
        if isinstance(error, store.Divergence):
            result.update(entity=error.entity, tick=error.tick)
        print(dump(result))
        return 2
    except ValueError as error:
        print(dump({'error': 'INVALID_INPUT', 'detail': str(error)}))
        return 2
    except (sqlite3.Error, OSError, ArithmeticError) as error:
        print(dump({'error': 'STORAGE_FAILURE', 'detail': str(error)}))
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
