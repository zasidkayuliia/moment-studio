
"""
Обробка HTTP-запитів інформаційної системи фотостудії.

Модуль забезпечує взаємодію користувачів із системою,
контроль доступу, виклик бізнес-логіки та формування відповідей.
"""

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import (
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.forms import modelform_factory
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from .forms import RegistrationForm, ReportPeriodForm
from .models import (
    Booking,
    BookingStatus,
    Hall,
    LoyaltyDiscount,
    PaymentMethod,
    PaymentStatus,
    Photo,
    Photosession,
    PromoCode,
    RawMaterial,
    Receipt,
    Role,
    ScheduleSlot,
    Service,
    SessionStatus,
    User,
)
from .services import (
    STAFF,
    BookingController,
    GalleryManager,
    PaymentManager,
    booking_access,
    get_available_slots,
    require,
)


# Моделі та поля, доступні для редагування через вебінтерфейс.
MANAGE_MODELS = {
    'service': (
        Service,
        ['name', 'duration_minutes', 'base_price', 'description', 'active'],
    ),
    'slot': (
        ScheduleSlot,
        ['hall', 'start_time', 'end_time'],
    ),
    'hall': (
        Hall,
        ['name', 'area', 'price_per_hour'],
    ),
    'promo': (
        PromoCode,
        ['code', 'percent', 'valid_until'],
    ),
    'loyalty': (
        LoyaltyDiscount,
        ['min_status', 'percent'],
    ),
}


# Реєстрація та автентифікація


def register(request: HttpRequest) -> HttpResponse:
    """Обробляє реєстрацію нового клієнта системи."""
    if request.user.is_authenticated:
        return redirect('home')

    if request.method == 'POST':
        form = RegistrationForm(request.POST)

        if form.is_valid():
            form.save()

            messages.success(
                request,
                'Реєстрація успішна! Увійдіть до системи.',
            )

            return redirect('login')
    else:
        form = RegistrationForm()

    return render(
        request,
        'studio/register.html',
        {'form': form},
    )


def sign_in(request: HttpRequest) -> HttpResponse:
    """Автентифікує користувача за логіном і паролем."""
    if request.method == 'POST':
        username = request.POST.get('username', '')
        password = request.POST.get('password', '')

        user = authenticate(
            request,
            username=username,
            password=password,
        )

        if user is not None:
            login(request, user)
            return redirect('home')

        messages.error(
            request,
            'Неправильне ім’я користувача або пароль.',
        )

    return render(request, 'studio/login.html')


@require_POST
@login_required
def sign_out(request: HttpRequest) -> HttpResponse:
    """Завершує сеанс автентифікованого користувача."""
    logout(request)
    return redirect('login')


# Головна сторінка та виконання операцій


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Формує головну сторінку відповідно до ролі користувача."""
    user = request.user
    role = user.role

    bookings = (
        Booking.objects
        .select_related('client', 'slot__hall')
        .prefetch_related('items__service', 'payments__receipt')
        .order_by('-booking_date')
    )

    sessions = (
        Photosession.objects
        .select_related('booking__client', 'photographer', 'retoucher')
        .prefetch_related('raw_materials', 'gallery__photos')
    )

    # Обмеження доступних записів відповідно до ролі користувача.
    if role == Role.CLIENT:
        bookings = bookings.filter(client=user)
        sessions = sessions.filter(
            booking__client=user,
            gallery__is_published=True,
        )

    elif role == Role.PHOTOGRAPHER:
        bookings = bookings.none()
        sessions = sessions.filter(photographer=user)

    elif role == Role.RETOUCHER:
        bookings = bookings.none()
        sessions = sessions.filter(
            retoucher=user,
            status=SessionStatus.COMPLETED,
        )

    if role in (*STAFF, Role.CLIENT):
        for booking in bookings:
            if (
                booking.status in (
                    BookingStatus.CREATED,
                    BookingStatus.CONFIRMED,
                )
                and booking.slot.start_time > timezone.now()
            ):
                duration = int(
                    (booking.slot.end_time - booking.slot.start_time)
                    .total_seconds() / 60
                )

                # Перенесення зберігає тривалість бронювання та зал.
                booking.available_slots = get_available_slots(
                    duration,
                    booking.slot.hall_id,
                )

    context = {
        'bookings': bookings,
        'sessions': sessions,
        'services': Service.objects.filter(active=True),
        'clients': User.objects.filter(role=Role.CLIENT),
        'photographers': User.objects.filter(role=Role.PHOTOGRAPHER),
        'retouchers': User.objects.filter(role=Role.RETOUCHER),
        'staff': role in STAFF,
        'can_book': role in (*STAFF, Role.CLIENT),
    }

    return render(request, 'studio/home.html', context)


@login_required
@require_GET
def available_slots(request: HttpRequest) -> JsonResponse:
    """Повертає доступні слоти відповідно до тривалості послуги."""
    require(request.user, Role.CLIENT, *STAFF)

    try:
        service_id = int(request.GET.get('service', ''))
    except ValueError:
        return JsonResponse(
            {'error': 'Оберіть послугу.'},
            status=400,
        )

    service = get_object_or_404(
        Service,
        pk=service_id,
        active=True,
    )

    return JsonResponse({
        'slots': get_available_slots(service.duration_minutes),
    })


@login_required
@require_POST
def action(request: HttpRequest, kind: str) -> HttpResponse:
    """
    Обробляє операції з бронюваннями, платежами та фотосесіями.

    Викликає відповідні методи бізнес-логіки та повідомляє
    користувача про результат виконання операції.
    """
    user = request.user
    data = request.POST

    try:
        if kind == 'book':
            client_id = (
                user.pk
                if user.role == Role.CLIENT
                else int(data['client'])
            )

            BookingController.create_booking(
                user,
                client_id,
                int(data['slot']),
                [
                    int(service_id)
                    for service_id in data.getlist('services')
                ],
                data.get('code', '').strip(),
                start_time=data.get('start_time'),
            )

        elif kind == 'cancel':
            BookingController.cancel_booking(
                user,
                int(data['booking']),
            )

        elif kind == 'reschedule':
            BookingController.reschedule_booking(
                user,
                int(data['booking']),
                int(data['slot']),
                start_time=data.get('start_time'),
            )

        elif kind == 'pay':
            payment = PaymentManager.pay(
                user,
                int(data['booking']),
                data.get('method', PaymentMethod.ONLINE),
                data.get('approved', 'yes') == 'yes',
            )

            if payment.status == PaymentStatus.DECLINED:
                messages.warning(
                    request,
                    'Платіж відхилено; слот звільнено.',
                )
                return redirect('home')

        elif kind == 'assign':
            require(user, *STAFF)

            with transaction.atomic():
                session = Photosession.objects.select_for_update().get(
                    pk=data['session'],
                    status=SessionStatus.SCHEDULED,
                )

                session.photographer = User.objects.get(
                    pk=data['photographer'],
                    role=Role.PHOTOGRAPHER,
                )

                session.retoucher = User.objects.get(
                    pk=data['retoucher'],
                    role=Role.RETOUCHER,
                )

                session.save(
                    update_fields=['photographer', 'retoucher'],
                )

        elif kind == 'complete':
            GalleryManager.complete(
                user,
                int(data['session']),
            )

        elif kind == 'upload':
            GalleryManager.upload(
                user,
                int(data['session']),
                request.FILES.get('file'),
            )

        elif kind == 'publish':
            GalleryManager.publish(
                user,
                int(data['session']),
            )

        else:
            raise Http404

        messages.success(request, 'Операцію виконано.')

    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))

    except (
        ObjectDoesNotExist,
        ValueError,
        KeyError,
        IntegrityError,
    ):
        messages.error(
            request,
            'Операцію відхилено. Перевірте дані.',
        )

    return redirect('home')


# Доступ до чеків та фотоматеріалів


@login_required
def receipt(request: HttpRequest, pk: int) -> HttpResponse:
    """Відображає електронний чек після перевірки прав доступу."""
    receipt_object = get_object_or_404(
        Receipt.objects.select_related('payment__booking__client'),
        pk=pk,
    )

    booking_access(
        request.user,
        receipt_object.payment.booking,
    )

    return render(
        request,
        'studio/receipt.html',
        {'receipt': receipt_object},
    )


@login_required
def media(
    request: HttpRequest,
    kind: str,
    pk: int,
) -> FileResponse:
    """
    Забезпечує контрольований доступ до приватних фотоматеріалів.

    Вихідні матеріали доступні персоналу, а опубліковані
    фотографії — також клієнту відповідної фотосесії.
    """
    user = request.user

    if kind == 'raw':
        item = get_object_or_404(
            RawMaterial.objects.select_related('session'),
            pk=pk,
        )

        session = item.session
        file = item.path

        has_access = (
            user.role in STAFF
            or (
                user.role == Role.PHOTOGRAPHER
                and session.photographer_id == user.pk
            )
            or (
                user.role == Role.RETOUCHER
                and session.retoucher_id == user.pk
            )
        )

    elif kind == 'photo':
        item = get_object_or_404(
            Photo.objects.select_related('gallery__session__booking'),
            pk=pk,
        )

        gallery = item.gallery
        session = gallery.session
        file = item.file_path

        has_access = (
            user.role in STAFF
            or (
                user.role == Role.RETOUCHER
                and session.retoucher_id == user.pk
            )
            or (
                user.role == Role.CLIENT
                and gallery.is_published
                and session.booking.client_id == user.pk
            )
        )

    else:
        raise Http404

    if not has_access:
        raise PermissionDenied

    try:
        return FileResponse(
            file.open('rb'),
            as_attachment=kind == 'raw',
        )

    except FileNotFoundError as error:
        raise Http404 from error


# Управління ресурсами та розкладом


@login_required
def manage(
    request: HttpRequest,
    kind: str,
    pk: int | None = None,
) -> HttpResponse:
    """
    Забезпечує створення та редагування ресурсів фотостудії.

    Для часових слотів додатково перевіряє доступність
    і відсутність перетинів з іншими інтервалами розкладу.
    """
    if kind not in MANAGE_MODELS:
        raise Http404

    allowed_roles = STAFF if kind == 'slot' else (Role.MANAGER,)
    require(request.user, *allowed_roles)

    model, fields = MANAGE_MODELS[kind]

    objects = model.objects.all()

    if kind == 'slot':
        objects = objects.filter(is_availability=True)

    instance = (
        get_object_or_404(objects, pk=pk)
        if pk is not None
        else None
    )

    original_hall_id = (
        instance.hall_id
        if kind == 'slot' and instance
        else None
    )

    form_class = modelform_factory(model, fields=fields)

    form = form_class(
        request.POST if request.method == 'POST' else None,
        instance=instance,
    )

    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                if kind == 'slot':
                    hall = form.cleaned_data['hall']
                    start_time = form.cleaned_data['start_time']
                    end_time = form.cleaned_data['end_time']

                    # Блокування залів синхронізує зміни розкладу
                    # та запобігає одночасному резервуванню часу.
                    hall_ids = {hall.pk}

                    if instance is not None:
                        hall_ids.add(original_hall_id)

                    list(
                        Hall.objects
                        .select_for_update()
                        .filter(pk__in=hall_ids)
                        .order_by('pk')
                    )

                    if instance is not None:
                        locked_slot = (
                            ScheduleSlot.objects
                            .select_for_update()
                            .get(pk=instance.pk)
                        )

                        # Інтервал із чинними бронюваннями
                        # не можна редагувати.
                        has_reservations = ScheduleSlot.objects.filter(
                            hall_id=locked_slot.hall_id,
                            is_availability=False,
                            is_free=False,
                            start_time__lt=locked_slot.end_time,
                            end_time__gt=locked_slot.start_time,
                        ).exists()

                        if not locked_slot.is_free or has_reservations:
                            form.add_error(
                                None,
                                'Зайнятий слот не можна змінювати.',
                            )

                        # Збереження актуального стану
                        # заблокованого інтервалу.
                        locked_slot.hall = hall
                        locked_slot.start_time = start_time
                        locked_slot.end_time = end_time

                        form.instance = locked_slot

                    # Перевіряються лише інтервали доступності,
                    # а не сформовані на їхній основі бронювання.
                    overlapping_slots = ScheduleSlot.objects.filter(
                        hall=hall,
                        is_availability=True,
                        start_time__lt=end_time,
                        end_time__gt=start_time,
                    ).exclude(pk=pk)

                    if (
                        end_time <= start_time
                        or overlapping_slots.exists()
                    ):
                        form.add_error(
                            None,
                            'Некоректний або перетинний інтервал.',
                        )

                if not form.errors:
                    form.save()

                    messages.success(request, 'Збережено.')

                    return redirect('manage', kind=kind)

        except IntegrityError:
            form.add_error(
                None,
                'Не вдалося зберегти дані. Перевірте їхню унікальність.',
            )

    context = {
        'form': form,
        'objects': objects,
        'kind': kind,
    }

    return render(request, 'studio/manage.html', context)


# Формування звітів та довідкова інформація


@login_required
def report(request: HttpRequest) -> HttpResponse:
    """Формує звіт про завершені фотосесії за вибраний період."""
    require(request.user, Role.MANAGER)

    form = ReportPeriodForm(request.GET or None)
    sessions = Photosession.objects.none()

    if form.is_valid():
        start_date = form.cleaned_data['start']
        end_date = form.cleaned_data['end']

        sessions = Photosession.objects.filter(
            status=SessionStatus.COMPLETED,
            session_date__date__range=(start_date, end_date),
        ).select_related(
            'booking__client',
            'photographer',
            'retoucher',
        )

    total = sessions.aggregate(
        total=Sum('booking__total_cost'),
    )['total'] or 0

    context = {
        'form': form,
        'sessions': sessions,
        'total': total,
    }

    return render(request, 'studio/report.html', context)


def help_page(request: HttpRequest) -> HttpResponse:
    """Відображає довідкову інформацію про роботу із системою."""
    return render(request, 'studio/help.html')
