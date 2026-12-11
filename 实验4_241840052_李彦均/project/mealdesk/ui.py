"""手写 tkinter 桌面界面。界面只调用服务入口，不直接修改数据库。"""

from __future__ import annotations

from datetime import datetime
import secrets
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from mealdesk.domain import (
    Address,
    BusinessError,
    DeliveryStatus,
    DishStatus,
    DuplicateOrder,
    OrderStatus,
    Role,
    ShopStatus,
    format_money,
)
from mealdesk.services import TakeoutService


def label(value):
    """表格中的状态代码转中文，不修改服务返回的原始值。"""
    for enum in (OrderStatus, DishStatus, ShopStatus, DeliveryStatus):
        if isinstance(value, str) and value in enum.__members__:
            return enum[value].value
    return str(value) if value is not None else "—"


class Table(ttk.Frame):
    """保留原始行数据的表格，同时提供水平和垂直滚动条。"""

    def __init__(self, parent, columns, height=12):
        super().__init__(parent)
        self.columns = columns
        self.records = {}
        names = [name for name, _ in columns]
        self.tree = ttk.Treeview(self, columns=names, show="headings", height=height)
        for name, title in columns:
            self.tree.heading(name, text=title)
            self.tree.column(name, width=120, minwidth=65, stretch=True)
        vertical = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(self, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

    def fill(self, rows):
        selected = self.tree.selection()
        previous = selected[0] if selected else None
        self.tree.delete(*self.tree.get_children())
        self.records.clear()
        for position, row in enumerate(rows):
            key = str(row.get("id", row.get("dish_id", position)))
            self.records[key] = row
            values = []
            for name, _ in self.columns:
                value = row.get(name, "")
                if name in {"price", "snapshot_price", "total", "amount", "unit_price"}:
                    value = format_money(int(value))
                elif name.endswith("_at") and value:
                    value = datetime.fromtimestamp(float(value)).strftime("%m-%d %H:%M:%S")
                else:
                    value = label(value)
                values.append(value)
            self.tree.insert("", "end", iid=key, values=values)
        if previous in self.records:
            self.tree.selection_set(previous)

    def selected(self):
        selection = self.tree.selection()
        if not selection:
            raise BusinessError("请先在表格中选择一条记录")
        return self.records[selection[0]]


class FormDialog(simpledialog.Dialog):
    """按字段定义生成手写表单；None 表示取消。"""

    def __init__(self, parent, title, fields):
        self.fields = fields
        self.variables = {}
        super().__init__(parent, title)

    def body(self, master):
        first = None
        for row, (key, title, default, options) in enumerate(self.fields):
            ttk.Label(master, text=title).grid(row=row, column=0, sticky="w", padx=8, pady=5)
            variable = tk.StringVar(value=str(default))
            self.variables[key] = variable
            if options:
                widget = ttk.Combobox(
                    master, textvariable=variable, values=options, state="readonly", width=35
                )
            else:
                widget = ttk.Entry(master, textvariable=variable, width=38)
            widget.grid(row=row, column=1, sticky="ew", padx=8, pady=5)
            first = first or widget
        return first

    def apply(self):
        self.result = {key: variable.get() for key, variable in self.variables.items()}


def button_bar(parent, actions):
    bar = ttk.Frame(parent)
    bar.pack(fill="x", pady=5)
    for title, action in actions:
        ttk.Button(bar, text=title, command=action).pack(side="left", padx=3)
    return bar


ORDER_COLUMNS = [
    ("id", "订单号"),
    ("shop_name", "店铺"),
    ("status", "状态"),
    ("total", "应付 / 元"),
    ("delivery_type", "交付方式"),
    ("created_at", "下单时间"),
]


class TakeoutApp(tk.Tk):
    """四角色桌面工作台，适用于鼠标、键盘及可调整大小的桌面窗口。"""

    def __init__(self, service: TakeoutService):
        super().__init__()
        self.service = service
        self.session = None
        self.view = None
        self.title("食途 · 外卖点餐与配送系统 | 实验三")
        self.geometry("1280x820")
        self.minsize(1000, 650)
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self.style.configure("Treeview", rowheight=29)
        self.style.configure("TButton", padding=(8, 5))
        self.style.configure("Title.TLabel", font=("Microsoft YaHei UI", 18, "bold"))
        self.status = tk.StringVar(value="所有支付均为本地模拟；数据自动提交保存")
        self.clock_text = tk.StringVar()
        self.container = ttk.Frame(self, padding=12)
        self.container.pack(fill="both", expand=True)
        ttk.Label(self, textvariable=self.status, anchor="w", padding=6).pack(fill="x")
        self.show_login()

    def clear(self):
        for child in self.container.winfo_children():
            child.destroy()

    def call(self, action, success="操作完成"):
        try:
            result = action()
            self.status.set(success)
            self.refresh()
            return result
        except BusinessError as error:
            self.status.set(str(error))
            messagebox.showwarning("操作未完成", str(error), parent=self)
        except (ValueError, KeyError) as error:
            self.status.set(f"输入格式错误：{error}")
            messagebox.showwarning("输入格式错误", str(error), parent=self)
        return None

    def show_login(self):
        self.clear()
        self.view = None
        card = ttk.Frame(self.container, padding=30)
        card.place(relx=0.5, rely=0.45, anchor="center")
        ttk.Label(card, text="食途", style="Title.TLabel").pack(pady=15)
        ttk.Label(card, text="顾客点餐 / 商家出餐 / 骑手配送 / 平台管理").pack(pady=5)
        self.account = tk.StringVar(value="customer")
        self.password = tk.StringVar(value="123456")
        for title, variable, mask in [("账号", self.account, ""), ("密码", self.password, "•")]:
            ttk.Label(card, text=title).pack(anchor="w", pady=(10, 2))
            entry = ttk.Entry(card, textvariable=variable, show=mask, width=40)
            entry.pack(fill="x")
        ttk.Button(card, text="登录", command=lambda: self.call(self.login)).pack(fill="x", pady=15)
        ttk.Label(card, text="演示密码：123456；下列按钮自动填入账号").pack(pady=5)
        shortcuts = ttk.Frame(card)
        shortcuts.pack()
        accounts = [
            ("customer", "顾客"),
            ("merchant", "商家"),
            ("courier", "配送员"),
            ("admin", "管理员"),
            ("merchant2", "商家2"),
            ("multi", "多角色集成"),
        ]
        for position, (account, title) in enumerate(accounts):
            ttk.Button(shortcuts, text=title, command=lambda value=account: self.account.set(value)).grid(
                row=position // 3,
                column=position % 3,
                padx=4,
                pady=4,
                sticky="ew",
            )
        self.bind("<Return>", lambda _event: self.call(self.login))

    def login(self):
        self.session = self.service.login(self.account.get(), self.password.get())
        self.unbind("<Return>")
        self.show_workspace()

    def logout(self):
        if self.session:
            self.service.logout(self.session)
        self.session = None
        self.show_login()

    def show_workspace(self):
        self.clear()
        user = self.service.current_user(self.session)
        header = ttk.Frame(self.container)
        header.pack(fill="x")
        ttk.Label(header, text=f"食途 / {self.session.role.value}工作台", style="Title.TLabel").pack(
            side="left"
        )
        ttk.Label(header, text=f"{user.name}  |  {user.account}").pack(side="right", padx=10)
        role_bar = ttk.Frame(self.container)
        role_bar.pack(fill="x", pady=6)
        ttk.Label(role_bar, text="切换已有角色：").pack(side="left")
        for role in user.roles:
            ttk.Button(
                role_bar,
                text=role.value,
                command=lambda value=role: self.call(
                    lambda: self.switch(value),
                    "角色已切换",
                ),
            ).pack(side="left", padx=3)
        ttk.Button(role_bar, text="退出登录", command=self.logout).pack(side="right")
        clock = ttk.Frame(self.container)
        clock.pack(fill="x", pady=4)
        ttk.Label(clock, textvariable=self.clock_text).pack(side="left", padx=5)
        for title, seconds in [("+1 分钟", 60), ("+5 分钟", 300), ("+15 分钟", 900), ("+2 小时", 7200)]:
            ttk.Button(
                clock,
                text=title,
                command=lambda step=seconds: self.call(
                    lambda: self.service.advance(step),
                    "业务时间已推进，到期规则已执行",
                ),
            ).pack(side="left", padx=3)
        ttk.Button(clock, text="刷新", command=lambda: self.call(lambda: None)).pack(side="right")
        ttk.Label(
            self.container, text="实验时钟只在点击按钮时推进，退出后保留当前业务时间。", foreground="#586174"
        ).pack(anchor="w", pady=3)
        self.notebook = ttk.Notebook(self.container)
        self.notebook.pack(fill="both", expand=True, pady=6)
        view_class = {
            Role.CUSTOMER: CustomerView,
            Role.MERCHANT: MerchantView,
            Role.COURIER: CourierView,
            Role.ADMIN: AdminView,
        }[self.session.role]
        self.view = view_class(self)
        self.notification_tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(self.notification_tab, text="站内通知")
        button_bar(
            self.notification_tab,
            [
                (
                    "全部标为已读",
                    lambda: self.call(
                        lambda: self.service.mark_notifications_read(self.session),
                    ),
                )
            ],
        )
        self.notification_table = Table(
            self.notification_tab,
            [
                ("id", "编号"),
                ("body", "通知内容"),
                ("is_read", "已读 1/0"),
                ("created_at", "时间"),
            ],
        )
        self.notification_table.pack(fill="both", expand=True)
        self.refresh()

    def switch(self, role):
        self.session = self.service.switch_role(self.session, role)
        self.show_workspace()

    def refresh(self):
        if self.session is None or self.view is None:
            return
        self.clock_text.set(
            "业务时间："
            + datetime.fromtimestamp(self.service.now()).strftime(
                "%Y-%m-%d %H:%M:%S",
            )
        )
        self.view.refresh()
        self.notification_table.fill(self.service.notifications(self.session))

    def close_app(self):
        self.service.close()
        self.destroy()


class BaseView:
    def __init__(self, app):
        self.app = app
        self.service = app.service
        self.session = app.session

    def tab(self, title):
        frame = ttk.Frame(self.app.notebook, padding=8)
        self.app.notebook.add(frame, text=title)
        return frame

    def action(self, function):
        return lambda: self.app.call(function)

    def order_info(self, table):
        row = table.selected()
        detail = self.service.order_detail(self.session, row.get("order_id", row["id"]))
        window = tk.Toplevel(self.app)
        window.title("订单明细 / 价格快照 / 状态轨迹")
        window.geometry("780x600")
        text = tk.Text(window, wrap="word", padx=15, pady=15)
        text.pack(fill="both", expand=True)
        order = detail["order"]
        lines = [
            f"订单 #{order['id']}  {label(order['status'])}",
            f"地址：{order['address']}  联系人：{order['contact']}  电话：{order['phone']}",
            f"备注：{order['note']}",
            "",
            "下单时的菜品快照：",
        ]
        for item in detail["items"]:
            lines.append(
                f"{item['dish_name']} × {item['quantity']}  单价 ¥{format_money(item['unit_price'])}"
            )
        lines.extend(
            [
                "",
                f"菜品 ¥{format_money(order['subtotal'])}  包装 ¥{format_money(order['packaging'])}",
                f"配送 ¥{format_money(order['delivery'])}  优惠 ¥{format_money(order['discount'])}",
                f"应付 ¥{format_money(order['total'])}",
                "",
                "操作轨迹：",
            ]
        )
        for event in detail["history"]:
            stamp = datetime.fromtimestamp(event["created_at"]).strftime("%m-%d %H:%M:%S")
            lines.append(f"{stamp}  {event['action']}  {event['reason']}")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

    def dispute(self, table):
        row = table.selected()
        reason = simpledialog.askstring("订单申诉", "请填写具体问题：", parent=self.app)
        if reason is not None:
            self.service.raise_dispute(self.session, row.get("order_id", row["id"]), reason)


class CustomerView(BaseView):
    def __init__(self, app):
        super().__init__(app)
        browse = self.tab("店铺与菜品")
        search = ttk.Frame(browse)
        search.pack(fill="x")
        self.keyword = tk.StringVar()
        self.quantity = tk.StringVar(value="1")
        ttk.Label(search, text="菜名搜索").pack(side="left")
        ttk.Entry(search, textvariable=self.keyword, width=28).pack(side="left", padx=6)
        ttk.Button(search, text="查询", command=self.action(self.refresh)).pack(side="left")
        ttk.Label(search, text="购买数量").pack(side="left", padx=(20, 4))
        ttk.Entry(search, textvariable=self.quantity, width=8).pack(side="left")
        button_bar(browse, [("加入购物车", self.action(self.add))])
        self.dishes = Table(
            browse,
            [
                ("id", "菜品号"),
                ("shop_name", "店铺"),
                ("name", "菜名"),
                ("category_name", "分类"),
                ("price", "单价 / 元"),
                ("available", "可售库存"),
                ("status", "菜品状态"),
                ("shop_status", "营业状态"),
            ],
        )
        self.dishes.pack(fill="both", expand=True)
        cart_tab = self.tab("购物车与结算")
        button_bar(
            cart_tab,
            [
                ("修改数量", self.action(self.change)),
                ("移除", self.action(self.remove)),
                ("确认选中菜品变动", self.action(self.confirm_change)),
                ("提交订单 / 查看价格", self.action(self.submit)),
            ],
        )
        self.cart_table = Table(
            cart_tab,
            [
                ("dish_id", "菜品号"),
                ("shop_name", "店铺"),
                ("name", "菜品"),
                ("quantity", "数量"),
                ("snapshot_price", "加购价格 / 元"),
                ("price", "当前价格 / 元"),
                ("notice", "变动提示"),
            ],
        )
        self.cart_table.pack(fill="both", expand=True)
        order_tab = self.tab("我的订单")
        self.order_table = Table(order_tab, ORDER_COLUMNS)
        button_bar(
            order_tab,
            [
                ("订单详情", self.action(lambda: self.order_info(self.order_table))),
                ("模拟支付", self.action(self.pay)),
                ("取消未支付订单", self.action(self.cancel)),
                ("确认收货 / 自取", self.action(self.receive)),
                ("申诉", self.action(lambda: self.dispute(self.order_table))),
            ],
        )
        self.order_table.pack(fill="both", expand=True)

    def refresh(self):
        self.dishes.fill(self.service.catalog(self.keyword.get()))
        self.cart_table.fill(self.service.cart(self.session))
        self.order_table.fill(self.service.orders(self.session))

    def add(self):
        self.service.add_cart(self.session, self.dishes.selected()["id"], self.quantity.get())

    def change(self):
        row = self.cart_table.selected()
        quantity = simpledialog.askstring("修改数量", "新数量，0 表示移除：", parent=self.app)
        if quantity is not None:
            self.service.change_cart(self.session, row["dish_id"], quantity)

    def remove(self):
        self.service.change_cart(self.session, self.cart_table.selected()["dish_id"], 0)

    def confirm_change(self):
        row = self.cart_table.selected()
        if messagebox.askyesno(
            "确认最新信息", f"接受 {row['name']} 当前价格 ¥{format_money(row['price'])}？", parent=self.app
        ):
            self.service.confirm_cart_change(self.session, row["dish_id"])

    def submit(self):
        values = FormDialog(
            self.app,
            "填写交付信息",
            [
                ("kind", "交付方式", "DELIVERY", ["DELIVERY", "PICKUP"]),
                ("address", "收货地址（配送必填）", "校园宿舍服务点", None),
                ("contact", "联系人", "演示顾客", None),
                ("phone", "联系电话", "13800000000", None),
                ("note", "备注", "", None),
            ],
        ).result
        if values is None:
            return
        preview = self.service.preview(self.session, values["kind"])
        text = "\n".join(
            f"{row['shop']}：菜品 {format_money(row['subtotal'])} + 包装 {format_money(row['packaging'])}"
            f" + 配送 {format_money(row['delivery'])} - 优惠 {format_money(row['discount'])}"
            f" = ¥{format_money(row['total'])}"
            for row in preview
        )
        if not messagebox.askyesno("按店铺拆单与价格确认", text + "\n确认提交？", parent=self.app):
            return
        address = Address(values["address"], values["contact"], values["phone"])
        try:
            ids = self.service.submit(self.session, address, values["kind"], values["note"])
        except DuplicateOrder as error:
            if not messagebox.askyesno("重复下单提示", str(error), parent=self.app):
                return
            ids = self.service.submit(self.session, address, values["kind"], values["note"], confirm=True)
        messagebox.showinfo("提交成功", f"订单号：{ids}，请到“我的订单”支付。", parent=self.app)

    def pay(self):
        row = self.order_table.selected()
        values = FormDialog(
            self.app,
            "模拟支付，不发生真实扣款",
            [
                ("result", "网关结果", "SUCCESS", ["SUCCESS", "FAILED", "PENDING"]),
            ],
        ).result
        if values:
            payment = self.service.pay(self.session, row["id"], secrets.token_hex(12), values["result"])
            messagebox.showinfo(
                "支付结果", f"支付记录 #{payment['id']}：{payment['status']}", parent=self.app
            )

    def cancel(self):
        row = self.order_table.selected()
        self.service.cancel(self.session, row["id"])

    def receive(self):
        self.service.receive(self.session, self.order_table.selected()["id"])


class MerchantView(BaseView):
    def __init__(self, app):
        super().__init__(app)
        self.shop_id = self.service.merchant_shops(self.session)[0]["id"]
        catalog = self.tab("店铺与菜品维护")
        self.shop_text = tk.StringVar()
        ttk.Label(catalog, textvariable=self.shop_text).pack(anchor="w", pady=5)
        button_bar(
            catalog,
            [
                ("修改店铺 / 自动接单", self.action(self.edit_shop)),
                ("新增菜品", self.action(lambda: self.edit_dish(False))),
                ("编辑选中菜品", self.action(lambda: self.edit_dish(True))),
            ],
        )
        self.dishes = Table(
            catalog,
            [
                ("id", "菜品号"),
                ("name", "菜品"),
                ("category_name", "分类"),
                ("price", "单价 / 元"),
                ("status", "状态"),
                ("available", "可售"),
                ("locked", "待支付锁定"),
            ],
        )
        self.dishes.pack(fill="both", expand=True)
        orders = self.tab("接单与出餐")
        self.order_table = Table(orders, ORDER_COLUMNS)
        button_bar(
            orders,
            [
                ("订单详情", self.action(lambda: self.order_info(self.order_table))),
                (
                    "接单",
                    self.action(lambda: self.service.accept(self.session, self.order_table.selected()["id"])),
                ),
                ("拒单并退款", self.action(self.reject)),
                (
                    "登记出餐",
                    self.action(lambda: self.service.ready(self.session, self.order_table.selected()["id"])),
                ),
            ],
        )
        self.order_table.pack(fill="both", expand=True)

    def refresh(self):
        shop = self.service.merchant_shops(self.session)[0]
        self.shop_text.set(
            f"{shop['name']} / {label(shop['status'])} / 自动接单：{bool(shop['auto_accept'])}"
        )
        self.dishes.fill(self.service.catalog(shop_id=self.shop_id))
        self.order_table.fill(self.service.orders(self.session))

    def edit_shop(self):
        shop = self.service.merchant_shops(self.session)[0]
        values = FormDialog(
            self.app,
            "店铺设置",
            [
                ("name", "店名", shop["name"], None),
                ("address", "地址", shop["address"], None),
                ("hours", "展示营业时间", shop["hours"], None),
                ("status", "营业状态", shop["status"], ["OPEN", "RESTING", "CLOSED"]),
                ("auto", "自动接单", str(shop["auto_accept"]), ["0", "1"]),
            ],
        ).result
        if values:
            self.service.update_shop(
                self.session,
                self.shop_id,
                values["name"],
                values["address"],
                values["hours"],
                values["status"],
                values["auto"] == "1",
            )

    def edit_dish(self, editing):
        dish = self.dishes.selected() if editing else {}
        values = FormDialog(
            self.app,
            "菜品维护",
            [
                ("name", "菜名", dish.get("name", ""), None),
                ("price", "单价 / 元", format_money(dish.get("price", 0)), None),
                ("stock", "可售库存", dish.get("available", 20), None),
                ("category", "分类", dish.get("category_name", "主食"), None),
                ("status", "菜品状态", dish.get("status", "ON_SALE"), list(DishStatus.__members__)),
            ],
        ).result
        if values:
            self.service.save_dish(
                self.session,
                self.shop_id,
                values["name"],
                values["price"],
                values["stock"],
                values["category"],
                values["status"],
                dish.get("id"),
            )

    def reject(self):
        order_id = self.order_table.selected()["id"]
        reason = simpledialog.askstring("拒单", "填写拒单原因：", parent=self.app)
        if reason is not None:
            self.service.reject(self.session, order_id, reason)


class CourierView(BaseView):
    def __init__(self, app):
        super().__init__(app)
        hall = self.tab("配送大厅")
        self.profile = tk.StringVar()
        ttk.Label(hall, textvariable=self.profile).pack(anchor="w")
        button_bar(
            hall, [("上线 / 接单上限", self.action(self.settings)), ("抢选中任务", self.action(self.grab))]
        )
        self.hall = Table(
            hall,
            [
                ("id", "任务号"),
                ("order_id", "订单号"),
                ("shop_name", "取餐店铺"),
                ("shop_address", "取餐地址"),
                ("status", "状态"),
            ],
        )
        self.hall.pack(fill="both", expand=True)
        tasks = self.tab("我的配送任务")
        self.my_tasks = Table(
            tasks,
            [
                ("id", "任务号"),
                ("order_id", "订单号"),
                ("status", "任务状态"),
                ("address", "送达地址"),
                ("contact", "联系人"),
                ("phone", "联系电话"),
            ],
        )
        button_bar(
            tasks,
            [
                ("订单详情", self.action(lambda: self.order_info(self.my_tasks))),
                ("确认取餐", self.action(self.pickup)),
                ("确认送达", self.action(lambda: self.deliver(False))),
                ("配送失败 / 图片留证", self.action(lambda: self.deliver(True))),
                ("申诉", self.action(lambda: self.dispute(self.my_tasks))),
            ],
        )
        self.my_tasks.pack(fill="both", expand=True)

    def refresh(self):
        profile = self.service.courier_profile(self.session)
        self.profile.set(
            f"在线：{bool(profile['online'])}  在途 {profile['active_orders']} / {profile['max_orders']}"
        )
        self.hall.fill(self.service.tasks(self.session, hall=True))
        self.my_tasks.fill(self.service.tasks(self.session))

    def settings(self):
        profile = self.service.courier_profile(self.session)
        values = FormDialog(
            self.app,
            "配送员设置",
            [
                ("online", "在线 1 / 离线 0", profile["online"], ["0", "1"]),
                ("maximum", "接单上限 1-20", profile["max_orders"], None),
            ],
        ).result
        if values:
            self.service.set_courier(self.session, values["online"] == "1", values["maximum"])

    def grab(self):
        self.service.grab(self.session, self.hall.selected()["id"])

    def pickup(self):
        self.service.pick_up(self.session, self.my_tasks.selected()["id"])

    def deliver(self, failed):
        task_id = self.my_tasks.selected()["id"]
        path = ""
        caption = "正常送达"
        if failed:
            caption = simpledialog.askstring("配送失败", "请说明异常和餐品放置地点：", parent=self.app)
            if caption is None:
                return
            path = filedialog.askopenfilename(
                parent=self.app, title="选择本地证据图片", filetypes=[("图片", "*.png *.jpg *.jpeg *.webp")]
            )
            if not path:
                return
        self.service.deliver(self.session, task_id, path, caption, failed)


class AdminView(BaseView):
    def __init__(self, app):
        super().__init__(app)
        orders = self.tab("平台订单")
        self.stats = tk.StringVar()
        ttk.Label(orders, textvariable=self.stats).pack(anchor="w", pady=4)
        self.order_table = Table(orders, ORDER_COLUMNS)
        button_bar(
            orders,
            [
                ("订单详情", self.action(lambda: self.order_info(self.order_table))),
                ("配送失败审核退款", self.action(self.refund)),
                ("模拟异步支付回调", self.action(self.callback)),
            ],
        )
        self.order_table.pack(fill="both", expand=True)
        disputes = self.tab("申诉处理")
        button_bar(disputes, [("处理选中申诉", self.action(self.resolve))])
        self.dispute_table = Table(
            disputes,
            [
                ("id", "申诉号"),
                ("order_id", "订单号"),
                ("reason", "原因"),
                ("status", "状态"),
                ("resolution", "处理意见"),
            ],
        )
        self.dispute_table.pack(fill="both", expand=True)
        users = self.tab("用户与店铺")
        button_bar(
            users,
            [
                ("启用用户", self.action(lambda: self.enable(True))),
                ("禁用用户", self.action(lambda: self.enable(False))),
                ("停业 / 恢复店铺", self.action(self.suspend)),
            ],
        )
        self.user_table = Table(
            users,
            [
                ("id", "用户号"),
                ("account", "账号"),
                ("name", "姓名"),
                ("roles", "角色"),
                ("enabled", "可用 1/0"),
                ("credit", "信誉分"),
            ],
        )
        self.user_table.pack(fill="both", expand=True)
        audit = self.tab("日志与交易")
        button_bar(
            audit,
            [
                ("归档交易记录", self.action(lambda: self.service.archive_transactions(self.session))),
                ("导出审计 JSON", self.action(self.export)),
            ],
        )
        self.audit_notebook = ttk.Notebook(audit)
        self.audit_notebook.pack(fill="both", expand=True)
        self.log_table = Table(
            self.audit_notebook,
            [
                ("id", "编号"),
                ("operator_id", "操作者"),
                ("action", "动作"),
                ("order_id", "订单"),
                ("reason", "说明"),
                ("created_at", "时间"),
            ],
        )
        self.transaction_table = Table(
            self.audit_notebook,
            [
                ("id", "流水号"),
                ("order_id", "订单号"),
                ("kind", "类型"),
                ("amount", "金额 / 元"),
                ("archived_at", "归档时间"),
            ],
        )
        self.audit_notebook.add(self.log_table, text="操作日志")
        self.audit_notebook.add(self.transaction_table, text="交易记录（不可删除）")

    def refresh(self):
        self.stats.set(
            "  |  ".join(f"{key}：{value}" for key, value in self.service.statistics(self.session).items())
        )
        self.order_table.fill(self.service.orders(self.session))
        self.dispute_table.fill(self.service.disputes(self.session))
        self.user_table.fill(self.service.users(self.session))
        self.log_table.fill(self.service.logs(self.session))
        self.transaction_table.fill(self.service.transactions(self.session))

    def refund(self):
        order_id = self.order_table.selected()["id"]
        reason = simpledialog.askstring("配送失败审核", "请填写批准退款的理由：", parent=self.app)
        if reason is not None:
            self.service.audit_failure(self.session, order_id, reason)

    def callback(self):
        payment_id = simpledialog.askinteger("模拟网关回调", "输入 PENDING 支付的记录号：", parent=self.app)
        if payment_id:
            self.service.settle_pending(self.session, payment_id)

    def resolve(self):
        dispute_id = self.dispute_table.selected()["id"]
        resolution = simpledialog.askstring("处理申诉", "处理意见：", parent=self.app)
        if resolution is not None:
            self.service.resolve(self.session, dispute_id, resolution)

    def enable(self, enabled):
        self.service.set_user_enabled(self.session, self.user_table.selected()["id"], enabled)

    def suspend(self):
        shops = self.service.shops()
        options = [str(shop["id"]) for shop in shops]
        values = FormDialog(
            self.app,
            "平台营业管理",
            [
                (
                    "shop",
                    "店铺编号 " + " / ".join(f"{s['id']}:{s['name']}" for s in shops),
                    options[0],
                    options,
                ),
                ("suspend", "停业 1 / 恢复 0", "1", ["0", "1"]),
                ("reason", "处理理由", "", None),
            ],
        ).result
        if values:
            self.service.suspend_shop(
                self.session, int(values["shop"]), values["suspend"] == "1", values["reason"]
            )

    def export(self):
        path = filedialog.asksaveasfilename(
            parent=self.app, title="导出审计记录", defaultextension=".json", filetypes=[("JSON", "*.json")]
        )
        if path:
            self.service.export_audit(self.session, path)
