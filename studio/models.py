
"""
Моделі даних інформаційної системи управління фотостудією.

Модуль визначає сутності предметної області, їхні атрибути,
зв'язки, статуси та обмеження цілісності даних.
"""

from decimal import Decimal
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


# Переліки допустимих значень


class Role(models.TextChoices):
    """Ролі користувачів інформаційної системи."""

    CLIENT = 'CLIENT', 'Клієнт'
    ADMIN = 'ADMIN', 'Адміністратор'
    MANAGER = 'MANAGER', 'Керівник'
    PHOTOGRAPHER = 'PHOTOGRAPHER', 'Фотограф'
    RETOUCHER = 'RETOUCHER', 'Ретушер'


class BookingStatus(models.TextChoices):
    """Можливі стани бронювання фотосесії."""

    CREATED = 'CREATED', 'Очікує оплати'
    CONFIRMED = 'CONFIRMED', 'Підтверджено'
    CANCELLED = 'CANCELLED', 'Скасовано'
    COMPLETED = 'COMPLETED', 'Завершено'


class PaymentStatus(models.TextChoices):
    """Можливі стани платежу."""

    PENDING = 'PENDING', 'Очікується'
    CONFIRMED = 'CONFIRMED', 'Підтверджено'
    DECLINED = 'DECLINED', 'Відхилено'


class SessionStatus(models.TextChoices):
    """Можливі стани фотосесії."""

    SCHEDULED = 'SCHEDULED', 'Заплановано'
    COMPLETED = 'COMPLETED', 'Завершено'
    CANCELLED = 'CANCELLED', 'Скасовано'


class PaymentMethod(models.TextChoices):
    """Підтримувані способи оплати послуг."""

    ONLINE = 'ONLINE', 'Онлайн'
    CASH = 'CASH', 'Готівка'
    CARD = 'CARD', 'Картка (термінал)'


# Користувачі системи


class User(AbstractUser):
    """Користувач системи з визначеною роллю та статусом лояльності."""

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.CLIENT,
    )
    loyalty_points = models.PositiveIntegerField(default=0)
    loyalty_status = models.CharField(
        max_length=20,
        default='standard',
    )
    shift = models.CharField(max_length=100, blank=True)
    specialization = models.CharField(max_length=100, blank=True)


# Ресурси, послуги та розклад фотостудії


class Hall(models.Model):
    """Знімальний зал із визначеною площею та погодинною вартістю."""

    name = models.CharField(max_length=100, unique=True)
    area = models.PositiveIntegerField()
    price_per_hour = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    def __str__(self) -> str:
        """Повертає назву знімального залу."""
        return self.name


class Service(models.Model):
    """Послуга фотостудії з визначеною тривалістю та вартістю."""

    name = models.CharField(max_length=100, unique=True)
    duration_minutes = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
    )
    base_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    description = models.TextField(blank=True)
    active = models.BooleanField(default=True)

    def __str__(self) -> str:
        """Повертає назву послуги."""
        return self.name


class ScheduleSlot(models.Model):
    """
    Часовий інтервал використання конкретного знімального залу.

    Представляє загальний інтервал доступності залу або окремий
    часовий слот, сформований під час бронювання послуги.
    """

    hall = models.ForeignKey(
        Hall,
        on_delete=models.PROTECT,
    )
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()

    # Для зарезервованого слота визначає, чи зайнятий він.
    # Після скасування бронювання слот позначається як вільний.
    is_free = models.BooleanField(default=True)

    # True — загальний інтервал доступності залу.
    # False — окремий слот, сформований під час бронювання.
    is_availability = models.BooleanField(default=True)

    class Meta:
        ordering = ['start_time']
        constraints = [
            # Інтервали доступності одного залу не можуть
            # мати однаковий час початку.
            models.UniqueConstraint(
                fields=['hall', 'start_time'],
                condition=models.Q(is_availability=True),
                name='unique_hall_availability_start',
            ),
            # Час завершення має бути пізнішим за час початку.
            models.CheckConstraint(
                condition=models.Q(
                    end_time__gt=models.F('start_time'),
                ),
                name='valid_slot_interval',
            ),
        ]

    def __str__(self) -> str:
        """Повертає назву залу та локальний час початку слота."""
        local_start = timezone.localtime(self.start_time)
        return f'{self.hall} · {local_start:%d.%m %H:%M}'


# Знижки та програма лояльності


class Discount(models.Model):
    """Абстрактна модель відсоткової знижки на послуги."""

    percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[
            MinValueValidator(0),
            MaxValueValidator(100),
        ],
    )

    class Meta:
        abstract = True

    def apply(self, amount: Decimal) -> Decimal:
        """Розраховує суму зі знижкою до двох десяткових знаків."""
        discounted_amount = amount * (
            1 - self.percent / Decimal(100)
        )

        return discounted_amount.quantize(Decimal('.01'))


