from datetime import datetime, timedelta
from decimal import Decimal

from django.db.models import Avg, Count, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import (
    Appointment,
    Barber,
    BarberTimeOff,
    DebtLedger,
    Notification,
    Profile,
    Rating,
    Service,
)


def ensure_profile(user, role=None):
    profile, _ = Profile.objects.get_or_create(
        user=user,
        defaults={"role": role or ("director" if user.is_staff else "barber")},
    )
    if role and profile.role != role:
        profile.role = role
        profile.save(update_fields=["role"])
    return profile


def is_director(user):
    return (
        user.is_superuser
        or user.is_staff
        or getattr(getattr(user, "profile", None), "role", "") == "director"
    )


def barber_for(user):
    return Barber.objects.filter(user=user, is_active=True).select_related("user").first()


def _money(qs):
    return qs.aggregate(x=Sum("amount"))["x"] or Decimal("0")


def _salary_due(barber):
    last = barber.settlements.order_by("-paid_at").first()
    qs = Appointment.objects.filter(barber=barber, status="done")
    if last and last.period_end:
        qs = qs.filter(date__gt=last.period_end)
    gross = sum((x.price_snapshot for x in qs), Decimal("0"))
    return (gross * barber.salary_percent / Decimal("100")).quantize(Decimal("1"))


def _notify_profiles(message, appointment=None, barber=None):
    profiles = list(Profile.objects.filter(role="director"))
    if barber:
        profiles += list(Profile.objects.filter(user=barber.user))
    for p in {x.pk: x for x in profiles}.values():
        if p.telegram_chat_id:
            Notification.objects.create(recipient=p, appointment=appointment, message=message)


def _customer_debt(customer):
    debt = (
        DebtLedger.objects.filter(customer=customer, type__in=["debt", "adjustment"])
        .aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )
    payment = (
        DebtLedger.objects.filter(customer=customer, type="payment")
        .aggregate(total=Sum("amount"))["total"]
        or Decimal("0")
    )
    return debt - payment


def _appointment_from_data(data, customer, actor_barber=None):
    service = get_object_or_404(Service, id=data["service"], is_active=True)
    date = (
        data["date"]
        if hasattr(data["date"], "year")
        else datetime.strptime(data["date"], "%Y-%m-%d").date()
    )
    start = (
        data["start_time"]
        if hasattr(data["start_time"], "hour")
        else datetime.strptime(data["start_time"], "%H:%M").time()
    )
    barber = get_object_or_404(Barber, id=data["barber"], is_active=True)
    if actor_barber and barber.pk != actor_barber.pk:
        raise ValueError("Faqat o‘zingizga navbat yaratishingiz mumkin.")
    if service.barbers.exists() and not service.barbers.filter(pk=barber.pk).exists():
        raise ValueError("Bu xizmatni tanlangan barber bajarmaydi.")
    if not barber.works_on(date):
        raise ValueError("Bu kuni sartarosh ishlamaydi.")
    end = (datetime.combine(date, start) + timedelta(minutes=service.duration)).time()
    if start < barber.work_start or end > barber.work_end:
        raise ValueError("Bu vaqt sartaroshning ish vaqtiga kirmaydi.")
    off = BarberTimeOff.objects.filter(
        barber=barber, date=date, start_time__lt=end, end_time__gt=start
    ).exists()
    if off:
        raise ValueError("Bu vaqt sartarosh tomonidan vaqtincha yopilgan.")
    clash = Appointment.objects.filter(
        barber=barber,
        date=date,
        status__in=["waiting", "confirmed", "progress"],
        start_time__lt=end,
        end_time__gt=start,
    ).exists()
    if clash:
        raise ValueError("Bu sartaroshning shu vaqtda boshqa navbati bor.")
    return Appointment.objects.create(
        customer=customer,
        barber=barber,
        service=service,
        date=date,
        start_time=start,
        end_time=end,
        status=data.get("status", "waiting"),
        notes=data.get("notes", ""),
        price_snapshot=service.price,
        duration_snapshot=service.duration,
    )


def compute_available_slots(barber, service, target_date):
    if not barber.works_on(target_date):
        return []
    if service.barbers.exists() and not service.barbers.filter(pk=barber.pk).exists():
        return []
    busy = list(
        Appointment.objects.filter(
            barber=barber,
            date=target_date,
            status__in=["waiting", "confirmed", "progress"],
        ).values_list("start_time", "end_time")
    )
    off = list(
        BarberTimeOff.objects.filter(barber=barber, date=target_date).values_list(
            "start_time", "end_time"
        )
    )
    slots = []
    cur = datetime.combine(target_date, barber.work_start)
    finish = datetime.combine(target_date, barber.work_end)
    now = timezone.localtime().replace(tzinfo=None)
    while cur + timedelta(minutes=service.duration) <= finish:
        st = cur.time()
        en = (cur + timedelta(minutes=service.duration)).time()
        clash = any(a and b and a < en and b > st for a, b in busy + off)
        future = target_date > now.date() or (target_date == now.date() and cur > now)
        if future and not clash:
            slots.append(cur.strftime("%H:%M"))
        cur += timedelta(minutes=30)
    return slots


def barber_rating_stats(barber):
    agg = Rating.objects.filter(appointment__barber=barber).aggregate(
        avg=Avg("stars"), count=Count("id")
    )
    count = agg["count"] or 0
    avg = round(float(agg["avg"]), 1) if agg["avg"] is not None else None
    return {"avg": avg, "count": count}


def build_barber_timeline(barber, target_date):
    apps = list(
        Appointment.objects.filter(barber=barber, date=target_date)
        .exclude(status="cancelled")
        .select_related("customer", "service")
        .order_by("start_time")
    )
    offs = list(
        BarberTimeOff.objects.filter(barber=barber, date=target_date).order_by(
            "start_time"
        )
    )
    slots = []
    cur = datetime.combine(target_date, barber.work_start)
    finish = datetime.combine(target_date, barber.work_end)
    while cur < finish:
        t = cur.time()
        t_next = (cur + timedelta(minutes=30)).time()
        ap = next(
            (a for a in apps if a.start_time < t_next and (a.end_time or a.start_time) > t),
            None,
        )
        off = next(
            (o for o in offs if o.start_time < t_next and o.end_time > t),
            None,
        )
        if ap:
            slots.append(
                {
                    "time": cur.strftime("%H:%M"),
                    "state": "busy",
                    "label": f"{ap.customer} • {ap.service.name}",
                    "status": ap.status,
                }
            )
        elif off:
            slots.append(
                {
                    "time": cur.strftime("%H:%M"),
                    "state": "off",
                    "label": off.reason or "Yopiq vaqt",
                    "status": "cancelled",
                }
            )
        else:
            slots.append(
                {"time": cur.strftime("%H:%M"), "state": "free", "label": "Bo‘sh", "status": ""}
            )
        cur += timedelta(minutes=30)
    return slots

