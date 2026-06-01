"""
بات تلگرام دستیار عکاس — نسخه با کد تخفیف
نصب:  pip install python-telegram-bot python-dotenv
اجرا: python photo_bot.py
"""

import logging
import os
import time
import html
import json
from collections import defaultdict
from datetime import datetime, timezone
from dotenv import load_dotenv

from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)

# ══════════════════════════════════════════════════════════════
#  بارگذاری تنظیمات از فایل .env
# ══════════════════════════════════════════════════════════════
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = set(
    int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()
)

if not BOT_TOKEN:
    raise RuntimeError("❌ BOT_TOKEN در فایل .env تنظیم نشده!")

# ─── قیمت‌ها (تومان) ───────────────────────────────────────
PRICE_WITH_EDIT    = 300_000
PRICE_WITHOUT_EDIT = 150_000
PRICE_EVENT        = 3_000_000
PREPAY_PERCENT     = 0.30

# ─── محدودیت‌های امنیتی ────────────────────────────────────
MAX_PHOTO_COUNT   = 5_000
RATE_LIMIT_MSGS   = 10
RATE_LIMIT_WINDOW = 60
BLOCKED_USERS: set = set()

# ─── فایل ذخیره کدهای تخفیف ───────────────────────────────
COUPONS_FILE = "coupons.json"

# ─── مراحل مکالمه ──────────────────────────────────────────
CHOOSE_TYPE, GET_COUNT, ASK_COUPON, GET_COUPON = range(4)

# ─── لاگ‌گذاری ─────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    level=logging.INFO,
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

# ─── ردیابی نرخ پیام ───────────────────────────────────────
_user_msg_times: dict = defaultdict(list)


# ══════════════════════════════════════════════════════════════
#  مدیریت کدهای تخفیف
# ══════════════════════════════════════════════════════════════

