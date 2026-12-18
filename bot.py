import asyncio
import json
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.methods import SendMessage
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from core.ai_assistant import ask_gemini_with_tools, execute_pending_action, get_gemini_config
from core.crm_helpers import compute_available_slots
from core.models import (
    Appointment,
    Barber,
    BarberTimeOff,
    Customer,
    DebtLedger,
    Notification,
    Profile,
    Rating,
    Service,
)
from translit import to_cyrillic

TOKEN = settings.TELEGRAM_BOT_TOKEN
bot = Bot(TOKEN) if TOKEN else None
dp = Dispatcher()
_TG_AI_PENDING = {}

# ---------- Til (lotin / kirill) ----------
LANG_FILE = Path(__file__).resolve().parent / "bot_lang.json"
try:
    _LANGS = json.loads(LANG_FILE.read_text(encoding="utf-8"))
except Exception:
    _LANGS = {}


def get_lang(chat_id):
    return _LANGS.get(str(chat_id), "lat")


def set_lang(chat_id, lang):
    _LANGS[str(chat_id)] = lang
    try:
        LANG_FILE.write_text(json.dumps(_LANGS, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        print("Til saqlanmadi:", exc)


def _is_lang_menu(markup):
    return isinstance(markup, InlineKeyboardMarkup) and any(
        (b.callback_data or "").startswith("lang:")
        for row in markup.inline_keyboard
        for b in row
    )


def _tr_markup(markup):
    if isinstance(markup, InlineKeyboardMarkup):
        return markup.model_copy(
            update={
                "inline_keyboard": [
                    [b.model_copy(update={"text": to_cyrillic(b.text)}) for b in row]
                    for row in markup.inline_keyboard
                ]
            }
        )
    if isinstance(markup, ReplyKeyboardMarkup):
        return markup.model_copy(
            update={
                "keyboard": [
                    [b.model_copy(update={"text": to_cyrillic(b.text)}) for b in row]
                    for row in markup.keyboard
                ]
            }
        )
    return markup


class CyrillicMiddleware(BaseRequestMiddleware):
    """Foydalanuvchi kirill tanlagan bo'lsa, botning barcha matn va tugmalarini kirillga o'tkazadi."""

    async def __call__(self, make_request, bot, method):
        if (
            isinstance(method, SendMessage)
            and get_lang(method.chat_id) == "cyr"
            and not _is_lang_menu(method.reply_markup)
        ):
            method = method.model_copy(
                update={
                    "text": to_cyrillic(method.text),
                    "reply_markup": _tr_markup(method.reply_markup),
                }
            )
        return await make_request(bot, method)


if bot:
    bot.session.middleware(CyrillicMiddleware())


class BookingState(StatesGroup):
    service = State()
    barber = State()
    date = State()
    time = State()
    name = State()
    phone = State()


class MiniChatState(StatesGroup):
    chat = State()


@sync_to_async
def link_phone(chat_id: int, phone: str):
    customer = Customer.objects.filter(phone=phone).first()
    if customer:
        customer.telegram_chat_id = str(chat_id)
        customer.save(update_fields=["telegram_chat_id"])
    linked = bool(customer)
    for p in Profile.objects.filter(phone=phone):
        p.telegram_chat_id = str(chat_id)
        p.save(update_fields=["telegram_chat_id"])
        linked = True
    return str(customer) if customer else ("profilingiz" if linked else None)


@sync_to_async
def upcoming_for_chat(chat_id: int):
    today = timezone.localdate()
    return list(
        Appointment.objects.filter(
            customer__telegram_chat_id=str(chat_id),
            date__gte=today,
            status__in=["waiting", "confirmed", "progress"],
        )
        .select_related("service", "barber", "customer")[:10]
    )


@sync_to_async
def active_services():
    return list(
        Service.objects.filter(is_active=True).prefetch_related("images").order_by("name")
    )


@sync_to_async
def service_info(service_id):
    s = Service.objects.get(pk=service_id, is_active=True)
    image_paths = []
    for x in s.images.all():
        if not x.image:
            continue
        try:
            p = Path(x.image.path)
        except (NotImplementedError, ValueError):
            p = Path(settings.MEDIA_ROOT) / str(x.image.name)
        if p.is_file():
            image_paths.append(str(p))
    return {
        "id": s.id,
        "name": s.name,
        "description": s.description,
        "price": s.price,
        "duration": s.duration,
        "images": image_paths,
    }


@sync_to_async
def active_barbers(service_id=None):
    qs = Barber.objects.filter(is_active=True).select_related("user")
    if service_id and Service.objects.filter(pk=service_id, barbers__isnull=False).exists():
        qs = qs.filter(services__id=service_id)
    return list(qs.order_by("user__first_name", "user__username"))


@sync_to_async
def available_times(barber_id, service_id, selected_date):
    service = Service.objects.get(pk=service_id, is_active=True)
    barber = Barber.objects.get(pk=barber_id, is_active=True)
    return compute_available_slots(barber, service, selected_date)


@sync_to_async
@transaction.atomic
def create_booking(chat_id, service_id, barber_id, selected_date, start_time, name, phone):
    service = Service.objects.select_for_update().get(pk=service_id, is_active=True)
    barber = Barber.objects.get(pk=barber_id, is_active=True)
    if barber.services.exists() and not barber.services.filter(pk=service.id).exists():
        raise ValueError("Bu xizmatni tanlangan barber bajarmaydi.")
    if not barber.works_on(selected_date):
        raise ValueError("Bu kuni barber ishlamaydi.")
    first, *last = name.strip().split()
    last_name = " ".join(last)
    st = datetime.strptime(start_time, "%H:%M").time()
    end = (datetime.combine(selected_date, st) + timedelta(minutes=service.duration)).time()
    if st < barber.work_start or end > barber.work_end:
        raise ValueError("Tanlangan vaqt ish jadvaliga kirmaydi.")
    if BarberTimeOff.objects.filter(
        barber=barber, date=selected_date, start_time__lt=end, end_time__gt=st
    ).exists():
        raise ValueError("Bu vaqt barber tomonidan vaqtincha yopilgan.")
    if Appointment.objects.filter(
        barber=barber,
        date=selected_date,
        status__in=["waiting", "confirmed", "progress"],
        start_time__lt=end,
        end_time__gt=st,
    ).exists():
        raise ValueError("Bu vaqt hozirgina band bo‘lib qoldi. Boshqa vaqtni tanlang.")
    customer, _ = Customer.objects.get_or_create(
        phone=phone, defaults={"first_name": first, "last_name": last_name}
    )
    customer.first_name = first
    customer.last_name = last_name
    customer.telegram_chat_id = str(chat_id)
    customer.save(update_fields=["first_name", "last_name", "telegram_chat_id"])
    ap = Appointment.objects.create(
        customer=customer,
        barber=barber,
        service=service,
        date=selected_date,
        start_time=st,
        end_time=end,
        status="waiting",
        price_snapshot=service.price,
        duration_snapshot=service.duration,
    )
    profiles = list(Profile.objects.filter(role="director")) + list(
        Profile.objects.filter(user=barber.user)
    )
    msg = (
        f"🔔 <b>Yangi navbat!</b>\n👤 {customer}\n💈 {barber}\n✂ {service.name}\n"
        f"📅 {selected_date:%d.%m.%Y}\n🕐 {st:%H:%M}–{end:%H:%M}\n💰 {service.price:,.0f} so‘m"
    )
    for p in {x.pk: x for x in profiles}.values():
        if p.telegram_chat_id:
            Notification.objects.create(recipient=p, appointment=ap, message=msg)
    return ap.id, service.name, str(barber), service.price


@sync_to_async
def notifications_due():
    return list(Notification.objects.filter(sent=False).select_related("recipient"))[:30]


@sync_to_async
def mark_notification(pk):
    Notification.objects.filter(pk=pk).update(sent=True)


@sync_to_async
def reminders_due():
    now = timezone.localtime()
    result = []
    for ap in Appointment.objects.filter(
        date=now.date(), status__in=["waiting", "confirmed"], reminder_sent=False
    ).select_related("customer", "service", "barber"):
        target = timezone.make_aware(
            datetime.combine(ap.date, ap.start_time), timezone.get_current_timezone()
        )
        minutes = ap.customer.notify_minutes or settings.TELEGRAM_REMINDER_MINUTES
        if timedelta(0) <= target - now <= timedelta(minutes=minutes):
            result.append(ap)
    return result


@sync_to_async
def mark_reminded(pk):
    Appointment.objects.filter(pk=pk).update(reminder_sent=True)


@sync_to_async
def confirm_attendance_for_chat(chat_id: int, aid: int):
    ap = (
        Appointment.objects.filter(
            pk=aid,
            customer__telegram_chat_id=str(chat_id),
            status__in=["waiting", "confirmed"],
        )
        .select_related("barber", "barber__user", "customer")
        .first()
    )
    if not ap:
        return False
    ap.client_confirmed = True
    if ap.status == "waiting":
        ap.status = "confirmed"
    ap.save(update_fields=["client_confirmed", "status"])
    for p in list(Profile.objects.filter(role="director")) + list(
        Profile.objects.filter(user=ap.barber.user)
    ):
        if p.telegram_chat_id:
            Notification.objects.create(
                recipient=p,
                appointment=ap,
                message=f"✅ Mijoz navbatga kelishini tasdiqladi!\n👤 {ap.customer}\n💈 {ap.barber}\n📅 {ap.date:%d.%m.%Y} {ap.start_time:%H:%M}",
            )
    return True


@sync_to_async
def ratings_due():
    return list(
        Appointment.objects.filter(
            status="done",
            rating_prompt_sent=False,
            customer__telegram_chat_id__isnull=False,
        )
        .exclude(customer__telegram_chat_id="")
        .filter(rating__isnull=True)
        .select_related("customer", "barber", "service")[:20]
    )


@sync_to_async
def mark_rating_prompt_sent(pk):
    Appointment.objects.filter(pk=pk).update(rating_prompt_sent=True)


@sync_to_async
def save_rating_for_chat(chat_id: int, aid: int, stars: int):
    if stars < 1 or stars > 5:
        return None
    ap = (
        Appointment.objects.filter(
            pk=aid, customer__telegram_chat_id=str(chat_id), status="done"
        )
        .select_related("barber", "barber__user", "customer", "service")
        .first()
    )
    if not ap:
        return None
    rating, created = Rating.objects.get_or_create(
        appointment=ap, defaults={"stars": stars}
    )
    if created:
        for p in list(Profile.objects.filter(role="director")) + list(
            Profile.objects.filter(user=ap.barber.user)
        ):
            if p.telegram_chat_id:
                Notification.objects.create(
                    recipient=p,
                    appointment=ap,
                    message=f"⭐ Yangi baho: {stars}/5!\n👤 {ap.customer}\n💈 {ap.barber}\n✂ {ap.service.name}",
                )
    return stars


@sync_to_async
def debt_reminders_due():
    today = timezone.localdate()
    result = []
    for customer in (
        Customer.objects.filter(telegram_chat_id__isnull=False)
        .exclude(telegram_chat_id="")
        .order_by("first_name", "last_name")
    ):
        if customer.last_debt_reminded_date == today:
            continue
        debt = (
            DebtLedger.objects.filter(
                customer=customer, type__in=["debt", "adjustment"]
            ).aggregate(total=Sum("amount"))["total"]
            or Decimal("0")
        )
        payment = (
            DebtLedger.objects.filter(customer=customer, type="payment").aggregate(
                total=Sum("amount")
            )["total"]
            or Decimal("0")
        )
        balance = debt - payment
        if balance > 0:
            result.append((customer.pk, customer.first_name, customer.telegram_chat_id, balance))
    return result


@sync_to_async
def mark_debt_reminded_today(customer_id: int):
    Customer.objects.filter(pk=customer_id).update(
        last_debt_reminded_date=timezone.localdate()
    )


@sync_to_async
def daily_care_due():
    today = timezone.localdate()
    birthdays = []
    retentions = []
    cutoff_visit = today - timedelta(days=21)
    cutoff_reminded = today - timedelta(days=30)

    for c in (
        Customer.objects.filter(telegram_chat_id__isnull=False)
        .exclude(telegram_chat_id="")
    ):
        if (
            c.birthday
            and c.birthday.month == today.month
            and c.birthday.day == today.day
            and c.last_birthday_wished_year != today.year
        ):
            birthdays.append((c.pk, c.first_name, c.telegram_chat_id))

        has_upcoming = Appointment.objects.filter(
            customer=c,
            date__gte=today,
            status__in=["waiting", "confirmed", "progress"],
        ).exists()
        if has_upcoming:
            continue
        if c.last_retention_reminded_date and c.last_retention_reminded_date > cutoff_reminded:
            continue
        last_done = (
            Appointment.objects.filter(customer=c, status="done")
            .order_by("-date")
            .first()
        )
        if last_done and last_done.date <= cutoff_visit:
            retentions.append((c.pk, c.first_name, c.telegram_chat_id))

    return birthdays, retentions


@sync_to_async
def mark_birthday_wished(customer_id: int):
    Customer.objects.filter(pk=customer_id).update(
        last_birthday_wished_year=timezone.localdate().year
    )


@sync_to_async
def mark_retention_reminded(customer_id: int):
    Customer.objects.filter(pk=customer_id).update(
        last_retention_reminded_date=timezone.localdate()
    )


@sync_to_async
def director_profile_for_chat(chat_id: int):
    p = (
        Profile.objects.filter(telegram_chat_id=str(chat_id))
        .select_related("user")
        .first()
    )
    if p and (p.role == "director" or p.user.is_staff or p.user.is_superuser):
        return p.user
    return None


@sync_to_async
def run_director_ai(user, prompt: str):
    api_key, model = get_gemini_config()
    if not api_key:
        return "⚠️ GEMINI_API_KEY .env faylida kiritilmagan.", None
    return ask_gemini_with_tools(user, prompt, [], api_key, model)


@sync_to_async
def execute_director_ai(user, pending):
    return execute_pending_action(user, pending)


def service_kb(items):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✂ {x.name} — {x.price:,.0f} so‘m", callback_data=f"svc:{x.id}"
                )
            ]
            for x in items
        ]
    )


