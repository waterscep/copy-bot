import json
import logging
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from models.types import PaperTradeLog, Order, Fill, BookSnapshot, InventoryState


# Configure structured logging
def setup_logging(level=logging.INFO):
    formatter = logging.Formatter(
        '%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        datefmt='%H:%M:%S'
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(handler)
    return root


log = logging.getLogger('mm-bot')


class PaperTradeWriter:
    """Writes paper trade entries to a JSONL file."""

    def __init__(self, filepath: str):
        self._path = Path(filepath)
        self._file = open(self._path, 'a')
        log.info(f"Paper trade log: {self._path.absolute()}")

    def log_action(
        self,
        action: str,
        ticker: str,
        exchange_ts: float,
        order: Optional[Order] = None,
        fill: Optional[Fill] = None,
        book: Optional[BookSnapshot] = None,
        inventory: Optional[InventoryState] = None,
        oracle_price: Optional[float] = None,
        gamma_multiplier: Optional[float] = None,
        pnl_cents: Optional[int] = None,
        notes: Optional[str] = None,
    ):
        entry = PaperTradeLog(
            exchange_timestamp=exchange_ts,
            local_timestamp=time.time(),
            action=action,
            ticker=ticker,
            order=asdict(order) if order else None,
            fill={
                'fill_price_cents': fill.fill_price_cents,
                'fill_count': fill.fill_count,
                'mid_at_fill': fill.mid_at_fill,
                'simulated': fill.simulated,
            } if fill else None,
            book_snapshot=asdict(book) if book else None,
            inventory=asdict(inventory) if inventory else None,
            oracle_price=oracle_price,
            gamma_multiplier=gamma_multiplier,
            pnl_cents=pnl_cents,
            notes=notes,
        )
        line = json.dumps(asdict(entry), default=str)
        self._file.write(line + '\n')
        self._file.flush()

        # Also log to console
        prefix = f"[PAPER] {action}"
        if order:
            log.info(f"{prefix} {order.side} {order.action} {order.count}x @ {order.price_cents}\u00a2 on {ticker}")
        elif fill:
            log.info(f"{prefix} {fill.order.side} {fill.fill_count}x @ {fill.fill_price_cents}\u00a2 on {ticker}")
        else:
            log.info(f"{prefix} {ticker}" + (f" | {notes}" if notes else ""))

    def close(self):
        self._file.close()
