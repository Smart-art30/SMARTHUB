from django.core.mail import send_mail
from django.conf import settings

from .models import Notification


def send_notification(
    user,
    school,
    title,
    message,
    notification_type="general",
    email=False
):
    notification = Notification.objects.create(
        user=user,
        school=school,
        title=title,
        message=message,
        notification_type=notification_type,
        channel="in_app"
    )

    if email and user.email:
        send_mail(
            subject=title,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=True
        )

    return notification