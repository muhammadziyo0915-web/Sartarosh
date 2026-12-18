from datetime import date as dt_date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import os
import urllib.error
import urllib.request

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from dotenv import dotenv_values

from .crm_helpers import (
    _appointment_from_data,
    _customer_debt,
    _money,
    _notify_profiles,
    _salary_due,
    barber_for,
    compute_available_slots,
    is_director,
)
from .models import (
    Appointment,
    Barber,
    BarberSettlement,
    BarberTimeOff,
    Customer,
    DebtLedger,
    Expense,
    Notification,
    Payment,
    Service,
)

STATUS_LABELS = dict(Appointment.STATUS_CHOICES)
METHOD_LABELS = dict(Payment.METHOD_CHOICES)
DEBT_TYPE_LABELS = dict(DebtLedger.TYPE_CHOICES)


def get_gemini_config():
    env_file = settings.BASE_DIR / ".env"
    file_vals = dotenv_values(env_file) if env_file.exists() else {}
    api_key = (file_vals.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
    model = (
        file_vals.get("GEMINI_MODEL")
        or os.getenv("GEMINI_MODEL")
        or getattr(settings, "GEMINI_MODEL", "gemini-3.5-flash-lite")
    ).strip()
    if api_key.startswith(("YOUR_", "PASTE_")):
        api_key = ""
    return api_key, model or "gemini-3.5-flash-lite"


def offline_answer(prompt):
    p = (prompt or "").lower()
    today = timezone.localdate()
    if any(x in p for x in ["narx", "xizmat", "price"]):
        items = Service.objects.filter(is_active=True)
        return (
            "\n".join(
                f"✂ {x.name} — {x.price:,.0f} so‘m — {x.duration} daqiqa"
                for x in items
            )
            or "Hozircha faol xizmat yo‘q."
        )
    if any(x in p for x in ["bugun", "navbat", "booking"]):
        apps = Appointment.objects.filter(date=today).count()
        return f"Bugun {apps} ta navbat bor."
    if any(x in p for x in ["mijoz", "customer"]):
        return f"CRM’da {Customer.objects.count()} ta mijoz bor."
    if any(x in p for x in ["sartarosh", "barber", "usta"]):
        return f"Hozir {Barber.objects.filter(is_active=True).count()} ta faol sartarosh bor."
    if any(x in p for x in ["daromad", "to‘lov", "tolov", "kassa"]):
        return f"Jami tushum: {_money(Payment.objects.all()):,.0f} so‘m."
    if any(x in p for x in ["xarajat", "expense"]):
        return f"Jami xarajat: {_money(Expense.objects.all()):,.0f} so‘m."
    if any(x in p for x in ["manzil", "adres", "address"]):
        return "Sartaroshxona manzilini direktor sozlamalarida kiritish mumkin."
    return "Men Barber Aura yordamchisiman 🤖. Xizmatlar, narxlar, navbatlar, barberlar, mijozlar, daromad va xarajatlar haqida so‘rashingiz mumkin."


def _parse_date(val, default=None):
    if not val:
        return default
    return datetime.strptime(str(val).strip(), "%Y-%m-%d").date()


def _parse_time(val):
    return datetime.strptime(str(val).strip(), "%H:%M").time()


def _parse_decimal(val, positive=True):
    try:
        dec = Decimal(str(val).replace(" ", "").replace(",", ""))
    except (InvalidOperation, ValueError):
        raise ValueError("Summa noto‘g‘ri formatda kiritildi.")
    if positive and dec <= 0:
        raise ValueError("Summa 0 dan katta bo‘lishi kerak.")
    return dec


def _resolve_barber(query, actor_barber=None):
    q = str(query or "").strip()
    if actor_barber is not None:
        if not q or str(actor_barber.pk) == q:
            return actor_barber, None
        full = str(actor_barber).lower()
        uname = actor_barber.user.username.lower()
        if q.lower() in full or q.lower() in uname:
            return actor_barber, None
        return None, "Siz faqat o‘zingizga tegishli amallarni bajara olasiz."

    if not q:
        return None, "Sartarosh nomi yoki ID sini ko‘rsating."
    qs = Barber.objects.filter(is_active=True).select_related("user")
    if q.isdigit():
        b = qs.filter(pk=int(q)).first()
        if b:
            return b, None
    ql = q.lower()
    matches = [
        b
        for b in qs
        if ql in str(b).lower() or ql in b.user.username.lower()
    ]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        names = ", ".join(f"{b} (#{b.pk})" for b in matches[:5])
        return None, f"Bir nechta sartarosh topildi: {names}. Qaysi birini nazarda tutdingiz?"
    return None, f"«{q}» nomli faol sartarosh topilmadi."


def _resolve_service(query, active_only=True):
    q = str(query or "").strip()
    if not q:
        return None, "Xizmat nomi yoki ID sini ko‘rsating."
    qs = Service.objects.all()
    if active_only:
        qs = qs.filter(is_active=True)
    if q.isdigit():
        s = qs.filter(pk=int(q)).first()
        if s:
            return s, None
    ql = q.lower()
    exact = [s for s in qs if s.name.lower() == ql]
    if len(exact) == 1:
        return exact[0], None
    matches = [s for s in qs if ql in s.name.lower()]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        names = ", ".join(f"{s.name} (#{s.pk})" for s in matches[:5])
        return None, f"Bir nechta xizmat topildi: {names}. Aniqrog‘ini ayting."
    return None, f"«{q}» nomli xizmat topilmadi."


def _resolve_customer(query):
    q = str(query or "").strip()
    if not q:
        return None, "Mijoz ismi, telefoni yoki ID sini kiriting."
    if q.isdigit():
        c = Customer.objects.filter(pk=int(q)).first()
        if c:
            return c, None
    phone_exact = Customer.objects.filter(phone__iexact=q).first()
    if phone_exact:
        return phone_exact, None
    matches = list(
        Customer.objects.filter(
            Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(phone__icontains=q)
        ).order_by("-created_at")[:6]
    )
    if not matches:
        for c in Customer.objects.all():
            if q.lower() in str(c).lower():
                matches.append(c)
                if len(matches) >= 6:
                    break
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        info = ", ".join(f"{c} ({c.phone}, #{c.pk})" for c in matches[:5])
        return None, f"Bir nechta mijoz topildi: {info}. Telefon yoki ID bilan aniqlashtiring."
    return None, f"«{q}» bo‘yicha mijoz topilmadi."


def build_crm_context(user):
    today = timezone.localdate()
    services_lines = [
        f"- #{s.pk} {s.name}: {s.price:,.0f} so‘m ({s.duration} daqiqa)"
        for s in Service.objects.filter(is_active=True).order_by("name")[:30]
    ]
    barbers_lines = [
        f"- #{b.pk} {b} (@{b.user.username}, {b.specialization or 'Sartarosh'}), "
        f"ish vaqti {b.work_start:%H:%M}–{b.work_end:%H:%M}, kunlar: {b.working_days}"
        for b in Barber.objects.filter(is_active=True).select_related("user")[:20]
    ]
    parts = [
        f"Bugungi sana: {today:%Y-%m-%d} ({today:%d.%m.%Y})",
        "Faol xizmatlar:\n" + ("\n".join(services_lines) or "Yo‘q"),
        "Faol sartaroshlar:\n" + ("\n".join(barbers_lines) or "Yo‘q"),
    ]
    actor_barber = None if is_director(user) else barber_for(user)
    if actor_barber:
        today_apps = Appointment.objects.filter(
            barber=actor_barber, date=today
        ).select_related("customer", "service")
        app_lines = [
            f"- #{a.pk} {a.start_time:%H:%M} {a.customer} ({a.service.name}) [{a.get_status_display()}]"
            for a in today_apps[:15]
        ]
        parts.extend(
            [
                f"Foydalanuvchi roli: Sartarosh ({actor_barber}, #{actor_barber.pk})",
                f"Bugungi navbatlar soni: {today_apps.count()}",
                f"Joriy hisob-kitob ulushi: {_salary_due(actor_barber):,.0f} so‘m",
                "Bugungi navbatlar:\n" + ("\n".join(app_lines) or "Yo‘q"),
            ]
        )
    else:
        today_apps = Appointment.objects.filter(date=today).select_related(
            "customer", "barber", "service"
        )
        app_lines = [
            f"- #{a.pk} {a.start_time:%H:%M} {a.customer} -> {a.barber} "
            f"({a.service.name}, {a.price_snapshot:,.0f} so‘m) [{a.get_status_display()}]"
            for a in today_apps[:20]
        ]
        month_income = _money(
            Payment.objects.filter(paid_at__year=today.year, paid_at__month=today.month)
        )
        month_expense = _money(
            Expense.objects.filter(date__year=today.year, date__month=today.month)
        )
        total_debt = sum(
            (max(_customer_debt(c), Decimal("0")) for c in Customer.objects.all()),
            Decimal("0"),
        )
        parts.extend(
            [
                "Foydalanuvchi roli: Direktor (barcha amallar ruxsat etilgan)",
                f"Jami mijozlar: {Customer.objects.count()}",
                f"Bugungi navbatlar: {today_apps.count()}",
                f"Bugungi tushum: {_money(Payment.objects.filter(paid_at__date=today)):,.0f} so‘m",
                f"Shu oylik tushum: {month_income:,.0f} so‘m",
                f"Shu oylik xarajat: {month_expense:,.0f} so‘m",
                f"Mijozlar qarzi: {total_debt:,.0f} so‘m",
                "Bugungi navbatlar:\n" + ("\n".join(app_lines) or "Yo‘q"),
            ]
        )
    return "\n\n".join(parts)


# ---------- Tool schemas (Gemini Function Calling) ----------

TOOL_DECLARATIONS = [
    {
        "name": "find_customers",
        "description": "Mijozlarni ism, familiya yoki telefon raqami bo‘yicha qidirish va qarz balansini ko‘rish.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Ism, familiya yoki telefon raqami"}
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_appointments",
        "description": "Navbatlar ro‘yxatini sana, holat yoki sartarosh bo‘yicha ko‘rish.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "date": {"type": "STRING", "description": "YYYY-MM-DD formatda sana (ixtiyoriy, bo‘sh bo‘lsa bugun)"},
                "status": {"type": "STRING", "description": "waiting, confirmed, progress, done, cancelled (ixtiyoriy)"},
                "barber_query": {"type": "STRING", "description": "Sartarosh ismi yoki ID (ixtiyoriy)"},
            },
        },
    },
    {
        "name": "get_available_slots",
        "description": "Berilgan sartarosh, xizmat va sana uchun bo‘sh vaqtlarni (HH:MM) tekshirish.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "barber_query": {"type": "STRING", "description": "Sartarosh ismi yoki ID"},
                "service_query": {"type": "STRING", "description": "Xizmat nomi yoki ID"},
                "date": {"type": "STRING", "description": "YYYY-MM-DD formatda sana"},
            },
            "required": ["barber_query", "service_query", "date"],
        },
    },
    {
        "name": "get_reports",
        "description": "Moliyaviy hisobot: tushum, xarajat, sof foyda, qarzdorlar va ommabop xizmatlar (faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "start_date": {"type": "STRING", "description": "Boshlanish sanasi YYYY-MM-DD (ixtiyoriy)"},
                "end_date": {"type": "STRING", "description": "Tugash sanasi YYYY-MM-DD (ixtiyoriy)"},
            },
        },
    },
    {
        "name": "create_customer",
        "description": "Yangi mijoz qo‘shish (tasdiqlash bilan, faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "first_name": {"type": "STRING", "description": "Mijoz ismi"},
                "last_name": {"type": "STRING", "description": "Mijoz familiyasi (ixtiyoriy)"},
                "phone": {"type": "STRING", "description": "Telefon raqami, masalan +998901234567"},
                "notes": {"type": "STRING", "description": "Izoh (ixtiyoriy)"},
            },
            "required": ["first_name", "phone"],
        },
    },
    {
        "name": "create_appointment",
        "description": "Yangi navbat yaratish (tasdiqlash bilan). Avval bo‘sh vaqt va mijoz tekshiriladi.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "customer_name": {"type": "STRING", "description": "Mijoz ismi (yangi mijoz bo‘lsa shart)"},
                "customer_phone": {"type": "STRING", "description": "Mijoz telefoni yoki mavjud mijoz qidiruvi"},
                "barber_query": {"type": "STRING", "description": "Sartarosh ismi yoki ID"},
                "service_query": {"type": "STRING", "description": "Xizmat nomi yoki ID"},
                "date": {"type": "STRING", "description": "YYYY-MM-DD formatda sana"},
                "start_time": {"type": "STRING", "description": "HH:MM formatda boshlanish vaqti"},
                "status": {"type": "STRING", "description": "waiting yoki confirmed (standart: waiting)"},
                "notes": {"type": "STRING", "description": "Izoh (ixtiyoriy)"},
            },
            "required": ["customer_phone", "barber_query", "service_query", "date", "start_time"],
        },
    },
    {
        "name": "update_appointment_status",
        "description": "Navbat holatini o‘zgartirish: waiting, confirmed, progress, done, cancelled (tasdiqlash bilan).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "appointment_id": {"type": "INTEGER", "description": "Navbat ID raqami"},
                "status": {"type": "STRING", "description": "waiting, confirmed, progress, done, cancelled"},
            },
            "required": ["appointment_id", "status"],
        },
    },
    {
        "name": "add_barber_time_off",
        "description": "Sartarosh uchun dam olish / yopiq vaqt oralig‘ini qo‘shish (tasdiqlash bilan).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "barber_query": {"type": "STRING", "description": "Sartarosh ismi yoki ID"},
                "date": {"type": "STRING", "description": "YYYY-MM-DD formatda sana"},
                "start_time": {"type": "STRING", "description": "HH:MM formatda boshlanish vaqti"},
                "end_time": {"type": "STRING", "description": "HH:MM formatda tugash vaqti"},
                "reason": {"type": "STRING", "description": "Sabab (ixtiyoriy)"},
            },
            "required": ["barber_query", "date", "start_time", "end_time"],
        },
    },
    {
        "name": "record_payment",
        "description": "Mijozdan to‘lov qabul qilish (tasdiqlash bilan, faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "customer_query": {"type": "STRING", "description": "Mijoz ismi, telefoni yoki ID"},
                "amount": {"type": "NUMBER", "description": "Summa (so‘mda, 0 dan katta)"},
                "payment_method": {"type": "STRING", "description": "cash, card, click, payme (standart: cash)"},
                "appointment_id": {"type": "INTEGER", "description": "Bog‘liq navbat ID (ixtiyoriy)"},
            },
            "required": ["customer_query", "amount"],
        },
    },
    {
        "name": "record_debt_entry",
        "description": "Qarz daftariga yozuv qo‘shish: debt (qarz qo‘shish) yoki payment (qarz to‘lovi) (tasdiqlash bilan, faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "customer_query": {"type": "STRING", "description": "Mijoz ismi, telefoni yoki ID"},
                "entry_type": {"type": "STRING", "description": "debt yoki payment"},
                "amount": {"type": "NUMBER", "description": "Summa (so‘mda, 0 dan katta)"},
                "note": {"type": "STRING", "description": "Izoh (ixtiyoriy)"},
                "appointment_id": {"type": "INTEGER", "description": "Bog‘liq navbat ID (ixtiyoriy)"},
            },
            "required": ["customer_query", "entry_type", "amount"],
        },
    },
    {
        "name": "add_expense",
        "description": "Salonga xarajat qo‘shish (tasdiqlash bilan, faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING", "description": "Xarajat nomi"},
                "amount": {"type": "NUMBER", "description": "Summa (so‘mda, 0 dan katta)"},
                "category": {"type": "STRING", "description": "Kategoriya, masalan Ijara, Kommunal, Mahsulot"},
                "date": {"type": "STRING", "description": "YYYY-MM-DD sana (ixtiyoriy, standart bugun)"},
                "description": {"type": "STRING", "description": "Izoh (ixtiyoriy)"},
            },
            "required": ["title", "amount"],
        },
    },
    {
        "name": "update_service",
        "description": "Xizmat narxi, davomiyligi yoki faollik holatini o‘zgartirish (tasdiqlash bilan, faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "service_query": {"type": "STRING", "description": "Xizmat nomi yoki ID"},
                "price": {"type": "NUMBER", "description": "Yangi narx so‘mda (ixtiyoriy)"},
                "duration": {"type": "INTEGER", "description": "Yangi davomiylik daqiqada (ixtiyoriy)"},
                "is_active": {"type": "BOOLEAN", "description": "Faol (true) yoki yashirin (false) (ixtiyoriy)"},
            },
            "required": ["service_query"],
        },
    },
    {
        "name": "close_barber_settlement",
        "description": "Sartarosh bilan joriy hisob-kitobni yopish (tasdiqlash bilan, faqat direktor).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "barber_query": {"type": "STRING", "description": "Sartarosh ismi yoki ID"},
                "note": {"type": "STRING", "description": "Izoh (ixtiyoriy)"},
            },
            "required": ["barber_query"],
        },
    },
]


