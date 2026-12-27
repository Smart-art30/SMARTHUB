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

            Message.objects.create(
                conversation=conversation,
                sender=request.user,
                recipient=recipient,
                body=body
            )

            conversation.save(update_fields=["updated_at"])

        return redirect(
            "notifications:conversation_detail",
            conversation_id=conversation.id
        )

    # Mark messages addressed to the current user as read.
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
                message.sender.first_name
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

TYPING_TTL = 5  # seconds


@require_http_methods(["GET", "POST"])
def typing_status(request, conversation_id):
    conversation = get_object_or_404(Conversation, id=conversation_id)

    # Optional: ensure the user is a participant
    # if not conversation.participants.filter(id=request.user.id).exists():
    #     return JsonResponse({"typing": False}, status=403)

    if request.method == "POST":
        import json
        try:
            payload = json.loads(request.body or "{}")
        except json.JSONDecodeError:
            payload = {}
        is_typing = bool(payload.get("typing"))

        key = f"typing:{conversation_id}:{request.user.id}"
        if is_typing:
            cache.set(key, request.user.get_full_name() or request.user.username, TYPING_TTL)
        else:
            cache.delete(key)
        return JsonResponse({"ok": True})

    # GET: is anyone else typing?
    # We can't enumerate cache keys portably, so track participants and check each
    other_ids = (
        conversation.participants
        .exclude(id=request.user.id)
        .values_list("id", flat=True)
    )
    for uid in other_ids:
        name = cache.get(f"typing:{conversation_id}:{uid}")
        if name:
            return JsonResponse({"typing": True, "name": f"{name} is typing"})

    return JsonResponse({"typing": False})