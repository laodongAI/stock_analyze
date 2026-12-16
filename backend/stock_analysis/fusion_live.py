# -*- coding: utf-8 -*-
"""Compatibility facade for the V1 fusion paper ledger.

The SQL, transaction, cash-accounting, fill and position/FIFO implementation lives
in Infrastructure. Existing imports remain valid during the migration window.
"""
from stock_analysis import store  # noqa: F401
from infrastructure.repositories.fusion_paper_ledger import *  # noqa: F403
from infrastructure.repositories.fusion_paper_ledger import (
    _record_paper_order_event,
    _connect,
    _finite,
    _exchange_local_day,
    log,
)  # noqa: F401
