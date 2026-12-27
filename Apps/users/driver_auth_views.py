import random
import re
from django.utils import timezone
from datetime import timedelta
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.contrib.auth.models import update_last_login
from django.core.validators import validate_email
from django.core.exceptions import ValidationError

from .models import User, UserAddress, OTPVerification
from .serializers import UserSerializer
from .views import send_otp_email
from .authentication import issue_tokens_for_user

# Fixed role for Driver API endpoints
DRIVER_ROLE = User.RoleChoices.DRIVER


def is_valid_email(email_str):
    """
    Validate that email has proper RFC structure with @ and valid top-level domain.
    """
    if not email_str or not isinstance(email_str, str):
        return False
    email_str = email_str.strip()
    if '@' not in email_str or '.' not in email_str.split('@')[-1]:
        return False
    pattern = r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$'
    if not re.match(pattern, email_str):
        return False
    try:
        validate_email(email_str)
        return True
    except ValidationError:
        return False


class DriverSendOTPView(APIView):
    """
    Dedicated Driver API Endpoint: Send OTP for Driver login or signup
    POST /api/v1/driver/send-otp/
    """
    def post(self, request):
        phone_number = request.data.get('phone_number')
        email = request.data.get('email')
        purpose = request.data.get('purpose', 'Login')
        user_id = request.data.get('user_id')

        if not phone_number and not email:
            return Response({'error': 'Either phone_number or email is required'}, status=status.HTTP_400_BAD_REQUEST)

        if email:
            email = email.strip()
            if not is_valid_email(email):
                return Response(
                    {'error': 'Please enter a valid email address format (e.g. name@gmail.com).'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        if purpose == 'Login':
            role_user = None
            if phone_number:
                role_user = User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE).first()
            elif email:
                role_user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE).first()

            if not role_user:
                # No Driver account found for this phone/email — regardless of whether they
                # exist as a Customer, they need to sign up as a Driver first.
                return Response(
                    {'error': 'Driver account is not registered. Please sign up first.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        if purpose == 'Register':
            if phone_number and User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE, is_verified=True).exists():
                return Response({'error': 'User is already registered as Driver. Please log in.'}, status=status.HTTP_400_BAD_REQUEST)
            if email and User.objects.filter(email__iexact=email, role=DRIVER_ROLE, is_verified=True).exists():
                return Response({'error': 'User is already registered as Driver. Please log in.'}, status=status.HTTP_400_BAD_REQUEST)

        associated_user = None
        if phone_number:
            associated_user = User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE).first()
        elif email:
            associated_user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE).first()

        otp_code = f"{random.randint(1000, 9999)}"
        expires_at = timezone.now() + timedelta(minutes=10)

        otp_record = OTPVerification.objects.create(
            phone_number=phone_number if phone_number else None,
            email=email if email else None,
            user=associated_user or (User.objects.filter(id=user_id, role=DRIVER_ROLE).first() if user_id else None),
            otp=otp_code,
            purpose=purpose,
            expires_at=expires_at
        )

        print(f"\n[DRIVER API OTP GENERATED] Target: {email or phone_number} | Code: {otp_code}")

        recipient_email = email or (associated_user.email if associated_user else None)
        email_sent = send_otp_email(
            recipient_email,
            otp_code,
            target=email or phone_number,
            role='Driver',
            purpose=purpose
        )

        return Response({
            'status': 'OTP sent successfully',
            'otp_id': otp_record.id,
            'target': email or phone_number,
            'otp': otp_code,
            'email_sent': email_sent
        }, status=status.HTTP_201_CREATED)


