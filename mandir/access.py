# -*- coding: utf-8 -*-
"""
Who is looking at the page?

Two kinds of logged-in user exist:

* committee users - Django staff / superusers, normally tied to a Mandir through
  ``UserProfile``.  They manage records for the temple.
* devotees - everybody else.  A devotee's username is their 10-digit mobile number
  and they only ever see the records that belong to that number.
"""
from mandir.models import Mandir


def is_committee_user(user):
    """True for staff, superusers and anyone linked to a Mandir via UserProfile."""
    if not (user and user.is_authenticated):
        return False
    return user.is_staff or user.is_superuser or hasattr(user, 'userprofile')


def is_devotee(user):
    """True for a logged-in user that is not committee staff."""
    return bool(user and user.is_authenticated) and not is_committee_user(user)


def default_mandir():
    """The temple shown to anonymous visitors and devotees."""
    return Mandir.objects.filter(status=True, id=1).first()


def get_user_mandir(user):
    """The committee user's own mandir, otherwise the default one (never raises)."""
    if user and user.is_authenticated and hasattr(user, 'userprofile'):
        return user.userprofile.mandir
    return default_mandir()
