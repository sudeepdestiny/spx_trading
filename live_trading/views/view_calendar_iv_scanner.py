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
from calendar_iv_ibkr import CaptureError, capture
from calendar_iv_context import ContextError, check_context, relative_to_expiries

DEMOS = {'AAPL and MSFT examples': VIEW_DIR / 'calendar_iv_equity_demo.json',
         'Synthetic scanner QA': VIEW_DIR / 'calendar_iv_demo_snapshot.json'}
RECORDED = 'Saved JSON snapshot'
LIVE = 'IBKR live capture (local)'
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


def snapshot_settings() -> tuple[str, Any, Settings]:
    with st.sidebar:
        st.header('Scan settings')
        source = st.radio('Data source', [*DEMOS, RECORDED, LIVE])
        upload = None if source != RECORDED else st.file_uploader('Snapshot JSON', type='json', max_upload_size=MAX_UPLOAD_MB)
        option_side = st.selectbox('Option type', list(RIGHTS))
        front = st.number_input('Front target (days)', min_value=1, max_value=1095, value=21)
        back = st.number_input('Back target (days)', min_value=2, max_value=1095, value=49)
        tolerance = st.number_input('Tolerance per leg (days)', min_value=0, max_value=365, value=10)
        with st.expander('Quote and history checks'):
            age = st.number_input('Maximum quote age at capture (seconds)', 0, 3600, 90)
            skew = st.number_input('Maximum timestamp skew (seconds)', 0, 3600, 15)
            flat = st.number_input('Flat band (± IV points)', 0.0, 100.0, 0.10, step=0.05)
            minimum = st.number_input('Minimum IV rank history (days)', 2, 252, 126)
            allow = False if source != RECORDED else st.checkbox('Include labelled delayed or frozen quotes')
        st.caption('Quote checks use the snapshot time, not the current time.')
    if front >= back or skew > age:
        st.error('Back target must be greater than front target, and timestamp skew cannot exceed maximum quote age.')
        st.stop()
    return source, upload, Settings(front, back, tolerance, age, skew, flat, minimum, RIGHTS[option_side], allow)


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


def earnings_for(context: dict[str, Any] | None, symbol: str) -> list[dict[str, Any]]:
    if not context or symbol not in context['tickers']:
        return []
    return [r for r in context['tickers'][symbol]['earnings'] if r['date'] >= context['checked_on']]


def earnings_cell(context: dict[str, Any] | None, pair: dict[str, Any]) -> str:
    rows = earnings_for(context, pair['symbol'])
    if not rows:
        return 'Not supplied'
    item = rows[0]
    status = 'est.' if item['status'] == 'estimate' else 'confirmed'
    location = relative_to_expiries(item['date'], pair)
    suffix = ' · between' if location == 'Between the matched expiries' else ' · on expiry' if location.startswith('On an expiry') else ''
    return f'{item["date"]:%b %d} ({status}){suffix}'


def show_context(context: dict[str, Any] | None, pair: dict[str, Any] | None) -> None:
    if not context or not context['tickers']:
        st.info('No sourced earnings or news were supplied for this snapshot.')
        return
    entries = context['tickers']
    if pair:
        symbol = pair['symbol']
        if symbol not in entries:
            st.info('No sourced earnings or news were supplied for this ticker.')
            return
    else:
        symbol = st.selectbox('Ticker context', sorted(entries))
    st.caption(f'Context checked {context["checked_on"]:%b %d, %Y}. Curated links only, not a live or complete news feed. Earnings dates can change.')
    earnings, news = st.columns(2)
    with earnings:
        st.subheader('Upcoming earnings')
        upcoming = earnings_for(context, symbol)
        if not upcoming:
            st.text('No upcoming date supplied.')
        for i, item in enumerate(upcoming):
            with st.container(border=True):
                st.markdown('**Estimate · not issuer-confirmed**' if item['status'] == 'estimate' else '**Issuer-confirmed in supplied context**')
                st.text(f'{item["date"]:%b %d, %Y} · {item["session"]}')
                st.text(item['title'])
                relation = relative_to_expiries(item['date'], pair)
                if relation == 'Between the matched expiries':
                    st.warning(relation)
                else:
                    st.caption(relation)
                st.link_button(f'Check {item["source"]}', item['url'], key=f'earnings-{symbol}-{i}')
    with news:
        st.subheader('Company news')
        if not entries[symbol]['news']:
            st.text('No items supplied.')
        for i, item in enumerate(entries[symbol]['news']):
            with st.container(border=True):
                st.caption(f'{item["date"]:%b %d, %Y}')
                st.text(item['title'])
                st.link_button(f'Read {item["source"]}', item['url'], key=f'news-{symbol}-{i}')