def style_kb(items):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✂ {x.name} — {x.price:,.0f} so‘m", callback_data=f"style:{x.id}"
                )
            ]
            for x in items
        ]
    )


def barber_kb(items):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💈 {str(x)}", callback_data=f"bar:{x.id}")]
            for x in items
        ]
    )


def date_kb():
    rows = []
    for i in range(7):
        d = timezone.localdate() + timedelta(days=i)
        label = "Bugun" if i == 0 else ("Ertaga" if i == 1 else d.strftime("%d.%m"))
        rows.append(
            [InlineKeyboardButton(text=f"📅 {label}", callback_data=f"date:{d.isoformat()}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def time_kb(slots):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"🕐 {x}", callback_data=f"time:{x}")
                for x in slots[i : i + 3]
            ]
            for i in range(0, len(slots), 3)
        ]
    )


def contact_kb():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Telefon raqamimni yuborish", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def home_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📅 Navbat olish", callback_data="book:start")],
            [InlineKeyboardButton(text="✂️ Soch stillari", callback_data="styles")],
            [InlineKeyboardButton(text="💈 Barberlar", callback_data="barbers")],
            [InlineKeyboardButton(text="📋 Mening navbatlarim", callback_data="my:apps")],
            [InlineKeyboardButton(text="🤖 Mini yordamchi", callback_data="minihelp")],
        ]
    )


