from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
import io
import zipfile
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.http import JsonResponse, FileResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.templatetags.static import static as _static_url
from django.views.decorators.cache import never_cache
from django.utils import timezone
from .ai_assistant import (
    ask_gemini_with_tools,
    execute_pending_action,
    get_gemini_config,
    offline_answer as assistant_answer,
)
from .crm_helpers import (
    _appointment_from_data,
    _customer_debt,
    _money,
    _notify_profiles,
    _salary_due,
    barber_for,
    barber_rating_stats,
    build_barber_timeline,
    compute_available_slots,
    ensure_profile,
    is_director,
)
from .models import Barber, BarberTimeOff, BarberSettlement, Customer, Service, ServiceImage, Appointment, Payment, Expense, Profile, Rating, Notification, DebtLedger
from .bot_manager import is_bot_running, start_bot, stop_bot
from .server_manager import is_server_running, start_server, stop_server


def director_required(view):
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated: return redirect("login")
        if not is_director(request.user):
            messages.error(request, "Bu bo‘lim faqat direktor uchun.")
            return redirect("dashboard")
        ensure_profile(request.user, "director")
        return view(request, *args, **kwargs)
    return wrapped


def login_view(request):
    if request.user.is_authenticated: return redirect("dashboard")
    if request.method == "POST":
        user = authenticate(request, username=request.POST.get("username"), password=request.POST.get("password"))
        if user:
            login(request, user); ensure_profile(user); return redirect("dashboard")
        messages.error(request, "Login yoki parol noto‘g‘ri.")
    return render(request, "core/login.html")


def logout_view(request):
    logout(request); return redirect("login")


@login_required
def dashboard(request):
    today = timezone.localdate()
    barber = barber_for(request.user) if not is_director(request.user) else None
    if barber:
        apps = Appointment.objects.filter(barber=barber, date=today).select_related("customer", "barber", "service")
        upcoming = Appointment.objects.filter(barber=barber, date__gte=today).exclude(status="cancelled").select_related("customer", "service")[:8]
        income = _money(Payment.objects.filter(appointment__barber=barber, paid_at__date=today))
        context = {"today":today,"today_apps":apps.count(),"today_done":apps.filter(status="done").count(),"today_income":income,"month_income":_money(Payment.objects.filter(appointment__barber=barber, paid_at__year=today.year, paid_at__month=today.month)),"month_expense":Decimal("0"),"customers_count":Customer.objects.filter(appointment__barber=barber).distinct().count(),"barbers_count":1,"services_count":barber.services.filter(is_active=True).count(),"appointments":apps[:10],"upcoming":upcoming,"role":"barber","barber":barber,"salary_due":_salary_due(barber),"rating_stats":barber_rating_stats(barber)}
    else:
        apps = Appointment.objects.filter(date=today).select_related("customer","barber","service")
        overall_rating = Rating.objects.aggregate(avg=Avg("stars"), count=Count("id"))
        context = {"today":today,"today_apps":apps.count(),"today_done":apps.filter(status="done").count(),"today_income":_money(Payment.objects.filter(paid_at__date=today)),"month_income":_money(Payment.objects.filter(paid_at__year=today.year, paid_at__month=today.month)),"month_expense":_money(Expense.objects.filter(date__year=today.year,date__month=today.month)),"customers_count":Customer.objects.count(),"barbers_count":Barber.objects.filter(is_active=True).count(),"services_count":Service.objects.filter(is_active=True).count(),"appointments":apps[:10],"upcoming":Appointment.objects.filter(date__gte=today).exclude(status="cancelled").select_related("customer","barber","service")[:8],"role":"director","rating_stats":{"avg":round(float(overall_rating["avg"]),1) if overall_rating["avg"] is not None else None,"count":overall_rating["count"] or 0}}
    return render(request,"core/dashboard.html",context)


@director_required
def customers(request):
    if request.method == "POST":
        Customer.objects.create(first_name=request.POST.get("first_name",""),last_name=request.POST.get("last_name",""),phone=request.POST.get("phone",""),telegram_chat_id=request.POST.get("telegram_chat_id",""),notify_minutes=request.POST.get("notify_minutes") or 60,birthday=request.POST.get("birthday") or None,notes=request.POST.get("notes",""))
        messages.success(request,"Mijoz qo‘shildi."); return redirect("customers")
    q=request.GET.get("q","").strip(); items=Customer.objects.all().order_by("-created_at")
    if q: items=items.filter(Q(first_name__icontains=q)|Q(last_name__icontains=q)|Q(phone__icontains=q))
    return render(request,"core/customers.html",{"items":items,"q":q})


