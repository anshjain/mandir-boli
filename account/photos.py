# -*- coding: utf-8 -*-
"""Profile photo handling: whatever a devotee uploads becomes a small, square, metadata-free JPEG."""
import io
import uuid

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024        # refuse anything bigger than 5 MB
MAX_PIXELS = 40000000                     # refuse "decompression bombs" (e.g. 20000 x 20000 pixels)
PHOTO_SIZE = 400                          # pixels, square


def process_profile_photo(uploaded):
    """
    Turn an uploaded image into a 400 x 400 JPEG.

    * straightened according to the camera's rotation flag, then centre-cropped to a square
    * every piece of metadata (EXIF, including GPS location and camera details) is dropped
    * transparent PNGs get a white background
    Raises ValidationError for anything that is not a usable image.
    """
    if uploaded.size > MAX_UPLOAD_BYTES:
        raise ValidationError('The photo is too large. Please choose one under {} MB.'.format(MAX_UPLOAD_BYTES // (1024 * 1024)))
    uploaded.seek(0)
    try:
        image = Image.open(uploaded)
        if image.width * image.height > MAX_PIXELS:
            raise ValidationError('The photo has too many pixels. Please choose a smaller one.')
        image = ImageOps.exif_transpose(image)
        if image.mode in ('RGBA', 'LA', 'P'):
            image = image.convert('RGBA')
            background = Image.new('RGBA', image.size, (255, 255, 255, 255))
            background.alpha_composite(image)
            image = background
        image = ImageOps.fit(image.convert('RGB'), (PHOTO_SIZE, PHOTO_SIZE), Image.Resampling.LANCZOS)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError('Please upload a valid image (JPEG, PNG or WebP).')

    buffer = io.BytesIO()
    image.save(buffer, 'JPEG', quality=85, optimize=True)      # no exif= argument, so none is written
    return ContentFile(buffer.getvalue(), name='{}.jpg'.format(uuid.uuid4().hex))