def lang_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇺🇿 O‘zbekcha", callback_data="lang:lat"),
                InlineKeyboardButton(text="🇺🇿 Ўзбекча", callback_data="lang:cyr"),
            ]
        ]
    )


def start_reply_kb():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🏠 Start")]], resize_keyboard=True
    )


@dp.message(Command("start"))
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🌐 <b>Tilni tanlang / Тилни танланг</b>",
        reply_markup=lang_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("lang:"))
async def choose_language(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    set_lang(call.message.chat.id, call.data.split(":")[1])
    name = call.from_user.first_name or "mehmon"
    await call.message.answer(
        f"✂️ <b>BARBER AURA</b> ga xush kelibsiz, {name}! 👋\n\n"
        "💈 Zamonaviy stillar, professional barberlar va qulay navbat — barchasi shu yerda.\n\n"
        "Quyidan kerakli bo‘limni tanlang 👇",
        reply_markup=home_kb(),
        parse_mode="HTML",
    )


@dp.message(F.text.in_({"🏠 Start", "🏠 Старт"}))
async def start_button(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🏠 <b>Bosh menyu</b>\n\nKerakli bo‘limni tanlang 👇",
        reply_markup=home_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "styles")
async def styles(call: CallbackQuery):
    await call.answer()
    items = await active_services()
    await call.message.answer(
        "✂️ <b>Soch stillari va xizmatlar</b>\n\nKerakli stilni tanlang:",
        reply_markup=style_kb(items),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("style:"))
async def service_detail(call: CallbackQuery, state: FSMContext):
    await call.answer()
    sid = int(call.data.split(":")[1])
    s = await service_info(sid)
    text = (
        f"✂️ <b>{s['name']}</b>\n\n{s['description'] or 'Professional sartarosh xizmati.'}\n\n"
        f"💰 <b>{s['price']:,.0f} so‘m</b>\n⏱️ <b>{s['duration']} daqiqa</b>"
    )
    paths = [p for p in s["images"][:10] if os.path.exists(p)]
    if len(paths) >= 2:
        try:
            await call.message.answer_media_group(
                [InputMediaPhoto(media=FSInputFile(p)) for p in paths]
            )
        except Exception as exc:
            print("Media group error:", exc)
            for p in paths:
                try:
                    await call.message.answer_photo(FSInputFile(p))
                except Exception:
                    pass
    elif len(paths) == 1:
        try:
            await call.message.answer_photo(FSInputFile(paths[0]))
        except Exception:
            pass
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Shu stilni tanlash", callback_data=f"choose:{sid}")]
        ]
    )
    await call.message.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("choose:"))
