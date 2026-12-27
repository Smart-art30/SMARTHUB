
from .models import NotificationRecipient


def navbar_notifications(request):

    if not request.user.is_authenticated:
        return {
            "unread_notification_count": 0,
            "recent_notifications": [],
        }

    recipients = (
        NotificationRecipient.objects
        .filter(user=request.user)
        .select_related("notification")
        .order_by("-notification__created_at")
    )

    unread_count = recipients.filter(read_at__isnull=True).count()

    recent_notifications = recipients[:5]

    return {
        "unread_notification_count": unread_count,
        "recent_notifications": [
            {
                "title": item.notification.title,
                "message": item.notification.message,
                "created_at": item.notification.created_at,
                "is_read": item.is_read,
            }
            for item in recent_notifications
        ],
    }
