"""应用服务：鉴权、目录、购物车、订单、支付、配送与运营。

所有公开写操作在数据库事务中运行。界面和测试共享同一组业务入口。
"""

from __future__ import annotations

from functools import wraps
from hashlib import pbkdf2_hmac, sha256
import hmac
import json
from pathlib import Path
import secrets
import time

from mealdesk.domain import (
    Address,
    BusinessError,
    DeliveryType,
    DishStatus,
    DuplicateOrder,
    Order,
    OrderStatus,
    PERMISSIONS,
    PriceBreakdown,
    Role,
    Rules,
    Session,
    ShopStatus,
    User,
    money,
    nonblank,
    positive_int,
)
from mealdesk.storage import Database

def atomic(method):
    """事务装饰器；内部组合流程使用私有方法，避免嵌套 BEGIN。"""

    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.db.transaction():
            return method(self, *args, **kwargs)

    return wrapped

class SimulatedPaymentGateway:
    """可注入结果的本地模拟网关。"""

    RESULTS = {"SUCCESS", "FAILED", "PENDING"}

    def charge(self, result: str) -> str:
        if result not in self.RESULTS:
            raise BusinessError("未知模拟支付结果")
        return result

class TakeoutService:
    """桌面进程的服务入口，数据库持久保存业务状态与定时任务。"""

    def __init__(self, path=":memory:", rules: Rules | None = None, start=None):
        self.db = Database(path)
        self.rules = rules or Rules()
        self.gateway = SimulatedPaymentGateway()
        self.sessions: dict[str, Session] = {}
        with self.db.transaction():
            self.db.execute(
                "INSERT OR IGNORE INTO settings(key,value) VALUES('clock',?)",
                (str(time.time() if start is None else start),),
            )
            if not self.db.one("SELECT id FROM users LIMIT 1"):
                self._seed()

    def close(self):
        self.sessions.clear()
        self.db.close()

    def now(self) -> float:
        return float(self.db.one("SELECT value FROM settings WHERE key='clock'")["value"])

    @staticmethod
    def _hash(password: str, salt: str) -> str:
        return pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120000).hex()

    def _seed(self):
        accounts = [
            ("customer", "演示顾客", ["CUSTOMER"]),
            ("customer2", "演示顾客2", ["CUSTOMER"]),
            ("merchant", "饭香小馆店主", ["MERCHANT"]),
            ("merchant2", "茶间店主", ["MERCHANT"]),
            ("courier", "演示配送员", ["COURIER"]),
            ("courier2", "演示配送员2", ["COURIER"]),
            ("admin", "平台管理员", ["ADMIN"]),
            ("multi", "多角色集成", ["CUSTOMER", "COURIER"]),
        ]
        for account, name, roles in accounts:
            salt = secrets.token_hex(16)
            self.db.execute(
                "INSERT INTO users(account,name,salt,password_hash,roles,online) " "VALUES(?,?,?,?,?,?)",
                (
                    account,
                    name,
                    salt,
                    self._hash("123456", salt),
                    json.dumps(roles),
                    int("COURIER" in roles),
                ),
            )
        self.db.execute(
            "INSERT INTO shops(owner_id,name,address) VALUES(3,'饭香小馆','校园东门')",
        )
        self.db.execute(
            "INSERT INTO shops(owner_id,name,address) VALUES(4,'茶间','校园西门')",
        )
        for shop_id, name in [(1, "主食"), (1, "小菜"), (2, "茶饮")]:
            self.db.execute("INSERT INTO categories(shop_id,name) VALUES(?,?)", (shop_id, name))
        dishes = [
            (1, 1, "香菇鸡肉饭", 2400, "ON_SALE", 20),
            (1, 1, "番茄牛腩饭", 3200, "ON_SALE", 15),
            (1, 2, "凉拌黄瓜", 800, "ON_SALE", 30),
            (1, 2, "季节小菜", 600, "OFF_SHELF", 10),
            (2, 3, "茉莉奶茶", 1600, "ON_SALE", 20),
            (2, 3, "柠檬茶", 1200, "ON_SALE", 25),
            (2, 3, "限定果茶", 2200, "SOLD_OUT", 0),
        ]
        for values in dishes:
            self.db.execute(
                "INSERT INTO dishes(shop_id,category_id,name,price,status,available) " "VALUES(?,?,?,?,?,?)",
                values,
            )
        self._log(None, "seed", None, "创建实验演示数据")

    @staticmethod
    def _user(row: dict) -> User:
        return User(
            row["id"],
            row["account"],
            row["name"],
            tuple(Role[item] for item in json.loads(row["roles"])),
            bool(row["enabled"]),
            row["credit"],
        )

    def login(self, account: str, password: str) -> Session:
        row = self.db.one("SELECT * FROM users WHERE account=?", (account.strip(),))
        if row is None or not hmac.compare_digest(
            self._hash(password, row["salt"]),
            row["password_hash"],
        ):
            raise BusinessError("账号或密码错误")
        if not row["enabled"]:
            raise BusinessError("账号已禁用")
        user = self._user(row)
        session = Session(secrets.token_urlsafe(32), user.user_id, user.roles[0])
        self.sessions[session.token] = session
        return session

    def logout(self, session: Session):
        self.sessions.pop(session.token, None)

    def current_user(self, session: Session) -> User:
        if self.sessions.get(session.token) != session:
            raise BusinessError("会话已失效，请重新登录")
        row = self.db.one("SELECT * FROM users WHERE id=?", (session.user_id,))
        if row is None or not row["enabled"]:
            raise BusinessError("账号不可用")
        user = self._user(row)
        if session.role not in user.roles:
            raise BusinessError("当前角色已被撤销")
        return user

    def switch_role(self, session: Session, role: Role) -> Session:
        user = self.current_user(session)
        if role not in user.roles:
            raise BusinessError("账号未获得此角色")
        self.logout(session)
        result = Session(secrets.token_urlsafe(32), user.user_id, role)
        self.sessions[result.token] = result
        return result

    def require(self, session: Session, permission: str):
        self.current_user(session)
        if permission not in PERMISSIONS[session.role]:
            raise BusinessError(f"{session.role.value}没有执行该操作的权限")

    def _log(self, operator, action, order_id, reason):
        self.db.execute(
            "INSERT INTO operation_logs(operator_id,action,order_id,reason,created_at) " "VALUES(?,?,?,?,?)",
            (operator, action, order_id, reason, self.now()),
        )

    def _notify(self, user_id, body):
        self.db.execute(
            "INSERT INTO notifications(user_id,body,created_at) VALUES(?,?,?)",
            (user_id, body, self.now()),
        )

    def notifications(self, session: Session) -> list[dict]:
        self.current_user(session)
        return self.db.rows(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100",
            (session.user_id,),
        )

    @atomic
    def mark_notifications_read(self, session):
        self.current_user(session)
        self.db.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (session.user_id,))

    def shops(self) -> list[dict]:
        return self.db.rows("SELECT * FROM shops ORDER BY id")

    def catalog(self, keyword="", shop_id=None, only_available=False) -> list[dict]:
        """参数化模糊查询；向所有角色开放公共菜品目录。"""
        sql = (
            "SELECT d.*,s.name AS shop_name,c.name AS category_name,s.status AS shop_status "
            "FROM dishes d JOIN shops s ON s.id=d.shop_id "
            "JOIN categories c ON c.id=d.category_id WHERE d.name LIKE ?"
        )
        values = [f"%{keyword.strip()}%"]
        if shop_id is not None:
            sql += " AND d.shop_id=?"
            values.append(shop_id)
        if only_available:
            sql += " AND d.status='ON_SALE' AND d.available>0 AND s.status='OPEN'"
        return self.db.rows(sql + " ORDER BY d.shop_id,d.id", tuple(values))

    def _owned_shop(self, session, shop_id):
        self.require(session, "catalog")
        shop = self.db.one("SELECT * FROM shops WHERE id=?", (shop_id,))
        if not shop or shop["owner_id"] != session.user_id:
            raise BusinessError("只能管理自己的店铺")
        return shop

    def merchant_shops(self, session):
        self.require(session, "catalog")
        return self.db.rows("SELECT * FROM shops WHERE owner_id=?", (session.user_id,))

    @atomic
    def update_shop(self, session, shop_id, name, address, hours, status, auto_accept):
        shop = self._owned_shop(session, shop_id)
        state = ShopStatus[status]
        if shop["status"] == "SUSPENDED" or state is ShopStatus.SUSPENDED:
            raise BusinessError("平台停业状态只能由管理员设置或解除")
        self.db.execute(
            "UPDATE shops SET name=?,address=?,hours=?,status=?,auto_accept=? WHERE id=?",
            (
                nonblank(name, "店名"),
                nonblank(address, "店铺地址"),
                nonblank(hours, "营业时间"),
                state.name,
                int(auto_accept),
                shop_id,
            ),
        )
        self._log(session.user_id, "shop.update", None, f"修改店铺 {shop_id}")

    @atomic
    def save_dish(self, session, shop_id, name, price, stock, category, status, dish_id=None):
        self._owned_shop(session, shop_id)
        name = nonblank(name, "菜名", 60)
        category = nonblank(category, "分类", 40)
        cents = money(price)
        if str(stock) == "0":
            stock = 0
        else:
            stock = positive_int(stock, "库存")
        state = DishStatus[status]
        self.db.execute(
            "INSERT OR IGNORE INTO categories(shop_id,name) VALUES(?,?)",
            (shop_id, category),
        )
        category_id = self.db.one(
            "SELECT id FROM categories WHERE shop_id=? AND name=?",
            (shop_id, category),
        )["id"]
        if dish_id is None:
            cursor = self.db.execute(
                "INSERT INTO dishes(shop_id,category_id,name,price,status,available) " "VALUES(?,?,?,?,?,?)",
                (shop_id, category_id, name, cents, state.name, stock),
            )
            dish_id = cursor.lastrowid
        else:
            dish = self._dish(dish_id)
            if dish["shop_id"] != shop_id:
                raise BusinessError("菜品不属于此店铺")
            self.db.execute(
                "UPDATE dishes SET category_id=?,name=?,price=?,status=?,available=? WHERE id=?",
                (category_id, name, cents, state.name, stock, dish_id),
            )
            self.db.execute(
                "UPDATE cart_items SET invalid=1,notice='商家修改菜品，请确认最新价格和状态' "
                "WHERE dish_id=?",
                (dish_id,),
            )
        self._log(session.user_id, "dish.save", None, f"保存菜品 {dish_id}")
        return dish_id

    def _dish(self, dish_id):
        dish = self.db.one(
            "SELECT d.*,s.status AS shop_status FROM dishes d " "JOIN shops s ON s.id=d.shop_id WHERE d.id=?",
            (dish_id,),
        )
        if dish is None:
            raise BusinessError("菜品不存在")
        return dish

    @staticmethod
    def _assert_available(dish, quantity):
        if dish["shop_status"] != "OPEN":
            raise BusinessError("店铺当前不营业")
        if dish["status"] != "ON_SALE" or dish["available"] < quantity:
            raise BusinessError("菜品已下架、售罄或库存不足")

    def cart(self, session):
        self.require(session, "cart")
        return self.db.rows(
            "SELECT c.*,d.name,d.price,d.available,d.status,d.shop_id,s.name AS shop_name "
            "FROM cart_items c JOIN dishes d ON d.id=c.dish_id "
            "JOIN shops s ON s.id=d.shop_id WHERE customer_id=? ORDER BY d.shop_id,d.id",
            (session.user_id,),
        )

    @atomic
    def add_cart(self, session, dish_id, quantity=1):
        self.require(session, "cart")
        quantity = positive_int(quantity)
        dish = self._dish(dish_id)
        existing = self.db.one(
            "SELECT * FROM cart_items WHERE customer_id=? AND dish_id=?",
            (session.user_id, dish_id),
        )
        target = quantity + (existing["quantity"] if existing else 0)
        self._assert_available(dish, target)
        self.db.execute(
            "INSERT INTO cart_items(customer_id,dish_id,quantity,snapshot_price) VALUES(?,?,?,?) "
            "ON CONFLICT(customer_id,dish_id) DO UPDATE SET quantity=excluded.quantity",
            (session.user_id, dish_id, target, dish["price"]),
        )

    @atomic
    def change_cart(self, session, dish_id, quantity):
        self.require(session, "cart")
        if str(quantity) == "0":
            self.db.execute(
                "DELETE FROM cart_items WHERE customer_id=? AND dish_id=?",
                (session.user_id, dish_id),
            )
            return
        quantity = positive_int(quantity)
        self._assert_available(self._dish(dish_id), quantity)
        self.db.execute(
            "UPDATE cart_items SET quantity=? WHERE customer_id=? AND dish_id=?",
            (quantity, session.user_id, dish_id),
        )

    @atomic
    def confirm_cart_change(self, session, dish_id):
        self.require(session, "cart")
        dish = self._dish(dish_id)
        item = self.db.one(
            "SELECT * FROM cart_items WHERE customer_id=? AND dish_id=?",
            (session.user_id, dish_id),
        )
        if not item:
            raise BusinessError("购物车条目不存在")
        self._assert_available(dish, item["quantity"])
        self.db.execute(
            "UPDATE cart_items SET snapshot_price=?,invalid=0,notice='' " "WHERE customer_id=? AND dish_id=?",
            (dish["price"], session.user_id, dish_id),
        )

    def _cart_groups(self, session, delivery_type): # 拆单
        groups = {}
        for item in self.cart(session):
            if item["invalid"] or item["snapshot_price"] != item["price"]:
                raise BusinessError("购物车菜品已变动，请逐项确认或移除")
            self._assert_available(self._dish(item["dish_id"]), item["quantity"])
            groups.setdefault(item["shop_id"], []).append(item)
        if not groups:
            raise BusinessError("购物车为空")
        result = []
        for shop_id, items in groups.items():
            subtotal = sum(item["snapshot_price"] * item["quantity"] for item in items)
            count = sum(item["quantity"] for item in items)
            price = PriceBreakdown.calculate(subtotal, count, delivery_type == "PICKUP")
            result.append((shop_id, items, price))
        return result

    def preview(self, session, delivery_type="DELIVERY"):
        DeliveryType[delivery_type]
        return [
            {
                "shop_id": shop_id,
                "shop": items[0]["shop_name"],
                "subtotal": price.dish_amount,
                "packaging": price.packaging_fee,
                "delivery": price.delivery_fee,
                "discount": price.discount,
                "total": price.total,
            }
            for shop_id, items, price in self._cart_groups(session, delivery_type)
        ]

    @atomic
    def submit(self, session, address: Address, delivery_type="DELIVERY", note="", confirm=False):
        self.require(session, "submit") # 提交订单
        DeliveryType[delivery_type]
        if delivery_type == "DELIVERY":
            address.validate()
        elif not address.contact_name.strip() or not address.phone.strip():
            raise BusinessError("到店自取仍须填写联系人和电话")
        else:
            Address("到店自取", address.contact_name, address.phone).validate()
        if len(note) > 200:
            raise BusinessError("备注最多 200 字")
        groups = self._cart_groups(session, delivery_type)
        fingerprint = json.dumps(
            [
                delivery_type,
                address.detail,
                address.phone,
                [
                    (item["dish_id"], item["quantity"], item["snapshot_price"])
                    for _, items, _ in groups
                    for item in items
                ],
            ],
            ensure_ascii=False,
        )
        signature = sha256(fingerprint.encode()).hexdigest()
        recent = self.db.one(
            "SELECT id FROM submissions WHERE customer_id=? AND signature=? AND created_at>?",
            (session.user_id, signature, self.now() - self.rules.duplicate_window),
        )
        if recent and not confirm:
            raise DuplicateOrder("短时间内提交过相同订单，是否确需重复购买？")
        ids = []
        for shop_id, items, price in groups:
            cursor = self.db.execute(
                "INSERT INTO orders(customer_id,shop_id,delivery_type,address,contact,phone,note,"
                "subtotal,packaging,delivery,discount,total,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    session.user_id,
                    shop_id,
                    delivery_type,
                    address.detail,
                    address.contact_name,
                    address.phone,
                    note,
                    price.dish_amount,
                    price.packaging_fee,
                    price.delivery_fee,
                    price.discount,
                    price.total,
                    self.now(),
                ),
            )
            order_id = cursor.lastrowid
            ids.append(order_id)
            for item in items:
                self.db.execute(
                    "UPDATE dishes SET available=available-?,locked=locked+? WHERE id=?",
                    (item["quantity"], item["quantity"], item["dish_id"]),
                )
                self.db.execute(
                    "INSERT INTO order_items(order_id,dish_id,dish_name,unit_price,quantity) "
                    "VALUES(?,?,?,?,?)",
                    (order_id, item["dish_id"], item["name"], item["snapshot_price"], item["quantity"]),
                )
            self._schedule("payment", order_id, self.rules.payment_timeout)
            self._log(session.user_id, "order.submit", order_id, "按店铺拆单并锁定库存")
        self.db.execute("DELETE FROM cart_items WHERE customer_id=?", (session.user_id,))
        self.db.execute(
            "INSERT INTO submissions(customer_id,signature,created_at) VALUES(?,?,?)",
            (session.user_id, signature, self.now()),
        )
        return ids

    def _order(self, order_id):
        order = self.db.one("SELECT * FROM orders WHERE id=?", (order_id,))
        if order is None:
            raise BusinessError("订单不存在")
        return order

    def _accessible_order(self, session, order_id):
        self.current_user(session)
        order = self._order(order_id)
        owner = self.db.one("SELECT owner_id FROM shops WHERE id=?", (order["shop_id"],))
        assigned = self.db.one(
            "SELECT id FROM delivery_tasks WHERE order_id=? AND courier_id=?",
            (order_id, session.user_id),
        )
        allowed = (
            session.role is Role.ADMIN
            or (session.role is Role.CUSTOMER and order["customer_id"] == session.user_id)
            or (session.role is Role.MERCHANT and owner["owner_id"] == session.user_id)
            or (session.role is Role.COURIER and assigned is not None)
        )
        if not allowed:
            raise BusinessError("无权访问此订单")
        return order

    def orders(self, session):
        self.current_user(session)
        sql = "SELECT o.*,s.name AS shop_name FROM orders o JOIN shops s ON s.id=o.shop_id"
        values = ()
        if session.role is Role.CUSTOMER:
            sql += " WHERE customer_id=?"
            values = (session.user_id,)
        elif session.role is Role.MERCHANT:
            sql += " WHERE s.owner_id=?"
            values = (session.user_id,)
        elif session.role is Role.COURIER:
            sql += " JOIN delivery_tasks t ON t.order_id=o.id WHERE t.courier_id=?"
            values = (session.user_id,)
        return self.db.rows(sql + " ORDER BY o.id DESC", values)

    def order_detail(self, session, order_id):
        order = self._accessible_order(session, order_id)
        return {
            "order": order,
            "items": self.db.rows("SELECT * FROM order_items WHERE order_id=?", (order_id,)),
            "history": self.db.rows(
                "SELECT action,reason,created_at FROM operation_logs WHERE order_id=? ORDER BY id",
                (order_id,),
            ),
        }

    def _move(self, order_id, target, operator=None, reason=""):
        row = self._order(order_id)
        order = Order(
            row["id"],
            row["customer_id"],
            row["shop_id"],
            OrderStatus[row["status"]],
            DeliveryType[row["delivery_type"]],
            row["created_at"],
        )
        pickup_ready = row["delivery_type"] == "PICKUP" and row["ready_at"] is not None
        if not (pickup_ready and row["status"] == "ACCEPTED" and target == "DELIVERED"):
            order.assert_transition(OrderStatus[target])
        self.db.execute("UPDATE orders SET status=? WHERE id=?", (target, order_id))
        timestamp_fields = {
            "PAID": "paid_at",
            "ACCEPTED": "accepted_at",
            "DELIVERED": "delivered_at",
            "COMPLETED": "closed_at",
            "CANCELLED": "closed_at",
            "REFUNDED": "closed_at",
        }
        field = timestamp_fields.get(target)
        if field:
            self.db.execute(f"UPDATE orders SET {field}=? WHERE id=?", (self.now(), order_id))
        self._log(operator, f"order.{target.lower()}", order_id, reason)
        self._notify(row["customer_id"], f"订单 #{order_id}：{OrderStatus[target].value} {reason}")

    def _schedule(self, kind, entity_id, delay):
        self.db.execute(
            "INSERT INTO jobs(kind,entity_id,due_at) VALUES(?,?,?) "
            "ON CONFLICT(kind,entity_id) DO UPDATE SET due_at=excluded.due_at,done=0",
            (kind, entity_id, self.now() + delay),
        )

    def _cancel_job(self, kind, entity_id):
        self.db.execute("UPDATE jobs SET done=1 WHERE kind=? AND entity_id=?", (kind, entity_id))

    def _transaction_record(self, order_id, kind, amount):
        self.db.execute(
            "INSERT INTO transactions(order_id,kind,amount,created_at) VALUES(?,?,?,?)",
            (order_id, kind, amount, self.now()),
        )

    @atomic
    def pay(self, session, order_id, key=None, result="SUCCESS", channel="模拟支付"):
        self.require(session, "pay")
        order = self._accessible_order(session, order_id)
        key = key or f"order-{order_id}"
        previous = self.db.one("SELECT * FROM payments WHERE idem_key=?", (key,))
        if previous:
            if previous["order_id"] != order_id or previous["payer_id"] != session.user_id:
                raise BusinessError("支付幂等键已被其他订单使用")
            return previous
        if order["status"] != "CREATED":
            raise BusinessError("当前订单不是待支付状态")
        outcome = self.gateway.charge(result)
        cursor = self.db.execute(
            "INSERT INTO payments(order_id,payer_id,idem_key,amount,status,channel,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                order_id,
                session.user_id,
                key,
                order["total"],
                outcome,
                nonblank(channel, "支付渠道", 40),
                self.now(),
            ),
        )
        payment_id = cursor.lastrowid
        self._log(session.user_id, "payment.attempt", order_id, outcome)
        if outcome == "SUCCESS":
            self._settle_payment(order_id, session.user_id)
        return self.db.one("SELECT * FROM payments WHERE id=?", (payment_id,))

    def _settle_payment(self, order_id, operator):
        self._move(order_id, "PAID", operator, "模拟支付成功")
        self.db.execute(
            "UPDATE dishes SET locked=locked-(SELECT quantity FROM order_items "
            "WHERE order_id=? AND dish_id=dishes.id) WHERE id IN "
            "(SELECT dish_id FROM order_items WHERE order_id=?)",
            (order_id, order_id),
        )
        self._cancel_job("payment", order_id)
        self._schedule("accept", order_id, self.rules.accept_timeout)
        order = self._order(order_id)
        self._transaction_record(order_id, "支付", order["total"])
        shop = self.db.one("SELECT * FROM shops WHERE id=?", (order["shop_id"],))
        self._notify(shop["owner_id"], f"新订单 #{order_id}，请及时接单")
        if shop["auto_accept"] and shop["status"] == "OPEN":
            self._accept(order_id, shop["owner_id"])

    @atomic
    def settle_pending(self, session, payment_id, success=True):
        """实验用回调入口由管理员操作；超时后迟到成功会自动退款。"""
        self.require(session, "audit")
        payment = self.db.one("SELECT * FROM payments WHERE id=?", (payment_id,))
        if not payment:
            raise BusinessError("支付记录不存在")
        if payment["status"] != "PENDING":
            return
        order = self._order(payment["order_id"])
        if not success:
            self.db.execute("UPDATE payments SET status='FAILED' WHERE id=?", (payment_id,))
            return
        other = self.db.one(
            "SELECT id FROM payments WHERE order_id=? AND status='SUCCESS'",
            (order["id"],),
        )
        if other:
            # 此模拟网关不额外扣款，仅把重复通知标为忽略。
            self.db.execute("UPDATE payments SET status='IGNORED' WHERE id=?", (payment_id,))
            self._log(session.user_id, "payment.duplicate", order["id"], "忽略重复成功通知")
            return
        self.db.execute("UPDATE payments SET status='SUCCESS' WHERE id=?", (payment_id,))
        if order["status"] == "CREATED":
            self._settle_payment(order["id"], session.user_id)
        else:
            self._transaction_record(order["id"], "支付", payment["amount"])
            self._refund(order["id"], "取消后收到迟到支付结果", session.user_id, restore=False)

    def _refund(self, order_id, reason, operator=None, restore=True):
        if self.db.one("SELECT id FROM refunds WHERE order_id=?", (order_id,)):
            return
        payment = self.db.one(
            "SELECT * FROM payments WHERE order_id=? AND status='SUCCESS'",
            (order_id,),
        )
        if not payment:
            raise BusinessError("没有可退的成功支付记录")
        self.db.execute(
            "INSERT INTO refunds(order_id,payment_id,amount,reason,created_at) VALUES(?,?,?,?,?)",
            (order_id, payment["id"], payment["amount"], reason, self.now()),
        )
        self._move(order_id, "REFUNDED", operator, reason)
        self._transaction_record(order_id, "退款", -payment["amount"])
        if restore:
            self._schedule("restore", order_id, self.rules.restore_buffer)

    def _release_stock(self, order_id, locked):
        for item in self.db.rows("SELECT * FROM order_items WHERE order_id=?", (order_id,)):
            if locked:
                self.db.execute(
                    "UPDATE dishes SET available=available+?,locked=locked-? WHERE id=?",
                    (item["quantity"], item["quantity"], item["dish_id"]),
                )
            else:
                self.db.execute(
                    "UPDATE dishes SET available=available+? WHERE id=?",
                    (item["quantity"], item["dish_id"]),
                )

    def _cancel(self, order_id, operator, reason):
        order = self._order(order_id)
        self._move(order_id, "CANCELLED", operator, reason)
        self._cancel_job("payment", order_id)
        self._cancel_job("accept", order_id)
        if order["paid_at"] is None:
            self._release_stock(order_id, locked=True)
        else:
            self._refund(order_id, reason, operator)

    @atomic
    def cancel(self, session, order_id, reason="顾客取消"):
        self.require(session, "cancel")
        order = self._accessible_order(session, order_id)
        if order["status"] != "CREATED":
            raise BusinessError("仅未支付订单支持顾客主动取消；其他情况请申诉")
        if self.now() - order["created_at"] > self.rules.cancel_window:
            raise BusinessError("超过主动取消窗口")
        self._cancel(order_id, session.user_id, reason)

    def _merchant_order(self, session, order_id, permission):
        self.require(session, permission)
        return self._accessible_order(session, order_id)

    def _accept(self, order_id, operator):
        self._move(order_id, "ACCEPTED", operator, "商家接单")
        self._cancel_job("accept", order_id)
        # 任务在出餐后发布，避免骑手等待尚未完成制作的餐食。

    @atomic
    def accept(self, session, order_id):
        self._merchant_order(session, order_id, "accept")
        self._accept(order_id, session.user_id)

    @atomic
    def reject(self, session, order_id, reason):
        self._merchant_order(session, order_id, "reject")
        reason = nonblank(reason, "拒单原因")
        self._move(order_id, "REJECTED", session.user_id, reason)
        self._cancel_job("accept", order_id)
        self._refund(order_id, reason, session.user_id)

    @atomic
    def ready(self, session, order_id):
        order = self._merchant_order(session, order_id, "ready")
        if order["status"] != "ACCEPTED" or order["ready_at"] is not None:
            raise BusinessError("只有已接单且尚未出餐的订单可以登记出餐")
        self.db.execute("UPDATE orders SET ready_at=? WHERE id=?", (self.now(), order_id))
        self._log(session.user_id, "order.ready", order_id, "制作完成")
        if order["delivery_type"] == "PICKUP":
            self._notify(order["customer_id"], f"订单 #{order_id} 已出餐，请到店取餐")
        else:
            task_id = self.db.execute(
                "INSERT INTO delivery_tasks(order_id,published_at) VALUES(?,?)",
                (order_id, self.now()),
            ).lastrowid
            self._schedule("assign", task_id, self.rules.grab_timeout)

    @atomic
    def receive(self, session, order_id):
        self.require(session, "receive")
        order = self._accessible_order(session, order_id)
        if order["status"] == "ACCEPTED" and order["delivery_type"] == "PICKUP":
            if order["ready_at"] is None:
                raise BusinessError("商家尚未出餐")
            self._move(order_id, "DELIVERED", session.user_id, "顾客到店取餐")
        self._complete(order_id, session.user_id, "顾客确认收货")

    def _complete(self, order_id, operator=None, reason="超时自动确认"):
        self._move(order_id, "COMPLETED", operator, reason)
        self._cancel_job("confirm", order_id)
        self._transaction_record(order_id, "完成", self._order(order_id)["total"])

    def _courier_load(self, courier_id):
        return self.db.one(
            "SELECT COUNT(*) AS n FROM delivery_tasks WHERE courier_id=? "
            "AND status IN ('GRABBED','PICKED_UP')",
            (courier_id,),
        )["n"]

    def courier_profile(self, session):
        self.require(session, "online")
        row = self.db.one("SELECT online,max_orders FROM users WHERE id=?", (session.user_id,))
        return {**row, "active_orders": self._courier_load(session.user_id)}

    @atomic
    def set_courier(self, session, online, maximum):
        self.require(session, "online")
        maximum = positive_int(maximum, "接单上限", 20)
        if maximum < self._courier_load(session.user_id):
            raise BusinessError("接单上限不能小于当前在途任务数")
        self.db.execute(
            "UPDATE users SET online=?,max_orders=? WHERE id=?",
            (int(online), maximum, session.user_id),
        )

    def tasks(self, session, hall=False):
        self.require(session, "grab")
        fields = (
            "t.id,t.order_id,t.status,t.courier_id,s.name AS shop_name,s.address AS shop_address"
            if hall
            else "t.*,o.address,o.contact,o.phone,s.name AS shop_name"
        )
        sql = (
            f"SELECT {fields} FROM delivery_tasks t JOIN orders o ON o.id=t.order_id "
            "JOIN shops s ON s.id=o.shop_id"
        )
        if hall:
            return self.db.rows(sql + " WHERE t.status='PENDING_ASSIGN' ORDER BY t.id")
        return self.db.rows(sql + " WHERE t.courier_id=? ORDER BY t.id DESC", (session.user_id,))

    def _assign(self, task_id, courier_id):
        courier = self.db.one("SELECT * FROM users WHERE id=?", (courier_id,))
        if not courier or not courier["enabled"] or not courier["online"]:
            raise BusinessError("配送员未上线或不可用")
        if "COURIER" not in json.loads(courier["roles"]):
            raise BusinessError("此用户没有配送员角色")
        if self._courier_load(courier_id) >= courier["max_orders"]:
            raise BusinessError("已达到接单上限")
        task = self.db.one("SELECT * FROM delivery_tasks WHERE id=?", (task_id,))
        if not task or task["status"] != "PENDING_ASSIGN":
            raise BusinessError("任务已被领取或不再开放")
        self.db.execute(
            "UPDATE delivery_tasks SET courier_id=?,status='GRABBED',assigned_at=? WHERE id=?",
            (courier_id, self.now(), task_id),
        )
        self._move(task["order_id"], "DELIVERING", courier_id, "出餐完成并分配配送员")
        self._cancel_job("assign", task_id)
        self._notify(courier_id, f"已分配配送任务 #{task_id}")

    @atomic
    def grab(self, session, task_id):
        self.require(session, "grab")
        self._assign(task_id, session.user_id)

    def _my_task(self, session, task_id, permission):
        self.require(session, permission)
        task = self.db.one("SELECT * FROM delivery_tasks WHERE id=?", (task_id,))
        if not task or task["courier_id"] != session.user_id:
            raise BusinessError("只能操作分配给自己的配送任务")
        return task

    @atomic
    def pick_up(self, session, task_id):
        task = self._my_task(session, task_id, "pickup")
        if task["status"] != "GRABBED":
            raise BusinessError("只有已接任务可以取餐")
        self.db.execute("UPDATE delivery_tasks SET status='PICKED_UP' WHERE id=?", (task_id,))
        self._log(session.user_id, "delivery.pickup", task["order_id"], "骑手已取餐")

    @atomic
    def deliver(self, session, task_id, image_path="", caption="正常送达", failed=False):
        task = self._my_task(session, task_id, "failure" if failed else "deliver")
        if task["status"] != "PICKED_UP":
            raise BusinessError("须先确认取餐，才能登记送达或配送失败")
        if failed:
            nonblank(caption, "配送失败说明")
            nonblank(image_path, "配送证据图片")
        if image_path:
            path = Path(image_path)
            if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise BusinessError("请选择实际存在的 PNG/JPG/WEBP 图片")
            self.db.execute(
                "INSERT INTO delivery_evidence(task_id,image_path,caption,created_at) " "VALUES(?,?,?,?)",
                (task_id, str(path.resolve()), caption, self.now()),
            )
        target = "FAILED" if failed else "DELIVERED"
        self.db.execute(
            "UPDATE delivery_tasks SET status=?,delivered_at=? WHERE id=?",
            (target, self.now(), task_id),
        )
        self._move(task["order_id"], "DELIVERY_FAILED" if failed else "DELIVERED", session.user_id, caption)
        if not failed:
            self._schedule("confirm", task["order_id"], self.rules.auto_confirm)

    @atomic
    def raise_dispute(self, session, order_id, reason):
        self.require(session, "dispute")
        self._accessible_order(session, order_id)
        reason = nonblank(reason, "申诉原因")
        self.db.execute(
            "INSERT INTO disputes(order_id,raiser_id,reason,created_at) VALUES(?,?,?,?)",
            (order_id, session.user_id, reason, self.now()),
        )
        self._log(session.user_id, "dispute.open", order_id, reason)

    def disputes(self, session):
        self.require(session, "audit")
        return self.db.rows("SELECT * FROM disputes ORDER BY id DESC")

    @atomic
    def resolve(self, session, dispute_id, resolution):
        self.require(session, "resolve")
        resolution = nonblank(resolution, "处理意见")
        dispute = self.db.one("SELECT * FROM disputes WHERE id=?", (dispute_id,))
        if not dispute or dispute["status"] != "OPEN":
            raise BusinessError("申诉不存在或已处理")
        self.db.execute(
            "UPDATE disputes SET status='RESOLVED',resolution=?,resolved_at=? WHERE id=?",
            (resolution, self.now(), dispute_id),
        )
        self._log(session.user_id, "dispute.resolve", dispute["order_id"], resolution)
        self._notify(dispute["raiser_id"], f"申诉 #{dispute_id} 已处理：{resolution}")

    @atomic
    def audit_failure(self, session, order_id, reason):
        self.require(session, "resolve")
        reason = nonblank(reason, "审核理由")
        if self._order(order_id)["status"] != "DELIVERY_FAILED":
            raise BusinessError("只有配送失败订单可审核退款")
        self._refund(order_id, f"平台审核：{reason}", session.user_id)

    def logs(self, session, keyword=""):
        self.require(session, "audit")
        return self.db.rows(
            "SELECT * FROM operation_logs WHERE action LIKE ? OR reason LIKE ? "
            "ORDER BY id DESC LIMIT 1000",
            (f"%{keyword}%", f"%{keyword}%"),
        )

    def users(self, session):
        self.require(session, "users")
        return self.db.rows("SELECT id,account,name,roles,enabled,credit FROM users ORDER BY id")

    @atomic
    def set_user_enabled(self, session, user_id, enabled):
        self.require(session, "users")
        if user_id == session.user_id:
            raise BusinessError("不能禁用当前管理员自身")
        user = self.db.one("SELECT id FROM users WHERE id=?", (user_id,))
        if not user:
            raise BusinessError("用户不存在")
        self.db.execute("UPDATE users SET enabled=? WHERE id=?", (int(enabled), user_id))
        self._log(session.user_id, "user.enabled", None, f"用户 {user_id}：{bool(enabled)}")

    @atomic
    def suspend_shop(self, session, shop_id, suspended, reason):
        self.require(session, "suspend")
        reason = nonblank(reason, "平台处理理由")
        if not self.db.one("SELECT id FROM shops WHERE id=?", (shop_id,)):
            raise BusinessError("店铺不存在")
        self.db.execute(
            "UPDATE shops SET status=? WHERE id=?",
            ("SUSPENDED" if suspended else "OPEN", shop_id),
        )
        self._log(session.user_id, "shop.suspend", None, f"店铺 {shop_id}：{reason}")

    def transactions(self, session):
        self.require(session, "audit")
        return self.db.rows("SELECT * FROM transactions ORDER BY id DESC")

    @atomic
    def archive_transactions(self, session):
        self.require(session, "archive")
        count = self.db.execute(
            "UPDATE transactions SET archived_at=? WHERE archived_at IS NULL",
            (self.now(),),
        ).rowcount
        self._log(session.user_id, "transactions.archive", None, f"归档 {count} 条交易")
        return count

    def export_audit(self, session, path):
        self.require(session, "audit")
        payload = {"logs": self.logs(session), "transactions": self.transactions(session)}
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def statistics(self, session):
        self.require(session, "audit")
        return {
            "订单数": self.db.one("SELECT COUNT(*) AS n FROM orders")["n"],
            "成功支付分": self.db.one(
                "SELECT COALESCE(SUM(amount),0) AS n FROM payments WHERE status='SUCCESS'",
            )["n"],
            "退款分": self.db.one("SELECT COALESCE(SUM(amount),0) AS n FROM refunds")["n"],
            "待处理申诉": self.db.one(
                "SELECT COUNT(*) AS n FROM disputes WHERE status='OPEN'",
            )["n"],
        }

    @atomic
    def advance(self, seconds):
        """推进持久化虚拟时间，按到期顺序执行任务及其新产生的后续任务。"""
        seconds = positive_int(seconds, "推进秒数", 86400 * 30)
        target = self.now() + seconds
        executed = 0
        while True:
            job = self.db.one(
                "SELECT * FROM jobs WHERE done=0 AND due_at<=? ORDER BY due_at,id LIMIT 1",
                (target,),
            )
            if job is None:
                break
            self.db.execute("UPDATE settings SET value=? WHERE key='clock'", (str(job["due_at"]),))
            self.db.execute("UPDATE jobs SET done=1 WHERE id=?", (job["id"],))
            self._execute_job(job)
            executed += 1
        self.db.execute("UPDATE settings SET value=? WHERE key='clock'", (str(target),))
        return executed

    def _execute_job(self, job):
        kind, entity_id = job["kind"], job["entity_id"]
        if kind == "assign":
            self._auto_assign(entity_id)
            return
        order = self._order(entity_id)
        if kind == "payment" and order["status"] == "CREATED":
            self._cancel(entity_id, None, "支付超时")
        elif kind == "accept" and order["status"] == "PAID":
            self._cancel(entity_id, None, "商家接单超时")
            self.db.execute(
                "UPDATE users SET credit=MAX(0,credit-2) WHERE id=" "(SELECT owner_id FROM shops WHERE id=?)",
                (order["shop_id"],),
            )
        elif kind == "confirm" and order["status"] == "DELIVERED":
            self._complete(entity_id)
        elif kind == "restore":
            self._release_stock(entity_id, locked=False)
            self._log(None, "inventory.restore", entity_id, "退款库存缓冲期结束")

    def _auto_assign(self, task_id):
        task = self.db.one("SELECT * FROM delivery_tasks WHERE id=?", (task_id,))
        if not task or task["status"] != "PENDING_ASSIGN":
            return
        candidates = []
        for user in self.db.rows("SELECT * FROM users WHERE enabled=1 AND online=1"):
            if "COURIER" not in json.loads(user["roles"]):
                continue
            load = self._courier_load(user["id"])
            if load < user["max_orders"]:
                candidates.append((load / user["max_orders"], user["id"]))
        if candidates:
            self._assign(task_id, min(candidates)[1])
        else:
            self._schedule("assign", task_id, 60)
            self._log(None, "delivery.retry", task["order_id"], "无空闲配送员，60 秒后重试")