async def choose_service(call: CallbackQuery, state: FSMContext):
    await call.answer()
    sid = int(call.data.split(":")[1])
    await state.update_data(service_id=sid)
    bars = await active_barbers(sid)
    if not bars:
        await call.message.answer("❌ Bu xizmatni bajaradigan faol barber topilmadi.")
        return
    await state.set_state(BookingState.barber)
    await call.message.answer(
        "1️⃣ <b>Sartaroshni tanlang:</b>",
        reply_markup=barber_kb(bars),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "book:start")
async def book_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    items = await active_services()
    await state.set_state(BookingState.service)
    await call.message.answer(
        "1️⃣ <b>Xizmatni tanlang:</b>",
        reply_markup=service_kb(items),
        parse_mode="HTML",
    )


@dp.callback_query(BookingState.service, F.data.startswith("svc:"))
async def choose_service_from_book(call: CallbackQuery, state: FSMContext):
    await choose_service(call, state)


@dp.callback_query(BookingState.barber, F.data.startswith("bar:"))
async def choose_barber(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(barber_id=int(call.data.split(":")[1]))
    await state.set_state(BookingState.date)
    await call.message.answer(
        "2️⃣ <b>Sanani tanlang:</b>", reply_markup=date_kb(), parse_mode="HTML"
    )


@dp.callback_query(BookingState.date, F.data.startswith("date:"))
async def choose_date(call: CallbackQuery, state: FSMContext):
    await call.answer()
    selected = date.fromisoformat(call.data.split(":", 1)[1])
    data = await state.get_data()
    slots = await available_times(data["barber_id"], data["service_id"], selected)
    if not slots:
        await call.message.answer(
            "❌ Bu kunda bo‘sh vaqt yo‘q. Boshqa sana tanlang.", reply_markup=date_kb()
        )
        return
    await state.update_data(selected_date=selected.isoformat())
    await state.set_state(BookingState.time)
    await call.message.answer(
        "3️⃣ <b>Bo‘sh vaqtni tanlang:</b>",
        reply_markup=time_kb(slots),
        parse_mode="HTML",
    )


@dp.callback_query(BookingState.time, F.data.startswith("time:"))
async def choose_time(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(start_time=call.data.split(":", 1)[1])
    await state.set_state(BookingState.name)
    await call.message.answer(
        "4️⃣ <b>Ism va familiyangizni yozing:</b>",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode="HTML",
    )


@dp.message(BookingState.name)
async def choose_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if len(name) < 2:
        await message.answer("Iltimos, ism-familiyangizni yozing.")
        return
    await state.update_data(name=name)
    await state.set_state(BookingState.phone)
    await message.answer(
        "5️⃣ <b>Telefon raqamingizni yuboring:</b>",
        reply_markup=contact_kb(),
        parse_mode="HTML",
    )


@dp.message(BookingState.phone, F.contact)
async def choose_contact(message: Message, state: FSMContext):
    await finish_booking(message, state, message.contact.phone_number)


@dp.message(BookingState.phone)
async def choose_phone_text(message: Message, state: FSMContext):
    phone = (message.text or "").strip()
    if len(phone) < 7:
        await message.answer("Telefon raqamini to‘g‘ri kiriting.", reply_markup=contact_kb())
        return
    await finish_booking(message, state, phone)


async def finish_booking(message, state, phone):
    data = await state.get_data()
    try:
        selected = date.fromisoformat(data["selected_date"])
        ap_id, service, barber, price = await create_booking(
            message.chat.id,
            data["service_id"],
            data["barber_id"],
            selected,
            data["start_time"],
            data["name"],
            phone,
        )
    except Exception as exc:
        await message.answer(
            f"❌ Navbat yaratilmadi: {exc}", reply_markup=start_reply_kb()
        )
        await state.clear()
        return
    await state.clear()
    await message.answer(
        f"✅ <b>Navbatingiz qabul qilindi!</b>\n\n🆔 #{ap_id}\n✂ {service}\n💈 {barber}\n"
        f"📅 {selected:%d.%m.%Y}\n🕐 {data['start_time']}\n💰 {price:,.0f} so‘m\n\n"
        "🔔 Direktor va barberga bildirishnoma yuborildi.\n\n"
        "Yana navbat olish uchun pastdagi «🏠 Start» tugmasini bosing 👇",
        reply_markup=start_reply_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "my:apps")
async def my_apps(call: CallbackQuery):
    await call.answer()
    apps = await upcoming_for_chat(call.message.chat.id)
    if not apps:
        await call.message.answer(
            "Sizda yaqin navbatlar yo‘q. 📅 Navbat olish tugmasidan foydalaning.",
            reply_markup=home_kb(),
        )
        return
    for a in apps:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"cancel:{a.id}")]
            ]
        )
        await call.message.answer(
            f"📅 <b>#{a.id}</b>\n✂ {a.service.name}\n💈 {a.barber}\n"
            f"🗓 {a.date:%d.%m.%Y}\n🕐 {a.start_time:%H:%M}–{a.end_time:%H:%M}\n"
            f"💰 {a.price_snapshot:,.0f} so‘m",
            reply_markup=kb,
            parse_mode="HTML",
        )


