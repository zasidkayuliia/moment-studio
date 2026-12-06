
"""Форми введення та валідації даних користувачів фотостудії."""

from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import Role, User


class RegistrationForm(UserCreationForm):
    """Форма реєстрації нового клієнта інформаційної системи."""

    first_name = forms.CharField(
        label='Ім’я',
        max_length=150,
    )

    last_name = forms.CharField(
        label='Прізвище',
        max_length=150,
    )

    email = forms.EmailField(
        label='Електронна пошта',
    )

    class Meta:
        model = User
        fields = (
            'first_name',
            'last_name',
            'email',
            'username',
            'password1',
            'password2',
        )
        labels = {
            'username': 'Логін',
        }

    def clean_email(self) -> str:
        """Нормалізує електронну адресу та перевіряє її унікальність."""
        email = self.cleaned_data['email'].lower()

        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                'Користувач із такою поштою вже існує.'
            )

        return email

    def save(self, commit: bool = True) -> User:
        """Створює користувача з роллю клієнта."""
        user = super().save(commit=False)

        # Самостійна реєстрація з привілейованою роллю заборонена.
        user.role = Role.CLIENT

        if commit:
            user.save()

        return user


class ReportPeriodForm(forms.Form):
    """Форма вибору періоду формування звіту."""

    start = forms.DateField(
        label='Від',
        widget=forms.DateInput(attrs={'type': 'date'}),
    )

    end = forms.DateField(
        label='До',
        widget=forms.DateInput(attrs={'type': 'date'}),
    )

    def clean(self):
        """Перевіряє хронологічну послідовність дат."""
        cleaned_data = super().clean()

        start_date = cleaned_data.get('start')
        end_date = cleaned_data.get('end')

        if (
            start_date is not None
            and end_date is not None
            and start_date > end_date
        ):
            self.add_error(
                'end',
                'Дата завершення має бути не раніше початку.',
            )

        return cleaned_data