# ---------- Read tool implementations ----------

def _tool_find_customers(user, args):
    q = str(args.get("query") or "").strip()
    qs = Customer.objects.all().order_by("-created_at")
    if q:
        qs = qs.filter(
            Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(phone__icontains=q)
        )
    director = is_director(user)
    items = []
    for c in qs[:10]:
        row = {"id": c.pk, "name": str(c), "phone": c.phone}
        if director:
            row["debt"] = float(_customer_debt(c))
        items.append(row)
    return {"ok": True, "customers": items, "count": len(items)}


def _tool_list_appointments(user, args):
    actor_barber = None if is_director(user) else barber_for(user)
    target_date = _parse_date(args.get("date"), default=timezone.localdate())
    qs = Appointment.objects.filter(date=target_date).select_related(
        "customer", "barber", "service"
    )
    if actor_barber:
        qs = qs.filter(barber=actor_barber)
    elif args.get("barber_query"):
        barber, err = _resolve_barber(args.get("barber_query"))
        if err:
            return {"ok": False, "error": err}
        qs = qs.filter(barber=barber)

    status = (args.get("status") or "").strip()
    if status:
        qs = qs.filter(status=status)

    rows = [
        {
            "id": a.pk,
            "date": a.date.isoformat(),
            "time": f"{a.start_time:%H:%M}-{a.end_time:%H:%M}" if a.end_time else f"{a.start_time:%H:%M}",
            "customer": str(a.customer),
            "customer_phone": a.customer.phone,
            "barber": str(a.barber),
            "service": a.service.name,
            "price": float(a.price_snapshot),
            "status": a.status,
            "status_label": a.get_status_display(),
        }
        for a in qs[:30]
    ]
    return {"ok": True, "date": target_date.isoformat(), "appointments": rows, "count": len(rows)}


