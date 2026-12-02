"""Readable, non-executable BOOT command listings and existing CSV conversion."""
import argparse
import csv
from pathlib import Path

SENTINEL = 0xFFFFFFFF
SOURCE = 'https://github.com/olli991/mib-std2-pq-zr-toolbox/blob/master/tools/extract-startup_x.boot.py'


def value(number):
    return '0xFFFFFFFF' if number == SENTINEL else str(number)


def coordinate(number):
    return str(number if number < 0x80000000 else number - 0x100000000)


def instruction(command):
    op, a = command['opcode'], command['args']
    used = set()
    if op in (0, 1, 2, 7, 11, 12):
        text = {0:'BEGIN_ANIMATION()', 1:'END_ANIMATION()', 2:'CLEAR_SCREEN()',
                7:'ANIMATION_BOUNDARY()', 11:'ELSE:', 12:'END_IF'}[op]
    elif op == 3:
        text = f'SET_RESOLUTION(width={value(a[2])}, height={value(a[3])})'
        used = {2, 3}
    elif op in (4, 5):
        name = 'DRAW' if op == 4 else 'DRAW_STICKER'
        image = f'"images/img_{a[0]:02d}.png"' if a[0] != SENTINEL else '0xFFFFFFFF'
        text = f'{name}({image}, x={coordinate(a[2])}, y={coordinate(a[3])})'
        used = {0, 2, 3}
    elif op == 6:
        ticks = a[0]
        text = f'WAIT(seconds={ticks//100}.{ticks%100:02d})' if ticks != SENTINEL else 'WAIT(raw_ticks=0xFFFFFFFF)'
        used = {0}
    elif op == 10:
        text = f'IF STICKER_MATCHES(value={value(a[1])}):'
        used = {1}
    else:
        raw = ', '.join(f'arg{i+1}={value(v)}' for i, v in enumerate(a))
        return f'UNKNOWN_OPCODE({op}, {raw})'
    extras = ', '.join(f'arg{i+1}={value(v)}' for i, v in enumerate(a) if i not in used and v != SENTINEL)
    return text + ('  # uninterpreted: ' + extras if extras else '')


def pseudocode(commands):
    """Preserve every record/label and show nesting without inventing jumps."""
    lines = [
        '# BOOT animation pseudocode (read-only interpretation; not executable)',
        '# Order and labels match CSV/binary records; labels do not imply jumps.',
        '# WAIT uses 0.01-second ticks; instruction meanings follow Toolbox:',
        '# ' + SOURCE,
        '# IF/STICKER semantics are provisional; extra arguments remain visible.',
        '# ANIMATION_BOUNDARY does not assume whether opcode 7 starts or ends a phase.',
        '# Unused 0xFFFFFFFF arguments are omitted for known instructions only.',
        '# CSV and commands.bin retain raw values. Coordinates are displayed signed.',
        '',
    ]
    frames = []
    for index, command in enumerate(commands):
        op = command['opcode']; warnings = []
        if op == 11:
            if not frames: warnings.append('ELSE without IF')
            elif frames[-1]: warnings.append('duplicate ELSE')
            else: frames[-1] = True
        elif op == 12:
            if frames: frames.pop()
            else: warnings.append('END_IF without IF')
        depth = len(frames) - (1 if op == 11 and frames else 0)
        label = f'[{index:04d} label={command["label"]}] '
        text = label + '    '*depth + instruction(command)
        if warnings: text += '  # WARNING: ' + '; '.join(warnings)
        lines.append(text)
        if op == 10: frames.append(False)
    if frames: lines.append(f'# WARNING: {len(frames)} unclosed IF block(s); no synthetic END_IF added.')
    if not any(c['opcode'] == 1 for c in commands):
        lines.append('# NOTE: no END opcode in source; no synthetic END_ANIMATION added.')
    return '\n'.join(lines) + '\n'


def read_csv(path):
    """Accept Dorothy CSVs and legacy headerless/empty-sentinel Toolbox CSVs."""
    commands = []
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        for line, row in enumerate(csv.reader(stream, delimiter=';'), 1):
            if not row or all(not cell.strip() for cell in row): continue
            if not commands and row[0].strip().lower() == 'label': continue
            if len(row) < 8: raise ValueError(f'CSV line {line}: expected label, opcode and six arguments')
            values = []
            for i, cell in enumerate(row[:8]):
                cell = cell.strip()
                if not cell and i >= 2:
                    values.append(SENTINEL); continue
                try:
                    number = int(cell, 16 if cell.lower().startswith('0x') else 10)
                except ValueError as exc:
                    raise ValueError(f'CSV line {line}, column {i+1}: invalid integer') from exc
                if i >= 2 and number == -1: number = SENTINEL
                if not 0 <= number <= SENTINEL:
                    raise ValueError(f'CSV line {line}, column {i+1}: outside unsigned 32-bit range')
                values.append(number)
            commands.append(dict(label=values[0], opcode=values[1], args=values[2:]))
    return commands


def main():
    parser = argparse.ArgumentParser(description='Convert a BOOT animation CSV into read-only pseudocode.')
    parser.add_argument('csv', type=Path)
    args = parser.parse_args()
    output = args.csv.with_suffix('.pseudo.txt')
    try:
        text = pseudocode(read_csv(args.csv))
        with output.open('x', encoding='utf-8') as stream: stream.write(text)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc)+'\n')
    print(output)


if __name__ == '__main__': main()