@dp.callback_query(F.data.startswith("attend:"))
async def attend_booking(call: CallbackQuery):
    await call.answer()
    aid = int(call.data.split(":")[1])
    ok = await confirm_attendance_for_chat(call.message.chat.id, aid)
    await call.message.answer(
        "✅ Rahmat! Sizni belgilangan vaqtda kutamiz."
        if ok
        else "❌ Navbat topilmadi."
    )


@dp.callback_query(F.data.startswith("cancel:"))
async def cancel_booking(call: CallbackQuery):
    await call.answer()
    aid = int(call.data.split(":")[1])
    ap = await cancel_for_chat(call.message.chat.id, aid)
    await call.message.answer(
        "✅ Navbat bekor qilindi."
        if ap
        else "❌ Navbat topilmadi yoki uni bekor qilib bo‘lmaydi."
    )


@sync_to_async
def cancel_for_chat(chat_id, aid):
    ap = (
        Appointment.objects.filter(
            pk=aid,
            customer__telegram_chat_id=str(chat_id),
            status__in=["waiting", "confirmed"],
        )
        .select_related("barber", "customer")
        .first()
    )
    if not ap:
        return False
    ap.status = "cancelled"
    ap.save(update_fields=["status"])
    for p in list(Profile.objects.filter(role="director")) + list(
        Profile.objects.filter(user=ap.barber.user)
    ):
        if p.telegram_chat_id:
            Notification.objects.create(
                recipient=p,
                appointment=ap,
                message=f"❌ Navbat bekor qilindi!\n👤 {ap.customer}\n💈 {ap.barber}\n📅 {ap.date:%d.%m.%Y} {ap.start_time:%H:%M}",
            )
    return True