class DriverVerifyOTPView(APIView):
    """
    Dedicated Driver API Endpoint: Verify OTP for Driver login
    POST /api/v1/driver/verify-otp/
    """
    def post(self, request):
        phone_number = request.data.get('phone_number')
        email = request.data.get('email')
        otp_code = request.data.get('otp')

        if not (phone_number or email) or not otp_code:
            return Response({'error': 'Either phone_number or email, and OTP code are required'}, status=status.HTTP_400_BAD_REQUEST)

        if email:
            email = email.strip()
            if not is_valid_email(email):
                return Response(
                    {'error': 'Please enter a valid email address format (e.g. name@gmail.com).'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        query = OTPVerification.objects.filter(
            is_verified=False,
            expires_at__gte=timezone.now()
        )
        if email:
            query = query.filter(email__iexact=email)
        elif phone_number:
            query = query.filter(phone_number=phone_number)

        otp_record = query.order_by('-created_at').first()

        if not otp_record:
            return Response({'error': 'Invalid or expired OTP'}, status=status.HTTP_400_BAD_REQUEST)

        otp_record.attempts += 1

        full_name = request.data.get('full_name') or request.data.get('name')
        first_name = request.data.get('first_name')
        last_name = request.data.get('last_name')

        if full_name and not (first_name or last_name):
            parts = full_name.strip().split(' ', 1)
            first_name = parts[0].strip()
            last_name = parts[1].strip() if len(parts) > 1 else ''

        if otp_record.otp == otp_code:
            otp_record.is_verified = True
            otp_record.save()

            role_user = None
            if email:
                role_user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE).first()
            elif phone_number:
                role_user = User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE).first()

            if not role_user:
                other_user = None
                if email:
                    other_user = User.objects.filter(email__iexact=email).exclude(role=DRIVER_ROLE).first()
                elif phone_number:
                    other_user = User.objects.filter(phone_number=phone_number).exclude(role=DRIVER_ROLE).first()

                # For Login: block if the phone/email belongs to a non-Driver account only.
                # For Register: allow — the DB uniqueness is now scoped per role, so a Customer
                # can also register as a Driver with the same phone/email.
                if other_user and otp_record.purpose == 'Login':
                    return Response(
                        {'error': 'User is not registered as Driver.'},
                        status=status.HTTP_400_BAD_REQUEST
                    )

                temp_username = f"driver_{random.randint(100000, 999999)}"
                user = User.objects.create(
                    username=temp_username,
                    email=email if email else None,
                    phone_number=phone_number if phone_number else None,
                    first_name=first_name or '',
                    last_name=last_name or '',
                    role=DRIVER_ROLE,
                    is_verified=False
                )
            else:
                user = role_user
                if first_name and not user.first_name:
                    user.first_name = first_name
                if last_name and not user.last_name:
                    user.last_name = last_name

            if email:
                user.is_email_verified = True
            if phone_number:
                user.is_phone_verified = True
            user.is_active = True
            user.is_verified = False
            user.save()

            # Ensure linked Driver record exists
            try:
                from drivers.models import Driver
                Driver.objects.get_or_create(
                    user=user,
                    defaults={
                        'license_number': f"DL{str(user.id).replace('-', '')[:8].upper()}",
                        'approval_status': Driver.ApprovalStatus.PENDING,
                        'availability_status': Driver.AvailabilityStatus.OFFLINE,
                    }
                )
            except Exception:
                pass

            tokens = issue_tokens_for_user(user, request)

            return Response({
                'status': 'OTP verified successfully',
                'access': tokens['access'],
                'refresh': tokens['refresh'],
                'user': UserSerializer(user).data
            }, status=status.HTTP_200_OK)

        otp_record.save()
        return Response({'error': 'Incorrect OTP'}, status=status.HTTP_400_BAD_REQUEST)


class DriverSignupView(APIView):
    """
    Dedicated Driver API Endpoint: Initiate Driver signup
    POST /api/v1/driver/signup/
    """
    def post(self, request):
        email = request.data.get('email')
        phone_number = request.data.get('phone_number')

        if not email and not phone_number:
            return Response({'error': 'Either email or phone_number is required for Driver signup.'}, status=status.HTTP_400_BAD_REQUEST)

        if email:
            email = email.strip()
            if not is_valid_email(email):
                return Response(
                    {'error': 'Please enter a valid email address format (e.g. name@gmail.com).'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        if email and User.objects.filter(email__iexact=email, role=DRIVER_ROLE, is_verified=True).exists():
            return Response({'error': 'Driver with this email already exists. Please log in.'}, status=status.HTTP_400_BAD_REQUEST)
        if phone_number and User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE, is_verified=True).exists():
            return Response({'error': 'Driver with this phone number already exists. Please log in.'}, status=status.HTTP_400_BAD_REQUEST)

        user = None
        if email:
            user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE, is_verified=False).first()
        elif phone_number:
            user = User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE, is_verified=False).first()

        if not user:
            temp_username = f"driver_{random.randint(100000, 999999)}"
            user = User.objects.create(
                username=temp_username,
                email=email if email else None,
                phone_number=phone_number if phone_number else None,
                role=DRIVER_ROLE,
                is_verified=False
            )

        otp_code = f"{random.randint(1000, 9999)}"
        expires_at = timezone.now() + timedelta(minutes=10)

        OTPVerification.objects.create(
            user=user,
            email=email if email else None,
            phone_number=phone_number if phone_number else None,
            otp=otp_code,
            purpose=OTPVerification.PurposeChoices.REGISTER,
            expires_at=expires_at
        )

        print(f"\n[DRIVER SIGNUP OTP GENERATED] Target: {email or phone_number} | Code: {otp_code}")

        email_sent = send_otp_email(
            email or (user.email if user else None),
            otp_code,
            target=email or phone_number,
            role='Driver',
            purpose='Register'
        )

        return Response({
            'status': 'Driver signup initiated. OTP sent successfully.',
            'user_id': str(user.id),
            'target': email or phone_number,
            'otp': otp_code,
            'email_sent': email_sent,
            'next_step': 'verify_signup_otp'
        }, status=status.HTTP_201_CREATED)


