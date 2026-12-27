from django.contrib import admin
from .models import Service, ServiceArea


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'is_active', 'created_at')
    search_fields = ('name', 'code')
    list_filter = ('is_active',)


@admin.register(ServiceArea)
class ServiceAreaAdmin(admin.ModelAdmin):
    list_display = ('name', 'city', 'is_active', 'enforce_dropoff', 'radius_km', 'updated_at')
    list_editable = ('is_active', 'enforce_dropoff')
    search_fields = ('name', 'city', 'description')
    list_filter = ('is_active', 'enforce_dropoff', 'city')
    fieldsets = (
        ('Zone Identity', {
            'fields': ('name', 'city', 'is_active', 'enforce_dropoff', 'description'),
        }),
        ('Custom Polygon Boundary (Option 2 — Preferred)', {
            'fields': ('polygon_geojson',),
            'description': 'Paste [[lat, lng], [lat, lng], ...] or a GeoJSON Polygon object.',
        }),
        ('Circle Fallback (Optional if Polygon is Empty)', {
            'fields': ('center_latitude', 'center_longitude', 'radius_km'),
        }),
    )