def _tool_get_available_slots(user, args):
    actor_barber = None if is_director(user) else barber_for(user)
    barber, err = _resolve_barber(args.get("barber_query"), actor_barber=actor_barber)
    if err:
        return {"ok": False, "error": err}
    service, err = _resolve_service(args.get("service_query"))
    if err:
        return {"ok": False, "error": err}
    if service.barbers.exists() and not service.barbers.filter(pk=barber.pk).exists():
        return {"ok": False, "error": f"{barber} «{service.name}» xizmatini bajarmaydi."}
    target_date = _parse_date(args.get("date"))
    if not target_date:
        return {"ok": False, "error": "Sana (YYYY-MM-DD) ko‘rsatilishi shart."}
    if not barber.works_on(target_date):
        return {"ok": True, "slots": [], "note": f"{barber} {target_date:%d.%m.%Y} kuni ishlamaydi."}

    slots = compute_available_slots(barber, service, target_date)

    return {
        "ok": True,
        "barber": str(barber),
        "service": service.name,
        "duration": service.duration,
        "date": target_date.isoformat(),
        "slots": slots,
    }


def _tool_get_reports(user, args):
    if not is_director(user):
        return {"ok": False, "error": "Hisobotlar faqat direktor uchun."}
    start = _parse_date(args.get("start_date"))
    end = _parse_date(args.get("end_date"))
    pay_qs = Payment.objects.all()
    exp_qs = Expense.objects.all()
    app_qs = Appointment.objects.filter(status="done")
    if start:
        pay_qs = pay_qs.filter(paid_at__date__gte=start)
        exp_qs = exp_qs.filter(date__gte=start)
        app_qs = app_qs.filter(date__gte=start)
    if end:
        pay_qs = pay_qs.filter(paid_at__date__lte=end)
        exp_qs = exp_qs.filter(date__lte=end)
        app_qs = app_qs.filter(date__lte=end)

    income = _money(pay_qs)
    expense = _money(exp_qs)
    top_services = list(
        app_qs.values("service__name").annotate(count=Count("id")).order_by("-count")[:5]
    )
    debtors = []
    for c in Customer.objects.all():
        d = _customer_debt(c)
        if d > 0:
            debtors.append({"name": str(c), "phone": c.phone, "debt": float(d)})
    debtors.sort(key=lambda x: x["debt"], reverse=True)
    return {
        "ok": True,
        "income": float(income),
        "expense": float(expense),
        "net_profit": float(income - expense),
        "top_services": top_services,
        "debtors": debtors[:10],
    }


