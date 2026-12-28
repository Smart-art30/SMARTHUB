from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST
from django.http import JsonResponse
from django.core.cache import cache
from .models import Conversation
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_POST, require_http_methods
from django.urls import reverse
from .models import (
    Conversation,
    Message,
    Notification,
    NotificationRecipient,
)
User = get_user_model()


@login_required
def create_teacher_notification(request):
    return manage_teacher_notifications(request)


@login_required
@require_POST
def mark_notification_read(request, recipient_id):

    recipient = get_object_or_404(
        NotificationRecipient,
        id=recipient_id,
        user=request.user,
        notification__channel='in_app',
        notification__status='sent',
    )

    if recipient.read_at is None:
        recipient.read_at = timezone.now()
        recipient.save(update_fields=['read_at'])

    messages.success(request, 'Notification marked as read.')

    return redirect('dashboard:teacher_dashboard')

from django.db.models import Count, Q


@login_required
def notification_history(request):

    if not (
        request.user.is_superuser
        or getattr(request.user, 'role', '') == 'schooladmin'
    ):
        raise PermissionDenied

    school = getattr(request.user, 'school', None)

    if school is None:
        raise PermissionDenied

    notifications = (
        Notification.objects
        .filter(school=school)
        .annotate(
            recipient_count=Count('recipients', distinct=True),
            read_count=Count(
                'recipients',
                filter=Q(recipients__read_at__isnull=False),
                distinct=True
            )
        )
        .order_by('-created_at')
    )

    return render(
        request,
        'notifications/notification_history.html',
        {'notifications': notifications}
    )

@login_required
def manage_teacher_notifications(request):
    if not (
        request.user.is_superuser
        or getattr(request.user, "role", "") == "schooladmin"
    ):
        raise PermissionDenied

    school = getattr(request.user, "school", None)

    if school is None:
        raise PermissionDenied("Your account is not linked to a school.")

    teachers = User.objects.filter(
        teacher__school=school
    ).distinct().order_by("first_name", "last_name")

    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        message = request.POST.get("message", "").strip()
        notification_type = request.POST.get("notification_type", "general")
        recipient_type = request.POST.get("recipient_type", "all")
        scheduled_value = request.POST.get("scheduled_for", "").strip()

        if not title or not message:
            messages.error(request, "Enter both a title and a message.")
            return redirect("notifications:manage_teacher_notifications")

        if notification_type not in dict(Notification.NOTIFICATION_TYPE_CHOICES):
            messages.error(request, "Invalid notification category.")
            return redirect("notifications:manage_teacher_notifications")

        if recipient_type == "selected":
            selected_ids = request.POST.getlist("recipients")
            recipients = teachers.filter(id__in=selected_ids)
        else:
            recipients = teachers

        if not recipients.exists():
            messages.error(request, "Select at least one teacher.")
            return redirect("notifications:manage_teacher_notifications")

        scheduled_for = None

        if scheduled_value:
            scheduled_for = parse_datetime(scheduled_value)

            if scheduled_for is None:
                messages.error(request, "Invalid scheduled date and time.")
                return redirect("notifications:manage_teacher_notifications")

            if timezone.is_naive(scheduled_for):
                scheduled_for = timezone.make_aware(
                    scheduled_for,
                    timezone.get_current_timezone()
                )

        now = timezone.now()
        is_future = scheduled_for is not None and scheduled_for > now

        with transaction.atomic():
            notification = Notification.objects.create(
                school=school,
                created_by=request.user,
                title=title,
                message=message,
                notification_type=notification_type,
                channel="in_app",
                scheduled_for=scheduled_for,
                status="pending" if is_future else "sent",
                sent_at=None if is_future else now,
            )

            NotificationRecipient.objects.bulk_create([
                NotificationRecipient(
                    notification=notification,
                    user=teacher
                )
                for teacher in recipients
            ])

        messages.success(
            request,
            f"Notification created for {recipients.count()} teacher(s)."
        )

        return redirect("notifications:manage_teacher_notifications")

    notification_history = (
        Notification.objects
        .filter(school=school)
        .annotate(
            recipient_count=Count("recipients", distinct=True),
            read_count=Count(
                "recipients",
                filter=Q(recipients__read_at__isnull=False),
                distinct=True
            )
        )
        .order_by("-created_at")[:30]
    )

    return render(
        request,
        "notifications/manage_teacher_notifications.html",
        {
            "teachers": teachers,
            "teacher_count": teachers.count(),
            "notification_types": Notification.NOTIFICATION_TYPE_CHOICES,
            "notification_history": notification_history,
        }
    )
