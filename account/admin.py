# -*- coding: utf-8 -*-
from __future__ import unicode_literals

from django.contrib import admin
from django.contrib.auth.models import User
from account.models import Account, DevoteeProfile, UserProfile

from import_export import resources
from import_export.admin import ImportExportModelAdmin


class AccountResource(resources.ModelResource):

    class Meta:
        model = Account
        export_order = ('id', 'phone_number', 'description')
        exclude = ('created', 'pan_card')
        skip_unchanged = True
        report_skipped = True


class AccountAdmin(ImportExportModelAdmin):
    list_display = ('phone_number', 'description', 'pan_card', 'has_login')
    search_fields = ('description', 'phone_number', 'pan_card')
    list_per_page = 15
    resource_class = AccountResource

    def has_login(self, obj):
        """A devotee's username is their mobile number, so a matching User means they have registered."""
        return User.objects.filter(username=obj.phone_number).exists()
    has_login.short_description = 'Registered'
    has_login.boolean = True


class UserProfileResource(resources.ModelResource):

    class Meta:
        model = UserProfile
        exclude = ('created',)


class UserProfileAdmin(ImportExportModelAdmin):
    list_display = ('user', 'get_mandir_name')

    def get_mandir_name(self, obj):
        return obj.mandir.name
    get_mandir_name.short_description = 'Mandir Name'


admin.site.register(Account, AccountAdmin)
admin.site.register(UserProfile, UserProfileAdmin)


class DevoteeProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'date_of_birth', 'is_married', 'anniversary', 'has_photo')
    list_filter = ('is_married',)
    search_fields = ('user__username', 'user__first_name')
    raw_id_fields = ('user',)

    def has_photo(self, obj):
        return bool(obj.photo)
    has_photo.boolean = True


admin.site.register(DevoteeProfile, DevoteeProfileAdmin)