@director_required
def barbers(request):
    if request.method == "POST":
        username=request.POST.get("username","").strip(); password=request.POST.get("password","")
        if not username or not password: messages.error(request,"Username va parol kerak."); return redirect("barbers")
        if User.objects.filter(username=username).exists(): messages.error(request,"Bu username band."); return redirect("barbers")
        user=User.objects.create_user(username=username,password=password,first_name=request.POST.get("first_name",""),last_name=request.POST.get("last_name",""))
        barber=Barber.objects.create(user=user,specialization=request.POST.get("specialization",""),phone=request.POST.get("phone",""),experience=request.POST.get("experience") or 0,salary_percent=request.POST.get("salary_percent") or 50,work_start=request.POST.get("work_start") or "09:00",work_end=request.POST.get("work_end") or "20:00",working_days=request.POST.get("working_days") or "0,1,2,3,4,5")
        ensure_profile(user,"barber"); barber.services.set(Service.objects.all()); messages.success(request,f"{barber} qo‘shildi."); return redirect("barbers")
    barber_rows = [
        {"barber": b, "rating": barber_rating_stats(b)}
        for b in Barber.objects.select_related("user").all()
    ]
    return render(request,"core/barbers.html",{"items":[r["barber"] for r in barber_rows],"barber_rows":barber_rows})


@director_required
def barber_delete(request, pk):
    barber=get_object_or_404(Barber,pk=pk)
    if request.method=="POST":
        if barber.user.is_superuser or barber.user.is_staff:
            messages.error(request,"Direktor akkauntini bu yerdan o‘chirib bo‘lmaydi.")
        elif Appointment.objects.filter(barber=barber).exists() or BarberSettlement.objects.filter(barber=barber).exists():
            messages.warning(request,f"{barber} bo‘yicha navbat yoki hisob-kitob yozuvlari bor, shuning uchun o‘chirib bo‘lmaydi. Uni «Yashirish» tugmasi bilan nofaol qiling.")
        else:
            name=str(barber)
            if barber.photo:
                try: barber.photo.delete(save=False)
                except Exception: pass
            barber.user.delete()
            messages.success(request,f"{name} o‘chirildi.")
    return redirect("barbers")


@director_required
def barber_toggle(request, pk):
    barber=get_object_or_404(Barber,pk=pk)
    if request.method=="POST":
        barber.is_active=not barber.is_active; barber.save(update_fields=["is_active"])
        messages.success(request,f"{barber} {'faollashtirildi' if barber.is_active else 'yashirildi'}.")
    return redirect("barbers")


@director_required
def services(request):
    if request.method=="POST":
        with transaction.atomic():
            price=request.POST.get("custom_price") or request.POST.get("price") or 0
            service=Service.objects.create(name=request.POST.get("name",""),price=price,duration=request.POST.get("duration") or 60,description=request.POST.get("description",""))
            ids=request.POST.getlist("barbers"); service.barbers.set(ids)
            files=request.FILES.getlist("images")
            for i,f in enumerate(files): ServiceImage.objects.create(service=service,image=f,sort_order=i)
        if len(request.FILES.getlist("images")) < 3: messages.warning(request,"Xizmat saqlandi, lekin tavsiya etilgan kamida 3 ta namuna rasmi yuklanmadi.")
        else: messages.success(request,"Xizmat qo‘shildi.")
        return redirect("services")
    return render(request,"core/services.html",{"items":Service.objects.prefetch_related("images","barbers__user").order_by("name"),"barbers":Barber.objects.filter(is_active=True)})


@director_required
def service_edit(request, pk):
    service=get_object_or_404(Service,pk=pk)
    if request.method=="POST":
        service.name=request.POST.get("name",service.name); service.price=request.POST.get("price") or service.price; service.duration=request.POST.get("duration") or service.duration; service.description=request.POST.get("description",""); service.is_active=request.POST.get("is_active") == "on"; service.save(); service.barbers.set(request.POST.getlist("barbers"))
        files=request.FILES.getlist("images")
        start=service.images.count()
        for i,f in enumerate(files,start): ServiceImage.objects.create(service=service,image=f,sort_order=i)
        messages.success(request,"Xizmat yangilandi."); return redirect("services")
    return render(request,"core/service_edit.html",{"service":service,"barbers":Barber.objects.filter(is_active=True)})