def live_document(settings: Settings) -> dict[str, Any]:
    st.info('One-shot capture of live data, then disconnect. Requests use 127.0.0.1 only. Nothing is sent until you click Capture.')
    st.caption('US stocks and ETFs only, regular hours. Verify live stock and option entitlements and spare quote lines. Do not start a second IBKR login or change production Gateway settings.')
    with st.form('ibkr-live'):
        tickers = st.text_input('US equity watchlist', value='AAPL, MSFT', help='Up to five symbols. SPX/SPXW need a separate index-options collector.')
        port = st.number_input('IBKR API port', min_value=0, max_value=65535, value=0, help='Use the port shown in your already-authorized local TWS or Gateway. 0 is unset.')
        client_id = st.number_input('Allocated non-master API client ID', min_value=0, max_value=2147483647, value=0, help='Pick an unused, nonzero ID that is not the Gateway Master Client ID. The scanner does not allocate or retry IDs.')
        authorized = st.checkbox('This is my authorized local API route. The client ID is unused and non-master, with five spare market-data lines.')
        submitted = st.form_submit_button('Capture live IBKR quotes', type='primary')
    if submitted:
        st.session_state.pop('ibkr_snapshot', None)
        if not authorized or not port or not client_id:
            st.error('Confirm the authorized route, enter the actual API port and assign a nonzero, unused, non-master client ID.')
            st.stop()
        try:
            with st.spinner('Capturing one symbol at a time. Bounded to about 2½ minutes.'):
                doc = capture(tickers, port, client_id, settings)
            doc['ticker_context'] = json.loads((VIEW_DIR / 'calendar_iv_equity_context.json').read_text(encoding='utf-8'))
            st.session_state['ibkr_snapshot'] = (doc, settings)
        except (CaptureError, OSError, ValueError) as exc:
            st.error(str(exc) if isinstance(exc, CaptureError) else 'The local IBKR capture could not complete. Check the API port and session; no retry ran.')
            st.stop()
    if 'ibkr_snapshot' not in st.session_state:
        st.stop()
    doc, used_settings = st.session_state['ibkr_snapshot']
    if used_settings != settings:
        st.warning('Scan settings changed. Click Capture again to request a new set of contracts.')
        st.stop()
    st.success('Showing the saved result of the last capture, not a streaming display. All quote and IV timestamps are local receipt times.')
    return doc


