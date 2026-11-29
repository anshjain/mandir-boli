# -*- coding: utf-8 -*-
import re

from captcha.fields import CaptchaField
from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from account.greetings import today_india
from account.photos import process_profile_photo
from account.utils import get_or_create_account, normalize_phone
from mandir.forms import CustomCaptchaTextInput

PAN_PATTERN = re.compile(r'^[A-Z]{5}[0-9]{4}[A-Z]$')


class PhoneOrUsernameAuthenticationForm(AuthenticationForm):
    """
    Login form for both kinds of user.

    Devotees sign in with their mobile number (typed any common way: "+91 98765 43210",
    "09876543210" ...); committee staff keep using their ordinary username.
    """
    error_messages = {
        **AuthenticationForm.error_messages,
        'invalid_login': _('Incorrect mobile number / username or password.'),
    }

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        return normalize_phone(username) or username


class RegisterForm(forms.Form):
    """Create a devotee profile: the mobile number becomes the username."""
    full_name = forms.CharField(
        max_length=60, label=_('Full name'),
        widget=forms.TextInput(attrs={'placeholder': 'Your full name', 'autocomplete': 'name'}))
    phone_number = forms.CharField(
        label=_('Mobile number'),
        widget=forms.TextInput(attrs={'placeholder': '10-digit mobile number', 'inputmode': 'numeric',
                                      'autocomplete': 'username', 'maxlength': '14'}))
    email = forms.EmailField(
        required=False, label=_('Email (optional)'),
        widget=forms.EmailInput(attrs={'placeholder': 'For payment receipts', 'autocomplete': 'email'}))
    password1 = forms.CharField(
        label=_('Password'),
        widget=forms.PasswordInput(attrs={'placeholder': 'Choose a password', 'autocomplete': 'new-password'}))
    password2 = forms.CharField(
        label=_('Confirm password'),
        widget=forms.PasswordInput(attrs={'placeholder': 'Type the password again', 'autocomplete': 'new-password'}))
    captcha = CaptchaField(widget=CustomCaptchaTextInput(attrs={'placeholder': 'Enter the characters shown',
                                                                'autocomplete': 'off'}))

    def clean_full_name(self):
        return ' '.join(self.cleaned_data['full_name'].split())

    def clean_phone_number(self):
        phone = normalize_phone(self.cleaned_data['phone_number'])
        if not phone:
            raise ValidationError(_('Enter a valid 10-digit mobile number.'))
        if User.objects.filter(username=phone).exists():
            raise ValidationError(_('This mobile number is already registered. Please log in instead.'))
        return phone

    def clean(self):
        cleaned = super().clean()
        password1, password2 = cleaned.get('password1'), cleaned.get('password2')
        if password1 and password2:
            if password1 != password2:
                self.add_error('password2', _('The two passwords do not match.'))
            else:
                candidate = User(username=cleaned.get('phone_number', ''), first_name=cleaned.get('full_name', ''),
                                 email=cleaned.get('email', ''))
                try:
                    validate_password(password1, user=candidate)
                except ValidationError as exc:
                    self.add_error('password1', exc)
        return cleaned

    @transaction.atomic
    def save(self):
        data = self.cleaned_data
        user = User.objects.create_user(
            username=data['phone_number'], password=data['password1'],
            first_name=data['full_name'], email=data.get('email', ''))
        # Link to the devotee's existing records (if any) or start a fresh account.
        get_or_create_account(data['phone_number'], description=data['full_name'])
        return user


class ProfileForm(forms.Form):
    """Editable parts of a devotee profile. The mobile number is the username and cannot change."""
    full_name = forms.CharField(
        max_length=60, label=_('Full name'),
        widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    email = forms.EmailField(
        required=False, label=_('Email'),
        widget=forms.EmailInput(attrs={'placeholder': 'Used to send payment receipts', 'autocomplete': 'email'}))
    pan_card = forms.CharField(
        required=False, max_length=10, label=_('PAN card'),
        widget=forms.TextInput(attrs={'placeholder': 'ABCDE1234F', 'autocomplete': 'off'}))
    # Optional extras the temple uses to send greetings
    photo = forms.ImageField(
        required=False, label=_('Profile photo'), widget=forms.FileInput(attrs={'accept': 'image/*'}))
    remove_photo = forms.BooleanField(required=False, label=_('Remove my photo'))
    date_of_birth = forms.DateField(
        required=False, label=_('Date of birth'), widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    is_married = forms.BooleanField(required=False, label=_('I am married'))
    anniversary = forms.DateField(
        required=False, label=_('Marriage anniversary'),
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))

    def clean_full_name(self):
        return ' '.join(self.cleaned_data['full_name'].split())

    def clean_photo(self):
        photo = self.cleaned_data.get('photo')
        return process_profile_photo(photo) if photo else None

    def clean(self):
        cleaned = super().clean()
        today = today_india()
        born, wedding, married = cleaned.get('date_of_birth'), cleaned.get('anniversary'), cleaned.get('is_married')
        if born:
            if born > today:
                self.add_error('date_of_birth', _('Your date of birth cannot be in the future.'))
            elif born.year < 1900:
                self.add_error('date_of_birth', _('Please check the year of your date of birth.'))
        if not married:
            cleaned['anniversary'] = None        # an anniversary only makes sense for someone who is married
        elif wedding:
            if wedding > today:
                self.add_error('anniversary', _('The anniversary cannot be in the future.'))
            elif born and wedding <= born:
                self.add_error('anniversary', _('The anniversary must be after your date of birth.'))
        return cleaned

    def clean_pan_card(self):
        entered = (self.cleaned_data.get('pan_card') or '').strip()
        stored = (self.initial.get('pan_card') or '').strip()
        if entered.upper() == stored.upper():
            return stored       # untouched: never block (or rewrite) a value saved before this check existed
        pan = entered.upper()
        if pan and not PAN_PATTERN.match(pan):
            raise ValidationError(_('Enter a valid PAN, for example ABCDE1234F.'))
        return pan
