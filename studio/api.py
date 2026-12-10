
"""REST API інформаційної системи управління фотостудією."""

from django.core.exceptions import (
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)
from django.db import IntegrityError
from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response
from .models import Booking, Role, Service
from .services import BookingController, STAFF, get_available_slots


class BookingSerializer(serializers.ModelSerializer):
    """Серіалізує дані бронювання для відповіді REST API."""

    class Meta:
        model = Booking
        fields = (
            'id',
            'client',
            'slot',
            'status',
            'total_cost',
            'discount_percent',
        )


class BookingInput(serializers.Serializer):
    """Перевіряє вхідні дані для створення бронювання."""

    client = serializers.IntegerField(
        required=False,
        min_value=1,
    )

    slot = serializers.IntegerField(
        min_value=1,
    )

    start_time = serializers.CharField()

    # Одне бронювання може містити лише одну послугу.
    services = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=1,
    )

    code = serializers.CharField(
        required=False,
        allow_blank=True,
    )


@api_view(['GET', 'POST'])
def bookings(request: Request) -> Response:
    """
    Повертає доступні користувачу бронювання або створює нове.

    Персонал має доступ до всіх бронювань, а клієнт —
    лише до власних.
    """
    user = request.user

    if not user.is_authenticated:
        return Response(
            {'detail': 'Необхідно авторизуватися.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    if user.role not in (*STAFF, Role.CLIENT):
        return Response(
            {'detail': 'Доступ заборонено.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    if request.method == 'GET':
        queryset = (
            Booking.objects.all()
            if user.role in STAFF
            else Booking.objects.filter(client=user)
        )

        serializer = BookingSerializer(queryset, many=True)

        return Response(
            serializer.data,
            status=status.HTTP_200_OK,
        )

    serializer = BookingInput(data=request.data)
    serializer.is_valid(raise_exception=True)

    data = serializer.validated_data

    # Створення бронювання виконується через спільну бізнес-логіку.
    # Ідентифікатор інтервалу та час початку визначають конкретний слот.
    try:
        booking = BookingController.create_booking(
            actor=user,
            client_id=data.get('client', user.pk),
            slot_id=data['slot'],
            service_ids=data['services'],
            code=data.get('code', ''),
            start_time=data['start_time'],
        )

    except PermissionDenied:
        return Response(
            {'detail': 'Доступ заборонено.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    except ValidationError as error:
        return Response(
            {'detail': ' '.join(error.messages)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    except (ObjectDoesNotExist, IntegrityError):
        return Response(
            {'detail': 'Некоректні дані або конфлікт.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    return Response(
        BookingSerializer(booking).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET'])
def catalog(request: Request) -> Response:
    """
    Повертає каталог активних послуг і доступні часові слоти.

    Якщо передано ідентифікатор послуги, часові слоти
    формуються відповідно до її тривалості.
    """
    services = Service.objects.filter(active=True)

    service_id = request.query_params.get('service')
    slots = []

    if service_id:
        try:
            service = services.get(pk=service_id)

        except (Service.DoesNotExist, ValueError):
            return Response(
                {'detail': 'Послугу не знайдено.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Використовується спільний механізм формування слотів,
        # щоб логіка REST API та вебінтерфейсу не відрізнялася.
        slots = get_available_slots(service.duration_minutes)

    return Response(
        {
            'services': list(
                services.values(
                    'id',
                    'name',
                    'base_price',
                    'duration_minutes',
                )
            ),
            'slots': slots,
        },
        status=status.HTTP_200_OK,
    )
