import logging
import os
import math
import random
from datetime import timedelta
from decimal import Decimal
from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone

logger = logging.getLogger(__name__)

from .models import Booking, RideDetail, ParcelDetail, MovingDetail, BookingTracking
from .serializers import (
    BookingSerializer,
    RideDetailSerializer,
    ParcelDetailSerializer,
    MovingDetailSerializer,
    BookingTrackingSerializer
)
from vehicles.models import VehicleType
from users.models import SystemSetting

# Auto-cancel a Searching ride after this many minutes with no driver (configurable via Admin Settings)
def get_customer_wait_time_minutes():
    try:
        return int(SystemSetting.get_setting('customer_wait_time', '5') or 5)
    except Exception:
        return 5


def calculate_haversine_distance(lat1, lon1, lat2, lon2):
    try:
        R = 6371.0 # Radius of Earth in km
        dlat = math.radians(float(lat2) - float(lat1))
        dlon = math.radians(float(lon2) - float(lon1))
        a = math.sin(dlat / 2)**2 + math.cos(math.radians(float(lat1))) * math.cos(math.radians(float(lat2))) * math.sin(dlon / 2)**2
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return R * c
    except Exception:
        return 0.0


class BookingViewSet(viewsets.ModelViewSet):
    serializer_class = BookingSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        user = self.request.user
        qs = Booking.objects.all().order_by('-created_at')

        # 1. Scope by authenticated user identity
        if user and user.is_authenticated:
            if hasattr(user, 'role') and user.role == 'Driver':
                # Driver sees rides assigned to them or active rides
                from django.db.models import Q
                qs = qs.filter(Q(driver__user=user) | Q(status__in=[Booking.BookingStatus.SEARCHING, Booking.BookingStatus.ACCEPTED, Booking.BookingStatus.IN_TRIP]))
            elif hasattr(user, 'role') and user.role == 'Customer':
                # Customer only sees their own bookings
                qs = qs.filter(customer=user)

        # 2. Filter by explicit query parameters
        customer_id = self.request.query_params.get('customer_id') or self.request.query_params.get('customer')
        if customer_id:
            qs = qs.filter(customer_id=customer_id)

        driver_id = self.request.query_params.get('driver_id') or self.request.query_params.get('driver')
        if driver_id:
            qs = qs.filter(driver_id=driver_id)

        status_param = self.request.query_params.get('status')
        if status_param:
            statuses = [s.strip() for s in status_param.split(',') if s.strip()]
            qs = qs.filter(status__in=statuses)

        # 3. Distance filter if GPS coordinates are provided
        driver_lat = self.request.query_params.get('driver_lat') or self.request.query_params.get('lat')
        driver_lng = self.request.query_params.get('driver_lng') or self.request.query_params.get('lng')
        max_dist_param = self.request.query_params.get('max_distance', 5.0)

        if driver_lat and driver_lng:
            try:
                d_lat = float(driver_lat)
                d_lng = float(driver_lng)
                max_dist = float(max_dist_param)
                filtered_ids = []
                for b in qs:
                    if b.status == Booking.BookingStatus.SEARCHING:
                        if b.pickup_latitude and b.pickup_longitude:
                            dist = calculate_haversine_distance(d_lat, d_lng, b.pickup_latitude, b.pickup_longitude)
                            if dist <= max_dist:
                                filtered_ids.append(b.id)
                        else:
                            filtered_ids.append(b.id)
                    else:
                        filtered_ids.append(b.id)
                qs = qs.filter(id__in=filtered_ids)
            except Exception as e:
                print('Distance query filter notice:', e)

        # 4. Limit to recent records by default to avoid returning stale historical dumps
        limit = self.request.query_params.get('limit')
        if limit:
            try:
                qs = qs[:int(limit)]
            except ValueError:
                pass
        elif not self.request.query_params.get('all') and not self.kwargs.get('pk'):
            qs = qs[:20]

        return qs

    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    # ── Active ride endpoint ────────────────────────────────────────────────
    @action(detail=False, methods=['get'], url_path='active')
    def active_ride(self, request):
        """
        GET /api/v1/bookings/bookings/active/
        Returns the customer's current non-terminal booking, auto-cancelling
        any Searching ride that has been waiting longer than customer_wait_time minutes.
        """
        from users.models import User
        user = request.user
        customer = None

        if user and getattr(user, 'is_authenticated', False) and isinstance(user, User):
            customer = user
        else:
            customer_id = request.query_params.get('customer_id')
            if customer_id:
                customer = User.objects.filter(id=customer_id, role=User.RoleChoices.CUSTOMER).first()

        if not customer:
            return Response(None, status=status.HTTP_200_OK)

        active = Booking.objects.filter(
            customer=customer,
            status__in=[
                Booking.BookingStatus.SEARCHING,
                Booking.BookingStatus.ACCEPTED,
                Booking.BookingStatus.ARRIVED,
                Booking.BookingStatus.IN_TRIP,
            ]
        ).order_by('-created_at').first()

        if not active:
            return Response(None, status=status.HTTP_200_OK)

        # Auto-cancel if Searching for longer than customer_wait_time
        if active.status == Booking.BookingStatus.SEARCHING:
            wait_time_mins = get_customer_wait_time_minutes()
            cutoff = timezone.now() - timedelta(minutes=wait_time_mins)
            if active.created_at <= cutoff:
                active.status = Booking.BookingStatus.CANCELLED
                active.save()
                BookingTracking.objects.create(
                    booking=active,
                    status=Booking.BookingStatus.CANCELLED,
                    remarks=f'Auto-cancelled: no driver found within {wait_time_mins} minutes.'
                )
                return Response(
                    {'auto_cancelled': True, 'booking': BookingSerializer(active).data},
                    status=status.HTTP_200_OK
                )

        return Response(BookingSerializer(active).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'])
    def searching_nearby(self, request):
        driver_id = request.query_params.get('driver_id')
        driver_lat = request.query_params.get('driver_lat') or request.query_params.get('lat')
        driver_lng = request.query_params.get('driver_lng') or request.query_params.get('lng')
        max_dist_param = request.query_params.get('max_distance', 5.0)

        # 1. Determine Driver's Registered Vehicle Type
        driver_v_name = None
        if driver_id:
            from drivers.models import Driver
            driver_obj = Driver.objects.filter(id=driver_id).first()
            if driver_obj and driver_obj.vehicles.exists():
                driver_v_name = driver_obj.vehicles.first().vehicle_type.name

        # Strictly filter Searching status in Django Backend DB (auto-cancelling expired rides)
        wait_time_mins = get_customer_wait_time_minutes()
        cutoff = timezone.now() - timedelta(minutes=wait_time_mins)
        stale_qs = Booking.objects.filter(status=Booking.BookingStatus.SEARCHING, created_at__lte=cutoff)
        for sb in stale_qs:
            sb.status = Booking.BookingStatus.CANCELLED
            sb.save()
            BookingTracking.objects.create(
                booking=sb,
                status=Booking.BookingStatus.CANCELLED,
                remarks=f'Auto-cancelled: no driver found within {wait_time_mins} minutes.'
            )

        qs = Booking.objects.filter(status=Booking.BookingStatus.SEARCHING, created_at__gt=cutoff).order_by('-created_at')

        nearby_list = []
        try:
            max_dist = float(max_dist_param)
            d_lat = float(driver_lat) if driver_lat else None
            d_lng = float(driver_lng) if driver_lng else None

            for b in qs:
                # Vehicle Type Matching Check (e.g. Bike vs Bike, Auto vs Auto, Sedan vs Sedan, SUV vs SUV)
                if driver_v_name and b.vehicle_type:
                    if driver_v_name.strip().lower() != b.vehicle_type.name.strip().lower():
                        continue # Skip ride request if vehicle type does not match driver's registered vehicle!

                # Proximity 5 km Check
                if d_lat and d_lng:
                    if b.pickup_latitude and b.pickup_longitude:
                        dist = calculate_haversine_distance(d_lat, d_lng, b.pickup_latitude, b.pickup_longitude)
                        if dist <= max_dist:
                            nearby_list.append(b)
                    else:
                        nearby_list.append(b)
                else:
                    nearby_list.append(b)
        except Exception as e:
            print('searching_nearby error:', e)
            nearby_list = list(qs)

        serializer = self.get_serializer(nearby_list, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def perform_create(self, serializer):
        from users.models import User
        from services.models import Service
        from vehicles.models import VehicleType
        from drivers.models import Driver

        # ── Auto-cancel stale Searching rides before allowing a new booking ──
        user = self.request.user
        if user and getattr(user, 'is_authenticated', False) and isinstance(user, User):
            wait_time_mins = get_customer_wait_time_minutes()
            cutoff = timezone.now() - timedelta(minutes=wait_time_mins)
            stale = Booking.objects.filter(
                customer=user,
                status=Booking.BookingStatus.SEARCHING,
                created_at__lte=cutoff
            )
            for b in stale:
                b.status = Booking.BookingStatus.CANCELLED
                b.save()
                BookingTracking.objects.create(
                    booking=b,
                    status=Booking.BookingStatus.CANCELLED,
                    remarks=f'Auto-cancelled: no driver found within {wait_time_mins} minutes.'
                )
        # ─────────────────────────────────────────────────────────────────────

        # Require valid pickup & destination coordinates before allowing booking
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from services.geofence import check_service_area
        pickup_lat_check = self.request.data.get('pickup_latitude')
        pickup_lng_check = self.request.data.get('pickup_longitude')
        drop_lat_check = self.request.data.get('dropoff_latitude')
        drop_lng_check = self.request.data.get('dropoff_longitude')
        drop_addr_check = str(self.request.data.get('dropoff_address') or '').strip()

        if not drop_addr_check or drop_lat_check in (None, '') or drop_lng_check in (None, ''):
            raise DRFValidationError({'error': 'Please select a valid destination point before booking.', 'code': 'INVALID_DESTINATION'})
        try:
            dlat_f, dlng_f = float(drop_lat_check), float(drop_lng_check)
            if dlat_f == 0.0 and dlng_f == 0.0:
                raise ValueError('zero coords')
        except (ValueError, TypeError):
            raise DRFValidationError({'error': 'Invalid destination coordinates.', 'code': 'INVALID_DESTINATION'})

        # Enforce active custom ServiceArea polygon/circle geofence (managed in Admin)
        area_ok, _, area_err = check_service_area(
            pickup_lat_check, pickup_lng_check,
            dropoff_lat=drop_lat_check, dropoff_lng=drop_lng_check
        )
        if not area_ok:
            raise DRFValidationError({'error': area_err, 'code': 'OUTSIDE_SERVICE_AREA'})

        # 1. Parse Selected Ride Vehicle Type (Bike, Auto, Sedan, SUV)
        selected_ride_param = self.request.data.get('selected_ride') or self.request.data.get('ride_type') or self.request.data.get('vehicle_type_name') or 'sedan'
        v_name_map = {
            'bike': 'Bike',
            'auto': 'Auto',
            'e-rickshaw': 'E-Rickshaw',
            'car': 'Car',
            'taxi': 'Taxi',
            'sedan': 'Sedan',
            'suv': 'SUV'
        }
        target_v_name = v_name_map.get(str(selected_ride_param).lower(), str(selected_ride_param).capitalize())

        vehicle_type, _ = VehicleType.objects.get_or_create(
            name=target_v_name,
            defaults={
                "base_fare": Decimal('50.00'),
                "per_km_rate": Decimal('12.00'),
                "per_minute_rate": Decimal('2.00')
            }
        )

        # 2. 4-Stage Matching Pipeline: VehicleType -> Driver Vehicle -> Online Status -> 5 km Proximity
        pickup_lat = self.request.data.get('pickup_latitude')
        pickup_lng = self.request.data.get('pickup_longitude')

        # Filter Captains with matching vehicle type & Online status
        matched_online_drivers = Driver.objects.filter(
            vehicles__vehicle_type=vehicle_type,
            availability_status=Driver.AvailabilityStatus.ONLINE
        ).distinct()

        eligible_notification_captains = []

        if pickup_lat and pickup_lng:
            for drv in matched_online_drivers:
                if drv.current_latitude and drv.current_longitude:
                    d_km = calculate_haversine_distance(pickup_lat, pickup_lng, drv.current_latitude, drv.current_longitude)
                    if d_km <= 5.0:
                        eligible_notification_captains.append((drv, d_km))

            print(f"\n==========================================")
            print(f"🚖 [4-STAGE MATCHING PIPELINE CHECK]")
            print(f"Requested Vehicle Type: {vehicle_type.name}")
            print(f"Total Captains Registered with {vehicle_type.name}: {Driver.objects.filter(vehicles__vehicle_type=vehicle_type).distinct().count()}")
            print(f"Matched Captains Currently ONLINE: {matched_online_drivers.count()}")
            print(f"Eligible Captains Notified (Matched Vehicle + ONLINE + <= 5 km): {len(eligible_notification_captains)}")
            print(f"==========================================\n")

        # Default Customer
        customer = None
        if self.request.user and getattr(self.request.user, 'is_authenticated', False) and isinstance(self.request.user, User):
            customer = self.request.user
        else:
            customer = User.objects.filter(role=User.RoleChoices.CUSTOMER).first()
            if not customer:
                customer = User.objects.create(
                    username=f"customer_{random.randint(1000, 9999)}",
                    role=User.RoleChoices.CUSTOMER,
                    first_name="Rider",
                    is_verified=True
                )

        # Default Service
        service, _ = Service.objects.get_or_create(
            name="City Ride",
            defaults={"description": "Standard Point to Point City Cab"}
        )

        booking_num = f"RG{random.randint(10000000, 99999999)}"

        kwargs = {
            'booking_number': booking_num,
        }
        if not serializer.validated_data.get('customer'):
            kwargs['customer'] = customer
        if not serializer.validated_data.get('service'):
            kwargs['service'] = service
        if not serializer.validated_data.get('vehicle_type'):
            kwargs['vehicle_type'] = vehicle_type
        if not serializer.validated_data.get('ride_pin'):
            kwargs['ride_pin'] = f"{random.randint(1000, 9999)}"

        booking = serializer.save(**kwargs)

        # Create RideDetail with notes_for_driver if provided
        notes = self.request.data.get('notes_for_driver') or self.request.data.get('notes')
        RideDetail.objects.create(
            booking=booking,
            notes_for_driver=notes or "",
            passenger_count=1
        )
        
        # Log initial status tracking
        BookingTracking.objects.create(
            booking=booking,
            status=booking.status,
            remarks="Booking created, searching for driver."
        )

        # Trigger matching engine asynchronously after DB commit
        from django.db import transaction
        from bookings.matching_service import MatchingService
        logger.info(
            "Booking created | booking=%s id=%s customer=%s vehicle_type=%s status=%s",
            booking.booking_number, booking.id, booking.customer_id, booking.vehicle_type_id, booking.status
        )
        transaction.on_commit(lambda: MatchingService.start_matching_for_booking(booking.id))

    @action(detail=False, methods=['post'])
    def calculate_fare(self, request):
        vehicle_type_id = request.data.get('vehicle_type_id')
        distance_km = Decimal(str(request.data.get('distance_km', '0.0')))
        duration_mins = Decimal(str(request.data.get('estimated_duration_mins', '0')))

        try:
            vehicle_type = VehicleType.objects.get(id=vehicle_type_id)
        except VehicleType.DoesNotExist:
            return Response({'error': 'Vehicle type not found'}, status=status.HTTP_404_NOT_FOUND)

        base_fare = vehicle_type.base_fare + (distance_km * vehicle_type.per_km_rate) + (duration_mins * vehicle_type.per_minute_rate)
        tax_amount = base_fare * Decimal('0.05')  # 5% tax
        total_fare = base_fare + tax_amount

        return Response({
            'base_fare': round(base_fare, 2),
            'tax_amount': round(tax_amount, 2),
            'total_fare': round(total_fare, 2)
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def accept(self, request, pk=None):
        from django.db import transaction
        from drivers.models import Driver

        driver_id = request.data.get('driver_id')
        if not driver_id:
            return Response({'error': 'driver_id is required.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(id=pk).first()
            if not booking:
                return Response({'error': 'Booking not found.'}, status=status.HTTP_404_NOT_FOUND)
            if booking.status != Booking.BookingStatus.SEARCHING:
                return Response({'error': f'Booking is no longer available (status: {booking.status}).'}, status=status.HTTP_409_CONFLICT)

            driver = Driver.objects.select_for_update().filter(id=driver_id).first()
            if not driver:
                return Response({'error': 'Driver not found.'}, status=status.HTTP_404_NOT_FOUND)

            booking.driver = driver
            booking.status = Booking.BookingStatus.ACCEPTED
            booking.save(update_fields=['driver', 'status', 'updated_at'])

            driver.is_available = False
            driver.active_ride = booking
            driver.save(update_fields=['is_available', 'active_ride'])

            BookingTracking.objects.create(
                booking=booking,
                status=booking.status,
                remarks=f"Accepted by driver {driver.user.first_name if (driver and driver.user) else ''}"
            )
            logger.info("Booking accepted | booking=%s driver=%s", booking.booking_number, driver.id)
        return Response(BookingSerializer(booking).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def start_trip(self, request, pk=None):
        booking = self.get_object()
        if booking.status not in [Booking.BookingStatus.ACCEPTED, Booking.BookingStatus.ARRIVED]:
            logger.warning("Start trip rejected (invalid status) | booking=%s status=%s", booking.booking_number, booking.status)
            return Response({'error': f'Cannot start trip from status {booking.status}.'}, status=status.HTTP_400_BAD_REQUEST)

        entered_pin = str(request.data.get('pin', '')).strip()
        expected_pin = str(booking.ride_pin or '').strip()

        if not expected_pin or entered_pin != expected_pin:
            logger.warning("Start trip rejected (invalid PIN) | booking=%s", booking.booking_number)
            return Response({
                'error': f'Incorrect PIN "{entered_pin}". Please ask customer for correct 4-digit PIN.'
            }, status=status.HTTP_400_BAD_REQUEST)

        booking.status = Booking.BookingStatus.IN_TRIP
        booking.save(update_fields=['status', 'updated_at'])

        BookingTracking.objects.create(
            booking=booking,
            status=booking.status,
            remarks=f"Trip started - Customer PIN {entered_pin} verified successfully"
        )
        logger.info("Trip started | booking=%s driver=%s", booking.booking_number, booking.driver_id)
        return Response(BookingSerializer(booking).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        from django.db import transaction
        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(id=pk).first()
            if not booking:
                return Response({'error': 'Booking not found.'}, status=status.HTTP_404_NOT_FOUND)
            if booking.status != Booking.BookingStatus.IN_TRIP:
                logger.warning("Complete trip rejected (invalid status) | booking=%s status=%s", booking.booking_number, booking.status)
                return Response({'error': f'Cannot complete trip from status {booking.status}.'}, status=status.HTTP_400_BAD_REQUEST)

            booking.status = Booking.BookingStatus.COMPLETED
            update_fields = ['status', 'updated_at']
            if booking.payment_method == Booking.PaymentMethod.COD:
                booking.payment_status = Booking.PaymentStatus.PAID
                update_fields.append('payment_status')
            booking.save(update_fields=update_fields)

            BookingTracking.objects.create(
                booking=booking,
                status=booking.status,
                remarks="Trip completed successfully"
            )
            logger.info("Trip completed | booking=%s driver=%s total_fare=%s", booking.booking_number, booking.driver_id, booking.total_fare)
        return Response({'status': 'Trip completed'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        from django.db import transaction
        reason = request.data.get('reason', 'Cancelled by user')
        refund_msg = ""

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(id=pk).first()
            if not booking:
                return Response({'error': 'Booking not found.'}, status=status.HTTP_404_NOT_FOUND)
            if booking.status in [Booking.BookingStatus.COMPLETED, Booking.BookingStatus.CANCELLED]:
                return Response({'error': f'Cannot cancel booking in status {booking.status}.'}, status=status.HTTP_400_BAD_REQUEST)

            booking.status = Booking.BookingStatus.CANCELLED
            booking.save(update_fields=['status', 'updated_at'])

            # Free assigned driver if any
            if booking.driver:
                from drivers.models import Driver
                d = Driver.objects.select_for_update().filter(id=booking.driver_id).first()
                if d and d.active_ride_id == booking.id:
                    d.active_ride = None
                    d.is_available = True
                    d.save(update_fields=['active_ride', 'is_available'])

            # Enforce Auto-Refund from Admin Settings
            try:
                auto_refund_enabled = str(SystemSetting.get_setting('auto_refund', 'false')).lower() == 'true'
                if auto_refund_enabled and booking.customer and booking.total_fare:
                    if booking.payment_status == Booking.PaymentStatus.PAID:
                        from wallets.models import Wallet, WalletTransaction
                        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=booking.customer)
                        wallet.balance = (Decimal(str(wallet.balance)) + Decimal(str(booking.total_fare))).quantize(Decimal('0.01'))
                        wallet.save(update_fields=['balance'])
                        WalletTransaction.objects.create(
                            wallet=wallet,
                            amount=booking.total_fare,
                            transaction_type=WalletTransaction.TransactionType.CREDIT,
                            description=f"Auto-refund for cancelled booking #{booking.booking_number}",
                            reference_id=str(booking.id)
                        )
                        booking.payment_status = Booking.PaymentStatus.REFUNDED
                        booking.save(update_fields=['payment_status', 'updated_at'])
                        refund_msg = f" (₹{booking.total_fare} refunded to customer wallet)"
            except Exception as e:
                logger.exception("Auto-refund failed | booking=%s error=%s", booking.booking_number, e)

            BookingTracking.objects.create(
                booking=booking,
                status=booking.status,
                remarks=f"Cancelled: {reason}{refund_msg}"
            )
            logger.info("Booking cancelled | booking=%s reason=%s%s", booking.booking_number, reason, refund_msg)
        return Response(BookingSerializer(booking).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        booking = self.get_object()
        reason = request.data.get('reason', 'Declined by driver')
        booking.status = Booking.BookingStatus.CANCELLED
        booking.save()

        BookingTracking.objects.create(
            booking=booking,
            status=booking.status,
            remarks=f"Declined by driver: {reason}"
        )
        return Response(BookingSerializer(booking).data, status=status.HTTP_200_OK)


class RideDetailViewSet(viewsets.ModelViewSet):
    queryset = RideDetail.objects.all()
    serializer_class = RideDetailSerializer


class ParcelDetailViewSet(viewsets.ModelViewSet):
    queryset = ParcelDetail.objects.all()
    serializer_class = ParcelDetailSerializer


class MovingDetailViewSet(viewsets.ModelViewSet):
    queryset = MovingDetail.objects.all()
    serializer_class = MovingDetailSerializer


class BookingTrackingViewSet(viewsets.ModelViewSet):
    queryset = BookingTracking.objects.all()
    serializer_class = BookingTrackingSerializer


from rest_framework.views import APIView
import urllib.request
import urllib.parse
import json

class LocationSuggestionView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        query = request.query_params.get('q', '').strip()
        lat = request.query_params.get('lat')
        lon = request.query_params.get('lon')
        
        if not query:
            return Response({'suggestions': []}, status=status.HTTP_200_OK)
        
        # OpenStreetMap Photon API for fetching real locations (Higher rate limits)
        url = f"https://photon.komoot.io/api/?q={urllib.parse.quote(query)}&limit=6"
        if lat and lon:
            url += f"&lat={lat}&lon={lon}"
            
        req = urllib.request.Request(url, headers={'User-Agent': 'RaahGoApp/1.0'})
        
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                data = json.loads(response.read().decode())
                
                # Simplify response structure for frontend
                suggestions = []
                for item in data.get('features', []):
                    props = item.get('properties', {})
                    
                    # Extract name/address parts
                    name = props.get('name') or props.get('street') or props.get('district') or ''
                    city = props.get('city') or props.get('state') or props.get('county') or ''
                    
                    parts = [name, city, props.get('country', '')]
                    # Filter out empty strings and duplicates while preserving order
                    seen = set()
                    filtered_parts = [p for p in parts if p and not (p in seen or seen.add(p))]
                    display_name = ', '.join(filtered_parts)
                    
                    coords = item.get('geometry', {}).get('coordinates', [])
                    
                    if len(coords) == 2:
                        dist_km = 0.0
                        if lat and lon:
                            try:
                                dist_km = calculate_haversine_distance(float(lat), float(lon), coords[1], coords[0])
                            except Exception:
                                pass
                                
                        # max_radius km restriction from Database SystemSetting
                        radius_str = SystemSetting.get_setting('location_suggestion_radius_km') or SystemSetting.get_setting('LOCATION_SUGGESTION_RADIUS_KM') or os.getenv('LOCATION_SUGGESTION_RADIUS_KM', '50')
                        try:
                            max_radius = float(radius_str)
                        except (ValueError, TypeError):
                            max_radius = 50.0

                        if lat and lon and dist_km > max_radius:
                            continue

                        suggestions.append({
                            'display_name': display_name,
                            'lat': coords[1], # Photon returns [lon, lat]
                            'lon': coords[0],
                            'type': props.get('osm_value', 'location'),
                            'distanceKm': dist_km
                        })
                return Response({'suggestions': suggestions}, status=status.HTTP_200_OK)
        except Exception as e:
            print('Location autocomplete error:', e)
            return Response({'suggestions': []}, status=status.HTTP_200_OK)
