"""Автоматизовані тести інформаційної системи управління фотостудією."""

from datetime import timedelta
from decimal import Decimal
from http import HTTPStatus
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .models import (
    Booking,
    BookingStatus,
    Hall,
    LoyaltyDiscount,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Photosession,
    PromoCode,
    Receipt,
    Role,
    ScheduleSlot,
    Service,
    SessionStatus,
    User,
)
from .services import (
    BookingController,
    GalleryManager,
    PaymentManager,
    get_available_slots,
)


class WorkflowTests(TestCase):
    """Перевіряє основні бізнес-процеси та права доступу системи."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Створює початкові дані для виконання тестів."""
        cls.customer = User.objects.create_user(
            username='client',
            password='Example123!',
            role=Role.CLIENT,
        )

        cls.other_customer = User.objects.create_user(
            username='other',
            role=Role.CLIENT,
        )

        cls.admin = User.objects.create_user(
            username='admin',
            role=Role.ADMIN,
        )

        cls.photographer = User.objects.create_user(
            username='photo',
            role=Role.PHOTOGRAPHER,
        )

        cls.hall = Hall.objects.create(
            name='Loft',
            area=50,
            price_per_hour=Decimal('500.00'),
        )

        cls.service = Service.objects.create(
            name='Portrait',
            duration_minutes=60,
            base_price=Decimal('1500.00'),
        )

        start_time = timezone.now() + timedelta(days=1)

        # Загальні інтервали доступності залу.
        cls.slot = ScheduleSlot.objects.create(
            hall=cls.hall,
            start_time=start_time,
            end_time=start_time + timedelta(hours=2),
            is_free=True,
            is_availability=True,
        )

        cls.next_slot = ScheduleSlot.objects.create(
            hall=cls.hall,
            start_time=start_time + timedelta(hours=2),
            end_time=start_time + timedelta(hours=4),
            is_free=True,
            is_availability=True,
        )

    def book(self, code: str = '') -> Booking:
        """Створює стандартне тестове бронювання."""