@director_required
def service_delete(request, pk):
    service=get_object_or_404(Service,pk=pk)
    if request.method=="POST":
        if Appointment.objects.filter(service=service).exists():
            messages.warning(request,"Bu xizmat bo‘yicha navbatlar mavjud, shuning uchun o‘chirib bo‘lmaydi. Uni «Yashirish» tugmasi bilan nofaol qiling.")
        else:
            name=service.name
            for img in service.images.all():
                try: img.image.delete(save=False)
                except Exception: pass
            service.delete(); messages.success(request,f"«{name}» xizmati o‘chirildi.")
    return redirect("services")


@director_required
def service_image_delete(request, pk):
    img=get_object_or_404(ServiceImage,pk=pk); service_id=img.service_id
    if request.method=="POST":
        try: img.image.delete(save=False)
        except Exception: pass
        img.delete(); messages.success(request,"Rasm o‘chirildi.")
    return redirect("service_edit",pk=service_id)


@director_required
def service_toggle(request, pk):
    service=get_object_or_404(Service,pk=pk); service.is_active=not service.is_active; service.save(update_fields=["is_active"]); messages.success(request,"Xizmat holati o‘zgartirildi."); return redirect("services")


@director_required
def appointments(request):
    if request.method=="POST":
        try:
            customer=get_object_or_404(Customer,id=request.POST["customer"]); ap=_appointment_from_data(request.POST,customer); _notify_profiles(f"🔔 Yangi navbat!\n👤 {customer}\n💈 {ap.barber}\n✂ {ap.service.name}\n📅 {ap.date:%d.%m.%Y}\n🕐 {ap.start_time:%H:%M}–{ap.end_time:%H:%M}\n💰 {ap.price_snapshot:,.0f} so‘m",ap,ap.barber); messages.success(request,"Navbat yaratildi.")
        except Exception as e: messages.error(request,str(e))
        return redirect("appointments")
    date_filter=request.GET.get("date",""); items=Appointment.objects.select_related("customer","barber","service").all()
    if date_filter: items=items.filter(date=date_filter)
    today = timezone.localdate()
    try:
        timeline_date = datetime.strptime(date_filter, "%Y-%m-%d").date() if date_filter else today
    except ValueError:
        timeline_date = today
    active_barbers = Barber.objects.filter(is_active=True).select_related("user")
    timelines = [{"barber": b, "slots": build_barber_timeline(b, timeline_date)} for b in active_barbers]
    paid_ids = set(Payment.objects.filter(appointment__isnull=False).values_list("appointment_id", flat=True))
    return render(request,"core/appointments.html",{"items":items,"customers":Customer.objects.all(),"barbers":active_barbers,"services":Service.objects.filter(is_active=True),"date_filter":date_filter,"today":today,"timeline_date":timeline_date,"timelines":timelines,"paid_ids":paid_ids})


@director_required
def appointment_quick_pay(request, pk):
    if request.method != "POST":
        return redirect("appointments")
    ap = get_object_or_404(Appointment, pk=pk)
    try:
        amount = Decimal(str(request.POST.get("amount") or ap.price_snapshot).replace(" ", "").replace(",", ""))
    except (InvalidOperation, ValueError):
        messages.error(request, "Summa noto‘g‘ri.")
        return redirect("appointments")
    if amount <= 0:
        messages.error(request, "Summa 0 dan katta bo‘lishi kerak.")
        return redirect("appointments")

    pay_kind = request.POST.get("pay_kind", "payment")
    if pay_kind == "debt":
        DebtLedger.objects.create(
            customer=ap.customer,
            appointment=ap,
            amount=amount,
            type="debt",
            note=request.POST.get("note", "") or f"Navbat #{ap.id} qarzi",
        )
        messages.success(request, f"{ap.customer} hisobiga {amount:,.0f} so‘m qarz yozildi.")
    else:
        method = request.POST.get("payment_method", "cash")
        if method not in dict(Payment.METHOD_CHOICES):
            method = "cash"
        Payment.objects.create(
            customer=ap.customer,
            appointment=ap,
            amount=amount,
            payment_method=method,
        )
        if ap.status != "done":
            ap.status = "done"
            ap.save(update_fields=["status"])
        messages.success(request, f"{ap.customer} dan {amount:,.0f} so‘m to‘lov saqlandi.")
    return redirect("appointments")