READ_TOOLS = {
    "find_customers": _tool_find_customers,
    "list_appointments": _tool_list_appointments,
    "get_available_slots": _tool_get_available_slots,
    "get_reports": _tool_get_reports,
}


# ---------- Write tool staging (validation + preview) ----------

def _stage_create_customer(user, args):
    if not is_director(user):
        return None, "Mijoz qo‘shish faqat direktor uchun."
    first_name = (args.get("first_name") or "").strip()
    last_name = (args.get("last_name") or "").strip()
    phone = (args.get("phone") or "").strip()
    notes = (args.get("notes") or "").strip()
    if not first_name or not phone:
        return None, "Mijoz ismi va telefon raqami shart."
    existing = Customer.objects.filter(phone__iexact=phone).first()
    if existing:
        return None, f"Bu telefon raqami bilan mijoz allaqachon mavjud: {existing} (#{existing.pk})."
    pending = {
        "action_type": "create_customer",
        "title": "Yangi mijoz qo‘shish",
        "details": [
            f"Ism: {first_name} {last_name}".strip(),
            f"Telefon: {phone}",
            f"Izoh: {notes or '—'}",
        ],
        "payload": {
            "first_name": first_name,
            "last_name": last_name,
            "phone": phone,
            "notes": notes,
        },
    }
    return pending, None


