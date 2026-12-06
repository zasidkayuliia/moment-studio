"""
Конфігурація інформаційної системи управління фотостудією.

Містить налаштування застосунку, бази даних, автентифікації,
локалізації, файлового сховища та REST API.
"""

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


# Налаштування безпеки.
# Значення за замовчуванням призначені для локального запуску.
SECRET_KEY = os.getenv('SECRET_KEY', 'local-demo-only-change-me')
DEBUG = os.getenv('DEBUG', '1') == '1'

ALLOWED_HOSTS = os.getenv(
    'ALLOWED_HOSTS',
    'localhost,127.0.0.1,testserver',
).split(',')


# Зареєстровані застосунки
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'studio',
]


# Проміжне програмне забезпечення
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]


# Маршрутизація та точка входу застосунку
ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'


# Налаштування HTML-шаблонів
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]


# Налаштування бази даних
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME', 'photostudio'),
        'USER': os.getenv('DB_USER', 'studio'),
        'PASSWORD': os.getenv('DB_PASSWORD', 'studio_local'),
        'HOST': os.getenv('DB_HOST', '127.0.0.1'),
        'PORT': os.getenv('DB_PORT', '5432'),
    },
}

# SQLite використовується для альтернативного локального запуску
# без налаштування сервера PostgreSQL.
if os.getenv('USE_SQLITE') == '1':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        },
    }


# Автентифікація користувачів
AUTH_USER_MODEL = 'studio.User'

AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
]

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'MinimumLengthValidator'
        ),
    },
]

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/login/'


# Локалізація
LANGUAGE_CODE = 'uk'
TIME_ZONE = 'Europe/Kyiv'
USE_TZ = True


# Статичні ресурси та файлове сховище
STATIC_URL = '/static/'

# Доступ до фотографій здійснюється через представлення
# застосунку з перевіркою прав користувача.
MEDIA_ROOT = BASE_DIR / 'private_media'


DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# Налаштування REST API
REST_FRAMEWORK = {
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
}