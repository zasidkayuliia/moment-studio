
"""
Бізнес-логіка інформаційної системи управління фотостудією.

Модуль забезпечує управління бронюваннями, обробку платежів,
завершення фотосесій та формування галерей незалежно
від вебінтерфейсу.
"""

from abc import ABC, abstractmethod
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


STAFF = (Role.ADMIN, Role.MANAGER)

MAX_IMAGE_SIZE = 20 * 1024 * 1024
ALLOWED_IMAGE_FORMATS = ('JPEG', 'PNG', 'WEBP')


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
    ) -> Booking:
        """
        Створює бронювання та резервує часовий слот.

        Перевіряє права доступу, доступність слота, тривалість
        послуг і можливість застосування знижки.

        Повертає створене бронювання або породжує виняток
        у разі порушення встановлених обмежень.
        """
        require(actor, Role.CLIENT, *STAFF)

        if actor.role == Role.CLIENT and actor.pk != client_id:
            raise PermissionDenied

        client = User.objects.get(
            pk=client_id,
            role=Role.CLIENT,
        )

        # Блокування запису запобігає одночасному резервуванню
        # одного слота декількома користувачами в PostgreSQL.
        slot = ScheduleSlot.objects.select_for_update().get(
            pk=slot_id,
        )

        if not slot.is_free or slot.start_time <= timezone.now():
            raise ValidationError('Час недоступний.')

        unique_service_ids = set(service_ids)

        services = list(
            Service.objects.filter(
                pk__in=unique_service_ids,
                active=True,
            )
        )

        if (
            not unique_service_ids
            or len(unique_service_ids) != len(services)
        ):
            raise ValidationError('Оберіть доступні послуги.')

        total_duration = sum(
            service.duration_minutes for service in services
        ) * 60

        slot_duration = (
            slot.end_time - slot.start_time
        ).total_seconds()

        if total_duration > slot_duration:
            raise ValidationError(
                'Послуги не вміщуються у слот.'
            )

        total_cost = sum(
            (service.base_price for service in services),
            Decimal('0'),
        )

        promo = None
        discount_percent = Decimal('0')

        # Промокод має пріоритет над знижкою лояльності.
        # Одночасне застосування двох знижок не допускається.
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

            discount_percent = promo.percent

        else:
            loyalty_discount = LoyaltyDiscount.objects.filter(
                min_status=client.loyalty_status,
            ).first()

            if loyalty_discount:
                discount_percent = loyalty_discount.percent

        final_cost = money(
            total_cost * (
                Decimal('1') - discount_percent / Decimal('100')
            )
        )

        booking = Booking.objects.create(
            client=client,
            slot=slot,
            total_cost=final_cost,
            discount_percent=discount_percent,
            promo=promo,
        )

        # Пакетне створення позицій зменшує кількість
        # окремих операцій запису до бази даних.
        BookingItem.objects.bulk_create([
            BookingItem(
                booking=booking,
                service=service,
                price=service.base_price,
            )
            for service in services
        ])

        slot.is_free = False
        slot.save(update_fields=['is_free'])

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
    ) -> Booking:
        """
        Переносить бронювання на інший доступний слот того самого залу.

        Зберігає вибрані послуги та вартість бронювання,
        звільняє попередній слот і оновлює дату фотосесії.
        """
        booking = Booking.objects.select_for_update().get(
            pk=booking_id,
        )

        booking_access(actor, booking)

        if booking.status not in (
            BookingStatus.CREATED,
            BookingStatus.CONFIRMED,
        ):
            raise ValidationError(
                'Бронювання не можна перенести.'
            )

        # Однаковий порядок блокування слотів зменшує ризик
        # взаємного блокування конкурентних транзакцій.
        slots = {
            slot.pk: slot
            for slot in ScheduleSlot.objects.select_for_update()
            .filter(pk__in=[booking.slot_id, slot_id])
            .order_by('pk')
        }

        old_slot = slots[booking.slot_id]

        if old_slot.start_time <= timezone.now():
            raise ValidationError(
                'Бронювання не можна перенести.'
            )

        if booking.slot_id == slot_id:
            return booking

        new_slot = slots.get(slot_id)

        if (
            not new_slot
            or not new_slot.is_free
            or new_slot.start_time <= timezone.now()
            or new_slot.hall_id != old_slot.hall_id
        ):
            raise ValidationError(
                'Оберіть вільний час у тому самому залі.'
            )

        total_duration = sum(
            item.service.duration_minutes * item.quantity
            for item in booking.items.select_related('service')
        ) * 60

        slot_duration = (
            new_slot.end_time - new_slot.start_time
        ).total_seconds()

        if total_duration > slot_duration:
            raise ValidationError('Недостатня тривалість.')

        booking.slot = new_slot
        booking.save(update_fields=['slot'])

        ScheduleSlot.objects.filter(
            pk=old_slot.pk,
        ).update(is_free=True)

        ScheduleSlot.objects.filter(
            pk=new_slot.pk,
        ).update(is_free=False)

        Photosession.objects.filter(
            booking=booking,
        ).update(session_date=new_slot.start_time)

        return booking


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