class DriverVerifySignupOTPView(APIView):
    """
    Dedicated Driver API Endpoint: Verify OTP for Driver signup
    POST /api/v1/driver/verify-signup-otp/
    """
    def post(self, request):
        user_id = request.data.get('user_id')
        email = request.data.get('email')
        phone_number = request.data.get('phone_number')
        otp_code = request.data.get('otp')

        if not otp_code or not (user_id or email or phone_number):
            return Response({'error': 'OTP code and user_id (or email/phone_number) are required.'}, status=status.HTTP_400_BAD_REQUEST)

        user = None
        if user_id:
            user = User.objects.filter(id=user_id, role=DRIVER_ROLE).first()
        elif email:
            user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE).first()
        elif phone_number:
            user = User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE).first()

        if not user:
            return Response({'error': 'Driver not found.'}, status=status.HTTP_404_NOT_FOUND)

        otp_record = OTPVerification.objects.filter(
            user=user,
            is_verified=False,
            expires_at__gte=timezone.now()
        ).order_by('-created_at').first()

        if not otp_record:
            return Response({'error': 'Invalid or expired OTP.'}, status=status.HTTP_400_BAD_REQUEST)

        otp_record.attempts += 1

        full_name = request.data.get('full_name') or request.data.get('name')
        first_name = request.data.get('first_name')
        last_name = request.data.get('last_name')

        if full_name and not (first_name or last_name):
            parts = full_name.strip().split(' ', 1)
            first_name = parts[0].strip()
            last_name = parts[1].strip() if len(parts) > 1 else ''

        operating_address = request.data.get('operating_address') or request.data.get('address')
        service_city = request.data.get('service_city') or request.data.get('city')
        operating_pincode = request.data.get('operating_pincode') or request.data.get('pincode')

        if otp_record.otp == otp_code:
            otp_record.is_verified = True
            otp_record.save()

            if user.email:
                user.is_email_verified = True
            if user.phone_number:
                user.is_phone_verified = True
            if first_name:
                user.first_name = first_name
            if last_name:
                user.last_name = last_name
            user.is_active = True
            user.is_verified = False
            user.save()

            # Ensure linked Driver record exists and update operating address
            try:
                from drivers.models import Driver
                driver, _ = Driver.objects.get_or_create(
                    user=user,
                    defaults={
                        'license_number': f"DL{str(user.id).replace('-', '')[:8].upper()}",
                        'approval_status': Driver.ApprovalStatus.PENDING,
                        'availability_status': Driver.AvailabilityStatus.OFFLINE,
                    }
                )
                if operating_address:
                    driver.operating_address = operating_address
                if service_city:
                    driver.service_city = service_city
                if operating_pincode:
                    driver.operating_pincode = operating_pincode
                driver.save()
            except Exception as ex:
                print(f"[DriverVerifySignupOTPView] Error updating driver operating address: {ex}")

            # Also create/update linked UserAddress
            if operating_address or service_city:
                try:
                    UserAddress.objects.update_or_create(
                        user=user,
                        title=UserAddress.TitleChoices.WORK,
                        defaults={
                            'address_line_1': operating_address or f"Riding Base - {service_city or 'City'}",
                            'city': service_city or 'Delhi NCR',
                            'postal_code': operating_pincode or '110001',
                            'state': 'Delhi NCR',
                            'country': 'India',
                            'is_default': True,
                        }
                    )
                except Exception as ex:
                    print(f"[DriverVerifySignupOTPView] Error saving UserAddress: {ex}")

            tokens = issue_tokens_for_user(user, request)

            return Response({
                'status': 'Driver OTP verified successfully.',
                'access': tokens['access'],
                'refresh': tokens['refresh'],
                'user_id': str(user.id),
                'user': UserSerializer(user).data,
                'next_step': 'complete_profile'
            }, status=status.HTTP_200_OK)

        otp_record.save()
        return Response({'error': 'Incorrect OTP.'}, status=status.HTTP_400_BAD_REQUEST)