@login_required
def barber_appointments(request):
    barber=barber_for(request.user)
    if not barber: return redirect("dashboard")
    if request.method=="POST" and request.POST.get("action")=="timeoff":
        try:
            d = datetime.strptime(request.POST["date"], "%Y-%m-%d").date()
            st = datetime.strptime(request.POST["start_time"], "%H:%M").time()
            en = datetime.strptime(request.POST["end_time"], "%H:%M").time()
            if st >= en:
                messages.error(request, "Boshlanish vaqti tugash vaqtidan oldin bo‘lishi kerak.")
            else:
                BarberTimeOff.objects.create(barber=barber, date=d, start_time=st, end_time=en, reason=request.POST.get("reason",""))
                messages.success(request,"Vaqt yopildi.")
        except Exception:
            messages.error(request, "Sana yoki vaqt noto‘g‘ri kiritildi.")
        return redirect("barber_appointments")
    if request.method=="POST" and request.POST.get("action")=="status":
        ap=get_object_or_404(Appointment,pk=request.POST["pk"],barber=barber); ap.status=request.POST["status"]; ap.save(update_fields=["status"]); messages.success(request,"Navbat holati yangilandi."); return redirect("barber_appointments")
    today = timezone.localdate()
    items=Appointment.objects.filter(barber=barber,date__gte=today).exclude(status="cancelled").select_related("customer","service")
    recent_ratings = Rating.objects.filter(appointment__barber=barber).select_related("appointment__customer", "appointment__service").order_by("-created_at")[:6]
    return render(request,"core/barber_appointments.html",{"barber":barber,"items":items,"timeoffs":barber.time_offs.filter(date__gte=today)[:20],"today":today,"timeline":build_barber_timeline(barber, today),"rating_stats":barber_rating_stats(barber),"recent_ratings":recent_ratings})


@login_required
def profile_view(request):
    profile=ensure_profile(request.user); barber=Barber.objects.filter(user=request.user).first()
    if request.method=="POST":
        request.user.first_name=request.POST.get("first_name",request.user.first_name); request.user.last_name=request.POST.get("last_name",request.user.last_name); request.user.save(update_fields=["first_name","last_name"])
        profile.phone=request.POST.get("phone",profile.phone); profile.telegram_chat_id=request.POST.get("telegram_chat_id",profile.telegram_chat_id)
        if request.FILES.get("photo"): profile.photo=request.FILES["photo"]
        profile.save()
        if barber:
            barber.phone=profile.phone or request.POST.get("barber_phone",barber.phone); barber.specialization=request.POST.get("specialization",barber.specialization)
            if request.FILES.get("barber_photo"): barber.photo=request.FILES["barber_photo"]
            barber.save()
        messages.success(request,"Profil saqlandi."); return redirect("profile")
    return render(request,"core/profile.html",{"profile":profile,"barber":barber})


def public_booking(request):
    if request.method=="POST":
        try:
            phone = (request.POST.get("phone") or "").strip()
            first_name = (request.POST.get("first_name") or "").strip()
            last_name = (request.POST.get("last_name") or "").strip()
            tg_id = (request.POST.get("telegram_chat_id") or "").strip()
            if not phone or not first_name:
                raise ValueError("Ism va telefon raqami kiritilishi shart.")
            customer, created = Customer.objects.get_or_create(
                phone=phone,
                defaults={"first_name": first_name, "last_name": last_name, "telegram_chat_id": tg_id},
            )
            if not created and tg_id and customer.telegram_chat_id != tg_id:
                customer.telegram_chat_id = tg_id
                customer.save(update_fields=["telegram_chat_id"])
            ap=_appointment_from_data(request.POST,customer); _notify_profiles(f"🔔 Yangi online navbat!\n👤 {customer}\n💈 {ap.barber}\n✂ {ap.service.name}\n📅 {ap.date:%d.%m.%Y}\n🕐 {ap.start_time:%H:%M}–{ap.end_time:%H:%M}\n💰 {ap.price_snapshot:,.0f} so‘m",ap,ap.barber); messages.success(request,"Navbatingiz qabul qilindi!")
        except Exception as e: messages.error(request,str(e))
    return render(request,"core/booking.html",{"services":Service.objects.filter(is_active=True),"barbers":Barber.objects.filter(is_active=True),"today":timezone.localdate(),"role":"director" if request.user.is_authenticated and is_director(request.user) else ("barber" if request.user.is_authenticated else "")})


