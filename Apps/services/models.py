import uuid
from django.db import models


class Service(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=50, unique=True)
    code = models.CharField(max_length=30, unique=True)
    description = models.TextField(blank=True, null=True)
    icon_url = models.CharField(max_length=500, blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'services'
        verbose_name = 'Service'
        verbose_name_plural = 'Services'

    def __str__(self):
        return f"{self.name} ({self.code})"


class ServiceArea(models.Model):
    """Custom polygon/circle operating zone managed from Django Admin or Admin UI."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    city = models.CharField(max_length=100, blank=True, default='')
    polygon_geojson = models.JSONField(
        default=list,
        blank=True,
        help_text="Custom boundary polygon: [[lat, lng], ...] or GeoJSON Polygon object."
    )
    center_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    center_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    radius_km = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=20.00,
        help_text="Fallback radius (km) used only when polygon_geojson has fewer than 3 points."
    )
    enforce_dropoff = models.BooleanField(
        default=False,
        help_text="If enabled, dropoff coordinates must also fall inside an active service area."
    )
    is_active = models.BooleanField(default=True)
    description = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'service_areas'
        verbose_name = 'Service Area (Geofence)'
        verbose_name_plural = 'Service Areas (Geofences)'
        ordering = ['city', 'name']

    def __str__(self):
        status_label = 'Active' if self.is_active else 'Inactive'
        return f"{self.name} ({self.city or 'Custom'}) [{status_label}]"


from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver


@receiver(post_save, sender=ServiceArea)
@receiver(post_delete, sender=ServiceArea)
def _clear_service_area_cache(sender, **kwargs):
    from services.geofence import invalidate_service_areas_cache
    invalidate_service_areas_cache()
