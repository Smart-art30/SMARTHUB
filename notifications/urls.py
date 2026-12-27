
from django.urls import path
from . import views

app_name = "notifications"

urlpatterns = [

    # Existing notification system
    path(
        "create/",
        views.create_teacher_notification,
        name="create_teacher_notification",
    ),

    path(
        "list/",
        views.notification_list,
        name="notification_list",
    ),

    path(
        "read/<int:recipient_id>/",
        views.mark_notification_read,
        name="mark_notification_read",
    ),

    path(
        "admin/teachers/",
        views.manage_teacher_notifications,
        name="manage_teacher_notifications",
    ),

    path(
        "history/",
        views.notification_history,
        name="notification_history",
    ),

    # New private messaging system
    path(
        "messages/",
        views.message_inbox,
        name="message_inbox",
    ),

    path(
        "messages/new/",
        views.new_message,
        name="new_message",
    ),

    path(
        "messages/<int:conversation_id>/",
        views.conversation_detail,
        name="conversation_detail",
    ),
    path(
    "messages/notification-status/",
    views.message_notification_status,
    name="message_notification_status"
),
path(
    "messages/<int:conversation_id>/typing/",
    views.typing_status,
    name="typing_status"
),
]
