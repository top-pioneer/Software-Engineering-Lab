"""由实验二类图提取的领域对象和值对象。金额统一使用整数分。"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Context, Decimal, InvalidOperation
from enum import Enum
import re

class BusinessError(Exception):
    """可以直接展示给操作者的业务错误。"""

class DuplicateOrder(BusinessError):
    """重复下单需要顾客明确确认。"""

class Role(str, Enum): # 角色
    """角色。"""
    CUSTOMER = "顾客"
    MERCHANT = "商家"
    COURIER = "配送员"
    ADMIN = "管理员"

class ShopStatus(str, Enum): # 商家状态
    """商家状态。"""
    OPEN = "营业中"
    RESTING = "休息中"
    SUSPENDED = "平台停业"
    CLOSED = "已关闭"

class DishStatus(str, Enum): # 菜品状态
    """菜品状态。"""
    ON_SALE = "在售"
    OFF_SHELF = "已下架"
    SOLD_OUT = "售罄"

class OrderStatus(str, Enum): # 订单状态
    """订单状态。"""
    CREATED = "待支付"
    PAID = "已支付"
    ACCEPTED = "已接单"
    DELIVERING = "配送中"
    DELIVERED = "已送达"
    COMPLETED = "已完成"
    CANCELLED = "已取消"
    REJECTED = "已拒单"
    REFUNDED = "已退款"
    DELIVERY_FAILED = "配送失败"

class DeliveryType(str, Enum): # 配送类型
    """配送类型。"""
    DELIVERY = "外卖配送"
    PICKUP = "到店自取"


class DeliveryStatus(str, Enum): # 配送状态
    """配送状态。"""
    PENDING_ASSIGN = "待分配"
    GRABBED = "已接任务"
    PICKED_UP = "已取餐"
    DELIVERED = "已送达"
    FAILED = "配送失败"
    CLOSED = "已关闭"


TRANSITIONS = {
    OrderStatus.CREATED: {OrderStatus.PAID, OrderStatus.CANCELLED},
    OrderStatus.PAID: {
        OrderStatus.ACCEPTED,
        OrderStatus.REJECTED,
        OrderStatus.CANCELLED,
    },
    OrderStatus.ACCEPTED: {OrderStatus.DELIVERING},
    OrderStatus.DELIVERING: {OrderStatus.DELIVERED, OrderStatus.DELIVERY_FAILED},
    OrderStatus.DELIVERED: {OrderStatus.COMPLETED},
    OrderStatus.CANCELLED: {OrderStatus.REFUNDED},
    OrderStatus.REJECTED: {OrderStatus.REFUNDED},
    OrderStatus.DELIVERY_FAILED: {OrderStatus.REFUNDED},
    OrderStatus.COMPLETED: set(),
    OrderStatus.REFUNDED: set(),
}

PERMISSIONS = {
    Role.CUSTOMER: {"browse", "cart", "submit", "pay", "cancel", "receive", "dispute"},
    Role.MERCHANT: {"catalog", "accept", "reject", "ready", "dispute"},
    Role.COURIER: {"online", "grab", "pickup", "deliver", "failure", "dispute"},
    Role.ADMIN: {"audit", "resolve", "users", "suspend", "archive"},
}

def money(value: str | int | Decimal) -> int:
    """把元转换成整数分，拒绝非法金额和超出两位的小数。"""
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise BusinessError("请输入合法金额") from exc
    if not amount.is_finite() or amount < 0 or amount > Decimal("999999"):
        raise BusinessError("金额须在 0 至 999999 元之间")
    context = Context(prec=8)
    rounded = amount.quantize(Decimal("0.01"), context=context)
    if rounded != amount:
        raise BusinessError("金额最多两位小数")
    return int(rounded.scaleb(2, context=context))

def format_money(cents: int) -> str:
    """不使用浮点数格式化金额。"""
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"

def positive_int(value: object, label: str = "数量", maximum: int = 100000) -> int:
    """统一验证从表单和服务 API 传入的整数。"""
    if isinstance(value, bool):
        raise BusinessError(f"{label}必须为正整数")
    if isinstance(value, int):
        number = int(value)
    else:
        text = str(value)
        if not re.fullmatch(r"\d+", text):
            raise BusinessError(f"{label}必须为正整数")
        try:
            number = int(text)
        except ValueError as exc:
            raise BusinessError(f"{label}必须在 1 至 {maximum} 之间") from exc
    if not 1 <= number <= maximum:
        raise BusinessError(f"{label}必须在 1 至 {maximum} 之间")
    return number

def nonblank(value: str, label: str, maximum: int = 200) -> str:
    """标准化必填字符串。"""
    value = value.strip()
    if not value or len(value) > maximum:
        raise BusinessError(f"{label}不能为空且不得超过 {maximum} 个字符")
    return value

# 实体属性（来自类图）
@dataclass(frozen=True)
class Address:
    detail: str
    contact_name: str
    phone: str

    def validate(self) -> None:
        nonblank(self.detail, "收货地址")
        nonblank(self.contact_name, "联系人", 40)
        if not re.fullmatch(r"1\d{10}", self.phone):
            raise BusinessError("联系电话须为 11 位手机号")

@dataclass(frozen=True)
class User:
    user_id: int
    account: str
    name: str
    roles: tuple[Role, ...]
    enabled: bool
    credit: int

@dataclass(frozen=True)
class Session:
    """随机令牌在服务端保存，UI 不能通过伪造 user_id 获得权限。"""
    token: str
    user_id: int
    role: Role

@dataclass(frozen=True)
class Shop:
    shop_id: int
    owner_id: int
    name: str
    address: str
    hours: str
    status: ShopStatus
    auto_accept: bool

@dataclass(frozen=True)
class Category:
    category_id: int
    shop_id: int
    name: str

@dataclass(frozen=True)
class Dish:
    dish_id: int
    shop_id: int
    category_id: int
    name: str
    price: int
    status: DishStatus

@dataclass
class Inventory:
    available: int
    locked: int = 0

    def lock(self, quantity: int | str) -> None:
        quantity = positive_int(quantity)
        if quantity > self.available:
            raise BusinessError("库存不足")
        self.available -= quantity
        self.locked += quantity

    def release(self, quantity: int | str) -> None:
        quantity = positive_int(quantity)
        if quantity > self.locked:
            raise BusinessError("释放数量超过锁定库存")
        self.available += quantity
        self.locked -= quantity

    def deduct(self, quantity: int | str) -> None:
        quantity = positive_int(quantity)
        if quantity > self.locked:
            raise BusinessError("扣减数量超过锁定库存")
        self.locked -= quantity

@dataclass(frozen=True)
class CartItem:
    dish_id: int
    quantity: int
    snapshot_price: int
    invalid: bool = False
    change_notice: str = ""

@dataclass
class Cart:
    customer_id: int
    items: list[CartItem] = field(default_factory=list)

    def contains_invalid_item(self) -> bool:
        return any(item.invalid for item in self.items)

@dataclass(frozen=True)
class PriceBreakdown:
    dish_amount: int
    packaging_fee: int
    delivery_fee: int
    discount: int

    @property
    def total(self) -> int:
        return self.dish_amount + self.packaging_fee + self.delivery_fee - self.discount

    @classmethod
    def calculate(cls, subtotal: int, quantity: int, pickup: bool) -> PriceBreakdown:
        return cls(subtotal, quantity * 50, 0 if pickup else 400, 500 if subtotal >= 3000 else 0)

@dataclass(frozen=True)
class OrderItem:
    dish_id: int
    dish_name_snapshot: str
    unit_price: int
    quantity: int

@dataclass
class Order:
    order_id: int
    customer_id: int
    shop_id: int
    status: OrderStatus
    delivery_type: DeliveryType
    created_at: float

    def assert_transition(self, target: OrderStatus) -> None:
        if target not in TRANSITIONS[self.status]:
            raise BusinessError(f"不能从“{self.status.value}”转为“{target.value}”")
        if self.delivery_type is DeliveryType.PICKUP and target is OrderStatus.DELIVERING:
            raise BusinessError("自取订单不得进入配送流程")

@dataclass(frozen=True)
class Rules:
    """实验规则中未定阈值的实现约定，单位为秒。"""

    payment_timeout: int = 900
    accept_timeout: int = 600
    grab_timeout: int = 300
    restore_buffer: int = 1800
    auto_confirm: int = 7200
    duplicate_window: int = 90
    cancel_window: int = 900
