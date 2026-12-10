
"""
Бізнес-логіка інформаційної системи управління фотостудією.

Модуль забезпечує управління бронюваннями, обробку платежів,
завершення фотосесій та формування галерей незалежно
від вебінтерфейсу.
"""

from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from .models import (
    Booking,
    BookingItem,
    BookingStatus,
    Gallery,
    Hall,
    LoyaltyDiscount,
    Payment,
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


# Константи та обмеження системи


STAFF = (Role.ADMIN, Role.MANAGER)

MAX_IMAGE_SIZE = 20 * 1024 * 1024
ALLOWED_IMAGE_FORMATS = ('JPEG', 'PNG', 'WEBP')


# Допоміжні функції


def require(user: User, *roles: Role) -> None:
    """Перевіряє автентифікацію користувача та його роль."""
    if not user.is_authenticated or user.role not in roles:
        raise PermissionDenied


def booking_access(user: User, booking: Booking) -> None:
    """Перевіряє право користувача на доступ до бронювання."""
    if not user.is_authenticated:
        raise PermissionDenied

    if user.role in STAFF:
        return

    if user.role == Role.CLIENT and booking.client_id == user.pk:
        return

    raise PermissionDenied


def money(value: Decimal) -> Decimal:
    """Округлює грошову суму до двох десяткових знаків."""
    return value.quantize(
        Decimal('0.01'),
        rounding=ROUND_HALF_UP,
    )


# Формування та резервування часових слотів


def get_available_slots(
    duration_minutes: int,
    hall_id: int | None = None,
) -> list[dict[str, int | str]]:
    """
    Формує доступні часові слоти відповідно до тривалості послуги.

    Враховує загальні інтервали доступності знімальних залів,
    наявні бронювання та поточний час.

    Якщо ідентифікатор залу не задано, пошук здійснюється
    серед усіх знімальних залів.
    """
    if duration_minutes <= 0:
        return []

    duration = timedelta(minutes=duration_minutes)
    now = timezone.now()

    intervals = ScheduleSlot.objects.filter(
        is_availability=True,
        is_free=True,
        end_time__gt=now,
    ).select_related('hall')

    if hall_id is not None:
        intervals = intervals.filter(hall_id=hall_id)

    result = []

    for interval in intervals:
        # Отримання зайнятих слотів, які перетинаються
        # з поточним інтервалом доступності залу.
        occupied = ScheduleSlot.objects.filter(
            hall_id=interval.hall_id,
            is_availability=False,
            is_free=False,
            start_time__lt=interval.end_time,
            end_time__gt=interval.start_time,
        ).order_by('start_time')

        free_intervals = []
        current = interval.start_time

        # Виділення вільних проміжків між наявними бронюваннями.
        for slot in occupied:
            if slot.start_time > current:
                free_intervals.append(
                    (current, slot.start_time),
                )

            current = max(current, slot.end_time)

        # Урахування вільного часу після останнього бронювання.
        if current < interval.end_time:
            free_intervals.append(
                (current, interval.end_time),
            )

        # Поділ вільних проміжків на слоти, тривалість яких
        # відповідає тривалості вибраної послуги.
        for start, end in free_intervals:
            while start + duration <= end:
                finish = start + duration

                if start > now:
                    result.append({
                        'id': interval.pk,
                        'hall': interval.hall.name,
                        'start_time': start.isoformat(),
                        'end_time': finish.isoformat(),
                        'label': (
                            f'{interval.hall.name} · '
                            f'{timezone.localtime(start):%d.%m %H:%M}'
                            f'–{timezone.localtime(finish):%H:%M}'
                        ),
                    })

                start = finish

    return result


def reserve_slot(
    interval_id: int,
    start_time: str | None,
    duration_minutes: int,
) -> ScheduleSlot:
    """
    Резервує часовий слот у межах інтервалу доступності залу.

    Повторно перевіряє доступність вибраного часу та створює
    окремий запис зарезервованого слота.

    Функція має викликатися в межах атомарної транзакції.
    """
    interval = ScheduleSlot.objects.get(
        pk=interval_id,
        is_availability=True,
    )

    # Блокування залу запобігає одночасному резервуванню
    # одного часового проміжку різними користувачами.
    Hall.objects.select_for_update().get(
        pk=interval.hall_id,
    )

    interval.refresh_from_db()

    try:
        start = datetime.fromisoformat(start_time)
    except (ValueError, TypeError):
        raise ValidationError('Некоректний час.')

    if timezone.is_naive(start):
        raise ValidationError('Некоректний часовий пояс.')

    available = get_available_slots(
        duration_minutes,
        interval.hall_id,
    )

    # Повторна перевірка потрібна, оскільки вибраний час
    # міг стати недоступним після відображення у вебінтерфейсі.
    if not any(
        item['id'] == interval.pk
        and datetime.fromisoformat(item['start_time']) == start
        for item in available
    ):
        raise ValidationError('Обраний час недоступний.')

    return ScheduleSlot.objects.create(
        hall=interval.hall,
        start_time=start,
        end_time=start + timedelta(minutes=duration_minutes),
        is_free=False,
        is_availability=False,
    )


# Управління бронюваннями


class BookingController:
    """Управління створенням, скасуванням і перенесенням бронювань."""

    @staticmethod
    @transaction.atomic
    def create_booking(
        actor: User,
        client_id: int,
        slot_id: int,
        service_ids: list[int],
        code: str = '',
        start_time: str | None = None,
    ) -> Booking:
        """
        Створює бронювання для клієнта на вибраний час.

        Перевіряє права доступу, доступність послуги та часу,
        резервує слот і розраховує вартість з урахуванням знижки.

        У поточній версії одне бронювання містить одну послугу.
        """
        require(actor, Role.CLIENT, *STAFF)

        if actor.role == Role.CLIENT and actor.pk != client_id:
            raise PermissionDenied

        client = User.objects.get(
            pk=client_id,
            role=Role.CLIENT,
        )

        if len(service_ids) != 1:
            raise ValidationError('Оберіть одну послугу.')

        services = list(
            Service.objects.filter(
                pk__in=service_ids,
                active=True,
            ),
        )

        if len(services) != 1:
            raise ValidationError('Оберіть доступну послугу.')

        # Тривалість зарезервованого слота визначається
        # тривалістю вибраної послуги.
        slot = reserve_slot(
            slot_id,
            start_time,
            services[0].duration_minutes,
        )

        total = sum(
            (service.base_price for service in services),
            Decimal(0),
        )

        promo = None
        percent = Decimal(0)

        # Промокод має пріоритет над знижкою за програмою
        # лояльності. Одночасне застосування не передбачено.
        if code:
            promo = PromoCode.objects.filter(
                code__iexact=code,
                valid_until__gte=timezone.now(),
            ).first()

            if not promo:
                raise ValidationError(
                    'Промокод недійсний. Повторіть без нього '
                    'або введіть інший.'
                )

            percent = promo.percent

        else:
            loyalty = LoyaltyDiscount.objects.filter(
                min_status=client.loyalty_status,
            ).first()

            if loyalty:
                percent = loyalty.percent

        booking = Booking.objects.create(
            client=client,
            slot=slot,
            total_cost=money(total * (1 - percent / 100)),
            discount_percent=percent,
            promo=promo,
        )

        # Фіксація вартості послуги на момент бронювання.
        BookingItem.objects.bulk_create([
            BookingItem(
                booking=booking,
                service=service,
                price=service.base_price,
            )
            for service in services
        ])

        return booking

    @staticmethod
    @transaction.atomic
    def cancel_booking(
        actor: User,
        booking_id: int,
    ) -> None:
        """
        Скасовує неоплачене бронювання та звільняє його слот.

        Скасування оплачених бронювань не підтримується,
        оскільки потребує механізму повернення коштів.
        """
        booking = Booking.objects.select_for_update().get(
            pk=booking_id,
        )

        booking_access(actor, booking)

        if booking.status != BookingStatus.CREATED:
            raise ValidationError(
                'Скасування оплаченого бронювання потребує '
                'повернення коштів; у демоверсії не підтримується.'
            )

        booking.status = BookingStatus.CANCELLED
        booking.save(update_fields=['status'])

        ScheduleSlot.objects.filter(
            pk=booking.slot_id,
        ).update(is_free=True)

        booking.payments.filter(
            status=PaymentStatus.PENDING,
        ).update(status=PaymentStatus.DECLINED)

    @staticmethod
    @transaction.atomic
    def reschedule_booking(
        actor: User,
        booking_id: int,
        slot_id: int,
        start_time: str | None = None,
    ) -> Booking:
        """
        Переносить бронювання на інший доступний час.

        Зберігає початкову тривалість бронювання, знімальний зал
        та вартість послуги. Після резервування нового слота
        звільняє попередній і оновлює дату фотосесії.
        """
        booking = Booking.objects.select_for_update().get(
            pk=booking_id,
        )

        booking_access(actor, booking)

        if (
            booking.status not in (
                BookingStatus.CREATED,
                BookingStatus.CONFIRMED,
            )
            or booking.slot.start_time <= timezone.now()
        ):
            raise ValidationError(
                'Бронювання не можна перенести.'
            )

        interval = ScheduleSlot.objects.get(
            pk=slot_id,
            is_availability=True,
        )

        if interval.hall_id != booking.slot.hall_id:
            raise ValidationError(
                'Оберіть час у тому самому залі.'
            )

        # Використовується початкова тривалість бронювання,
        # навіть якщо тривалість послуги у прайсі змінилася.
        duration = int(
            (booking.slot.end_time - booking.slot.start_time)
            .total_seconds() / 60
        )

        new_slot = reserve_slot(
            slot_id,
            start_time,
            duration,
        )

        old_slot_id = booking.slot_id

        booking.slot = new_slot
        booking.save(update_fields=['slot'])

        # Попередній слот звільняється лише після успішного
        # резервування нового часового проміжку.
        ScheduleSlot.objects.filter(
            pk=old_slot_id,
        ).update(is_free=True)

        Photosession.objects.filter(
            booking=booking,
        ).update(session_date=new_slot.start_time)

        return booking


# Інтерфейс платіжного шлюзу та його демонстраційна реалізація


class IPaymentGateway(ABC):
    """Інтерфейс взаємодії системи з платіжним шлюзом."""

    @abstractmethod
    def init_payment(self, amount: Decimal) -> str:
        """Ініціює платіж і повертає ідентифікатор транзакції."""
        ...

    @abstractmethod
    def check_status(self, transaction_id: str) -> PaymentStatus:
        """Повертає поточний статус платіжної транзакції."""
        ...


class DemoPaymentGateway(IPaymentGateway):
    """Імітує онлайн-оплату без здійснення реальних транзакцій."""

    def __init__(self, approved: bool = True) -> None:
        """Визначає результат демонстраційної платіжної операції."""
        self.approved = approved

    def init_payment(self, amount: Decimal) -> str:
        """Генерує унікальний ідентифікатор демотранзакції."""
        return f'demo-{uuid4().hex}'

    def check_status(self, transaction_id: str) -> PaymentStatus:
        """Повертає заданий результат демонстраційної оплати."""
        return (
            PaymentStatus.CONFIRMED
            if self.approved
            else PaymentStatus.DECLINED
        )


# Управління платежами


class PaymentManager:
    """Управління онлайн- та офлайн-оплатою бронювань."""

    @staticmethod
    @transaction.atomic
    def pay(
        actor: User,
        booking_id: int,
        method: PaymentMethod = PaymentMethod.ONLINE,
        approved: bool = True,
    ) -> Payment:
        """
        Реєструє платіж за бронювання.

        У разі успішної оплати підтверджує бронювання,
        створює електронний чек і фотосесію.

        У разі відхилення платежу скасовує бронювання
        та звільняє зарезервований слот.
        """
        booking = Booking.objects.select_for_update().get(
            pk=booking_id,
        )

        booking_access(actor, booking)

        if method not in PaymentMethod.values:
            raise ValidationError('Невідомий спосіб оплати.')

        if method == PaymentMethod.ONLINE:
            require(actor, Role.CLIENT)
        else:
            require(actor, *STAFF)

        # Повторний запит не повинен створювати новий платіж,
        # якщо бронювання вже успішно оплачено.
        existing_payment = booking.payments.filter(
            status=PaymentStatus.CONFIRMED,
        ).first()

        if existing_payment:
            return existing_payment

        if (
            booking.status != BookingStatus.CREATED
            or booking.slot.start_time <= timezone.now()
        ):
            raise ValidationError(
                'Бронювання недоступне для оплати.'
            )

        gateway = DemoPaymentGateway(approved)

        if method == PaymentMethod.ONLINE:
            transaction_id = gateway.init_payment(
                booking.total_cost,
            )
        else:
            transaction_id = f'offline-{uuid4().hex}'

        payment = Payment.objects.create(
            booking=booking,
            amount=booking.total_cost,
            method=method,
            transaction_id=transaction_id,
        )

        if method == PaymentMethod.ONLINE:
            payment.status = gateway.check_status(
                payment.transaction_id,
            )
        else:
            payment.status = PaymentStatus.CONFIRMED

        if payment.status == PaymentStatus.CONFIRMED:
            payment.paid_at = timezone.now()
            booking.status = BookingStatus.CONFIRMED

            Receipt.objects.create(
                payment=payment,
                number=f'PS-{uuid4().hex[:16]}',
                total=payment.amount,
            )

            Photosession.objects.create(
                booking=booking,
                session_date=booking.slot.start_time,
            )

        else:
            booking.status = BookingStatus.CANCELLED

            ScheduleSlot.objects.filter(
                pk=booking.slot_id,
            ).update(is_free=True)

        payment.save(
            update_fields=['status', 'paid_at'],
        )

        booking.save(update_fields=['status'])

        return payment


# Управління фотосесіями та галереями


class GalleryManager:
    """Управління фотосесіями, фотоматеріалами та галереями."""

    @staticmethod
    def validate_file(file) -> None:
        """
        Перевіряє розмір, формат і цілісність зображення.

        Допускаються зображення JPEG, PNG та WebP
        розміром не більше 20 МіБ.
        """
        if not file or file.size > MAX_IMAGE_SIZE:
            raise ValidationError(
                'Максимальний розмір 20 МБ.'
            )

        try:
            with Image.open(file) as image:
                if image.format not in ALLOWED_IMAGE_FORMATS:
                    raise ValidationError(
                        'Допустимі лише JPEG, PNG, WebP.'
                    )

                image.verify()

        except (
            UnidentifiedImageError,
            OSError,
            SyntaxError,
            ValueError,
            Image.DecompressionBombError,
        ) as error:
            raise ValidationError(
                'Допустимі лише JPEG, PNG, WebP.'
            ) from error

        finally:
            # Відновлення позиції читання перед збереженням файла.
            file.seek(0)

    @staticmethod
    @transaction.atomic
    def complete(
        actor: User,
        session_id: int,
    ) -> None:
        """Позначає призначену фотографу фотосесію як завершену."""
        require(actor, Role.PHOTOGRAPHER)

        session = Photosession.objects.select_for_update().get(
            pk=session_id,
            photographer=actor,
        )

        if session.status != SessionStatus.SCHEDULED:
            raise ValidationError(
                'Фотосесію вже завершено або скасовано.'
            )

        session.status = SessionStatus.COMPLETED
        session.save(update_fields=['status'])

        Booking.objects.filter(
            pk=session.booking_id,
        ).update(status=BookingStatus.COMPLETED)

    @staticmethod
    @transaction.atomic
    def upload(
        actor: User,
        session_id: int,
        file,
    ) -> RawMaterial | Photo:
        """
        Завантажує вихідний матеріал або опрацьовану фотографію.

        Тип створеного об'єкта залежить від ролі користувача.
        Завантаження дозволено лише призначеному персоналу
        після завершення фотосесії.
        """
        require(actor, Role.PHOTOGRAPHER, Role.RETOUCHER)

        GalleryManager.validate_file(file)

        # Блокування фотосесії синхронізує завантаження
        # фотографій та публікацію галереї.
        session = Photosession.objects.select_for_update().get(
            pk=session_id,
        )

        if session.status != SessionStatus.COMPLETED:
            raise ValidationError(
                'Спочатку завершіть фотосесію.'
            )

        if (
            actor.role == Role.PHOTOGRAPHER
            and session.photographer_id == actor.pk
        ):
            return RawMaterial.objects.create(
                session=session,
                path=file,
                size_bytes=file.size,
            )

        if (
            actor.role == Role.RETOUCHER
            and session.retoucher_id == actor.pk
        ):
            if not session.raw_materials.exists():
                raise ValidationError(
                    'Немає вихідних матеріалів.'
                )

            gallery, _ = Gallery.objects.get_or_create(
                session=session,
                defaults={
                    'title': f'Фотосесія №{session.pk}',
                },
            )

            if gallery.is_published:
                raise ValidationError(
                    'Галерею вже опубліковано.'
                )

            return Photo.objects.create(
                gallery=gallery,
                file_path=file,
            )

        raise PermissionDenied

    @staticmethod
    @transaction.atomic
    def publish(
        actor: User,
        session_id: int,
    ) -> None:
        """Публікує непорожню галерею призначеної фотосесії."""
        require(actor, Role.RETOUCHER)

        session = Photosession.objects.select_for_update().get(
            pk=session_id,
            retoucher=actor,
        )

        gallery = Gallery.objects.get(session=session)

        if not gallery.photos.exists():
            raise ValidationError('Додайте фотографії.')

        gallery.is_published = True
        gallery.save(update_fields=['is_published'])