def _stage_create_appointment(user, args):
    actor_barber = None if is_director(user) else barber_for(user)
    if not is_director(user) and not actor_barber:
        return None, "Sizda navbat yaratish huquqi yo‘q."
    barber, err = _resolve_barber(args.get("barber_query"), actor_barber=actor_barber)
    if err:
        return None, err
    service, err = _resolve_service(args.get("service_query"))
    if err:
        return None, err
    target_date = _parse_date(args.get("date"))
    if not target_date:
        return None, "Sana (YYYY-MM-DD) ko‘rsatilishi shart."
    start_str = (args.get("start_time") or "").strip()
    start_time = _parse_time(start_str)
    end_time = (datetime.combine(target_date, start_time) + timedelta(minutes=service.duration)).time()

    if service.barbers.exists() and not service.barbers.filter(pk=barber.pk).exists():
        return None, f"«{service.name}» xizmatini {barber} bajarmaydi."
    if not barber.works_on(target_date):
        return None, f"{barber} {target_date:%d.%m.%Y} kuni ishlamaydi."
    if start_time < barber.work_start or end_time > barber.work_end:
        return None, f"{start_time:%H:%M}–{end_time:%H:%M} oralig‘i sartarosh ish vaqtiga ({barber.work_start:%H:%M}–{barber.work_end:%H:%M}) kirmaydi."
    if BarberTimeOff.objects.filter(
        barber=barber, date=target_date, start_time__lt=end_time, end_time__gt=start_time
    ).exists():
        return None, "Bu vaqt sartarosh tomonidan yopilgan."
    if Appointment.objects.filter(
        barber=barber,
        date=target_date,
        status__in=["waiting", "confirmed", "progress"],
        start_time__lt=end_time,
        end_time__gt=start_time,
    ).exists():
        return None, "Bu vaqtda sartaroshning boshqa navbati bor."

    cust_phone = (args.get("customer_phone") or "").strip()
    cust_name = (args.get("customer_name") or "").strip()
    customer, _ = _resolve_customer(cust_phone)
    if not customer and cust_name:
        customer, _ = _resolve_customer(cust_name)
    if not customer and (not cust_name or len(cust_phone) < 7):
        return None, "Mijoz bazada topilmadi. Yangi mijoz yaratish uchun ism va to‘liq telefon raqamini kiriting."

    status = (args.get("status") or "waiting").strip()
    if status not in STATUS_LABELS:
        status = "waiting"
    notes = (args.get("notes") or "").strip()

    cust_display = f"{customer} ({customer.phone})" if customer else f"{cust_name} ({cust_phone}, yangi mijoz)"
    pending = {
        "action_type": "create_appointment",
        "title": "Yangi navbat yaratish",
        "details": [
            f"Mijoz: {cust_display}",
            f"Sartarosh: {barber}",
            f"Xizmat: {service.name} ({service.price:,.0f} so‘m • {service.duration} daq)",
            f"Sana va vaqt: {target_date:%d.%m.%Y} • {start_time:%H:%M}–{end_time:%H:%M}",
            f"Holat: {STATUS_LABELS[status]}",
        ],
        "payload": {
            "customer_id": customer.pk if customer else None,
            "customer_name": cust_name,
            "customer_phone": cust_phone,
            "barber_id": barber.pk,
            "service_id": service.pk,
            "date": target_date.isoformat(),
            "start_time": start_time.strftime("%H:%M"),
            "status": status,
            "notes": notes,
        },
    }
    return pending, None


def _stage_update_appointment_status(user, args):
    try:
        ap_id = int(args.get("appointment_id"))
    except (TypeError, ValueError):
        return None, "Navbat ID raqami noto‘g‘ri."
    status = (args.get("status") or "").strip()
    if status not in STATUS_LABELS:
        return None, "Noto‘g‘ri status. Ruxsat etilgan: waiting, confirmed, progress, done, cancelled."
    ap = Appointment.objects.filter(pk=ap_id).select_related("customer", "barber", "service").first()
    if not ap:
        return None, f"#{ap_id} raqamli navbat topilmadi."
    actor_barber = None if is_director(user) else barber_for(user)
    if not is_director(user) and (not actor_barber or ap.barber_id != actor_barber.pk):
        return None, "Siz faqat o‘zingizga tegishli navbat holatini o‘zgartira olasiz."
    pending = {
        "action_type": "update_appointment_status",
        "title": f"Navbat #{ap.pk} holatini o‘zgartirish",
        "details": [
            f"Mijoz: {ap.customer} • {ap.service.name}",
            f"Sana: {ap.date:%d.%m.%Y} {ap.start_time:%H:%M}",
            f"Holat: {ap.get_status_display()} → {STATUS_LABELS[status]}",
        ],
        "payload": {"appointment_id": ap.pk, "status": status},
    }
    return pending, None


def _stage_add_barber_time_off(user, args):
    actor_barber = None if is_director(user) else barber_for(user)
    if not is_director(user) and not actor_barber:
        return None, "Ruxsat yo‘q."
    barber, err = _resolve_barber(args.get("barber_query"), actor_barber=actor_barber)
    if err:
        return None, err
    target_date = _parse_date(args.get("date"))
    if not target_date:
        return None, "Sana (YYYY-MM-DD) ko‘rsatilishi shart."
    start_time = _parse_time(args.get("start_time"))
    end_time = _parse_time(args.get("end_time"))
    if start_time >= end_time:
        return None, "Boshlanish vaqti tugash vaqtidan oldin bo‘lishi kerak."
    reason = (args.get("reason") or "").strip()
    pending = {
        "action_type": "add_barber_time_off",
        "title": "Sartarosh vaqtini yopish",
        "details": [
            f"Sartarosh: {barber}",
            f"Sana va vaqt: {target_date:%d.%m.%Y} • {start_time:%H:%M}–{end_time:%H:%M}",
            f"Sabab: {reason or '—'}",
        ],
        "payload": {
            "barber_id": barber.pk,
            "date": target_date.isoformat(),
            "start_time": start_time.strftime("%H:%M"),
            "end_time": end_time.strftime("%H:%M"),
            "reason": reason,
        },
    }
    return pending, None