class DriverCompleteProfileView(APIView):
    """
    Dedicated Driver API Endpoint: Complete Driver Profile
    POST /api/v1/driver/complete-profile/
    """
    def post(self, request):
        user_id = request.data.get('user_id')
        full_name = request.data.get('full_name') or request.data.get('name')
        first_name = request.data.get('first_name')
        last_name = request.data.get('last_name')
        email = request.data.get('email')
        phone_number = request.data.get('phone_number')
        operating_address = request.data.get('operating_address') or request.data.get('address')
        service_city = request.data.get('service_city') or request.data.get('city')
        operating_pincode = request.data.get('operating_pincode') or request.data.get('pincode')

        if full_name and not (first_name or last_name):
            parts = full_name.strip().split(' ', 1)
            first_name = parts[0].strip()
            last_name = parts[1].strip() if len(parts) > 1 else ''

        if not user_id and hasattr(request, 'user') and request.user and request.user.is_authenticated:
            user = request.user
        elif user_id:
            user = User.objects.filter(id=user_id, role=DRIVER_ROLE).first()
        else:
            user = None

        if not user:
            return Response({'error': 'Driver not found.'}, status=status.HTTP_404_NOT_FOUND)

        if first_name: user.first_name = first_name
        if last_name: user.last_name = last_name

        if email:
            email = email.strip()
            if not is_valid_email(email):
                return Response({'error': 'Please enter a valid email address format (e.g. name@gmail.com).'}, status=status.HTTP_400_BAD_REQUEST)
            if not user.email:
                if User.objects.filter(email__iexact=email, role=DRIVER_ROLE).exclude(id=user.id).exists():
                    return Response({'error': 'This email is already in use by another driver.'}, status=status.HTTP_400_BAD_REQUEST)
                user.email = email
            elif user.email.lower() != email.lower():
                if User.objects.filter(email__iexact=email, role=DRIVER_ROLE).exclude(id=user.id).exists():
                    return Response({'error': 'This email is already in use by another driver.'}, status=status.HTTP_400_BAD_REQUEST)
                user.email = email

        if phone_number and not user.phone_number:
            if User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE).exclude(id=user.id).exists():
                return Response({'error': 'This phone number is already in use by another driver.'}, status=status.HTTP_400_BAD_REQUEST)
            user.phone_number = phone_number

        user.save()

        # Update linked Driver record operating address
        try:
            from drivers.models import Driver
            driver = Driver.objects.filter(user=user).first()
            if driver:
                if operating_address:
                    driver.operating_address = operating_address
                if service_city:
                    driver.service_city = service_city
                if operating_pincode:
                    driver.operating_pincode = operating_pincode
                driver.save()
        except Exception as ex:
            print(f"[DriverCompleteProfileView] Error updating driver operating address: {ex}")

        # Update UserAddress record
        if operating_address or service_city:
            try:
                UserAddress.objects.update_or_create(
                    user=user,
                    title=UserAddress.TitleChoices.WORK,
                    defaults={
                        'address_line_1': operating_address or f"Riding Base - {service_city or 'City'}",
                        'city': service_city or 'Delhi NCR',
                        'postal_code': operating_pincode or '110001',
                        'state': 'Delhi NCR',
                        'country': 'India',
                        'is_default': True,
                    }
                )
            except Exception as ex:
                print(f"[DriverCompleteProfileView] Error saving UserAddress: {ex}")

        return Response({
            'status': 'Driver profile completed successfully.',
            'user': UserSerializer(user).data
        }, status=status.HTTP_200_OK)


