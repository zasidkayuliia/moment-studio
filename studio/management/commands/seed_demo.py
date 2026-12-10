
"""Команда наповнення бази даних демонстраційними записами."""

from datetime import timedelta
from decimal import Decimal
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from studio.models import (
    Hall,
    LoyaltyDiscount,
    PromoCode,
    Role,
    ScheduleSlot,
    Service,
    User,
)


DEMO_PASSWORD = 'StudioDemo2026!'

DEMO_USERS = (
    ('client', Role.CLIENT),
    ('client2', Role.CLIENT),
    ('admin', Role.ADMIN),
    ('manager', Role.MANAGER),
    ('photographer', Role.PHOTOGRAPHER),
    ('retoucher', Role.RETOUCHER),
)

DEMO_HALLS = (
    ('Зал 1', 55, Decimal('600.00')),
    ('Зал 2', 75, Decimal('800.00')),
)

DEMO_SERVICES = (
    (
        'Портретна фотосесія',
        60,
        Decimal('1500.00'),
        'Індивідуальна фотозйомка з акцентом на зовнішності, '
        'характері та емоціях клієнта.',
    ),
    (
        'Сімейна фотосесія',
        90,
        Decimal('2200.00'),
        'Фотозйомка членів родини для створення спільних '
        'портретів і збереження сімейних спогадів.',
    ),
    (
        'Дитяча фотосесія',
        60,
        Decimal('1600.00'),
        'Фотозйомка дітей в ігровій атмосфері з урахуванням '
        'їхнього віку та індивідуальних особливостей.',
    ),
    (
        'Фотосесія для пари',
        90,
        Decimal('2000.00'),
        'Спільна фотозйомка пари з акцентом на щирих '
        'емоціях, взаємодії та романтичній атмосфері.',
    ),
    (
        'Іміджева фотосесія',
        60,
        Decimal('1800.00'),
        'Створення професійних фотографій для резюме, '
        'особистого бренду та соціальних мереж.',
    ),
    (
        'Предметна фотозйомка',
        60,
        Decimal('1400.00'),
        'Фотозйомка товарів і предметів для каталогів, '
        'інтернет-магазинів та презентацій.',
    ),
    (
        'Рекламна фотозйомка',
        120,
        Decimal('3000.00'),
        'Створення комерційних фотографій для рекламних '
        'кампаній, просування товарів і послуг.',
    ),
    (
        'Фотосесія для вагітних',
        90,
        Decimal('2300.00'),
        'Індивідуальна або сімейна фотозйомка для '
        'збереження спогадів про період очікування дитини.',
    ),
    (
        'Експрес-фотосесія',
        30,
        Decimal('900.00'),
        'Коротка фотозйомка для отримання невеликої '
        'серії професійних фотографій.',
    ),
)

# Параметри демонстраційного розкладу.
SCHEDULE_DAYS = 7
WORK_START_HOUR = 10
WORK_END_HOUR = 18


class Command(BaseCommand):
    """Створює початкові дані для демонстрації роботи системи."""

    help = 'Створює демонстраційні облікові записи, каталог і розклад.'

    def handle(self, *args, **kwargs) -> None:
        """Виконує наповнення бази даних демонстраційними записами."""
        with transaction.atomic():
            self._create_users()
            self._create_halls_and_schedule()
            self._create_services()
            self._create_discounts()

        self.stdout.write(
            self.style.SUCCESS('Демонстраційні дані створено.')
        )

    def _create_users(self) -> None:
        """Створює демонстраційних користувачів та їхні групи."""
        for username, role in DEMO_USERS:
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    'role': role,
                    'first_name': username,
                },
            )

            # Повторний запуск не змінює паролі наявних користувачів.
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save(update_fields=['password'])

            group, _ = Group.objects.get_or_create(name=role)
            user.groups.add(group)

    def _create_halls_and_schedule(self) -> None:
        """
        Створює знімальні зали та інтервали їхньої доступності.

        Для кожного залу формується один загальний інтервал
        доступності на день протягом семи наступних днів.

        Конкретні часові слоти формуються відповідно
        до тривалості вибраної послуги.
        """
        current_time = timezone.localtime()

        for name, area, price in DEMO_HALLS:
            hall, _ = Hall.objects.get_or_create(
                name=name,
                defaults={
                    'area': area,
                    'price_per_hour': price,
                },
            )

            # Блокування запису залу для синхронізації
            # паралельних операцій із його розкладом.
            Hall.objects.select_for_update().get(pk=hall.pk)

            for day in range(1, SCHEDULE_DAYS + 1):
                schedule_date = current_time + timedelta(days=day)

                start_time = schedule_date.replace(
                    hour=WORK_START_HOUR,
                    minute=0,
                    second=0,
                    microsecond=0,
                )

                end_time = schedule_date.replace(
                    hour=WORK_END_HOUR,
                    minute=0,
                    second=0,
                    microsecond=0,
                )

                # Перевіряються лише загальні інтервали доступності,
                # оскільки зарезервовані слоти можуть бути їх частинами.
                overlapping_intervals = ScheduleSlot.objects.filter(
                    hall=hall,
                    is_availability=True,
                    start_time__lt=end_time,
                    end_time__gt=start_time,
                )

                # Повторний запуск не створює інтервали,
                # які перетинаються з наявними.
                if not overlapping_intervals.exists():
                    ScheduleSlot.objects.create(
                        hall=hall,
                        start_time=start_time,
                        end_time=end_time,
                        is_free=True,
                        is_availability=True,
                    )

    def _create_services(self) -> None:
        """Створює демонстраційні послуги та оновлює їхні описи."""
        for name, duration, price, description in DEMO_SERVICES:
            service, created = Service.objects.get_or_create(
                name=name,
                defaults={
                    'duration_minutes': duration,
                    'base_price': price,
                    'description': description,
                },
            )

            # Заповнює відсутні описи наявних послуг.
            if not created and not service.description:
                service.description = description
                service.save(update_fields=['description'])

    def _create_discounts(self) -> None:
        """Створює демонстраційний промокод і знижку лояльності."""
        PromoCode.objects.get_or_create(
            code='FRAME10',
            defaults={
                'percent': Decimal('10.00'),
                'valid_until': timezone.now() + timedelta(days=365),
            },
        )

        LoyaltyDiscount.objects.get_or_create(
            min_status='gold',
            defaults={
                'percent': Decimal('15.00'),
            },
        )