def main() -> None:
    st.set_page_config(page_title='Calendar IV Scanner', layout='wide')
    st.title('Calendar IV Scanner')
    st.caption('Watchlist term structure · Same strike and option type across two expiries')
    source, upload, settings = snapshot_settings()
    demo = source in DEMOS
    if source == 'AAPL and MSFT examples':
        st.info('Fictional AAPL and MSFT quotes. Earnings estimates and news links are dated separately. No live feed.')
    elif demo:
        st.info('Synthetic QA. Quotes, symbols and events are fictional. No broker connection.')
    elif source == RECORDED:
        st.warning('Offline snapshot only. Data is not live now, even if a quote was marked live at capture.')
        if upload is None:
            st.info('Choose a version 1 JSON snapshot in Scan settings. Keep real market data out of GitHub.')
            st.stop()
    live_doc = live_document(settings) if source == LIVE else None
    try:
        if upload is not None and upload.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise ValueError('The snapshot exceeds the upload limit.')
        doc = live_doc if source == LIVE else json.loads(DEMOS[source].read_bytes() if demo else upload.getvalue())
        rows = scan(OfflineSnapshot(doc), settings)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        st.error('Could not scan this snapshot. Check the version 1 JSON format, timestamps and duplicate keys against the scanner README.')
        st.stop()
    if not demo and doc['source_kind'] == 'synthetic':
        st.info('The uploaded snapshot is labelled synthetic.')
    try:
        context = check_context(doc.get('ticker_context'))
    except ContextError:
        context = None
        st.warning('Ticker context was ignored because it did not match the optional context schema. Quotes are unaffected.')
    # scan validated the ISO timestamp; format that parsed value rather than rendering raw input.
    if source == LIVE:
        st.caption(f'Batch completed: {doc["as_of"]} · symbol capture times are in Pair details')
    elif rows:
        st.caption(f'Snapshot captured: {rows[0]["snapshot_at"]}')
    compared = [r for r in rows if r['status'] == 'compared']
    skipped = [r for r in rows if r['status'] == 'skipped']
    preflight_skips = doc.get('capture_skips', []) if source == LIVE else []
    with st.container(horizontal=True, horizontal_alignment='distribute'):
        st.metric('Symbols in scan', len({r['symbol'] for r in rows + preflight_skips}), width='content')
        st.metric('Pairs compared', len(compared), width='content')
        st.metric('Rows skipped', len(skipped) + len(preflight_skips), width='content')
    st.subheader('Expiry comparisons')
    st.caption('Gap = front IV minus back IV, in percentage points. Backwardation, contango and flat describe the pair, not a trade signal. Scroll the table for more columns.')
    if compared:
        table = [{
            'Symbol': r['symbol'], 'Type': SIDES[r['right']], 'Strike': r['strike'],
            'Front IV': r['front_iv_pct'], 'Back IV': r['back_iv_pct'],
            'Gap': r['front_minus_back_iv_pp'], 'Curve': r['term_structure'].capitalize(),
            **({'Next earnings': earnings_cell(context, r)} if context else {}),
            'IV rank': r['iv_rank'], 'Event coverage': r['event_status'].capitalize(),
            'State at capture': r['front_state'], 'Series': r['series'],
        } for r in compared]
        st.dataframe(table, hide_index=True, width='stretch', column_config={
            'Front IV': st.column_config.NumberColumn(format='%.2f%%'),
            'Back IV': st.column_config.NumberColumn(format='%.2f%%'),
            'Gap': st.column_config.NumberColumn('Gap (pp)', format='%+.2f'),
            'IV rank': st.column_config.NumberColumn(format='%.2f'),
        })
        selected = st.selectbox('Inspect a matched pair', list(range(len(compared))),
            format_func=lambda i: f'{compared[i]["symbol"]} / {compared[i]["series"]} · '
                                  f'{SIDES[compared[i]["right"]]} · {compared[i]["strike"]}')
        pair = compared[selected]
        default_tab = 'Earnings & news' if context else 'Pair details'
        detail_tab, context_tab = st.tabs(['Pair details', 'Earnings & news'], default=default_tab)
        with detail_tab:
            show_details(pair)
        with context_tab:
            show_context(context, pair)
    else:
        st.info('No pairs passed the scan. Check the inputs, DTE bands and skipped rows.')
        show_context(context, None)
    if preflight_skips:
        with st.expander(f'Capture skips ({len(preflight_skips)})', expanded=True):
            st.dataframe([{'Symbol': r['symbol'], 'Reason': r['reason']} for r in preflight_skips], hide_index=True, width='stretch')
    if skipped:
        with st.expander(f'Skipped rows ({len(skipped)})'):
            st.dataframe([
                {'Symbol': r['symbol'], 'Series': r['series'], 'Type': SIDES[r['right']], 'Reason': r['reason']}
                for r in skipped
            ], hide_index=True, width='stretch')
    if rows or preflight_skips:
        skipped_export = [dict(symbol=r['symbol'], status='capture skipped', reason=r['reason']) for r in preflight_skips]
        st.download_button('Download scan CSV', export_csv(rows + skipped_export), 'calendar_iv_scan.csv', 'text/csv', on_click='ignore')


if __name__ == '__main__':
    main()