@dp.callback_query(F.data.startswith("rate:"))
async def rate_appointment(call: CallbackQuery):
    await call.answer()
    _, aid_str, stars_str = call.data.split(":")
    stars = await save_rating_for_chat(call.message.chat.id, int(aid_str), int(stars_str))
    if stars:
        await call.message.answer(
            f"🙏 Bahoyingiz uchun rahmat! ({'⭐' * stars})\nSizni yana kutib qolamiz!"
        )
    else:
        await call.message.answer("Baho saqlanmadi yoki allaqachon baholangan.")


@dp.callback_query(F.data == "barbers")
async def barbers_cmd(call: CallbackQuery):
    await call.answer()
    bars = await active_barbers()
    text = "💈 <b>Bizning barberlar</b>\n\n" + "\n".join(
        f"• {b} — {b.specialization or 'Professional barber'}\n  🕐 {b.work_start:%H:%M}–{b.work_end:%H:%M}"
        for b in bars
    )
    await call.message.answer(text, parse_mode="HTML")


@dp.callback_query(F.data == "minihelp")
async def minihelp(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(MiniChatState.chat)
    await call.message.answer(
        "🤖 Mini-chat yoqildi.\n\nXizmat va narxlar, soch stillari, barberlar, bo‘sh vaqtlar, navbatlarim yoki navbat olish haqida yozing.",
        parse_mode="HTML",
    )


@dp.message(Command("ai"))
async def ai_command(message: Message):
    user = await director_profile_for_chat(message.chat.id)
    if not user:
        await message.answer(
            "❌ /ai buyrug‘i faqat Telegram profilingiz direktor sifatida bog‘langanda ishlaydi (/link +998...)."
        )
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Misol: /ai Bugun nechta navbat va tushum qancha?")
        return
    reply, staged = await run_director_ai(user, parts[1].strip())
    if staged:
        _TG_AI_PENDING[str(message.chat.id)] = staged
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Tasdiqlash", callback_data="tg_ai_confirm"),
                    InlineKeyboardButton(text="❌ Bekor qilish", callback_data="tg_ai_cancel"),
                ]
            ]
        )
        details = "\n".join(f"• {d}" for d in staged.get("details", []))
        await message.answer(
            f"⚠️ <b>{staged['title']}</b>\n{details}", reply_markup=kb, parse_mode="HTML"
        )
    else:
        await message.answer(reply)