def _stage_record_payment(user, args):
    if not is_director(user):
        return None, "To‘lov kiritish faqat direktor uchun."
    customer, err = _resolve_customer(args.get("customer_query"))
    if err:
        return None, err
    amount = _parse_decimal(args.get("amount"), positive=True)
    method = (args.get("payment_method") or "cash").strip()
    if method not in METHOD_LABELS:
        method = "cash"
    ap_id = args.get("appointment_id")
    if ap_id:
        ap_id = int(ap_id)
        if not Appointment.objects.filter(pk=ap_id).exists():
            return None, f"#{ap_id} navbat topilmadi."
    pending = {
        "action_type": "record_payment",
        "title": "To‘lov qabul qilish",
        "details": [
            f"Mijoz: {customer} ({customer.phone})",
            f"Summa: {amount:,.0f} so‘m",
            f"Usul: {METHOD_LABELS[method]}",
        ],
        "payload": {
            "customer_id": customer.pk,
            "amount": str(amount),
            "payment_method": method,
            "appointment_id": ap_id or None,
        },
    }
    return pending, None


def _stage_record_debt_entry(user, args):
    if not is_director(user):
        return None, "Qarz daftari faqat direktor uchun."
    customer, err = _resolve_customer(args.get("customer_query"))
    if err:
        return None, err
    entry_type = (args.get("entry_type") or "").strip()
    if entry_type not in ("debt", "payment"):
        return None, "Yozuv turi 'debt' (qarz) yoki 'payment' (qarz to‘lovi) bo‘lishi kerak."
    amount = _parse_decimal(args.get("amount"), positive=True)
    note = (args.get("note") or "").strip()
    ap_id = args.get("appointment_id")
    if ap_id:
        ap_id = int(ap_id)
        if not Appointment.objects.filter(pk=ap_id).exists():
            return None, f"#{ap_id} navbat topilmadi."
    pending = {
        "action_type": "record_debt_entry",
        "title": f"Qarz daftari: {DEBT_TYPE_LABELS[entry_type]}",
        "details": [
            f"Mijoz: {customer} ({customer.phone})",
            f"Tur: {DEBT_TYPE_LABELS[entry_type]}",
            f"Summa: {amount:,.0f} so‘m",
            f"Izoh: {note or '—'}",
        ],
        "payload": {
            "customer_id": customer.pk,
            "entry_type": entry_type,
            "amount": str(amount),
            "note": note,
            "appointment_id": ap_id or None,
        },
    }
    return pending, None


def _stage_add_expense(user, args):
    if not is_director(user):
        return None, "Xarajat qo‘shish faqat direktor uchun."
    title = (args.get("title") or "").strip()
    if not title:
        return None, "Xarajat nomi kiritilishi shart."
    amount = _parse_decimal(args.get("amount"), positive=True)
    category = (args.get("category") or "Umumiy").strip()
    target_date = _parse_date(args.get("date"), default=timezone.localdate())
    description = (args.get("description") or "").strip()
    pending = {
        "action_type": "add_expense",
        "title": "Yangi xarajat qo‘shish",
        "details": [
            f"Nomi: {title}",
            f"Summa: {amount:,.0f} so‘m",
            f"Kategoriya: {category}",
            f"Sana: {target_date:%d.%m.%Y}",
        ],
        "payload": {
            "title": title,
            "amount": str(amount),
            "category": category,
            "date": target_date.isoformat(),
            "description": description,
        },
    }
    return pending, None


def _stage_update_service(user, args):
    if not is_director(user):
        return None, "Xizmatlarni tahrirlash faqat direktor uchun."
    service, err = _resolve_service(args.get("service_query"), active_only=False)
    if err:
        return None, err
    changes = []
    payload = {"service_id": service.pk}
    if args.get("price") is not None:
        price = _parse_decimal(args.get("price"), positive=False)
        if price < 0:
            return None, "Narx manfiy bo‘lishi mumkin emas."
        payload["price"] = str(price)
        changes.append(f"Narx: {service.price:,.0f} → {price:,.0f} so‘m")
    if args.get("duration") is not None:
        dur = int(args.get("duration"))
        if dur <= 0:
            return None, "Davomiylik 0 dan katta bo‘lishi kerak."
        payload["duration"] = dur
        changes.append(f"Davomiylik: {service.duration} → {dur} daqiqa")
    if args.get("is_active") is not None:
        active = bool(args.get("is_active"))
        payload["is_active"] = active
        changes.append(f"Holat: {'Faol' if active else 'Yashirin'}")
    if not changes:
        return None, "O‘zgartirish uchun narx, davomiylik yoki faollik holatini ko‘rsating."
    pending = {
        "action_type": "update_service",
        "title": f"Xizmatni tahrirlash: {service.name}",
        "details": changes,
        "payload": payload,
    }
    return pending, None