def load_coupons() -> dict:
    """
    ساختار هر کوپن در JSON:
    {
      "CODE": {
        "percent": 20,          ← درصد تخفیف
        "max_uses": 5,          ← حداکثر تعداد استفاده (0 = نامحدود)
        "used_count": 0,        ← تعداد استفاده شده
        "used_by": [uid, ...]   ← آیدی‌های استفاده‌کننده
      }
    }
    """
    if not os.path.exists(COUPONS_FILE):
        return {}
    with open(COUPONS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_coupons(coupons: dict) -> None:
    with open(COUPONS_FILE, "w", encoding="utf-8") as f:
        json.dump(coupons, f, ensure_ascii=False, indent=2)


def validate_coupon(code: str, user_id: int) -> tuple[bool, str, int]:
    """
    اعتبارسنجی کد تخفیف.
    برمی‌گرداند: (valid, message, discount_percent)
    """
    coupons = load_coupons()
    code_upper = code.strip().upper()

    if code_upper not in coupons:
        return False, "❌ کد تخفیف معتبر نیست.", 0

    coupon = coupons[code_upper]

    # بررسی محدودیت استفاده
    max_uses = coupon.get("max_uses", 0)
    if max_uses > 0 and coupon.get("used_count", 0) >= max_uses:
        return False, "❌ این کد تخفیف به پایان رسیده است.", 0

    # بررسی استفاده قبلی توسط همین کاربر
    if user_id in coupon.get("used_by", []):
        return False, "❌ شما قبلاً از این کد تخفیف استفاده کرده‌اید.", 0

    percent = coupon.get("percent", 0)
    return True, f"✅ کد تخفیف {percent}٪ اعمال شد!", percent


def consume_coupon(code: str, user_id: int) -> None:
    """استفاده از کد تخفیف را ثبت می‌کند."""
    coupons = load_coupons()
    code_upper = code.strip().upper()
    if code_upper in coupons:
        coupons[code_upper]["used_count"] = coupons[code_upper].get("used_count", 0) + 1
        if user_id not in coupons[code_upper].get("used_by", []):
            coupons[code_upper].setdefault("used_by", []).append(user_id)
        save_coupons(coupons)


# ══════════════════════════════════════════════════════════════
#  توابع امنیتی
# ══════════════════════════════════════════════════════════════

def is_rate_limited(user_id: int) -> bool:
    now = time.time()
    _user_msg_times[user_id] = [t for t in _user_msg_times[user_id] if now - t < RATE_LIMIT_WINDOW]
    if len(_user_msg_times[user_id]) >= RATE_LIMIT_MSGS:
        return True
    _user_msg_times[user_id].append(now)
    return False


def is_blocked(user_id: int) -> bool:
    return user_id in BLOCKED_USERS


def safe_text(text: str, max_len: int = 200) -> str:
    return html.escape(str(text))[:max_len]


def log_event(action: str, update: Update) -> None:
    user = update.effective_user
    uid  = user.id if user else "unknown"
    name = safe_text(user.full_name) if user else "unknown"
    ts   = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    logger.info(f"[{action}] user={uid} name={name} time={ts}")


async def security_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if not user:
        return False
    if not update.message or not update.message.text:
        return False
    uid = user.id
    if is_blocked(uid):
        logger.warning(f"[BLOCKED] user={uid}")
        await update.message.reply_text("⛔ دسترسی شما محدود شده است.")
        return False
    if is_rate_limited(uid):
        logger.warning(f"[RATE_LIMIT] user={uid}")
        await update.message.reply_text("⚠️ تعداد پیام‌های شما زیاد است. لطفاً چند لحظه صبر کنید.")
        return False
    if update.effective_chat and update.effective_chat.type != "private":
        await update.message.reply_text("❌ این بات فقط در چت خصوصی کار می‌کند.")
        return False
    return True


# ══════════════════════════════════════════════════════════════
#  تابع نمایش فاکتور نهایی
# ══════════════════════════════════════════════════════════════

def build_invoice(order_type: str, count: int, price_per: int, discount_percent: int, coupon_code: str = "") -> str:
    type_label = "با ادیت" if order_type == "with_edit" else "بدون ادیت"
    original   = count * price_per
    discount_amount = int(original * discount_percent / 100)
    total      = original - discount_amount
    prepay     = int(total * PREPAY_PERCENT)
    remaining  = total - prepay

    lines = [
        "📸 *خلاصه سفارش*\n",
        "━━━━━━━━━━━━━━━━━━",
        f"🔹 نوع:         {type_label}",
        f"🔹 تعداد:       {count} عکس",
        f"🔹 قیمت واحد:  {price_per:,} تومان",
        "━━━━━━━━━━━━━━━━━━",
    ]

    if discount_percent > 0:
        lines += [
            f"💵 قیمت اولیه:       {original:,} تومان",
            f"🎟 تخفیف ({discount_percent}٪ — {coupon_code}): ~~{discount_amount:,}~~ تومان",
            f"💰 قیمت نهایی:       *{total:,} تومان*",
        ]
    else:
        lines.append(f"💰 قیمت کل:          *{original:,} تومان*")

    lines += [
        f"💳 پیش‌پرداخت (۳۰٪): *{prepay:,} تومان*",
        f"📅 مانده:             *{remaining:,} تومان*",
        "━━━━━━━━━━━━━━━━━━\n",
        "برای سفارش جدید /start بزن 🔄",
    ]
    return "\n".join(lines)


def build_event_invoice(discount_percent: int, coupon_code: str = "") -> str:
    original        = PRICE_EVENT
    discount_amount = int(original * discount_percent / 100)
    total           = original - discount_amount
    prepay          = int(total * PREPAY_PERCENT)
    remaining       = total - prepay

    lines = [
        "🎉 *عکاسی مجالس*\n",
        "━━━━━━━━━━━━━━━━━━",
        "📦 پکیج شامل ۱۰۰ عکس (بدون ادیت)\n",
    ]

    if discount_percent > 0:
        lines += [
            f"💵 قیمت اولیه:       {original:,} تومان",
            f"🎟 تخفیف ({discount_percent}٪ — {coupon_code}): ~~{discount_amount:,}~~ تومان",
            f"💰 قیمت نهایی:       *{total:,} تومان*",
        ]
    else:
        lines.append(f"💰 قیمت کل:          *{original:,} تومان*")

    lines += [
        f"💳 پیش‌پرداخت (۳۰٪): *{prepay:,} تومان*",
        f"📅 مانده پس از جلسه: *{remaining:,} تومان*",
        "━━━━━━━━━━━━━━━━━━\n",
        "برای شروع مجدد /start بزن 🔄",
    ]
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════
#  مراحل مکالمه
# ══════════════════════════════════════════════════════════════

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await security_check(update, context):
        return ConversationHandler.END

    log_event("START", update)
    context.user_data.clear()  # پاک‌سازی داده قبلی

    keyboard = [["📷 عکس با ادیت"], ["🖼 عکس بدون ادیت"], ["🎉 عکاسی مجالس"]]
    markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)
    first_name = safe_text(update.effective_user.first_name, 50)

    await update.message.reply_text(
        f"سلام {first_name} عزیز 👋\n\n"
        "به دستیار استودیو عکاسی خوش اومدی 📸\n\n"
        "لطفاً نوع سفارشت رو انتخاب کن:",
        reply_markup=markup,
    )
    return CHOOSE_TYPE