@login_required
def notification_list(request):

    now = timezone.now()

    recipients = (
        NotificationRecipient.objects
        .filter(
            user=request.user,
            notification__channel="in_app",
            notification__status="sent",
        )
        .filter(
            Q(notification__scheduled_for__isnull=True)
            | Q(notification__scheduled_for__lte=now)
        )
        .select_related("notification")
        .order_by("-created_at")
    )

    unread_count = recipients.filter(
        read_at__isnull=True
    ).count()

    return render(
        request,
        "notifications/notification_list.html",
        {
            "notifications": recipients,
            "unread_count": unread_count,
        }
    )


# ============================================================
# PRIVATE MESSAGING — ADMINISTRATOR AND TEACHER COMMUNICATION
# ============================================================

def get_messaging_school(user):
    """
    Determine the school associated with the logged-in user.
    """

    if getattr(user, "role", "") == "teacher":
        teacher = getattr(user, "teacher", None)
        return teacher.school if teacher else None

    return getattr(user, "school", None)


def get_messaging_recipients(user, school):
    """
    Administrators can message teachers.
    Teachers can message administrators from their school.
    """

    if getattr(user, "role", "") == "schooladmin":
        return User.objects.filter(
            teacher__school=school
        ).distinct().order_by("first_name", "last_name")

    if getattr(user, "role", "") == "teacher":
        # Filter administrators belonging to this school.
        admins = User.objects.filter(role="schooladmin")

        return [
            admin for admin in admins
            if getattr(admin, "school", None) == school
        ]

    return []


@login_required
def message_inbox(request):

    school = get_messaging_school(request.user)

    if school is None:
        raise PermissionDenied(
            "Your account is not linked to a school."
        )

    conversations = (
        Conversation.objects
        .filter(
            school=school,
            participants=request.user
        )
        .prefetch_related("messages", "participants")
        .distinct()
        .order_by("-updated_at")
    )

    unread_count = Message.objects.filter(
        recipient=request.user,
        conversation__school=school,
        read_at__isnull=True
    ).count()

    return render(
        request,
        "notifications/message_inbox.html",
        {
            "conversations": conversations,
            "unread_count": unread_count,
        }
    )


@login_required
def new_message(request):

    school = get_messaging_school(request.user)

    if school is None:
        raise PermissionDenied(
            "Your account is not linked to a school."
        )

    recipients = get_messaging_recipients(
        request.user,
        school
    )

    if request.method == "POST":

        recipient_id = request.POST.get("recipient")
        subject = request.POST.get("subject", "").strip()
        body = request.POST.get("body", "").strip()

        if not recipient_id or not body:
            messages.error(
                request,
                "Select a recipient and enter your message."
            )

            return redirect("notifications:new_message")

        recipient = get_object_or_404(
            User,
            pk=recipient_id
        )

        # Prevent messaging users outside the permitted directory.
        if not any(
            str(person.pk) == str(recipient.pk)
            for person in recipients
        ):
            raise PermissionDenied(
                "You cannot message this user."
            )

        if recipient.pk == request.user.pk:
            messages.error(
                request,
                "You cannot send a message to yourself."
            )
            return redirect("notifications:new_message")

        with transaction.atomic():

            conversation = Conversation.objects.create(
                school=school,
                subject=subject or "New conversation",
                created_by=request.user
            )

            conversation.participants.add(
                request.user,
                recipient
            )

            Message.objects.create(
                conversation=conversation,
                sender=request.user,
                recipient=recipient,
                body=body
            )

        messages.success(
            request,
            "Your message has been sent."
        )

        return redirect(
            "notifications:conversation_detail",
            conversation_id=conversation.id
        )

    return render(
        request,
        "notifications/new_message.html",
        {
            "recipients": recipients,
        }
    )

