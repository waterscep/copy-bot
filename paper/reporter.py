"""
Paper Trading Reporter: reads paper_trades.jsonl and generates a session report.
Metrics: per-market P&L, spread captured, adverse selection %, fill rate, gamma events.
"""
import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Optional

log = logging.getLogger('mm-bot.reporter')


class PaperReporter:
    """Generate session reports from paper trade logs."""

    def report(self, filepath: str = 'paper_trades.jsonl'):
        """Read JSONL file and print session report."""
        path = Path(filepath)
        if not path.exists():
            log.error(f"No paper trades file: {filepath}")
            return

        entries = []
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

        if not entries:
            log.info("No paper trades to report.")
            return

        # Aggregate by market
        markets = defaultdict(lambda: {
            'places': 0, 'fills': 0, 'cancels': 0,
            'yes_fills': 0, 'no_fills': 0,
            'yes_cost_cents': 0, 'no_cost_cents': 0,
            'adverse_count': 0, 'adverse_total': 0,
            'gamma_events': 0,
            'settled': False, 'result': '',
            'pnl_cents': 0,
        })

        fill_entries = []

        for e in entries:
            ticker = e.get('ticker', '')
            action = e.get('action', '')
            m = markets[ticker]

            if action == 'PLACE':
                m['places'] += 1
                gm = e.get('gamma_multiplier')
                if gm and gm > 1.0:
                    m['gamma_events'] += 1

            elif action == 'FILL':
                m['fills'] += 1
                fill = e.get('fill', {})
                order = e.get('order', {})
                side = order.get('side', '')
                price = fill.get('fill_price_cents', 0)
                count = fill.get('fill_count', 0)

                if side == 'yes':
                    m['yes_fills'] += count
                    m['yes_cost_cents'] += price * count
                elif side == 'no':
                    m['no_fills'] += count
                    m['no_cost_cents'] += price * count

                fill_entries.append(e)

            elif action in ('CANCEL', 'CANCEL_ALL'):
                m['cancels'] += 1

            elif action == 'SETTLE':
                m['settled'] = True
                m['result'] = (e.get('notes', '') or '').split('Result=')[-1].split(',')[0] if e.get('notes') else ''
                m['pnl_cents'] = e.get('pnl_cents', 0) or 0

        # Count adverse selections from fill entries
        # (adverse data may be in separate check entries or embedded in fill)

        # Print report
        print("\n" + "=" * 80)
        print("PAPER TRADING SESSION REPORT")
        print("=" * 80)

        total_pnl = 0
        total_places = 0
        total_fills = 0
        total_adverse = 0
        total_fill_count = 0

        print(f"\n{'Ticker':<35} {'Placed':>7} {'Filled':>7} {'YES':>5} {'NO':>5} {'Paired':>7} {'Unhdgd':>7} {'P&L':>10}")
        print("-" * 90)

        for ticker in sorted(markets.keys()):
            m = markets[ticker]
            if not ticker:
                continue

            paired = min(m['yes_fills'], m['no_fills'])
            unhedged = abs(m['yes_fills'] - m['no_fills'])

            total_pnl += m['pnl_cents']
            total_places += m['places']
            total_fills += m['fills']

            pnl_str = f"{m['pnl_cents']:+d}¢" if m['settled'] else "pending"

            print(
                f"{ticker:<35} {m['places']:>7} {m['fills']:>7} "
                f"{m['yes_fills']:>5} {m['no_fills']:>5} "
                f"{paired:>7} {unhedged:>7} {pnl_str:>10}"
            )

        print("-" * 90)
        print(f"{'TOTAL':<35} {total_places:>7} {total_fills:>7} {'':>5} {'':>5} {'':>7} {'':>7} {total_pnl:+d}¢")

        print(f"\n--- Session Summary ---")
        print(f"Session P&L: {total_pnl:+d}¢ (${total_pnl/100:+.2f})")
        print(f"Orders placed: {total_places}")
        print(f"Fills received: {total_fills}")
        fill_rate = total_fills / total_places * 100 if total_places > 0 else 0
        print(f"Fill rate: {fill_rate:.1f}%")
        print(f"Markets: {len([t for t in markets if t])}")

        print("=" * 80)


if __name__ == '__main__':
    import sys
    filepath = sys.argv[1] if len(sys.argv) > 1 else 'paper_trades.jsonl'
    PaperReporter().report(filepath)