class DriverGoogleAuthView(APIView):
    """
    Dedicated Driver (Captain) API Endpoint: Google Authentication for Driver
    POST /api/v1/driver/google-auth/
    Body: { "token": "<google_id_token>" }
    """
    def post(self, request):
        import logging
        from .google_auth import verify_google_id_token
        logger = logging.getLogger(__name__)

        token = request.data.get('token') or request.data.get('credential')
        if not token:
            return Response({'error': 'Google ID token (token or credential) is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            info = verify_google_id_token(token)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_401_UNAUTHORIZED)

        email = info['email']
        first_name = info['given_name'] or request.data.get('first_name', '')
        last_name = info['family_name'] or request.data.get('last_name', '')

        user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE).first()

        if not user:
            other_user = User.objects.filter(email__iexact=email).first()
            if other_user:
                return Response({'error': 'User is not registered as Driver.'}, status=status.HTTP_400_BAD_REQUEST)

            base_uname = email.split('@')[0]
            temp_username = base_uname if not User.objects.filter(username=base_uname, role=DRIVER_ROLE).exists() else f"{base_uname}_{random.randint(100, 999)}"
            user = User.objects.create(
                username=temp_username,
                email=email,
                first_name=first_name,
                last_name=last_name,
                role=DRIVER_ROLE,
                is_active=True,
                is_verified=True,
                is_email_verified=True,
            )
            logger.info("Driver created via Google Auth | user_id=%s email=%s", user.id, email)
        elif not user.is_active:
            user.is_active = True
            user.save(update_fields=['is_active'])

        otp_code = f"{random.randint(1000, 9999)}"
        expires_at = timezone.now() + timedelta(minutes=10)
        OTPVerification.objects.filter(
            email__iexact=email,
            is_verified=False
        ).update(expires_at=timezone.now())

        otp_record = OTPVerification.objects.create(
            user=user,
            email=email,
            otp=otp_code,
            purpose=OTPVerification.PurposeChoices.LOGIN,
            expires_at=expires_at
        )

        logger.info("Driver Google OTP generated | user_id=%s email=%s code=%s", user.id, email, otp_code)
        print(f"\n[DRIVER GOOGLE OTP GENERATED] Target: {email} | Code: {otp_code}", flush=True)
        email_sent = send_otp_email(email, otp_code)

        return Response({
            'status': 'OTP sent to your Gmail address. Please verify to continue.' if email_sent else 'OTP generated. Please verify to continue.',
            'otp_required': True,
            'next_step': 'verify_otp',
            'otp_id': str(otp_record.id),
            'user_id': str(user.id),
            'email': email,
            'email_sent': email_sent,
        }, status=status.HTTP_200_OK)


class DriverResendOTPView(APIView):
    """
    Dedicated Driver API Endpoint: Resend OTP
    POST /api/v1/driver/auth/resend-otp/

    Body:
        phone_number  OR  email   (required)
        purpose                   (optional, default: 'Login')

    Behaviour:
        - Enforces a 30-second cooldown between resends.
        - Invalidates (expires) all previous pending OTPs for the target.
        - Generates and stores a fresh OTP valid for 10 minutes.
        - Returns the new OTP in the response (for dev/testing; remove in production).
    """

    COOLDOWN_SECONDS = 30

    def post(self, request):
        phone_number = request.data.get('phone_number')
        email = request.data.get('email')
        purpose = request.data.get('purpose', 'Login')

        if not phone_number and not email:
            return Response(
                {'error': 'Either phone_number or email is required.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # ── Cooldown check ──────────────────────────────────────────────────
        recent_query = OTPVerification.objects.filter(is_verified=False)
        if email:
            recent_query = recent_query.filter(email__iexact=email)
        elif phone_number:
            recent_query = recent_query.filter(phone_number=phone_number)

        last_otp = recent_query.order_by('-created_at').first()
        if last_otp:
            elapsed = (timezone.now() - last_otp.created_at).total_seconds()
            if elapsed < self.COOLDOWN_SECONDS:
                wait = int(self.COOLDOWN_SECONDS - elapsed)
                return Response(
                    {'error': f'Please wait {wait} second(s) before requesting a new OTP.'},
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )

        # ── Invalidate all previous pending OTPs for this target ────────────
        recent_query.update(expires_at=timezone.now())

        # ── Find associated driver user (if already exists) ─────────────────
        associated_user = None
        if phone_number:
            associated_user = User.objects.filter(phone_number=phone_number, role=DRIVER_ROLE).first()
        elif email:
            associated_user = User.objects.filter(email__iexact=email, role=DRIVER_ROLE).first()

        # ── Generate new OTP ────────────────────────────────────────────────
        otp_code = f"{random.randint(1000, 9999)}"
        expires_at = timezone.now() + timedelta(minutes=10)

        otp_record = OTPVerification.objects.create(
            phone_number=phone_number if phone_number else None,
            email=email if email else None,
            user=associated_user,
            otp=otp_code,
            purpose=purpose,
            expires_at=expires_at,
        )

        print(f"\n[DRIVER RESEND OTP] Target: {email or phone_number} | Code: {otp_code}")

        recipient_email = email or (associated_user.email if associated_user else None)
        email_sent = send_otp_email(
            recipient_email,
            otp_code,
            target=email or phone_number,
            role='Driver',
            purpose=purpose
        )

        return Response({
            'status': 'OTP resent successfully',
            'otp_id': otp_record.id,
            'target': email or phone_number,
            'otp': otp_code,
            'email_sent': email_sent,
            'expires_in_seconds': 600,
        }, status=status.HTTP_201_CREATED)