@login_required
def conversation_detail(request, conversation_id):

    school = get_messaging_school(request.user)

    if school is None:
        raise PermissionDenied(
            "Your account is not linked to a school."
        )

    conversation = get_object_or_404(
        Conversation.objects.prefetch_related(
            "participants",
            "messages__sender",
            "messages__recipient"
        ),
        id=conversation_id,
        school=school,
        participants=request.user
    )

    if request.method == "POST":

        body = request.POST.get("body", "").strip()

        if not body:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({
                    "success": False,
                    "error": "Enter a message before sending."
                }, status=400)

            messages.error(
                request,
                "Enter a message before sending."
            )

            return redirect(
                "notifications:conversation_detail",
                conversation_id=conversation.id
            )

        recipient = conversation.participants.exclude(
            pk=request.user.pk
        ).first()

        if recipient is None:
            raise PermissionDenied(
                "This conversation has no other participant."
            )

        with transaction.atomic():

            new_message = Message.objects.create(
                conversation=conversation,
                sender=request.user,
                recipient=recipient,
                body=body
            )

            conversation.save(update_fields=["updated_at"])

        # AJAX requests must receive JSON, not a redirect.
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":

            return JsonResponse({
                "success": True,
                "message": {
                    "id": new_message.id,
                    "body": new_message.body,
                    "time": timezone.localtime(
                        new_message.created_at
                    ).strftime("%H:%M"),
                }
            })

        return redirect(
            "notifications:conversation_detail",
            conversation_id=conversation.id
        )

    # Mark incoming messages as read.
    Message.objects.filter(
        conversation=conversation,
        recipient=request.user,
        read_at__isnull=True
    ).update(read_at=timezone.now())

    conversation_messages = conversation.messages.select_related(
        "sender",
        "recipient"
    ).order_by("created_at")

    other_participant = conversation.participants.exclude(
        pk=request.user.pk
    ).first()

    return render(
        request,
        "notifications/conversation_detail.html",
        {
            "conversation": conversation,
            "conversation_messages": conversation_messages,
            "other_participant": other_participant,
        }
    )

@login_required
@require_GET
def conversation_messages(request, conversation_id):

    school = get_messaging_school(request.user)

    if school is None:
        raise PermissionDenied(
            "Your account is not linked to a school."
        )

    conversation = get_object_or_404(
        Conversation,
        id=conversation_id,
        school=school,
        participants=request.user
    )

    try:
        after_id = int(request.GET.get("after", 0))
    except (TypeError, ValueError):
        after_id = 0

    if after_id < 0:
        return JsonResponse({
            "success": False,
            "error": "Invalid message ID."
        }, status=400)

    # Mark incoming messages as read.
    Message.objects.filter(
        conversation=conversation,
        recipient=request.user,
        read_at__isnull=True
    ).update(read_at=timezone.now())

    new_messages = (
        Message.objects
        .filter(
            conversation=conversation,
            id__gt=after_id
        )
        .select_related("sender")
        .order_by("id")[:200]
    )

    messages_data = []

    for message in new_messages:

        sender = message.sender
        created = timezone.localtime(message.created_at)

        profile_image = getattr(sender, "profile_image", None)

        try:
            image_url = profile_image.url if profile_image else ""
        except (ValueError, AttributeError):
            image_url = ""

        messages_data.append({
            "id": message.id,
            "body": message.body,
            "time": created.strftime("%H:%M"),
            "date_key": created.strftime("%Y-%m-%d"),
            "date_label": created.strftime("%A, %d %b %Y"),
            "is_mine": message.sender_id == request.user.id,
            "read": message.read_at is not None,
            "sender_name": (
                sender.get_full_name() or sender.username
            ),
            "sender_username": sender.username,
            "sender_profile_url": reverse(
                "accounts:user_profile",
                args=[sender.username]
            ),
            "sender_image_url": image_url,
            "sender_initial": (
                sender.first_name or sender.username
            )[:1].upper(),
        })

    read_message_ids = list(
        Message.objects.filter(
            conversation=conversation,
            sender=request.user,
            read_at__isnull=False
        ).values_list("id", flat=True)
    )

    latest_id = (
        Message.objects
        .filter(conversation=conversation)
        .order_by("-id")
        .values_list("id", flat=True)
        .first()
        or 0
    )

    return JsonResponse({
        "success": True,
        "messages": messages_data,
        "read_message_ids": read_message_ids,
        "latest_id": latest_id,
    })

def messaging_notifications(request):
    if not request.user.is_authenticated:
        return {
            "unread_messages_count": 0,
        }

    school = get_messaging_school(request.user)

    if school is None:
        return {
            "unread_messages_count": 0,
        }

    unread_messages_count = Message.objects.filter(
        recipient=request.user,
        conversation__school=school,
        read_at__isnull=True
    ).count()

    return {
        "unread_messages_count": unread_messages_count,
    }

@login_required
def message_notification_status(request):

    school = get_messaging_school(request.user)

    if school is None:
        return JsonResponse({
            "unread_count": 0,
            "new_messages": [],
        })

    unread_messages = (
        Message.objects
        .filter(
            recipient=request.user,
            conversation__school=school,
            read_at__isnull=True,
        )
        .select_related("sender", "conversation")
        .order_by("-created_at")[:10]
    )

    unread_count = Message.objects.filter(
        recipient=request.user,
        conversation__school=school,
        read_at__isnull=True,
    ).count()

    new_messages = []

    for message in unread_messages:
        new_messages.append({
            "id": message.id,
            "sender": (
                message.sender.get_full_name()
                or message.sender.username
            ),
            "subject": message.conversation.subject,
            "body": message.body[:100],
            "url": reverse(
                "notifications:conversation_detail",
                kwargs={
                    "conversation_id": message.conversation.id
                }
            ),
        })

    return JsonResponse({
        "unread_count": unread_count,
        "new_messages": new_messages,
    })


