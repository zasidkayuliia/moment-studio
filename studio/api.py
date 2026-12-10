
"""REST API інформаційної системи управління фотостудією."""

from django.core.exceptions import (
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)
from django.db import IntegrityError
from django.utils import timezone

from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from .models import Booking, Role, ScheduleSlot, Service
from .services import STAFF, BookingController


class BookingSerializer(serializers.ModelSerializer):
    """Серіалізує дані бронювання для відповіді REST API."""

    class Meta:
        model = Booking
        fields = [
            'id',
            'client',
            'slot',
            'status',
            'total_cost',
            'discount_percent',
        ]


class BookingInput(serializers.Serializer):
    """Валідує вхідні дані для створення бронювання."""

    client = serializers.IntegerField(required=False)
    slot = serializers.IntegerField()

    services = serializers.ListField(
        child=serializers.IntegerField(),
        allow_empty=False,
        max_length=1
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

    if user.role not in (*STAFF, Role.CLIENT):
        return Response(
            {'detail': 'Доступ заборонено'},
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
    try:
        booking = BookingController.create_booking(
            user,
            data.get('client', user.pk),
            data['slot'],
            data['services'],
            data.get('code', ''),
        )

    except PermissionDenied:
        return Response(
            {'detail': 'Доступ заборонено'},
            status=status.HTTP_403_FORBIDDEN,
        )

    except ValidationError as error:
        return Response(
            {'detail': ' '.join(error.messages)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    except (ObjectDoesNotExist, IntegrityError):
        return Response(
            {'detail': 'Некоректні дані або конфлікт'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    return Response(
        BookingSerializer(booking).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET'])
def catalog(request: Request) -> Response:
    """Повертає активні послуги та доступні майбутні часові слоти."""
    services = Service.objects.filter(active=True).values(
        'id',
        'name',
        'base_price',
        'duration_minutes',
    )

    slots = ScheduleSlot.objects.filter(
        is_free=True,
        start_time__gt=timezone.now(),
    ).values(
        'id',
        'hall__name',
        'start_time',
        'end_time',
    )

    return Response(
        {
            'services': list(services),
            'slots': list(slots),
        },
        status=status.HTTP_200_OK,
    )