async def choose_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await security_check(update, context):
        return ConversationHandler.END

    text = update.message.text

    if text == "📷 عکس با ادیت":
        context.user_data.update({"type": "with_edit", "price_per": PRICE_WITH_EDIT})
        log_event("CHOOSE_WITH_EDIT", update)
        await update.message.reply_text(
            "✅ عکس با ادیت انتخاب شد.\n\n"
            "قیمت هر عکس: *۳۰۰,۰۰۰ تومان*\n\n"
            f"📌 چند عکس نیاز داری؟ (عدد بین ۱ تا {MAX_PHOTO_COUNT:,} بنویس)",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardRemove(),
        )
        return GET_COUNT

    elif text == "🖼 عکس بدون ادیت":
        context.user_data.update({"type": "without_edit", "price_per": PRICE_WITHOUT_EDIT})
        log_event("CHOOSE_WITHOUT_EDIT", update)
        await update.message.reply_text(
            "✅ عکس بدون ادیت انتخاب شد.\n\n"
            "قیمت هر عکس: *۱۵۰,۰۰۰ تومان*\n\n"
            f"📌 چند عکس نیاز داری؟ (عدد بین ۱ تا {MAX_PHOTO_COUNT:,} بنویس)",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardRemove(),
        )
        return GET_COUNT

    elif text == "🎉 عکاسی مجالس":
        log_event("CHOOSE_EVENT", update)
        context.user_data["type"] = "event"
        # پرسیدن کد تخفیف برای مجالس هم
        return await ask_coupon_step(update, context)

    else:
        logger.warning(f"[UNKNOWN_INPUT] user={update.effective_user.id} text={safe_text(text, 50)}")
        await update.message.reply_text("☝️ لطفاً یکی از گزینه‌های منو رو انتخاب کن.")
        return CHOOSE_TYPE


async def get_count(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await security_check(update, context):
        return ConversationHandler.END

    raw = update.message.text.strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))

    if not raw.isdigit() or int(raw) == 0:
        logger.warning(f"[INVALID_COUNT] user={update.effective_user.id} input={safe_text(raw)}")
        await update.message.reply_text("❌ لطفاً یه عدد درست وارد کن (مثلاً: ۵ یا 10)")
        return GET_COUNT

    count = int(raw)
    if count > MAX_PHOTO_COUNT:
        await update.message.reply_text(
            f"❌ حداکثر تعداد سفارش {MAX_PHOTO_COUNT:,} عکس است.\nبرای سفارش بیشتر با ما تماس بگیرید."
        )
        return GET_COUNT

    context.user_data["count"] = count
    return await ask_coupon_step(update, context)


async def ask_coupon_step(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """مرحله پرسیدن کد تخفیف با دکمه‌های inline"""
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎟 دارم، کد تخفیف وارد می‌کنم", callback_data="has_coupon")],
        [InlineKeyboardButton("⏭ ندارم، ادامه بده", callback_data="no_coupon")],
    ])
    await update.message.reply_text(
        "🎟 آیا کد تخفیف داری؟",
        reply_markup=keyboard,
    )
    return ASK_COUPON


