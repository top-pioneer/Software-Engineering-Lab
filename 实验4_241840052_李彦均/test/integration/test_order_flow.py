import sys
from types import SimpleNamespace

import pytest

from mealdesk import __main__, ui
from mealdesk.domain import Address, BusinessError
from mealdesk.services import TakeoutService


def test_desktop_entry_checkout_delivery_and_persistence(tmp_path, monkeypatch):
    path = tmp_path / "orders.sqlite3"
    notices = []
    answers = iter([
        {"kind": "DELIVERY", "address": "校园宿舍", "contact": "顾客", "phone": "13800000000", "note": ""},
        {"result": "SUCCESS"},
    ])
    monkeypatch.setattr(sys, "argv", ["mealdesk", "--data", str(path)])
    monkeypatch.setattr(ui, "FormDialog", lambda *_: SimpleNamespace(result=next(answers)))
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr(ui.messagebox, "showinfo", lambda title, body, **kwargs: notices.append(title))

    class DesktopHarness:
        def __init__(self, service):
            self.service = service

        def mainloop(self):
            service = self.service
            try:
                customer = service.login("customer", "123456")
                merchant = service.login("merchant", "123456")
                courier = service.login("courier", "123456")
                admin = service.login("admin", "123456")
                view = SimpleNamespace(
                    service=service, session=customer, app=self,
                    dishes=SimpleNamespace(selected=lambda: {"id": 1}),
                    quantity=SimpleNamespace(get=lambda: "2"),
                )
                ui.CustomerView.add(view)
                ui.CustomerView.submit(view)
                [order] = service.orders(customer)
                assert (order["status"], order["total"]) == ("CREATED", 4800)
                assert service.db.one("SELECT available,locked FROM dishes WHERE id=1") == {
                    "available": 18, "locked": 2,
                }
                assert service.cart(customer) == []
                view.order_table = SimpleNamespace(selected=lambda: order)
                ui.CustomerView.pay(view)
                assert service.db.one("SELECT available,locked FROM dishes WHERE id=1") == {
                    "available": 18, "locked": 0,
                }
                order_id = order["id"]
                service.accept(merchant, order_id)
                service.ready(merchant, order_id)
                [task] = service.tasks(courier, hall=True)
                service.grab(courier, task["id"])
                with pytest.raises(BusinessError, match="须先确认取餐"):
                    service.deliver(courier, task["id"])
                service.pick_up(courier, task["id"])
                service.deliver(courier, task["id"])
                ui.CustomerView.receive(view)
                detail = service.order_detail(customer, order_id)
                assert (detail["order"]["status"], detail["items"][0]["unit_price"]) == ("COMPLETED", 2400)
                assert [row["action"] for row in detail["history"]] == [
                    "order.submit", "payment.attempt", "order.paid", "order.accepted", "order.ready",
                    "order.delivering", "delivery.pickup", "order.delivered", "order.completed",
                ]
                assert [(row["kind"], row["amount"]) for row in service.transactions(admin)] == [
                    ("完成", 4800), ("支付", 4800),
                ]
            finally:
                service.close()

    monkeypatch.setattr(ui, "TakeoutApp", DesktopHarness)
    __main__.main()
    assert notices == ["提交成功", "支付结果"]
    reopened = TakeoutService(path)
    try:
        customer = reopened.login("customer", "123456")
        assert [(row["status"], row["total"]) for row in reopened.orders(customer)] == [("COMPLETED", 4800)]
    finally:
        reopened.close()


def test_late_payment_keeps_balanced_ledger_after_restart(tmp_path):
    path = tmp_path / "late.sqlite3"
    service = TakeoutService(path, start=1000)
    try:
        customer = service.login("customer", "123456")
        service.add_cart(customer, 1)
        [order_id] = service.submit(customer, Address("校园宿舍", "顾客", "13800000000"))
        payment = service.pay(customer, order_id, result="PENDING")
        service.advance(service.rules.payment_timeout)
        assert service.order_detail(customer, order_id)["order"]["status"] == "CANCELLED"
    finally:
        service.close()

    reopened = TakeoutService(path)
    try:
        admin = reopened.login("admin", "123456")
        reopened.settle_pending(admin, payment["id"])
        reopened.settle_pending(admin, payment["id"])
        reopened.advance(reopened.rules.restore_buffer)
        assert reopened.order_detail(admin, order_id)["order"]["status"] == "REFUNDED"
        assert reopened.db.one("SELECT available,locked FROM dishes WHERE id=1") == {"available": 20, "locked": 0}
        ledger = [(row["kind"], row["amount"]) for row in reversed(reopened.transactions(admin))]
        assert ledger == [("支付", 2850), ("退款", -2850)]
    finally:
        reopened.close()