class PromoCode(Discount):
    """Промокод із визначеним терміном дії."""

    code = models.CharField(max_length=30, unique=True)
    valid_until = models.DateTimeField()

    def is_valid(self) -> bool:
        """Перевіряє, чи не закінчився термін дії промокоду."""
        return self.valid_until >= timezone.now()


class LoyaltyDiscount(Discount):
    """Знижка, що відповідає певному статусу лояльності клієнта."""

    min_status = models.CharField(max_length=20, unique=True)

    def is_applicable(self, client: User) -> bool:
        """Перевіряє відповідність статусу клієнта умовам знижки."""
        return client.loyalty_status == self.min_status


# Бронювання фотосесій


class Booking(models.Model):
    """
    Бронювання клієнтом часового слота для отримання послуги.

    Зберігає інформацію про клієнта, зарезервований час,
    поточний статус, загальну вартість і застосовану знижку.
    """

    client = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='bookings',
    )
    slot = models.ForeignKey(
        ScheduleSlot,
        on_delete=models.PROTECT,
    )
    booking_date = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=20,
        choices=BookingStatus.choices,
        default=BookingStatus.CREATED,
    )
    total_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )
    discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
    )
    promo = models.ForeignKey(
        PromoCode,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )

    class Meta:
        constraints = [
            # Заборона повторного бронювання того самого слота.
            # Скасовані бронювання не обмежують його використання.
            models.UniqueConstraint(
                fields=['slot'],
                condition=models.Q(
                    status__in=[
                        'CREATED',
                        'CONFIRMED',
                        'COMPLETED',
                    ],
                ),
                name='one_active_booking_per_slot',
            ),
        ]


class BookingItem(models.Model):
    """
    Позиція бронювання з вибраною послугою та зафіксованою ціною.

    У поточній версії системи створення бронювання з однією
    послугою забезпечується на рівні бізнес-логіки.
    """

    booking = models.ForeignKey(
        Booking,
        on_delete=models.CASCADE,
        related_name='items',
    )
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
    )
    quantity = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
    )
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
    )

    def calc_subtotal(self) -> Decimal:
        """Розраховує вартість позиції з урахуванням кількості."""
        return self.quantity * self.price


# Платежі та електронні чеки


class Payment(models.Model):
    """Платіж за бронювання з визначеним способом оплати та статусом."""

    booking = models.ForeignKey(
        Booking,
        on_delete=models.PROTECT,
        related_name='payments',
    )
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )
    paid_at = models.DateTimeField(null=True)
    method = models.CharField(
        max_length=10,
        choices=PaymentMethod.choices,
    )
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
    )
    transaction_id = models.CharField(
        max_length=100,
        unique=True,
    )

    class Meta:
        constraints = [
            # Для одного бронювання допускається лише один
            # підтверджений платіж.
            models.UniqueConstraint(
                fields=['booking'],
                condition=models.Q(status='CONFIRMED'),
                name='one_confirmed_payment',
            ),
        ]


class Receipt(models.Model):
    """Електронний чек, що підтверджує зареєстровану оплату."""

    payment = models.OneToOneField(
        Payment,
        on_delete=models.PROTECT,
        related_name='receipt',
    )
    number = models.CharField(max_length=50, unique=True)
    issued_at = models.DateTimeField(auto_now_add=True)
    total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )


# Фотосесії та фотоматеріали


class Photosession(models.Model):
    """Фотосесія з визначеною датою, персоналом та поточним статусом."""

    booking = models.OneToOneField(
        Booking,
        on_delete=models.PROTECT,
        related_name='photosession',
    )
    photographer = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='shoots',
        null=True,
    )
    retoucher = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='retouches',
        null=True,
    )
    session_date = models.DateTimeField()
    theme = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=20,
        choices=SessionStatus.choices,
        default=SessionStatus.SCHEDULED,
    )


class RawMaterial(models.Model):
    """Вихідний фотоматеріал, завантажений після фотосесії."""

    session = models.ForeignKey(
        Photosession,
        on_delete=models.CASCADE,
        related_name='raw_materials',
    )
    path = models.FileField(upload_to='raw/%Y/%m/')
    size_bytes = models.PositiveBigIntegerField()
    uploaded_at = models.DateTimeField(auto_now_add=True)


class Gallery(models.Model):
    """Галерея опрацьованих фотографій конкретної фотосесії."""

    session = models.OneToOneField(
        Photosession,
        on_delete=models.CASCADE,
        related_name='gallery',
    )
    title = models.CharField(max_length=100)
    is_published = models.BooleanField(default=False)


class Photo(models.Model):
    """Фотографія, що належить до галереї фотосесії."""

    gallery = models.ForeignKey(
        Gallery,
        on_delete=models.CASCADE,
        related_name='photos',
    )
    file_path = models.ImageField(upload_to='gallery/%Y/%m/')
    is_retouched = models.BooleanField(default=True)
