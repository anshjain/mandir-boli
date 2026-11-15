# -*- coding: utf-8 -*-
from __future__ import unicode_literals

import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.utils.translation import gettext_lazy as _


class Account(models.Model):
    phone_number = models.CharField(max_length=10, verbose_name=_("phone number"))
    description = models.TextField(verbose_name=_("description"), blank=True, null=True)
    pan_card = models.CharField(max_length=10, verbose_name=_("PAN Card"), blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True, verbose_name=_("created"))

    class Meta:
        verbose_name = _("Account")
        verbose_name_plural = _("Accounts")

    def __unicode__(self):
        return self.phone_number

    def __str__(self):
        return self.phone_number


class UserProfile(models.Model):
    """
    User profile which will associate with temple (Mandir)
    """
    user = models.OneToOneField(User, blank=True, null=True, on_delete=models.CASCADE)
    mandir = models.ForeignKey('mandir.Mandir', verbose_name=_('mandir'), related_name='user_mandir', on_delete=models.CASCADE)

    def __unicode__(self):
        return self.user.username

    def __str__(self):
        return self.user.username


def profile_photo_path(instance, filename):
    """Photos are stored under random names, so a photo's address cannot be guessed from a mobile number."""
    return 'profile_pics/{}.jpg'.format(uuid.uuid4().hex)


class DevoteeProfile(models.Model):
    """
    Extra details a devotee chooses to share: used to send birthday / anniversary greetings.
    Everything is optional. A devotee's login (User.username) is their mobile number.
    """
    user = models.OneToOneField(settings.AUTH_USER_MODEL, related_name='devotee_profile', on_delete=models.CASCADE)
    date_of_birth = models.DateField(null=True, blank=True, verbose_name=_("date of birth"))
    is_married = models.BooleanField(default=False, verbose_name=_("married"))
    anniversary = models.DateField(null=True, blank=True, verbose_name=_("marriage anniversary"))
    photo = models.ImageField(upload_to=profile_photo_path, null=True, blank=True, verbose_name=_("profile photo"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Devotee profile")
        verbose_name_plural = _("Devotee profiles")

    def __str__(self):
        return 'Profile of {}'.format(self.user)

    def delete_photo(self):
        """Remove the stored file (not just the database reference)."""
        if self.photo:
            self.photo.delete(save=False)