@dp.callback_query(F.data == "tg_ai_confirm")
async def tg_ai_confirm(call: CallbackQuery):
    await call.answer()
    user = await director_profile_for_chat(call.message.chat.id)
    pending = _TG_AI_PENDING.pop(str(call.message.chat.id), None)
    if not user or not pending:
        await call.message.answer("Tasdiqlash uchun kutilayotgan amal topilmadi.")
        return
    _, msg = await execute_director_ai(user, pending)
    await call.message.answer(msg)


@dp.callback_query(F.data == "tg_ai_cancel")
async def tg_ai_cancel(call: CallbackQuery):
    await call.answer()
    _TG_AI_PENDING.pop(str(call.message.chat.id), None)
    await call.message.answer("❌ Amal bekor qilindi.")


@dp.message(Command("link"))
async def link(message: Message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Telefoningizni yuboring: /link +998901234567")
        return
    phone = parts[1].strip()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"confirm_link:{phone}"),
                InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel_link"),
            ]
        ]
    )
    await message.answer(
        f"{phone} raqamini Telegram profilingizga bog‘lashni tasdiqlaysizmi?",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("confirm_link:"))
async def confirm_link(call: CallbackQuery):
    await call.answer()
    phone = call.data.split(":", 1)[1]
    customer = await link_phone(call.message.chat.id, phone)
    await call.message.answer(
        "✅ Telegram profilingiz bog‘landi." if customer else "❌ Bu telefon CRMda topilmadi.",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "cancel_link")
async def cancel_link(call: CallbackQuery):
    await call.answer("Bog‘lash bekor qilindi.")
    await call.message.answer(
        "Bog‘lash jarayoni bekor qilindi. Agar kerak bo‘lsa, /link +998... komandasi orqali qayta urinib ko‘ring.",
        parse_mode="HTML",
    )