async def coupon_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """پاسخ به دکمه‌های inline کد تخفیف"""
    query = update.callback_query
    await query.answer()

    if query.data == "has_coupon":
        await query.edit_message_text("✍️ کد تخفیف خودت رو بنویس:")
        return GET_COUPON

    # بدون کد تخفیف
    context.user_data["discount"] = 0
    context.user_data["coupon"]   = ""
    return await finalize_order(update, context)


async def get_coupon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await security_check(update, context):
        return ConversationHandler.END

    code    = update.message.text.strip().upper()
    user_id = update.effective_user.id

    # اعتبارسنجی کد
    valid, msg, percent = validate_coupon(code, user_id)

    if not valid:
        logger.info(f"[INVALID_COUPON] user={user_id} code={safe_text(code)}")
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 دوباره امتحان کن", callback_data="has_coupon")],
            [InlineKeyboardButton("⏭ بدون تخفیف ادامه بده", callback_data="no_coupon")],
        ])
        await update.message.reply_text(msg, reply_markup=keyboard)
        return ASK_COUPON

    # کد معتبر — ثبت مصرف
    consume_coupon(code, user_id)
    context.user_data["discount"] = percent
    context.user_data["coupon"]   = code
    logger.info(f"[COUPON_USED] user={user_id} code={code} percent={percent}")

    await update.message.reply_text(msg)
    return await finalize_order(update, context)