def _stage_close_barber_settlement(user, args):
    if not is_director(user):
        return None, "Hisob-kitobni yopish faqat direktor uchun."
    barber, err = _resolve_barber(args.get("barber_query"))
    if err:
        return None, err
    due = _salary_due(barber)
    note = (args.get("note") or "").strip()
    pending = {
        "action_type": "close_barber_settlement",
        "title": f"Hisob-kitobni yopish: {barber}",
        "details": [
            f"Sartarosh: {barber} ({barber.salary_percent}%)",
            f"Yopiladigan summa: {due:,.0f} so‘m",
            f"Izoh: {note or '—'}",
        ],
        "payload": {"barber_id": barber.pk, "note": note},
    }
    return pending, None


WRITE_STAGERS = {
    "create_customer": _stage_create_customer,
    "create_appointment": _stage_create_appointment,
    "update_appointment_status": _stage_update_appointment_status,
    "add_barber_time_off": _stage_add_barber_time_off,
    "record_payment": _stage_record_payment,
    "record_debt_entry": _stage_record_debt_entry,
    "add_expense": _stage_add_expense,
    "update_service": _stage_update_service,
    "close_barber_settlement": _stage_close_barber_settlement,
}


# ---------- Confirmed execution ----------

@transaction.atomic
def execute_pending_action(user, pending):
    if not pending:
        return False, "Tasdiqlash uchun kutilayotgan amal yo‘q."
    action_type = pending.get("action_type")
    p = pending.get("payload") or {}
    actor_barber = None if is_director(user) else barber_for(user)

    if action_type == "create_customer":
        if not is_director(user):
            return False, "Ruxsat yo‘q."
        if Customer.objects.filter(phone__iexact=p["phone"]).exists():
            return False, "Bu telefon raqami bilan mijoz allaqachon mavjud."
        c = Customer.objects.create(
            first_name=p["first_name"],
            last_name=p.get("last_name", ""),
            phone=p["phone"],
            notes=p.get("notes", ""),
        )
        return True, f"✅ Mijoz qo‘shildi: {c} ({c.phone}, #{c.pk})."

    if action_type == "create_appointment":
        if not is_director(user) and not actor_barber:
            return False, "Ruxsat yo‘q."
        if p.get("customer_id"):
            customer = Customer.objects.get(pk=p["customer_id"])
        else:
            parts = p["customer_name"].split()
            customer, _ = Customer.objects.get_or_create(
                phone=p["customer_phone"],
                defaults={
                    "first_name": parts[0],
                    "last_name": " ".join(parts[1:]),
                },
            )
        ap = _appointment_from_data(
            {
                "service": p["service_id"],
                "barber": p["barber_id"],
                "date": p["date"],
                "start_time": p["start_time"],
                "status": p.get("status", "waiting"),
                "notes": p.get("notes", ""),
            },
            customer,
            actor_barber=actor_barber,
        )
        _notify_profiles(
            f"🔔 Yangi navbat (Mini Chat)!\n👤 {customer}\n💈 {ap.barber}\n✂ {ap.service.name}\n"
            f"📅 {ap.date:%d.%m.%Y}\n🕐 {ap.start_time:%H:%M}–{ap.end_time:%H:%M}\n💰 {ap.price_snapshot:,.0f} so‘m",
            ap,
            ap.barber,
        )
        return True, (
            f"✅ Navbat #{ap.pk} yaratildi: {customer} • {ap.barber} • "
            f"{ap.service.name} ({ap.date:%d.%m.%Y} {ap.start_time:%H:%M})."
        )

    if action_type == "update_appointment_status":
        ap = Appointment.objects.select_related("customer", "barber", "barber__user").get(
            pk=p["appointment_id"]
        )
        if not is_director(user) and (not actor_barber or ap.barber_id != actor_barber.pk):
            return False, "Ruxsat yo‘q."
        ap.status = p["status"]
        ap.save(update_fields=["status"])
        profile = getattr(ap.barber.user, "profile", None)
        if profile and profile.telegram_chat_id:
            Notification.objects.create(
                recipient=profile,
                appointment=ap,
                message=f"🔔 Navbat #{ap.id} holati: {ap.get_status_display()}",
            )
        return True, f"✅ Navbat #{ap.pk} holati «{ap.get_status_display()}» ga o‘zgartirildi."

    if action_type == "add_barber_time_off":
        barber = Barber.objects.get(pk=p["barber_id"])
        if not is_director(user) and (not actor_barber or barber.pk != actor_barber.pk):
            return False, "Ruxsat yo‘q."
        BarberTimeOff.objects.create(
            barber=barber,
            date=_parse_date(p["date"]),
            start_time=_parse_time(p["start_time"]),
            end_time=_parse_time(p["end_time"]),
            reason=p.get("reason", ""),
        )
        return True, f"✅ {barber} uchun {p['date']} ({p['start_time']}–{p['end_time']}) vaqti yopildi."

    if action_type == "record_payment":
        if not is_director(user):
            return False, "Ruxsat yo‘q."
        pay = Payment.objects.create(
            customer_id=p["customer_id"],
            appointment_id=p.get("appointment_id"),
            amount=Decimal(p["amount"]),
            payment_method=p["payment_method"],
        )
        return True, f"✅ To‘lov saqlandi: {pay.customer} — {pay.amount:,.0f} so‘m ({pay.get_payment_method_display()})."

    if action_type == "record_debt_entry":
        if not is_director(user):
            return False, "Ruxsat yo‘q."
        entry = DebtLedger.objects.create(
            customer_id=p["customer_id"],
            appointment_id=p.get("appointment_id"),
            amount=Decimal(p["amount"]),
            type=p["entry_type"],
            note=p.get("note", ""),
        )
        return True, f"✅ Qarz daftari yangilandi: {entry}."

    if action_type == "add_expense":
        if not is_director(user):
            return False, "Ruxsat yo‘q."
        exp = Expense.objects.create(
            title=p["title"],
            amount=Decimal(p["amount"]),
            category=p["category"],
            date=_parse_date(p["date"]),
            description=p.get("description", ""),
        )
        return True, f"✅ Xarajat saqlandi: {exp.title} — {exp.amount:,.0f} so‘m."

    if action_type == "update_service":
        if not is_director(user):
            return False, "Ruxsat yo‘q."
        service = Service.objects.get(pk=p["service_id"])
        if "price" in p:
            service.price = Decimal(p["price"])
        if "duration" in p:
            service.duration = int(p["duration"])
        if "is_active" in p:
            service.is_active = bool(p["is_active"])
        service.save()
        return True, f"✅ Xizmat yangilandi: {service.name} ({service.price:,.0f} so‘m, {service.duration} daq)."

    if action_type == "close_barber_settlement":
        if not is_director(user):
            return False, "Ruxsat yo‘q."
        barber = Barber.objects.get(pk=p["barber_id"])
        amount = _salary_due(barber)
        end = timezone.localdate()
        last = barber.settlements.order_by("-paid_at").first()
        start = (last.period_end + timedelta(days=1)) if last else None
        BarberSettlement.objects.create(
            barber=barber,
            amount=amount,
            period_start=start,
            period_end=end,
            note=p.get("note", ""),
        )
        return True, f"✅ {barber} uchun {amount:,.0f} so‘mlik hisob-kitob yopildi."

    return False, "Noma’lum amal turi."