@dp.message(Command("book"))
async def book_command(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(BookingState.service)
    await message.answer(
        "1️⃣ <b>Xizmatni tanlang:</b>",
        reply_markup=service_kb(await active_services()),
        parse_mode="HTML",
    )


@dp.message(Command("myappointments"))
async def my_appointments(message: Message):
    apps = await upcoming_for_chat(message.chat.id)
    await message.answer(
        "Yaqin navbatlaringiz yo‘q."
        if not apps
        else "\n".join(
            f"#{a.id} — {a.date:%d.%m.%Y} {a.start_time:%H:%M} — {a.service.name} — {a.barber}"
            for a in apps
        )
    )


@dp.message(Command("help"))
async def help_cmd(message: Message):
    await message.answer(
        "/start — bosh menyu\n"
        "/book — navbat olish\n"
        "/myappointments — navbatlar\n"
        "/link +998... — Telegramni CRM bilan bog‘lash\n"
        "/ai <so‘rov> — direktor uchun AI boshqaruv"
    )


@sync_to_async
def customer_chat_answer(chat_id: int, text: str):
    """Oddiy mijoz savollariga offline, avtomatik javob beradi."""
    p = (text or "").lower().strip()
    compact = "".join(ch for ch in p if ch.isalnum())

    if any(x in compact for x in ("salom", "assalom", "hello", "privet", "qales", "qalaysiz")):
        return "Assalomu alaykum! 👋 BARBER AURA yordamchisiman. Xizmatlar, narxlar, barberlar, bo‘sh vaqtlar yoki navbatlaringiz haqida yozishingiz mumkin.", None

    if any(x in compact for x in ("navbatol", "bandqil", "yozmoqchiman", "navbatkerak", "zapis")):
        return None, "book"

    if any(x in compact for x in ("stil", "soch", "hair", "rasmlar")):
        items = list(Service.objects.filter(is_active=True).order_by("name")[:20])
        matched = [s for s in items if s.name.lower() in p]
        if len(matched) == 1:
            s = matched[0]
            return f"✂️ {s.name}\n{s.description or 'Professional sartarosh xizmati.'}\n\n💰 {s.price:,.0f} so‘m\n⏱️ {s.duration} daqiqa", None
        return None, "styles"

    if any(x in p for x in ("narx", "qancha", "стоимость", "xizmat")):
        items = list(Service.objects.filter(is_active=True).order_by("name")[:20])
        if not items:
            return "Hozircha faol xizmat yo‘q.", None
        lines = [f"✂️ {s.name} — {s.price:,.0f} so‘m ({s.duration} daqiqa)" for s in items]
        return "Bizning xizmatlar:\n" + "\n".join(lines), None

    if any(x in compact for x in ("barber", "ustal", "sartarosh", "master")):
        bars = list(Barber.objects.filter(is_active=True).select_related("user").order_by("user__first_name", "user__username")[:20])
        if not bars:
            return "Hozir faol barber yo‘q.", None
        lines = [f"💈 {b} — {b.specialization or 'Professional barber'} ({b.work_start:%H:%M}–{b.work_end:%H:%M})" for b in bars]
        return "Bizning barberlar:\n" + "\n".join(lines), None

    if any(x in compact for x in ("navbatlarim", "meningnavbat", "qachonnavbat", "myappointment")):
        today = timezone.localdate()
        apps = list(Appointment.objects.filter(customer__telegram_chat_id=str(chat_id), date__gte=today, status__in=["waiting", "confirmed", "progress"]).select_related("service", "barber", "customer")[:10])
        if not apps:
            return "Sizga hozircha yaqin keladigan navbat yo‘q. /link telefon raqamingiz orqali Telegramni mijoz profiliga bog‘lashingiz mumkin.", None
        lines = [f"#{a.id} — {a.date:%d.%m.%Y} {a.start_time:%H:%M} — {a.service.name} — {a.barber}" for a in apps]
        return "Sizning yaqin navbatlaringiz:\n" + "\n".join(lines), None

    if any(x in compact for x in ("boshvaqt", "boshjoy", "qachonbo", "free", "vaqtlar", "ishvaqt")):
        return "Bo‘sh vaqtni ko‘rish uchun «Navbat olish» tugmasini bosing, keyin xizmat, barber, sana va bo‘sh vaqtni tanlang.", None

    if any(x in compact for x in ("bekor", "cancel", "otmen")):
        return "Navbatni bekor qilish uchun «Mening navbatlarim» bo‘limiga kiring va kerakli navbatni tanlang.", None

    if any(x in compact for x in ("manzil", "adres", "address", "qayerda")):
        return "Sartaroshxona manzilini administrator beradi. Xizmat va stil uchun «Soch stillari» bo‘limini ko‘ring.", None

    if any(x in compact for x in ("rahmat", "rakhmat", "thanks", "spasibo")):
        return "Arzimaydi! 😊 Yana yordam kerak bo‘lsa yozing.", None

    return "Savolingizni tushundim, lekin aniqroq yozing: xizmatlar va narxlar, soch stillari, barberlar, bo‘sh vaqtlar, navbat olish yoki mening navbatlarim haqida so‘rashingiz mumkin.", None


@dp.message(MiniChatState.chat, F.text)
async def free_text_chat(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    if not text:
        await message.answer("Iltimos, savolingizni yoki so‘rovingizni yozing.")
        return

    # /start, /book, /help kabi buyruqlar alohida handlerlarda ishlaydi.
    if text.startswith("/"):
        return

    compact = "".join(ch for ch in text.lower() if ch.isalnum())
    if compact in ("chiqish", "yopish", "boshmenyu", "exit", "stop", "back"):
        await state.clear()
        await message.answer("🏠 Mini-chat yopildi.", reply_markup=home_kb())
        return

    reply, action = await customer_chat_answer(message.chat.id, text)
    if action == "book":
        await state.clear()
        await book_command(message, state)
    elif action == "styles":
        await state.clear()
        items = await active_services()
        await message.answer("✂️ <b>Soch stillari va xizmatlar</b>", reply_markup=style_kb(items), parse_mode="HTML")
    elif reply:
        await message.answer(reply)
