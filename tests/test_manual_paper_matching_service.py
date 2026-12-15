from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd

from application.services.manual_paper_matching import ManualPaperMatchingService
from api.v1.routers.manual_paper import manual_order_match, manual_stop_event_ack


class FakeLedger:
    def __init__(self, orders=None, stops=None):
        self.orders = list(orders or [])
        self.stops = list(stops or [])
        self.events = []
        self.fills = []

    def list_pending_manual_orders(self, account_id=None):
        self.events.append("orders")
        return self.orders

    def get_order_fill_cursor(self, order_id):
        return None

    def list_active_manual_stops(self):
        self.events.append("stops")
        return [stop for stop in self.stops if stop["status"] in ("active", "triggered")]

    def advance_manual_stop_cursor(self, stop_id, bar_at):
        self.events.append(("cursor", stop_id, bar_at))
        for stop in self.stops:
            if stop["stop_id"] == stop_id:
                stop["last_checked_at"] = bar_at
        return True

    def trigger_manual_stop(self, stop_id, bar_at):
        self.events.append(("trigger", stop_id, bar_at))
        for stop in self.stops:
            if stop["stop_id"] == stop_id:
                newly = stop["status"] != "triggered"
                stop["status"] = "triggered"
                return {"triggered": newly, "stop_id": stop_id}
        return {"triggered": False, "reason": "inactive"}

    def apply_manual_order_fill(self, **kwargs):
        self.events.append(("order_fill", kwargs["order_id"], kwargs["bar_at"]))
        order = next(item for item in self.orders if item["order_id"] == kwargs["order_id"])
        plan = kwargs["fill_calculator"](order, None)
        if not plan.get("filled"):
            return plan
        result = {"filled": True, "status": "filled", "order_id": kwargs["order_id"],
                  "bar_at": kwargs["bar_at"], **plan}
        self.fills.append(result)
        return result

    def apply_manual_stop_fill(self, **kwargs):
        self.events.append(("stop_fill", kwargs["stop_id"], kwargs["bar_at"]))
        stop = next(item for item in self.stops if item["stop_id"] == kwargs["stop_id"])
        plan = kwargs["fill_calculator"](stop, stop["position"])
        if not plan.get("filled"):
            return plan
        stop["status"] = "filled"
        stop["last_checked_at"] = kwargs["bar_at"]
        return {"filled": True, "status": "filled", "stop_loss": True,
                "quantity": plan["quantity"], "stop_id": kwargs["stop_id"],
                "bar_at": kwargs["bar_at"], **plan}

    def expire_order(self, order_id):
        self.events.append(("expire", order_id))
        return {"status": "expired"}


def _cost():
    return SimpleNamespace(
        slippage=0.001, commission=0.0001, min_commission=1.0,
        stamp_tax_sell=0.0005,
    )


def _bar(at, *, open_=99, high=101, low=98, volume=100):
    return {
        "datetime": at, "open": open_, "high": high, "low": low, "volume": volume,
        "volume_source": "exchange", "volume_unit": "lots",
        "volume_mode": "bar", "volume_period": "1",
    }


def test_matching_excludes_signal_bar_and_delegates_precomputed_fill():
    signal = "2026-12-15T09:30:00+08:00"
    thin_bar = "2026-12-15T09:31:00+08:00"
    later = "2026-12-15T09:32:00+08:00"
    ledger = FakeLedger(orders=[{
        "order_id": "o1", "account_id": "a1", "code": "123001", "side": "BUY",
        "limit_price": 100.0, "requested_quantity": 100, "filled_quantity": 0,
        "reserved_cash": 10100, "reserved_quantity": 0, "signal_at": signal,
        "expires_at": "2026-12-15T10:00:00+08:00", "stop_price": 95.0,
    }])
    service = ManualPaperMatchingService(
        # Provider order is deliberately scrambled; matching must be chronological.
        ledger, lambda code, period: pd.DataFrame([
            _bar(later), _bar(thin_bar, volume=10), _bar(signal),
        ]),
        lambda metadata, period: {"trusted": True}, _cost(),
        clock=lambda: datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc),
    )

    result = service.match_pending(period="1", max_participation=0.05)

    assert result["filled_count"] == 1
    assert len(ledger.fills) == 1
    assert ledger.fills[0]["bar_at"] == later
    assert ledger.fills[0]["quantity"] == 50
    # Preserve the current V1 fee formula exactly during this migration.
    gross = ledger.fills[0]["price"] * ledger.fills[0]["quantity"]
    expected_fee = max(gross * _cost().commission, _cost().min_commission)
    expected_fee += gross * _cost().stamp_tax_sell
    assert ledger.fills[0]["fee"] == expected_fee
    assert [event for event in ledger.events if isinstance(event, tuple) and event[0] == "order_fill"] == [
        ("order_fill", "o1", later)
    ]


def test_stop_trigger_precedes_order_scan_and_invalid_volume_does_not_undo_trigger():
    at = "2026-12-15T09:31:00+08:00"
    later = "2026-12-15T09:32:00+08:00"
    ledger = FakeLedger(stops=[{
        "stop_id": "s1", "parent_order_id": "o1", "account_id": "a1",
        "code": "123001", "stop_price": 98.0, "requested_quantity": 10,
        "filled_quantity": 0, "status": "active", "last_checked_at": None,
        "position": {"quantity": 10, "average_cost": 100.0, "entry_fee": 1.0},
    }])
    first_bar = _bar(at, low=97)
    first_bar["volume_source"] = "untrusted"
    second_bar = _bar(later, low=99)
    service = ManualPaperMatchingService(
        ledger, lambda code, period: pd.DataFrame([first_bar, second_bar]),
        lambda metadata, period: {
            "trusted": metadata["volume_source"] != "untrusted",
            "reason": "volume not trusted",
        },
        _cost(),
        clock=lambda: datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc),
    )

    result = service.match_pending(period="1")

    assert result["stop_loss"]["triggered_count"] == 1
    assert result["stop_loss"]["filled_count"] == 1
    assert result["stop_loss"]["warnings"][0]["reason"] == "volume not trusted"
    assert any(isinstance(event, tuple) and event[0] == "trigger" for event in ledger.events)
    assert ("cursor", "s1", at) in ledger.events
    assert ("stop_fill", "s1", later) in ledger.events



def test_manual_matching_api_uses_injected_application_service():
    class CapturingService:
        def __init__(self):
            self.args = None

        def match_pending(self, *args):
            self.args = args
            return {"filled_count": 3, "fills": []}

    service = CapturingService()
    result = manual_order_match(
        body={"account_id": "a1", "period": "5", "max_participation": 0.1},
        matching_service=service,
    )
    assert result == {"filled_count": 3, "fills": []}
    assert service.args == ("a1", "5", 0.1)



def test_manual_stop_event_ack_api_is_account_scoped_and_idempotent():
    class CapturingLedger:
        def __init__(self):
            self.calls = []

        def acknowledge_manual_stop_event(self, event_id, account_id=None):
            self.calls.append((event_id, account_id))
            return len(self.calls) == 1

    ledger = CapturingLedger()
    first = manual_stop_event_ack(
        event_id="event-1", account_id="account-1", ledger_repository=ledger,
    )
    second = manual_stop_event_ack(
        event_id="event-1", account_id="account-1", ledger_repository=ledger,
    )

    assert first == {"event_id": "event-1", "acknowledged": True}
    assert second == {"event_id": "event-1", "acknowledged": False}
    assert ledger.calls == [
        ("event-1", "account-1"), ("event-1", "account-1"),
    ]