# ---------- Gemini tool-calling loop ----------

def _call_gemini_api(contents, system_text, api_key, model):
    payload = json.dumps(
        {
            "system_instruction": {"parts": [{"text": system_text}]},
            "contents": contents,
            "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 1024},
        }
    ).encode("utf-8")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ask_gemini_with_tools(user, prompt, history, api_key, model):
    crm_context = build_crm_context(user)
    system_text = (
        "Sen Barber Aura CRM tizimining rasmiy AI boshqaruv yordamchisisansan. "
        "Foydalanuvchiga o‘zbek tilida (ruscha so‘rasa ruscha) aniq, qisqa va foydali javob ber.\n"
        "Qoidalar:\n"
        "1. CRM ma’lumotlarini tekshirish va amallarni bajarish uchun berilgan toollardan foydalan.\n"
        "2. Navbat yaratishdan oldin mijoz va bo‘sh vaqtni (get_available_slots) tekshir.\n"
        "3. Yozish/o‘zgartirish toollari chaqirilganda natija 'PENDING_CONFIRMATION' bo‘lsa, foydalanuvchiga "
        "qisqacha tafsilotni aytib, pastdagi «✅ Tasdiqlash» tugmasini bosishini so‘ra.\n"
        "4. Hech qachon mavjud bo‘lmagan raqam yoki navbatni to‘qib chiqarma.\n\n"
        f"=== JONLI CRM MA'LUMOTLARI ===\n{crm_context}"
    )

    contents = []
    for item in (history or [])[-8:]:
        role = "user" if item.get("role") == "user" else "model"
        text = (item.get("text") or "").strip()
        if text:
            contents.append({"role": role, "parts": [{"text": text}]})
    contents.append({"role": "user", "parts": [{"text": prompt}]})

    pending_action = None

    try:
        for _ in range(6):
            data = _call_gemini_api(contents, system_text, api_key, model)
            candidates = data.get("candidates") or []
            if not candidates:
                return "Gemini javob qaytarmadi.", pending_action

            model_content = candidates[0].get("content") or {}
            parts = model_content.get("parts") or []
            fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]

            if not fn_calls:
                reply = "\n".join(
                    p.get("text", "") for p in parts if p.get("text")
                ).strip()
                return (
                    reply or "So‘rovingiz bajarildi.",
                    pending_action,
                )

            contents.append(model_content)
            fn_responses = []
            for call in fn_calls:
                fn_name = call.get("name", "")
                fn_args = call.get("args") or {}
                try:
                    if fn_name in READ_TOOLS:
                        res = READ_TOOLS[fn_name](user, fn_args)
                    elif fn_name in WRITE_STAGERS:
                        if pending_action is not None:
                            res = {
                                "ok": False,
                                "error": "Bir vaqtda bitta amal tayyorlanadi. Avval joriy amalni tasdiqlang.",
                            }
                        else:
                            staged, err = WRITE_STAGERS[fn_name](user, fn_args)
                            if err:
                                res = {"ok": False, "error": err}
                            else:
                                pending_action = staged
                                res = {
                                    "ok": True,
                                    "status": "PENDING_CONFIRMATION",
                                    "title": staged["title"],
                                    "details": staged["details"],
                                }
                    else:
                        res = {"ok": False, "error": f"Noma’lum funksiya: {fn_name}"}
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}

                fn_responses.append(
                    {"functionResponse": {"name": fn_name, "response": {"result": res}}}
                )

            contents.append({"role": "user", "parts": fn_responses})

        return (
            "Amal juda ko‘p bosqichga cho‘zildi. Iltimos, so‘rovni aniqroq yozing.",
            pending_action,
        )

    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
            detail = err_body.get("error", {}).get("message", "")
        except Exception:
            pass
        if exc.code in (400, 401, 403):
            return f"⚠️ Gemini API kaliti yoki modeli noto‘g‘ri ({exc.code}). {detail}".strip(), None
        if exc.code == 429:
            return "⚠️ Gemini API so‘rov limiti (quota) tugadi. Birozdan keyin qayta urinib ko‘ring.", None
        return f"⚠️ Gemini API xatosi ({exc.code}). {detail}".strip(), None
    except Exception:
        return "⚠️ Gemini serveriga ulanib bo‘lmadi. Internet aloqasini tekshiring.", None
