# -*- coding: utf-8 -*-
import re

from account.models import Account

# Bulk-created logins get a temporary password built from the devotee's PAN and mobile number.
TEMP_PASSWORD_WORD = 'SusJain'
PAN_PREFIX = re.compile(r'^[A-Za-z]{4}')


def normalize_phone(raw):
    """
    Return the 10-digit mobile number contained in ``raw`` or ``None``.

    Tolerates spaces, dashes and the usual prefixes people type: "+91 98765 43210",
    "919876543210" and "09876543210" all become "9876543210".
    """
    digits = re.sub(r'[\s\-().]', '', str(raw or ''))
    if digits.startswith('+'):
        digits = digits[1:]
    if not digits.isdigit():
        return None
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def get_or_create_account(phone, description=None):
    """
    The Account row for ``phone`` (Account.phone_number is not unique, so take the oldest).
    A new account gets ``description`` so committee screens show the devotee's name.
    """
    account = Account.objects.filter(phone_number=phone).order_by('id').first()
    if account is None:
        account = Account.objects.create(phone_number=phone, description=description)
    return account


def pan_prefix(pan):
    """The first four letters of a PAN with the first one capital ("ABCD1928J" -> "Abcd"), or None if unusable."""
    pan = re.sub(r'[^A-Za-z0-9]', '', pan or '')
    return pan[:4].capitalize() if PAN_PREFIX.match(pan) else None


def temporary_password(pan, phone):
    """
    Temporary password for a bulk-created login: the first four letters of the PAN (first letter capital),
    then "SusJain", then the last two digits of the mobile number.

        PAN ABCD1928J, mobile 9515535398  ->  AbcdSusJain98

    An account with no usable PAN (it must start with four letters) uses the first four digits of the mobile
    number in place of the PAN letters:

        no PAN,        mobile 9515535398  ->  9515SusJain98

    Returns None only when the mobile number is not 10 digits.
    """
    if not re.fullmatch(r'\d{10}', phone or ''):
        return None
    return (pan_prefix(pan) or phone[:4]) + TEMP_PASSWORD_WORD + phone[-2:]
