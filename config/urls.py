"""Маршрутизація HTTP-запитів інформаційної системи фотостудії."""

from django.urls import path

from studio import api, views


urlpatterns = [
    # Головна сторінка та довідкова інформація
    path("", views.home, name="home"),
    path("help/", views.help_page, name="help"),

    # Реєстрація та автентифікація користувачів
    path("register/", views.register, name="register"),
    path("login/", views.sign_in, name="login"),
    path("logout/", views.sign_out, name="logout"),

    # Виконання операцій та доступ до файлів
    path("action/<str:kind>/", views.action, name="action"),
    path("receipt/<int:pk>/", views.receipt, name="receipt"),
    path("file/<str:kind>/<int:pk>/", views.media, name="media"),

    # Управління ресурсами та формування звітів
    path("manage/<str:kind>/", views.manage, name="manage"),
    path("manage/<str:kind>/<int:pk>/", views.manage, name="edit"),
    path("report/", views.report, name="report"),

    # REST API
    path("api/bookings/", api.bookings, name="api_bookings"),
    path("api/catalog/", api.catalog, name="api_catalog"),
    path("api/slots/", views.available_slots, name="available_slots"),
]