import json
from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

TYPING_TTL = 5  # seconds


@login_required
@require_http_methods(["GET", "POST"])
def typing_status(request, conversation_id):
    school = get_messaging_school(request.user)
    if school is None:
        raise PermissionDenied("Your account is not linked to a school.")

    conversation = get_object_or_404(
        Conversation,
        id=conversation_id,
        school=school,
        participants=request.user,
    )

    if request.method == "POST":
        try:
            payload = json.loads(request.body or b"{}")
        except (json.JSONDecodeError, ValueError):
            payload = {}

        is_typing = payload.get("typing") is True
        key = f"typing:{conversation_id}:{request.user.id}"

        if is_typing:
            cache.set(
                key,
                request.user.get_full_name() or request.user.username,
                TYPING_TTL,
            )
        else:
            cache.delete(key)

        return JsonResponse({"ok": True})

    other_ids = (
        conversation.participants
        .exclude(id=request.user.id)
        .values_list("id", flat=True)
    )

    typing_names = [
        name
        for uid in other_ids
        if (name := cache.get(f"typing:{conversation_id}:{uid}"))
    ]

    if not typing_names:
        return JsonResponse({"typing": False})

    if len(typing_names) == 1:
        label = f"{typing_names[0]} is typing"
    else:
        label = (
            f"{typing_names[0]} and {len(typing_names) - 1} "
            f"other{'s' if len(typing_names) > 2 else ''} are typing"
        )

    return JsonResponse({
        "typing": True,
        "name": label,
        "users": typing_names,
    })

@login_required
@require_GET
def dashboard_live_status(request):
    """
    Return live unread messages and notifications for teachers
    and school administrators.
    Only returns records belonging to the logged-in user's school.
    """

    user = request.user
    role = getattr(user, "role", "")

    if not (
        user.is_superuser
        or role in ("schooladmin", "teacher")
    ):
        raise PermissionDenied

    school = get_messaging_school(user)

    if school is None:
        return JsonResponse({
            "success": True,
            "unread_messages_count": 0,
            "unread_notifications_count": 0,
            "messages": [],
            "notifications": [],
        })

    now = timezone.now()

    # --------------------------------------------------
    # UNREAD MESSAGES
    # --------------------------------------------------

    unread_messages = (
        Message.objects
        .filter(
            recipient=user,
            conversation__school=school,
            read_at__isnull=True,
        )
        .select_related("sender", "conversation")
        .order_by("-created_at")
    )

    unread_messages_count = unread_messages.count()

    recent_messages = []

    for message in unread_messages[:5]:
        recent_messages.append({
            "id": message.id,
            "sender": (
                message.sender.get_full_name()
                or message.sender.username
            ),
            "subject": message.conversation.subject,
            "body": message.body[:120],
            "time": timezone.localtime(
                message.created_at
            ).strftime("%d %b, %H:%M"),
            "url": reverse(
                "notifications:conversation_detail",
                kwargs={
                    "conversation_id": message.conversation_id
                }
            ),
        })

    # --------------------------------------------------
    # UNREAD IN-APP NOTIFICATIONS
    # --------------------------------------------------

    unread_notifications = (
        NotificationRecipient.objects
        .filter(
            user=user,
            read_at__isnull=True,
            notification__school=school,
            notification__channel="in_app",
            notification__status="sent",
        )
        .filter(
            Q(notification__scheduled_for__isnull=True)
            | Q(notification__scheduled_for__lte=now)
        )
        .select_related("notification")
        .order_by("-created_at")
    )

    unread_notifications_count = unread_notifications.count()

    recent_notifications = []

    for recipient in unread_notifications[:5]:
        notification = recipient.notification

        recent_notifications.append({
            "id": recipient.id,
            "title": notification.title,
            "message": notification.message[:120],
            "type": notification.get_notification_type_display(),
            "time": timezone.localtime(
                notification.created_at
            ).strftime("%d %b, %H:%M"),
            "url": reverse(
                "notifications:notification_list"
            ),
        })

    return JsonResponse({
        "success": True,
        "unread_messages_count": unread_messages_count,
        "unread_notifications_count": unread_notifications_count,
        "messages": recent_messages,
        "notifications": recent_notifications,
    })
