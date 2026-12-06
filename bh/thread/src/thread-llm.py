#!/usr/bin/env python3
"""Report active Cortex seats with recipient-readable Thread mail (R131L81)."""
import argparse
import json
import os
import time
from pathlib import Path

from panel_inbox import disabled_seats, oldest_hours, scan

W = Path(os.environ.get('WORK_ROOT') or Path.home() / 'Work')
H = W / 'Obsidian/BH/Harness'
LABEL = {'Heron': ('Opus 5.5', '高'), 'Goose': ('6', 'xhigh'), 'Wren': ('Gemini', '—')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--caller', default=os.environ.get('BH_SEAT') or 'PO-Heron')
    parser.add_argument('--waiting', default='')
    args = parser.parse_args()
    rev = json.loads((H / 'current.json').read_text())['revision']
    seats = json.loads((H / 'revisions' / rev / 'REGISTRY/CURRENT-SEATS.json').read_text())
    waiting = set(filter(None, args.waiting.split(',')))
    off = disabled_seats(W) | set(seats.get('retired_seats') or [])
    out = {'harness': rev[:12], 'at': time.strftime('%Y-%m-%dT%H:%M%z'), 'caller': args.caller,
           'thread_llm': [], 'husk_waiting': [], 'waiting_no_letter': [], 'other_pending': [], 'scan_errors': []}
    for kind in ('Heron', 'Goose', 'Wren', 'Agent'):
        for seat in seats.get(kind, ()):
            if kind == 'Wren' and not (W / '.bh/Thread' / kind / seat).is_dir():
                continue
            groups, errors = scan(W / '.bh/Thread' / kind / seat, kind, seat)
            letters = groups['letter'] + groups['action'] + groups['doctor']
            if errors:
                out['scan_errors'].append({'seat': seat, 'errors': errors})
            if any(groups[k] for k in ('returns', 'notice', 'stored', 'doctor', 'review')) or (seat in off and letters):
                out['other_pending'].append({'seat': seat, 'weaver': len(groups['returns']),
                    'automatic_notice': len(groups['notice']), 'machine_directory': len(groups['stored']),
                    'action': len(groups['action']), 'doctor': len(groups['doctor']), 'review': len(groups['review']), 'disabled_letters': len(letters) if seat in off else 0})
            if seat in off or seat == args.caller or errors:
                continue
            if not letters:
                if seat in waiting:
                    out['waiting_no_letter'].append(seat)
                continue
            row = {'seat': seat, 'root_unread': len(letters), 'oldest_h': oldest_hours(letters)}
            if kind == 'Agent':
                out['husk_waiting'].append(row)
            else:
                model, effort = LABEL[kind]
                row.update(kind=kind, label=f'{seat}（{model}｜{effort}）',
                           from_po_heron=sum('PO-Heron' in entry['name'] for entry in letters))
                out['thread_llm'].append(row)
    rank = {'Heron': 0, 'Goose': 1, 'Wren': 2}
    out['thread_llm'].sort(key=lambda x: (rank[x['kind']], -x['root_unread']))
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
