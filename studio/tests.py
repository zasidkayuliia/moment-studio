
"""Автоматизовані тести інформаційної системи управління фотостудією."""

from datetime import timedelta
from decimal import Decimal
from http import HTTPStatus

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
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

        cls.slot = ScheduleSlot.objects.create(
            hall=cls.hall,
            start_time=start_time,
            end_time=start_time + timedelta(hours=2),
        )

        cls.next_slot = ScheduleSlot.objects.create(
            hall=cls.hall,
            start_time=start_time + timedelta(hours=2),
            end_time=start_time + timedelta(hours=4),
        )

    def book(self):
        """Створює стандартне тестове бронювання."""
        return BookingController.create_booking(
            self.customer,
            self.customer.pk,
            self.slot.pk,
            [self.service.pk],
        )

    def test_double_booking(self) -> None:
        """Перевіряє заборону повторного бронювання зайнятого слота."""
        self.book()

        with self.assertRaises(ValidationError):
            self.book()

    def test_discount(self) -> None:
        """Перевіряє правильність розрахунку вартості за промокодом."""
        promo = PromoCode.objects.create(
            code='TEST',
            percent=Decimal('10.00'),
            valid_until=timezone.now() + timedelta(days=1),
        )

        booking = BookingController.create_booking(
            self.customer,
            self.customer.pk,
            self.slot.pk,
            [self.service.pk],
            'TEST',
        )

        self.assertEqual(
            booking.total_cost,
            Decimal('1350.00'),
        )
        self.assertEqual(
            booking.discount_percent,
            Decimal('10.00'),
        )
        self.assertEqual(booking.promo_id, promo.pk)

    def test_loyalty_discount(self) -> None:
        """Перевіряє застосування знижки лояльності без промокоду."""
        LoyaltyDiscount.objects.create(
            min_status=self.customer.loyalty_status,
            percent=Decimal('5.00'),
        )

        booking = self.book()

        self.assertEqual(
            booking.total_cost,
            Decimal('1425.00'),
        )
        self.assertEqual(
            booking.discount_percent,
            Decimal('5.00'),
        )
        self.assertIsNone(booking.promo_id)

    def test_invalid_promo(self) -> None:
        """Перевіряє відхилення недійсного промокоду."""
        PromoCode.objects.create(
            code='EXPIRED',
            percent=Decimal('10.00'),
            valid_until=timezone.now() - timedelta(days=1),
        )

        with self.assertRaises(ValidationError):
            BookingController.create_booking(
                self.customer,
                self.customer.pk,
                self.slot.pk,
                [self.service.pk],
                'EXPIRED',
            )

        self.slot.refresh_from_db()

        self.assertTrue(self.slot.is_free)
        self.assertFalse(self.customer.bookings.exists())

    def test_payment_idempotence(self) -> None:
        """Перевіряє відсутність дублювання платежів і пов'язаних записів."""
        booking = self.book()

        first_payment = PaymentManager.pay(
            self.customer,
            booking.pk,
        )

        repeated_payment = PaymentManager.pay(
            self.customer,
            booking.pk,
        )

        booking.refresh_from_db()

        self.assertEqual(
            first_payment.pk,
            repeated_payment.pk,
        )
        self.assertEqual(
            first_payment.status,
            PaymentStatus.CONFIRMED,
        )
        self.assertEqual(
            booking.status,
            BookingStatus.CONFIRMED,
        )
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Receipt.objects.count(), 1)
        self.assertEqual(Photosession.objects.count(), 1)

    def test_decline(self) -> None:
        """Перевіряє скасування бронювання після відхилення платежу."""
        booking = self.book()

        payment = PaymentManager.pay(
            self.customer,
            booking.pk,
            approved=False,
        )

        booking.refresh_from_db()
        self.slot.refresh_from_db()

        self.assertEqual(
            payment.status,
            PaymentStatus.DECLINED,
        )
        self.assertEqual(
            booking.status,
            BookingStatus.CANCELLED,
        )
        self.assertTrue(self.slot.is_free)
        self.assertFalse(Receipt.objects.exists())
        self.assertFalse(Photosession.objects.exists())

    def test_reschedule(self) -> None:
        """Перевіряє перенесення бронювання та оновлення станів слотів."""
        booking = self.book()

        BookingController.reschedule_booking(
            self.customer,
            booking.pk,
            self.next_slot.pk,
        )

        self.slot.refresh_from_db()
        self.next_slot.refresh_from_db()
        booking.refresh_from_db()

        self.assertTrue(self.slot.is_free)
        self.assertFalse(self.next_slot.is_free)
        self.assertEqual(
            booking.slot_id,
            self.next_slot.pk,
        )

    def test_cancel(self) -> None:
        """Перевіряє скасування неоплаченого бронювання."""
        booking = self.book()

        BookingController.cancel_booking(
            self.customer,
            booking.pk,
        )

        booking.refresh_from_db()
        self.slot.refresh_from_db()

        self.assertEqual(
            booking.status,
            BookingStatus.CANCELLED,
        )
        self.assertTrue(self.slot.is_free)

    def test_paid_booking_cancel_denied(self) -> None:
        """Перевіряє заборону скасування оплаченого бронювання."""
        booking = self.book()

        PaymentManager.pay(
            self.customer,
            booking.pk,
        )

        with self.assertRaises(ValidationError):
            BookingController.cancel_booking(
                self.customer,
                booking.pk,
            )

        booking.refresh_from_db()
        self.slot.refresh_from_db()

        self.assertEqual(
            booking.status,
            BookingStatus.CONFIRMED,
        )
        self.assertFalse(self.slot.is_free)

    def test_other_client_denied(self) -> None:
        """Перевіряє заборону скасування чужого бронювання."""
        booking = self.book()

        with self.assertRaises(PermissionDenied):
            BookingController.cancel_booking(
                self.other_customer,
                booking.pk,
            )

        booking.refresh_from_db()

        self.assertEqual(
            booking.status,
            BookingStatus.CREATED,
        )

    def test_offline(self) -> None:
        """Перевіряє реєстрацію офлайн-оплати адміністратором."""
        booking = self.book()

        payment = PaymentManager.pay(
            self.admin,
            booking.pk,
            PaymentMethod.CASH,
        )

        booking.refresh_from_db()

        self.assertEqual(
            payment.status,
            PaymentStatus.CONFIRMED,
        )
        self.assertEqual(
            payment.method,
            PaymentMethod.CASH,
        )
        self.assertEqual(
            booking.status,
            BookingStatus.CONFIRMED,
        )
        self.assertTrue(
            Receipt.objects.filter(payment=payment).exists()
        )

    def test_complete(self) -> None:
        """Перевіряє завершення фотосесії призначеним фотографом."""
        booking = self.book()

        PaymentManager.pay(
            self.customer,
            booking.pk,
        )

        session = Photosession.objects.get(booking=booking)
        session.photographer = self.photographer
        session.save(update_fields=['photographer'])

        GalleryManager.complete(
            self.photographer,
            session.pk,
        )

        session.refresh_from_db()
        booking.refresh_from_db()

        self.assertEqual(
            session.status,
            SessionStatus.COMPLETED,
        )
        self.assertEqual(
            booking.status,
            BookingStatus.COMPLETED,
        )

    def test_registration(self) -> None:
        """Перевіряє реєстрацію користувача з роллю клієнта."""
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Test',
                'last_name': 'Customer',
                'email': 'customer@example.com',
                'username': 'new_customer',
                'password1': 'Example123!',
                'password2': 'Example123!',
            },
        )

        self.assertRedirects(response, reverse('login'))

        customer = User.objects.get(username='new_customer')

        self.assertEqual(customer.role, Role.CLIENT)
        self.assertEqual(customer.email, 'customer@example.com')
        self.assertTrue(customer.check_password('Example123!'))

    def test_login_after_failed_attempts(self) -> None:
        """Перевіряє можливість входу після невдалих спроб."""
        login_url = reverse('login')

        for _ in range(3):
            response = self.client.post(
                login_url,
                {
                    'username': self.customer.username,
                    'password': 'IncorrectPassword',
                },
            )

            self.assertEqual(
                response.status_code,
                HTTPStatus.OK,
            )
            self.assertNotIn(
                '_auth_user_id',
                self.client.session,
            )

        response = self.client.post(
            login_url,
            {
                'username': self.customer.username,
                'password': 'Example123!',
            },
        )

        self.assertRedirects(response, reverse('home'))
        self.assertEqual(
            self.client.session.get('_auth_user_id'),
            str(self.customer.pk),
        )

    def test_dashboard(self) -> None:
        """Перевіряє доступ клієнта до сторінок відповідно до його ролі."""
        self.client.force_login(self.customer)

        response = self.client.get(reverse('home'))
        self.assertEqual(
            response.status_code,
            HTTPStatus.OK,
        )

        response = self.client.get(reverse('report'))
        self.assertEqual(
            response.status_code,
            HTTPStatus.FORBIDDEN,
        )

    def test_api(self) -> None:
        """Перевіряє отримання каталогу через REST API."""
        self.client.force_login(self.customer)

        response = self.client.get(reverse('api_catalog'))

        self.assertEqual(
            response.status_code,
            HTTPStatus.OK,
        )

        data = response.json()

        self.assertIn('services', data)
        self.assertIn('slots', data)
        self.assertEqual(len(data['services']), 1)
        self.assertEqual(len(data['slots']), 2)



    