def available_slots_api(request):
    try:
        barber_id = int(request.GET.get("barber", ""))
        service_id = int(request.GET.get("service", ""))
        target_date = datetime.strptime(request.GET.get("date", ""), "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "slots": [], "message": "Sartarosh, xizmat va sanani tanlang."})
    barber = Barber.objects.filter(pk=barber_id, is_active=True).first()
    service = Service.objects.filter(pk=service_id, is_active=True).first()
    if not barber or not service:
        return JsonResponse({"ok": False, "slots": [], "message": "Sartarosh yoki xizmat topilmadi."})
    if not barber.works_on(target_date):
        return JsonResponse({"ok": True, "slots": [], "works": False, "message": "Sartarosh bu kuni ishlamaydi."})
    if service.barbers.exists() and not service.barbers.filter(pk=barber.pk).exists():
        return JsonResponse({"ok": True, "slots": [], "works": False, "message": "Tanlangan sartarosh bu xizmatni bajarmaydi."})
    slots = compute_available_slots(barber, service, target_date)
    msg = "" if slots else "Bu kunda bo‘sh vaqt qolmagan."
    return JsonResponse({"ok": True, "slots": slots, "works": True, "message": msg})


@director_required
def appointment_status(request,pk):
    ap=get_object_or_404(Appointment,pk=pk); old=ap.status; ap.status=request.POST.get("status",ap.status); ap.save(update_fields=["status"])
    if old != ap.status and ap.barber.user.profile.telegram_chat_id:
        Notification.objects.create(recipient=ap.barber.user.profile,appointment=ap,message=f"🔔 Navbat #{ap.id} holati: {ap.get_status_display()}")
    if ap.status=="done" and ap.customer.telegram_chat_id:
        # Rating link is represented by bot message; no external URL required.
        pass
    messages.success(request,"Navbat holati yangilandi."); return redirect("appointments")


@director_required
def payments(request):
    if request.method=="POST":
        customer_id=request.POST.get("customer")
        amount_raw=request.POST.get("amount")
        if not customer_id or not amount_raw:
            messages.error(request, "Mijoz va summa kiritilishi shart.")
            return redirect("payments")
        try:
            amount_val = Decimal(str(amount_raw).replace(" ", "").replace(",", ""))
        except (InvalidOperation, ValueError):
            messages.error(request, "Summa noto‘g‘ri.")
            return redirect("payments")
        if amount_val <= 0:
            messages.error(request, "Summa 0 dan katta bo‘lishi kerak.")
            return redirect("payments")
        if request.POST.get("record_type") == "debt":
            DebtLedger.objects.create(customer_id=customer_id, appointment_id=request.POST.get("appointment") or None, amount=amount_val, type="debt", note=request.POST.get("note",""))
            messages.success(request, "Qarz yozuvi saqlandi.")
        elif request.POST.get("record_type") == "payment":
            DebtLedger.objects.create(customer_id=customer_id, appointment_id=request.POST.get("appointment") or None, amount=amount_val, type="payment", note=request.POST.get("note",""))
            messages.success(request, "Qarz to‘lovi saqlandi.")
        else:
            Payment.objects.create(customer_id=customer_id, appointment_id=request.POST.get("appointment") or None, amount=amount_val, payment_method=request.POST.get("payment_method","cash"))
            messages.success(request, "To‘lov saqlandi.")
        return redirect("payments")
    items=Payment.objects.select_related("customer","appointment").order_by("-paid_at")[:100]
    debt_items=DebtLedger.objects.select_related("customer","appointment").order_by("-created_at")[:100]
    customer_debts=[]
    for customer in Customer.objects.all().order_by("first_name","last_name"):
        total = _customer_debt(customer)
        customer_debts.append({"customer": customer, "total": total})
    total_debt = sum((max(x["total"], Decimal("0")) for x in customer_debts), Decimal("0"))
    return render(request,"core/payments.html",{"items":items,"debt_items":debt_items,"customer_debts":customer_debts,"total":_money(Payment.objects.all()),"total_debt":total_debt,"customers":Customer.objects.all(),"appointments":Appointment.objects.exclude(status="cancelled").order_by("-date","-start_time")[:100]})


@director_required
def settlements(request):
    if request.method=="POST":
        barber=get_object_or_404(Barber,pk=request.POST["barber"]); amount=_salary_due(barber); end=timezone.localdate(); last=barber.settlements.order_by("-paid_at").first(); start=(last.period_end+timedelta(days=1)) if last else None; BarberSettlement.objects.create(barber=barber,amount=amount,period_start=start,period_end=end,note=request.POST.get("note","")); messages.success(request,f"{barber} uchun {amount:,.0f} so‘mlik hisob-kitob yopildi."); return redirect("settlements")
    rows=[{"barber":b,"due":_salary_due(b)} for b in Barber.objects.filter(is_active=True).select_related("user")]
    return render(request,"core/settlements.html",{"rows":rows,"history":BarberSettlement.objects.select_related("barber","barber__user").order_by("-paid_at")[:50]})


@director_required
def expenses(request):
    if request.method=="POST":
        try:
            amount_val = Decimal(str(request.POST.get("amount") or "0").replace(" ", "").replace(",", ""))
        except (InvalidOperation, ValueError):
            amount_val = Decimal("0")
        if amount_val <= 0:
            messages.error(request, "Xarajat summasi 0 dan katta bo‘lishi kerak.")
            return redirect("expenses")
        Expense.objects.create(title=request.POST["title"],amount=amount_val,category=request.POST.get("category",""),description=request.POST.get("description",""),date=request.POST["date"]); messages.success(request,"Xarajat saqlandi."); return redirect("expenses")
    return render(request,"core/expenses.html",{"items":Expense.objects.all().order_by("-date")[:100]})


@director_required
def reports(request):
    income=_money(Payment.objects.all()); expense=_money(Expense.objects.all())
    by_service=list(Appointment.objects.filter(status="done").values("service__name").annotate(n=Count("id")).order_by("-n")[:10])
    barber_kpis = []
    for b in Barber.objects.filter(is_active=True).select_related("user"):
        done_qs = Appointment.objects.filter(barber=b, status="done")
        rev = done_qs.aggregate(total=Sum("price_snapshot"))["total"] or Decimal("0")
        r_stats = barber_rating_stats(b)
        barber_kpis.append({
            "barber": b,
            "done_count": done_qs.count(),
            "revenue": rev,
            "rating_avg": r_stats["avg"],
            "rating_count": r_stats["count"],
        })
    top_customers = list(
        Appointment.objects.filter(status="done")
        .values("customer__first_name", "customer__last_name", "customer__phone")
        .annotate(visits=Count("id"), spent=Sum("price_snapshot"))
        .order_by("-visits")[:8]
    )
    recent_ratings = Rating.objects.select_related("appointment__barber__user", "appointment__customer", "appointment__service").order_by("-created_at")[:8]
    return render(request,"core/reports.html",{"income":income,"expense":expense,"net":income-expense,"by_service":by_service,"barber_kpis":barber_kpis,"top_customers":top_customers,"recent_ratings":recent_ratings})


@login_required
def assistant(request):
    api_key, model = get_gemini_config()
    history = list(request.session.get("mini_chat_history", []))

    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "clear":
            request.session.pop("mini_chat_history", None)
            request.session.pop("mini_chat_pending", None)
            return redirect("assistant")
        if action == "cancel_action":
            request.session.pop("mini_chat_pending", None)
            history.append({"role": "bot", "text": "❌ Amal bekor qilindi."})
            request.session["mini_chat_history"] = history[-16:]
            return redirect("assistant")
        if action == "confirm":
            pending = request.session.pop("mini_chat_pending", None)
            try:
                _, msg = execute_pending_action(request.user, pending)
            except Exception as exc:
                msg = f"❌ Amalni bajarishda xatolik: {exc}"
            history.append({"role": "bot", "text": msg})
            request.session["mini_chat_history"] = history[-16:]
            return redirect("assistant")

        prompt = (request.POST.get("prompt") or "").strip()
        if prompt:
            request.session.pop("mini_chat_pending", None)
            if api_key:
                answer, staged = ask_gemini_with_tools(
                    request.user, prompt, history, api_key, model
                )
                if staged:
                    request.session["mini_chat_pending"] = staged
            else:
                answer = assistant_answer(prompt)
            history.append({"role": "user", "text": prompt})
            history.append({"role": "bot", "text": answer})
            request.session["mini_chat_history"] = history[-16:]
            return redirect("assistant")

    return render(
        request,
        "core/assistant.html",
        {
            "chat_history": history,
            "pending_action": request.session.get("mini_chat_pending"),
            "gemini_enabled": bool(api_key),
            "gemini_model": model,
            "role": "director" if is_director(request.user) else "barber",
        },
    )


@login_required
def profile_link(request):
    return redirect("profile")


def bot_control(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "start":
            start_bot()
            messages.success(request, "Bot ishga tushdi.")
        elif action == "stop":
            stop_bot()
            messages.success(request, "Bot to‘xtatildi.")
        else:
            messages.error(request, "Noto‘g‘ri amal.")
        return redirect("dashboard")
    return render(request, "core/bot_control.html", {"is_running": is_bot_running()})


@login_required
def bot_toggle(request):
    if not is_director(request.user):
        messages.error(request, "Faqat direktor botni boshqara oladi.")
        return redirect("dashboard")

    if request.method != "POST":
        return redirect("dashboard")

    if is_bot_running():
        if stop_bot():
            messages.success(request, "Bot o‘chirildi.")
        else:
            messages.error(request, "Botni o‘chirishda xatolik yuz berdi.")
    else:
        token = getattr(settings, "TELEGRAM_BOT_TOKEN", "")
        if not token or token.startswith(("PASTE_", "YOUR_")):
            messages.error(request, ".env faylida TELEGRAM_BOT_TOKEN kiritilmagan.")
            return redirect("dashboard")
        if start_bot():
            messages.success(request, "Bot ishga tushdi.")
        else:
            messages.error(request, "Botni yoqishda xatolik yuz berdi.")

    return redirect("dashboard")


@login_required
def server_toggle(request):
    if not is_director(request.user):
        messages.error(request, "Faqat direktor loyiha serverini boshqara oladi.")
        return redirect("dashboard")

    if request.method != "POST":
        return redirect("dashboard")

    if is_server_running():
        if stop_server():
            messages.success(request, "Web ilova o‘chirildi.")
        else:
            messages.error(request, "Web ilovani o‘chirishda xatolik yuz berdi.")
    else:
        if start_server():
            messages.success(request, "Web ilova ishga tushdi.")
        else:
            messages.error(request, "Web ilovani ishga tushirishda xatolik yuz berdi.")

    return redirect("dashboard")


@director_required
def download_windows_bundle(request):
    project_root = Path(__file__).resolve().parent.parent
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(project_root.rglob("*")):
            if not file_path.is_file():
                continue
            if any(part in {".git", ".venv", "__pycache__", "node_modules", "build", "dist"} for part in file_path.parts):
                continue
            if file_path.name in {".env", "db.sqlite3", ".bot_pid", ".server_pid", ".bot.log"}:
                continue
            rel_path = file_path.relative_to(project_root)
            zf.write(file_path, arcname=str(rel_path).replace("\\", "/"))

    zip_buffer.seek(0)
    response = FileResponse(zip_buffer, as_attachment=True, filename="barber_aura_windows_bundle.zip")
    response["Content-Type"] = "application/zip"
    response["Content-Disposition"] = 'attachment; filename="barber_aura_windows_bundle.zip"'
    return response


def download_zip(request):
    return download_windows_bundle(request)


def guide_page(request):
    return render(request, "core/guide.html")


@never_cache
def pwa_manifest(request):
    data = {
        "id": "/",
        "name": "Barber Aura CRM",
        "short_name": "Barber Aura",
        "description": "Sartaroshxona uchun CRM: navbatlar, mijozlar, hisob-kitob va Telegram bot.",
        "lang": "uz",
        "dir": "ltr",
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "background_color": "#08090b",
        "theme_color": "#0b0d12",
        "categories": ["business", "productivity"],
        "icons": [
            {"src": _static_url("core/pwa/icon-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": _static_url("core/pwa/icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": _static_url("core/pwa/icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [{
            "name": "Online bron",
            "short_name": "Bron",
            "url": "/book/",
            "icons": [{"src": _static_url("core/pwa/icon-192.png"), "sizes": "192x192", "type": "image/png"}],
        }],
    }
    return JsonResponse(data, content_type="application/manifest+json", json_dumps_params={"ensure_ascii": False})


@never_cache
def pwa_service_worker(request):
    response = render(request, "core/sw.js", content_type="application/javascript; charset=utf-8")
    response["Service-Worker-Allowed"] = "/"
    return response


def pwa_offline(request):
    return render(request, "core/offline.html")
