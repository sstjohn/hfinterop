# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Written physical-layer performance requirements, and the bench channel each one maps to."""
from channel_filters import RATE
from interop_channel import PRESETS

FIELDS = ('id', 'rate', 'paths', 'multipath_ms', 'fading_bw_hz', 'snr_db', 'ber')


def _rows(*rows):
    """A row whose transcription is in doubt carries the doubt in `uncertain` and gets no verdict."""
    return tuple(dict(zip(FIELDS, row), uncertain=None) for row in rows)


TABLES = {
    'mil-std-188-110-serial': dict(
        standard='MIL-STD-188-110C w/Change 1',
        clause='5.3.2.5 Performance requirements; Table XVI, Serial (single-tone) mode minimum performance',
        conditions=('fixed-frequency operation at the maximum interleaving period; fading rows are two '
                    'independent, equal average power Rayleigh paths with the stated multipath spread and '
                    'two-sigma fading bandwidth, simulated per Appendix E'),
        snr_reference_hz=3000,
        interleave='maximum',
        rows=_rows(
            ('4800-fixed', 4800, '1 fixed', None, None, 17, 1e-3),
            ('4800-2ms-0.5hz', 4800, '2 fading', 2, .5, 27, 1e-3),
            ('2400-fixed', 2400, '1 fixed', None, None, 10, 1e-5),
            ('2400-2ms-1hz', 2400, '2 fading', 2, 1, 18, 1e-5),
            ('2400-2ms-5hz', 2400, '2 fading', 2, 5, 30, 1e-3),
            ('2400-5ms-1hz', 2400, '2 fading', 5, 1, 30, 1e-5),
            ('1200-2ms-1hz', 1200, '2 fading', 2, 1, 11, 1e-5),
            ('600-2ms-1hz', 600, '2 fading', 2, 1, 7, 1e-5),
            ('300-5ms-5hz', 300, '2 fading', 5, 5, 7, 1e-5),
            ('150-5ms-5hz', 150, '2 fading', 5, 5, 5, 1e-5),
            ('75-5ms-5hz', 75, '2 fading', 5, 5, 2, 1e-5),
        )),
}


def channel(row):
    """The bench model that matches the row's channel exactly, or None and the difference."""
    if row['paths'] == '1 fixed':
        return 'awgn/1', None
    for model, preset in PRESETS.items():
        if preset['delay_samples'] == row['multipath_ms']*RATE/1000 and preset['spread_hz'] == row['fading_bw_hz']:
            return model, None
    return None, (f'no bench preset has two equal paths {row["multipath_ms"]:g} ms apart '
                  f'with {row["fading_bw_hz"]:g} Hz fading bandwidth')


def requirement(table, row_id):
    """The row with its table's citation and bench channel."""
    if table not in TABLES:
        raise ValueError(f'unknown requirement table {table!r}; tables: {", ".join(TABLES)}')
    spec = TABLES[table]
    for row in spec['rows']:
        if row['id'] == row_id:
            model, difference = channel(row)
            return dict(row, table=table, standard=spec['standard'], clause=spec['clause'],
                        snr_reference_hz=spec['snr_reference_hz'], interleave=spec['interleave'],
                        model=model, difference=difference)
    raise ValueError(f'{table} has no row {row_id!r}; rows: {", ".join(r["id"] for r in spec["rows"])}')


def requirements(table):
    return [requirement(table, row['id']) for row in TABLES[table]['rows']]
