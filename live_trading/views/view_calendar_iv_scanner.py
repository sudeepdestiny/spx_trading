"""Read-only Streamlit view of Calendar IV scanner results from saved JSON."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from io import StringIO
import json
from pathlib import Path
import sys
from typing import Any

import streamlit as st

VIEW_DIR = Path(__file__).resolve().parent
if str(VIEW_DIR) not in sys.path:
    sys.path.insert(0, str(VIEW_DIR))
from calendar_iv_scanner import Settings, csv_value, scan

DEMO = VIEW_DIR / 'calendar_iv_demo_snapshot.json'
MAX_UPLOAD_MB = 5
RIGHTS = {'Calls and puts': 'both', 'Calls': 'C', 'Puts': 'P'}
SIDES = {'C': 'Call', 'P': 'Put'}


@dataclass(frozen=True)
class OfflineSnapshot:
    document: dict[str, Any]

    def read(self) -> dict[str, Any]:
        return self.document


def export_csv(rows: list[dict[str, Any]]) -> str:
    out = StringIO(newline='')
    fields = list(dict.fromkeys(key for row in rows for key in row))
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow({key: csv_value(val) for key, val in row.items()})
    return out.getvalue()


def snapshot_settings() -> tuple[bool, Any, Settings]:
    with st.sidebar:
        st.header('Scan settings')
        source = st.radio('Data source', ['Synthetic demo', 'Saved JSON snapshot'])
        demo = source == 'Synthetic demo'
        upload = None if demo else st.file_uploader('Snapshot JSON', type='json', max_upload_size=MAX_UPLOAD_MB)
        option_side = st.selectbox('Option type', list(RIGHTS))
        front = st.number_input('Front target (days)', min_value=1, max_value=1095, value=21)
        back = st.number_input('Back target (days)', min_value=2, max_value=1095, value=49)
        tolerance = st.number_input('Tolerance per leg (days)', min_value=0, max_value=365, value=10)
        with st.expander('Quote and history checks'):
            age = st.number_input('Maximum quote age at capture (seconds)', 0, 3600, 90)
            skew = st.number_input('Maximum timestamp skew (seconds)', 0, 3600, 15)
            flat = st.number_input('Flat band (± IV points)', 0.0, 100.0, 0.10, step=0.05)
            minimum = st.number_input('Minimum IV rank history (days)', 2, 252, 126)
            allow = False if demo else st.checkbox('Include labelled delayed or frozen quotes')
        st.caption('Quote checks use the snapshot time, not the current time.')
    if front >= back or skew > age:
        st.error('Back target must be greater than front target, and timestamp skew cannot exceed maximum quote age.')
        st.stop()
    return demo, upload, Settings(front, back, tolerance, age, skew, flat, minimum, RIGHTS[option_side], allow)


def show_details(row: dict[str, Any]) -> None:
    front, back = st.columns(2)
    for col, leg, label in ((front, 'front', 'Front leg'), (back, 'back', 'Back leg')):
        with col:
            st.metric(label + ' IV', f'{row[f"{leg}_iv_pct"]:.2f}%')
            st.text(f'{row[f"{leg}_expiry"]} · {row[f"{leg}_dte"]} DTE')
            st.text(f'Bid {row[f"{leg}_bid"]:.2f} | Ask {row[f"{leg}_ask"]:.2f}')
    with st.expander('Quote timestamps and IV basis'):
        st.text(f'Snapshot: {row["snapshot_at"]}')
        st.text(f'Front bid/ask: {row["front_quote_at"]} | IV: {row["front_iv_at"]}')
        st.text(f'Back bid/ask: {row["back_quote_at"]} | IV: {row["back_iv_at"]}')
        st.text(f'IV basis: {row["iv_basis"]}')
    st.markdown('**Events in the expiry window**')
    st.text(f'Coverage: {row["event_status"]}')
    if row['event_source']:
        st.text(f'Source: {row["event_source"]}')
    for event in row['events']:
        boundary = ' (expiry boundary; check event and settlement times)' if event['boundary'] else ''
        st.text(f'{event["date"]} | {event["name"]}{boundary}')
    rank = row['iv_rank']
    st.markdown('**Underlying IV rank**')
    if rank is None:
        st.text(f'Unavailable: {row["rank_status"]}')
    else:
        st.text(f'{rank:.2f} / 100 · {row["rank_observations"]} prior daily readings')
        st.text(f'Benchmark: {row["rank_benchmark"]}')


def main() -> None:
    st.set_page_config(page_title='Calendar IV Scanner', layout='wide')
    st.title('Calendar IV Scanner')
    st.caption('Watchlist term structure · Same strike and option type across two expiries')
    demo, upload, settings = snapshot_settings()
    if demo:
        st.info('Synthetic demo. Quotes, symbols and events are fictional. No broker connection.')
    else:
        st.warning('Offline snapshot only. Data is not live now, even if a quote was marked live at capture.')
        if upload is None:
            st.info('Choose a version 1 JSON snapshot in Scan settings. Keep real market data out of GitHub.')
            st.stop()
    try:
        if upload is not None and upload.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise ValueError('The snapshot exceeds the upload limit.')
        raw = DEMO.read_bytes() if demo else upload.getvalue()
        doc = json.loads(raw)
        rows = scan(OfflineSnapshot(doc), settings)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        st.error('Could not scan this snapshot. Check the version 1 JSON format, timestamps and duplicate keys against the scanner README.')
        st.stop()
    if not demo and doc['source_kind'] == 'synthetic':
        st.info('The uploaded snapshot is labelled synthetic.')
    # scan validated the ISO timestamp; format that parsed value rather than rendering raw input.
    if rows:
        st.caption(f'Snapshot captured: {rows[0]["snapshot_at"]}')
    compared = [r for r in rows if r['status'] == 'compared']
    skipped = [r for r in rows if r['status'] == 'skipped']
    with st.container(horizontal=True, horizontal_alignment='distribute'):
        st.metric('Symbols in scan', len({r['symbol'] for r in rows}), width='content')
        st.metric('Pairs compared', len(compared), width='content')
        st.metric('Rows skipped', len(skipped), width='content')
    st.subheader('Expiry comparisons')
    st.caption('Gap = front IV minus back IV, in percentage points. Backwardation, contango and flat describe the pair, not a trade signal. Scroll the table for more columns.')
    if compared:
        table = [{
            'Symbol': r['symbol'], 'Type': SIDES[r['right']], 'Strike': r['strike'],
            'Front IV': r['front_iv_pct'], 'Back IV': r['back_iv_pct'],
            'Gap': r['front_minus_back_iv_pp'], 'Curve': r['term_structure'].capitalize(),
            'IV rank': r['iv_rank'], 'Event coverage': r['event_status'].capitalize(),
            'State at capture': r['front_state'], 'Series': r['series'],
        } for r in compared]
        st.dataframe(table, hide_index=True, width='stretch', column_config={
            'Front IV': st.column_config.NumberColumn(format='%.2f%%'),
            'Back IV': st.column_config.NumberColumn(format='%.2f%%'),
            'Gap': st.column_config.NumberColumn('Gap (pp)', format='%+.2f'),
            'IV rank': st.column_config.NumberColumn(format='%.2f'),
        })
        st.subheader('Pair details')
        selected = st.selectbox('Inspect a matched pair', list(range(len(compared))),
            format_func=lambda i: f'{compared[i]["symbol"]} / {compared[i]["series"]} · '
                                  f'{SIDES[compared[i]["right"]]} · {compared[i]["strike"]}')
        show_details(compared[selected])
    else:
        st.info('No pairs passed the scan. Check the inputs, DTE bands and skipped rows.')
    if skipped:
        with st.expander(f'Skipped rows ({len(skipped)})'):
            st.dataframe([
                {'Symbol': r['symbol'], 'Series': r['series'], 'Type': SIDES[r['right']], 'Reason': r['reason']}
                for r in skipped
            ], hide_index=True, width='stretch')
    if rows:
        st.download_button('Download scan CSV', export_csv(rows), 'calendar_iv_scan.csv', 'text/csv', on_click='ignore')


if __name__ == '__main__':
    main()