async def finalize_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """ساخت و ارسال فاکتور نهایی"""
    data     = context.user_data
    discount = data.get("discount", 0)
    coupon   = data.get("coupon", "")

    # تعیین اینکه آیا update از callback یا message آمده
    send = update.callback_query.message.reply_text if update.callback_query else update.message.reply_text

    if data.get("type") == "event":
        text = build_event_invoice(discount, coupon)
    else:
        text = build_invoice(
            order_type    = data["type"],
            count         = data["count"],
            price_per     = data["price_per"],
            discount_percent = discount,
            coupon_code   = coupon,
        )

    log_event(f"ORDER_FINAL type={data.get('type')} discount={discount}%", update if update.message else update)

    await send(text, parse_mode="Markdown")
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    log_event("CANCEL", update)
    await update.message.reply_text(
        "❌ سفارش لغو شد.\nبرای شروع مجدد /start بزن.",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await security_check(update, context):
        return
    await update.message.reply_text(
        "📋 *راهنما*\n\n"
        "/start — شروع سفارش جدید\n"
        "/cancel — لغو سفارش فعلی\n"
        "/help — نمایش این پیام\n\n"
        "💡 *تعرفه‌ها:*\n"
        "• عکس با ادیت: ۳۰۰,۰۰۰ تومان\n"
        "• عکس بدون ادیت: ۱۵۰,۰۰۰ تومان\n"
        "• مجالس (۱۰۰ عکس): ۳,۰۰۰,۰۰۰ تومان\n"
        "• پیش‌پرداخت: ۳۰٪ از مبلغ کل",
        parse_mode="Markdown",
    )


# ══════════════════════════════════════════════════════════════
#  دستورات ادمین — مدیریت کوپن‌ها
# ══════════════════════════════════════════════════════════════

async def admin_addcoupon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /addcoupon CODE PERCENT [MAX_USES]
    مثال: /addcoupon SUMMER25 25 100
    """
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return

    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /addcoupon CODE PERCENT [MAX\\_USES]\n"
            "مثال: /addcoupon SUMMER25 25 100\n"
            "مثال بدون محدودیت: /addcoupon VIP10 10",
            parse_mode="Markdown",
        )
        return

    code    = args[0].upper()
    percent = args[1]
    max_uses = args[2] if len(args) >= 3 else "0"

    if not percent.isdigit() or not (1 <= int(percent) <= 100):
        await update.message.reply_text("❌ درصد تخفیف باید عددی بین ۱ تا ۱۰۰ باشد.")
        return
    if not max_uses.isdigit():
        await update.message.reply_text("❌ تعداد استفاده باید عدد باشد (0 = نامحدود).")
        return

    coupons = load_coupons()
    coupons[code] = {
        "percent":   int(percent),
        "max_uses":  int(max_uses),
        "used_count": coupons.get(code, {}).get("used_count", 0),
        "used_by":    coupons.get(code, {}).get("used_by", []),
    }
    save_coupons(coupons)

    limit_text = f"{max_uses} بار" if int(max_uses) > 0 else "نامحدود"
    logger.info(f"[ADMIN_ADDCOUPON] admin={uid} code={code} percent={percent} max={max_uses}")
    await update.message.reply_text(
        f"✅ کد تخفیف ساخته شد:\n\n"
        f"🎟 کد:     `{code}`\n"
        f"💸 تخفیف:  {percent}٪\n"
        f"🔢 محدودیت: {limit_text}",
        parse_mode="Markdown",
    )


async def admin_listcoupons(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/listcoupons — لیست همه کوپن‌ها"""
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return

    coupons = load_coupons()
    if not coupons:
        await update.message.reply_text("📭 هیچ کد تخفیفی وجود ندارد.")
        return

    lines = ["📋 *کدهای تخفیف فعال:*\n"]
    for code, info in coupons.items():
        max_u  = info.get("max_uses", 0)
        used   = info.get("used_count", 0)
        limit  = f"{used}/{max_u}" if max_u > 0 else f"{used}/∞"
        lines.append(
            f"🎟 `{code}` — {info['percent']}٪ — استفاده: {limit}"
        )

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def admin_delcoupon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delcoupon CODE — حذف یک کوپن"""
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return

    args = context.args
    if not args:
        await update.message.reply_text("استفاده: /delcoupon CODE")
        return

    code    = args[0].upper()
    coupons = load_coupons()
    if code not in coupons:
        await update.message.reply_text(f"❌ کد `{code}` پیدا نشد.", parse_mode="Markdown")
        return

    del coupons[code]
    save_coupons(coupons)
    logger.info(f"[ADMIN_DELCOUPON] admin={uid} code={code}")
    await update.message.reply_text(f"🗑 کد `{code}` حذف شد.", parse_mode="Markdown")


async def admin_block(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("استفاده: /block <user_id>")
        return
    target = int(args[0])
    BLOCKED_USERS.add(target)
    logger.warning(f"[ADMIN_BLOCK] admin={uid} blocked user={target}")
    await update.message.reply_text(f"✅ کاربر {target} مسدود شد.")


async def admin_unblock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("استفاده: /unblock <user_id>")
        return
    target = int(args[0])
    BLOCKED_USERS.discard(target)
    logger.info(f"[ADMIN_UNBLOCK] admin={uid} unblocked user={target}")
    await update.message.reply_text(f"✅ کاربر {target} از مسدودی خارج شد.")


# ══════════════════════════════════════════════════════════════
#  خطاگیر سراسری
# ══════════════════════════════════════════════════════════════

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error(f"[ERROR] {context.error}", exc_info=context.error)


# ══════════════════════════════════════════════════════════════
#  راه‌اندازی بات
# ══════════════════════════════════════════════════════════════

def main() -> None:
    app = Application.builder().token(BOT_TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            CHOOSE_TYPE: [MessageHandler(filters.TEXT & ~filters.COMMAND, choose_type)],
            GET_COUNT:   [MessageHandler(filters.TEXT & ~filters.COMMAND, get_count)],
            ASK_COUPON:  [CallbackQueryHandler(coupon_callback, pattern="^(has_coupon|no_coupon)$")],
            GET_COUPON:  [MessageHandler(filters.TEXT & ~filters.COMMAND, get_coupon)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        conversation_timeout=300,
    )

    app.add_handler(conv_handler)
    app.add_handler(CommandHandler("help",        help_cmd))
    app.add_handler(CommandHandler("cancel",      cancel))
    app.add_handler(CommandHandler("block",       admin_block))
    app.add_handler(CommandHandler("unblock",     admin_unblock))
    app.add_handler(CommandHandler("addcoupon",   admin_addcoupon))
    app.add_handler(CommandHandler("listcoupons", admin_listcoupons))
    app.add_handler(CommandHandler("delcoupon",   admin_delcoupon))
    app.add_error_handler(error_handler)

    logger.info("✅ بات با موفقیت راه‌اندازی شد 🚀")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
